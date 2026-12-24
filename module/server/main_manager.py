# This Python file uses the following encoding: utf-8
# @author runhey
# 主进程的管理
# github https://github.com/runhey
from __future__ import annotations

from module.config.config import Config
from module.logger import logger
from module.server.config_manager import ConfigManager
from module.server.script_process import ScriptProcess, ScriptState


class MainManager(ConfigManager):
    """Manage script instances lazily on the active FastAPI event loop.

    Never spawns a background thread event loop or pre-allocates IPC pipes/queues
    for idle/role config files.
    """

    signal_kill_server: bool = False

    def __init__(self) -> None:
        super().__init__()
        self.script_process: dict[str, ScriptProcess] = {}

    @staticmethod
    def config_cache(name: str) -> Config:
        ConfigManager.validate_config_name(name)
        return Config(name)

    def get_or_create_process(self, name: str) -> ScriptProcess:
        ConfigManager.validate_config_name(name)
        proc = self.script_process.get(name)
        if proc is None:
            proc = ScriptProcess(name)
            self.script_process[name] = proc
        return proc

    def add_script_file(self, file_name: str) -> None:
        ConfigManager.validate_config_name(file_name)
        # Lazy: do not pre-allocate ScriptProcess until actually started or connected.

    async def start_process(self, name: str) -> ScriptProcess:
        proc = self.get_or_create_process(name)
        await proc.start()
        return proc

    async def stop_process(self, name: str) -> None:
        proc = self.script_process.get(name)
        if proc is None:
            return
        await proc.stop()

    async def restart_processes(self, script_instances: list[str]) -> None:
        for instance in script_instances:
            logger.info(f'Restart script {instance}')
            try:
                await self.start_process(instance)
            except (FileNotFoundError, ValueError) as exc:
                logger.error(f'Cannot start script {instance}: {exc}')

    async def shutdown(self) -> None:
        for name, proc in list(self.script_process.items()):
            if proc.state != ScriptState.INACTIVE or proc._process is not None:
                try:
                    await proc.stop()
                except Exception as exc:
                    logger.warning(f'Error stopping script {name}: {exc}')
        self.script_process.clear()


mm = MainManager()
