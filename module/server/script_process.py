# This Python file uses the following encoding: utf-8
# @author runhey
# 脚本进程
# github https://github.com/runhey
from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import queue
import signal
import sys
import time
from asyncio import CancelledError, QueueEmpty, sleep
from enum import Enum

from module.logger import logger
from module.server.config_manager import ConfigManager
from module.server.script_websocket import ScriptWSManager


class ScriptState(int, Enum):
    INACTIVE = 0
    RUNNING = 1
    WARNING = 2
    UPDATING = 3


class _GracefulExit(BaseException):
    """Internal signal-triggered clean shutdown exception."""


class ScriptProcess(ScriptWSManager):

    def __init__(self, config_name: str) -> None:
        super().__init__()
        ConfigManager.validate_config_name(config_name)
        if config_name not in ConfigManager.all_script_files():
            raise FileNotFoundError(f'{config_name}.json not found')
        self.config_name = config_name
        # Lazily allocated only when start() is called to avoid leaking pipes/queues per role.
        self.log_pipe_out = None
        self.log_pipe_in = None
        self.state_queue = None
        self.state: ScriptState = ScriptState.INACTIVE
        self._process: multiprocessing.Process | None = None
        self._state_task: asyncio.Task | None = None
        self._log_task: asyncio.Task | None = None

    def _close_ipc(self) -> None:
        for pipe in (self.log_pipe_out, self.log_pipe_in):
            if pipe is not None:
                with contextlib.suppress(Exception):
                    pipe.close()
        self.log_pipe_out = None
        self.log_pipe_in = None

        if self.state_queue is not None:
            with contextlib.suppress(Exception):
                self.state_queue.close()
            with contextlib.suppress(Exception):
                self.state_queue.cancel_join_thread()
            self.state_queue = None

    async def _cancel_broadcast_tasks(self) -> None:
        tasks = [t for t in (self._state_task, self._log_task) if t is not None and not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._state_task = None
        self._log_task = None

    async def start(self):
        # 已经运行的实例无需再次启动，避免多个 worker 同时操作同一个游戏。
        if self._process and self._process.is_alive():
            await self.broadcast_state({"state": self.state})
            return

        await self._cancel_broadcast_tasks()
        self._close_ipc()

        self.log_pipe_out, self.log_pipe_in = multiprocessing.Pipe(False)
        self.state_queue = multiprocessing.Queue()
        self.state = ScriptState.RUNNING
        await self.broadcast_state({"state": self.state})

        self._process = multiprocessing.Process(
            target=func,
            args=(self.config_name, self.state_queue, self.log_pipe_in),
            name=self.config_name,
            daemon=True,
        )
        self._process.start()
        # Close child-owned write end in parent so parent detects EOF when child exits.
        with contextlib.suppress(Exception):
            self.log_pipe_in.close()
        self.log_pipe_in = None

        loop = asyncio.get_running_loop()
        self._state_task = loop.create_task(
            self.coroutine_broadcast_state(),
            name=f'coroutine_state_{self.config_name}',
        )
        self._log_task = loop.create_task(
            self.coroutine_broadcast_log(),
            name=f'coroutine_log_{self.config_name}',
        )

    async def stop(self):
        self.state = ScriptState.INACTIVE
        await self.broadcast_state({"state": self.state})
        proc = self._process
        self._process = None
        try:
            if proc is None:
                logger.warning(f'Script {self.config_name} process is not running')
            else:
                if proc.is_alive():
                    proc.terminate()
                    await asyncio.to_thread(proc.join, 2.0)
                if proc.is_alive():
                    logger.error(f'Script {self.config_name} subprocess terminate failed; killing')
                    proc.kill()
                    await asyncio.to_thread(proc.join, 5.0)
                else:
                    await asyncio.to_thread(proc.join, 0.5)
                with contextlib.suppress(Exception):
                    proc.close()
        finally:
            await self._cancel_broadcast_tasks()
            self._close_ipc()

    def _is_child_alive(self) -> bool:
        proc = self._process
        return proc is not None and proc.is_alive()

    async def coroutine_broadcast_state(self):
        try:
            while True:
                q = self.state_queue
                if q is None:
                    return
                if self.state == ScriptState.INACTIVE:
                    return
                try:
                    data = q.get_nowait()
                except (queue.Empty, QueueEmpty):
                    if not self._is_child_alive():
                        if self.state == ScriptState.RUNNING:
                            self.state = ScriptState.INACTIVE
                            await self.broadcast_state({"state": self.state})
                        return
                    await sleep(0.5)
                    continue
                except (OSError, ValueError):
                    return
                except Exception as exc:
                    logger.error(f'[{self.config_name}] State queue error: {exc}')
                    await sleep(0.5)
                    continue

                if not data:
                    await sleep(0.2)
                    continue
                if 'state' in data and data['state'] == ScriptState.WARNING:
                    self.state = ScriptState.WARNING
                await self.broadcast_state(data)
                await sleep(0.05)
        except CancelledError:
            logger.info(f'{self.config_name} state coroutine cancelled')
            return

    async def coroutine_broadcast_log(self):
        try:
            while True:
                pipe = self.log_pipe_out
                if pipe is None:
                    return
                if self.state == ScriptState.INACTIVE:
                    return
                try:
                    has_data = pipe.poll()
                except (OSError, ValueError):
                    return
                if not has_data:
                    if not self._is_child_alive():
                        return
                    await sleep(0.25)
                    continue
                try:
                    log = pipe.recv()
                except (EOFError, OSError, ValueError):
                    logger.info(f'[{self.config_name}] log pipe closed (EOF)')
                    return
                except Exception as exc:
                    logger.error(f'[{self.config_name}] Log pipe error: {exc}')
                    await sleep(0.25)
                    continue

                if log:
                    await self.broadcast_log(log)
                await sleep(0.02)
        except CancelledError:
            logger.info(f'{self.config_name} log coroutine cancelled')
            return


def func(config: str, state_queue: multiprocessing.Queue, log_pipe_in) -> None:
    stop_requested = [False]

    def signal_handler(signum, frame):
        # Strictly async-signal-safe: never touch logger locks or close pipes/queues here.
        stop_requested[0] = True
        raise _GracefulExit()

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    def start_log() -> None:
        try:
            from module.logger import set_file_logger, set_func_logger
            set_file_logger(name=config)
            set_func_logger(log_pipe_in.send)
        except Exception as e:
            logger.exception('Start log error')
            logger.error(f'Error: {e}')
            raise

    try:
        start_log()
        from script import Script
        script = Script(config_name=config)
        script.state_queue = state_queue
        script.loop()
    except _GracefulExit:
        return
    except SystemExit as e:
        if stop_requested[0]:
            return
        logger.info(f'Script {config} process exit')
        logger.error(f'Error: {e}')
        with contextlib.suppress(Exception):
            state_queue.put({"state": ScriptState.WARNING})
        time.sleep(0.1)
        sys.exit(-1)
    except Exception as e:
        logger.exception(f'Run script {config} error')
        logger.error(f'Error: {e}')
        with contextlib.suppress(Exception):
            state_queue.put({"state": ScriptState.WARNING})
        raise
    finally:
        with contextlib.suppress(Exception):
            log_pipe_in.close()
        with contextlib.suppress(Exception):
            state_queue.close()
            state_queue.cancel_join_thread()
