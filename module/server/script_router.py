# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import asyncio
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, StrictBool

from module import role_store as role_store
from module.config.utils import convert_to_underscore
from module.logger import logger
from module.server.config_manager import ConfigManager
from module.server.main_manager import mm
from module.server.script_process import ScriptProcess, ScriptState
from tasks.Component.config_base import TimeDelta

script_app = APIRouter()

_TIME_DELTA_RE = re.compile(r'^(\d{1,3})\s+(\d{2}):(\d{2}):(\d{2})$')
_SENSITIVE_ARG_RE = re.compile(
    r'(notify_config|token|cookie|password|passwd|secret|api_?key|webhook)',
    re.IGNORECASE,
)


def is_sensitive_arg(group: str, argument: str) -> bool:
    return bool(_SENSITIVE_ARG_RE.search(str(group or '')) or _SENSITIVE_ARG_RE.search(str(argument or '')))


def parse_typed_value(types: str, value: Any) -> Any:
    """Strictly parse and validate a typed task argument value."""
    if not isinstance(types, str) or not types:
        raise ValueError('缺少参数类型')

    match types:
        case 'integer':
            if isinstance(value, bool):
                raise ValueError('整数项不能填写开关值')
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError('请填写有效整数') from exc
        case 'number':
            if isinstance(value, bool):
                raise ValueError('数值项不能填写开关值')
            try:
                parsed = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError('请填写有效数字') from exc
            if not math.isfinite(parsed):
                raise ValueError('数值必须为有限数字')
            return parsed
        case 'boolean':
            if isinstance(value, bool):
                return value
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            if isinstance(value, str):
                low = value.strip().lower()
                if low in ('true', '1'):
                    return True
                if low in ('false', '0'):
                    return False
            raise ValueError('开关项仅支持 true/false 或 1/0')
        case 'string' | 'enum' | 'multi_line':
            if value is None:
                raise ValueError('文本值不能为空')
            text = str(value)
            if len(text) > 16384:
                raise ValueError('文本内容超出长度限制')
            return text
        case 'date_time':
            if not isinstance(value, str):
                raise ValueError('日期时间必须为 YYYY-MM-DD HH:MM:SS 格式')
            try:
                return datetime.strptime(value.strip(), '%Y-%m-%d %H:%M:%S')
            except ValueError as exc:
                raise ValueError('日期时间格式无效，应为 YYYY-MM-DD HH:MM:SS') from exc
        case 'time_delta':
            if not isinstance(value, str):
                raise ValueError('时间间隔必须为 "DD HH:MM:SS" 格式')
            m = _TIME_DELTA_RE.fullmatch(value.strip())
            if not m:
                raise ValueError('时间间隔格式无效，应为 "DD HH:MM:SS"（如 00 01:00:00）')
            days = int(m.group(1))
            hours = int(m.group(2))
            minutes = int(m.group(3))
            seconds = int(m.group(4))
            if not (0 <= hours <= 23 and 0 <= minutes <= 59 and 0 <= seconds <= 59):
                raise ValueError('时间间隔的时分秒数值超出有效范围')
            return TimeDelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        case 'time':
            if not isinstance(value, str):
                raise ValueError('时间必须为 HH:MM:SS 格式')
            try:
                return datetime.strptime(value.strip(), '%H:%M:%S').time()
            except ValueError as exc:
                raise ValueError('时间格式无效，应为 HH:MM:SS') from exc
        case _:
            raise ValueError(f'不支持的参数类型：{types}')


# 仅由 Caddy 的已登录面板转发；账号操作仅接受同源 JSON。
class RoleSelection(BaseModel):
    account: str
    zone: str
    active: StrictBool


class RotationRetry(BaseModel):
    id: int


@script_app.get('/oas1/rotation')
def rotation_get():
    return role_store.state()


@script_app.post('/oas1/rotation/select')
def rotation_select(payload: RoleSelection):
    try:
        role_store.save(payload.account, payload.zone, payload.active)
    except role_store.Issue as e:
        raise HTTPException(409, str(e))
    return role_store.state()


@script_app.post('/oas1/rotation/scan')
def rotation_scan():
    try:
        role_store.start_scan()
    except role_store.Issue as e:
        raise HTTPException(409, str(e))
    return {'ok': True}


@script_app.post('/oas1/rotation/retry')
def rotation_retry(payload: RotationRetry):
    try:
        role_store.edit_history(payload.id)
    except role_store.Issue as e:
        raise HTTPException(409, str(e))
    return role_store.state()


def panel_schedule(config, process):
    """面板允许查看空队列。只有运行中的调度器才把首个到期任务显示为运行中。"""
    config.update_scheduler()
    if process is not None and process.state == ScriptState.RUNNING and config.pending_task:
        config.task = config.pending_task[0]
        return config.get_schedule_data()

    def entry(task):
        return {"name": task.command, "next_run": str(task.next_run)}

    return {
        "running": {},
        "pending": [entry(task) for task in config.pending_task],
        "waiting": [entry(task) for task in config.waiting_task],
    }


def _validate_name_or_400(name: str) -> str:
    try:
        return ConfigManager.validate_config_name(name)
    except ValueError:
        raise HTTPException(status_code=400, detail='配置名称格式无效')


@script_app.get('/test')
async def script_test():
    return 'success'


@script_app.get('/script_menu')
async def script_menu():
    return await asyncio.to_thread(lambda: mm.config_cache('template').gui_menu_list)


# ----------------------------------   配置文件管理   ----------------------------------
@script_app.get('/config_list')
async def config_list():
    return await asyncio.to_thread(mm.all_script_files)


@script_app.post('/config_copy')
async def config_copy(file: str, template: str = 'template'):
    try:
        await asyncio.to_thread(mm.copy, file, template)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await asyncio.to_thread(mm.all_script_files)


@script_app.get('/config_new_name')
async def config_new_name():
    return await asyncio.to_thread(mm.generate_script_name)


@script_app.get('/config_all')
async def config_all():
    return await asyncio.to_thread(mm.all_json_file)


@script_app.put('/config')
async def config_rename(old_name: str = '', new_name: str = ''):
    """
    update config name
    """
    if old_name == new_name or new_name == '':
        return False
    _validate_name_or_400(old_name)
    _validate_name_or_400(new_name)
    if old_name in mm.script_process:
        if mm.script_process[old_name].state != ScriptState.INACTIVE:
            await mm.stop_process(old_name)
        del mm.script_process[old_name]
    try:
        ok = await asyncio.to_thread(mm.rename, old_name, new_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=400, detail='配置重命名失败')
    return True


@script_app.delete('/config')
async def config_delete(name: str = ''):
    """
    delete config file
    """
    if name == '' or name == 'template':
        raise HTTPException(status_code=400, detail='配置删除失败')
    _validate_name_or_400(name)
    if name in mm.script_process:
        if mm.script_process[name].state != ScriptState.INACTIVE:
            await mm.stop_process(name)
        del mm.script_process[name]
    try:
        ok = await asyncio.to_thread(mm.delete, name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=400, detail='配置删除失败')
    return True


@script_app.put('/config/task/copy')
async def task_copy(task_name: str, dest_config_name: str, source_config_name: str):
    _validate_name_or_400(dest_config_name)
    _validate_name_or_400(source_config_name)
    available = await asyncio.to_thread(mm.all_script_files)
    if dest_config_name not in available or source_config_name not in available:
        return False

    def _do_copy():
        source_task = getattr(mm.config_cache(source_config_name).model, convert_to_underscore(task_name), None)
        if source_task is None:
            return False
        return mm.config_cache(dest_config_name).model.copy_script_task(task_name, source_task)

    return await asyncio.to_thread(_do_copy)


@script_app.put('/config/task/group/copy')
async def task_group_copy(task_name: str, group_name: str, dest_config_name: str, source_config_name: str):
    _validate_name_or_400(dest_config_name)
    _validate_name_or_400(source_config_name)
    available = await asyncio.to_thread(mm.all_script_files)
    if dest_config_name not in available or source_config_name not in available:
        return False

    def _do_copy():
        source_task = getattr(mm.config_cache(source_config_name).model, convert_to_underscore(task_name), None)
        if source_task is None:
            return False
        return mm.config_cache(dest_config_name).model.copy_task_group(task_name, group_name, source_task)

    return await asyncio.to_thread(_do_copy)


# ---------------------------------   脚本实例管理   ----------------------------------
@script_app.get('/{script_name}/start')
async def script_start(script_name: str):
    _validate_name_or_400(script_name)
    try:
        await mm.start_process(script_name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail='未找到对应的脚本实例')
    return {'ok': True}


@script_app.get('/{script_name}/stop')
async def script_stop(script_name: str):
    _validate_name_or_400(script_name)
    if script_name not in mm.script_process:
        logger.warning(f'[{script_name}] script process does not exist')
        return {'ok': True}
    await mm.stop_process(script_name)
    return {'ok': True}


@script_app.get('/{script_name}/{task}/args')
async def get_script_task_args(script_name: str, task: str):
    _validate_name_or_400(script_name)
    return await asyncio.to_thread(lambda: mm.config_cache(script_name).model.script_task(task))


@script_app.put('/{script_name}/{task}/{group}/{argument}/value')
async def set_script_task_value(
    script_name: str,
    task: str,
    group: str,
    argument: str,
    types: str,
    value: Any,
):
    _validate_name_or_400(script_name)
    try:
        parsed_value = parse_typed_value(types, value)
    except ValueError as exc:
        if is_sensitive_arg(group, argument):
            raise HTTPException(status_code=400, detail='敏感参数格式错误，请检查后重试')
        raise HTTPException(status_code=400, detail=f'参数格式错误：{exc}')

    def _save() -> bool:
        config = mm.config_cache(script_name)
        return config.model.script_set_arg(task, group, argument, parsed_value)

    saved = await asyncio.to_thread(_save)
    if saved:
        logged_val = '<redacted>' if is_sensitive_arg(group, argument) else parsed_value
        logger.info(f'[{script_name}] updated {task}.{group}.{argument}={logged_val!r}')
        if group.lower() == 'scheduler' and script_name in mm.script_process:
            process = mm.script_process[script_name]
            sched = await asyncio.to_thread(lambda: panel_schedule(mm.config_cache(script_name), process))
            await process.broadcast_state({"schedule": sched})
    return saved


@script_app.put('/{script_name}/{task}/sync_next_run')
async def sync_next_run(script_name: str, task: str, target_dt: str = ''):
    _validate_name_or_400(script_name)
    available = await asyncio.to_thread(mm.all_script_files)
    if script_name not in available:
        raise HTTPException(status_code=404, detail='未找到对应的脚本实例')
    try:
        target = datetime.strptime(target_dt.strip(), '%Y-%m-%d %H:%M:%S') if target_dt and target_dt.strip() else None
    except ValueError:
        raise HTTPException(status_code=400, detail='时间格式无效，应为 YYYY-MM-DD HH:MM:SS')

    def _apply():
        config = mm.config_cache(script_name)
        if target is not None:
            config.task_delay(task=task, success=None, server=False, target=target)
        else:
            config.task_delay(task=task, success=True, target=None)
        return config

    config = await asyncio.to_thread(_apply)
    if script_name in mm.script_process:
        script_process = mm.script_process[script_name]
        sched = await asyncio.to_thread(panel_schedule, config, script_process)
        await script_process.broadcast_state({"schedule": sched})
    return True


# --------------------------------------  Recent Log  --------------------------------------
def _read_recent_log_sync(script_name: str) -> str | None:
    if not ConfigManager.validate_config_name(script_name):
        return None
    if script_name not in mm.all_script_files():
        return None
    files = sorted(Path("log").glob(f"????-??-??_{script_name}.txt"))
    if not files:
        return "该实例还没有运行记录。"
    with files[-1].open("rb") as source:
        source.seek(0, 2)
        size = source.tell()
        start = max(0, size - 131072)
        source.seek(start)
        raw = source.read()
        if start > 0:
            nl = raw.find(b"\n")
            if nl != -1:
                raw = raw[nl + 1:]
        lines = raw.decode("utf-8", errors="replace").splitlines()
    entries = []
    for line in lines:
        fields = [field.strip() for field in line.split("|", 3)]
        if len(fields) == 4 and re.match(r"^\d{4}-\d{2}-\d{2} ", fields[0]):
            entries.append(f"{fields[0]}  {fields[2]:8}  {fields[3]}")
    return "\n".join(entries[-200:])


@script_app.get('/{script_name}/recent-log')
async def recent_log(script_name: str):
    """重新打开浏览器后也可读取最近一次运行记录，只读取有界的日志尾部。"""
    try:
        ConfigManager.validate_config_name(script_name)
    except ValueError:
        raise HTTPException(status_code=404, detail="未找到对应的脚本实例")
    text = await asyncio.to_thread(_read_recent_log_sync, script_name)
    if text is None:
        raise HTTPException(status_code=404, detail="未找到对应的脚本实例")
    return PlainTextResponse(text, headers={"Cache-Control": "private, no-store"})


# -------------------------------------- websocket --------------------------------------
@script_app.websocket("/ws/{script_name}")
async def websocket_endpoint(websocket: WebSocket, script_name: str):
    try:
        ConfigManager.validate_config_name(script_name)
        script_process = mm.get_or_create_process(script_name)
    except (ValueError, FileNotFoundError):
        await websocket.close(code=1008)
        return

    await script_process.connect(websocket)

    try:
        await script_process.send_json(websocket, {"state": script_process.state})
        sched = await asyncio.to_thread(lambda: panel_schedule(mm.config_cache(script_name), script_process))
        await script_process.send_json(websocket, {"schedule": sched})

        while True:
            data = await websocket.receive_text()
            if data == 'get_state':
                await script_process.broadcast_state({"state": script_process.state})
            elif data == 'get_schedule':
                sched = await asyncio.to_thread(lambda: panel_schedule(mm.config_cache(script_name), script_process))
                await script_process.broadcast_state({"schedule": sched})
            elif data == 'start':
                has_tasks = await asyncio.to_thread(
                    lambda: (
                        (cfg := mm.config_cache(script_name)).update_scheduler() or True
                    ) and bool(cfg.pending_task or cfg.waiting_task)
                )
                if has_tasks:
                    await script_process.start()
                else:
                    await script_process.broadcast_state({"state": script_process.state})
                    await script_process.broadcast_log("请先在任务设置中勾选“启用该功能”。")
            elif data == 'stop':
                await script_process.stop()
                sched = await asyncio.to_thread(lambda: panel_schedule(mm.config_cache(script_name), script_process))
                await script_process.broadcast_state({"schedule": sched})

    except WebSocketDisconnect:
        logger.warning(f'[{script_name}] websocket disconnect')
        await script_process.disconnect(websocket)
    except Exception as e:
        logger.exception(f'[{script_name}] websocket error: {e}')
        await script_process.disconnect(websocket)
