from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, StrictStr

from module import role_profiles as profiles, role_store
try:
    from module.role_clock import now_naive_shanghai
except ImportError:
    def now_naive_shanghai() -> datetime:
        return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
from module.config.config import Config
from module.config.utils import convert_to_underscore
from module.server import script_router as native
from module.server.home_router import additional_translate, home_menu, home_test
from module.server.role_logs import local_stamp, readable

try:
    from pydantic import Field as _PydanticField
except ImportError:
    _PydanticField = None

_log = logging.getLogger('oas.role_routes')

MAX_WS_CLIENTS = 16
MAX_COPY_TARGETS = 64
_ALLOWED_VALUE_TYPES = frozenset({
    'integer', 'number', 'boolean', 'string', 'multi_line', 'date_time', 'time_delta', 'time', 'enum',
})
_SENSITIVE_ARG_RE = re.compile(
    r'(notify_config|token|cookie|password|passwd|secret|api_?key|webhook)',
    re.IGNORECASE,
)
_active_ws_clients: set[Any] = set()

router = APIRouter()


def _is_sensitive_arg(group: str, argument: str) -> bool:
    return bool(_SENSITIVE_ARG_RE.search(str(group or '')) or _SENSITIVE_ARG_RE.search(str(argument or '')))


@router.get('/role-catalog')
def catalog():
    with role_store.database() as db:
        scan_text = role_store.active_scan_msg(db) if hasattr(role_store, 'active_scan_msg') else (
            (db.execute("SELECT v FROM meta WHERE k='scan'").fetchone() or [''])[0]
        )
    catalog_public_fn = getattr(profiles, 'catalog_public', None)
    if callable(catalog_public_fn):
        roles = catalog_public_fn()
    else:
        from module import role_quiet
        rows = profiles.available()
        eff_map = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
        roles = [profiles.public(r, effective_quiet=eff_map.get(r['id'])) for r in rows]
    return {'roles': roles, 'scan': scan_text}


class RoleEdit(BaseModel):
    action: Literal['rename', 'archive', 'restore', 'set_quiet']
    name: StrictStr | None = None
    quiet_windows: list | None = None
    copy_to_pids: list[StrictStr] | None = None


@router.get('/role-catalog/recycle')
def recycle():
    return {'roles': [profiles.public(row) for row in profiles.recycled()]}


@router.post('/role-catalog/{pid}/manage')
def manage_role(pid: str, edit: RoleEdit):
    try:
        profiles.manage(
            pid,
            edit.action,
            edit.name,
            quiet_windows=edit.quiet_windows,
            copy_to_pids=edit.copy_to_pids,
        )
    except KeyError:
        raise HTTPException(404, '角色不存在')
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return {'ok': True}


@router.get('/role-catalog/board')
def global_board(pid: str = '', errors: bool = False, lite: bool = False):
    from module.role_board import overview
    if pid and not profiles.PATTERN.fullmatch(pid):
        raise HTTPException(400, '无效角色')
    return overview(pid, errors, lite=lite)


@router.post('/role-catalog/scan')
def scan():
    try:
        role_store.start_scan()
    except role_store.Issue as e:
        raise HTTPException(409, str(e))
    return {'ok': True}


class NotifyRoleOverride(BaseModel):
    mode: Literal['inherit', 'append', 'override', 'mute'] = 'inherit'
    recipients: list[StrictStr] = []


class NotifySettingsBody(BaseModel):
    enabled: bool = False
    smtp_host: StrictStr = ''
    smtp_port: int = 465
    use_ssl: bool = True
    username: StrictStr = ''
    password: StrictStr | None = None
    clear_password: bool = False
    sender_name: StrictStr = ''
    body_prefix: StrictStr | None = None
    cooldown_seconds: int = 1800
    daily_digest_enabled: bool = False
    daily_digest_time: StrictStr = '21:30'
    recipients: list[StrictStr] = []
    events: dict[StrictStr, bool] = {}
    role_overrides: dict[StrictStr, NotifyRoleOverride] = {}


class NotifyTestBody(BaseModel):
    pid: StrictStr = ''


class DailyDigestSendBody(BaseModel):
    date: StrictStr = ''


@router.get('/role-catalog/notify')
def get_notify_settings():
    from module import role_notify
    return role_notify.get_public_notify_settings(roles=profiles.available())


@router.put('/role-catalog/notify')
def put_notify_settings(body: NotifySettingsBody):
    from module import role_notify
    payload = {
        'enabled': body.enabled,
        'smtp_host': body.smtp_host,
        'smtp_port': body.smtp_port,
        'use_ssl': body.use_ssl,
        'username': body.username,
        'password': body.password,
        'clear_password': body.clear_password,
        'sender_name': body.sender_name,
        'body_prefix': body.body_prefix,
        'cooldown_seconds': body.cooldown_seconds,
        'daily_digest_enabled': body.daily_digest_enabled,
        'daily_digest_time': body.daily_digest_time,
        'recipients': list(body.recipients),
        'events': dict(body.events),
        'role_overrides': {
            pid: {'mode': ov.mode, 'recipients': list(ov.recipients)}
            for pid, ov in body.role_overrides.items()
        },
    }
    try:
        saved = role_notify.save_notify_settings(payload, roles=profiles.available())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    _log.info(
        'notify settings updated: enabled=%s daily_digest=%s global_recipients=%d role_overrides=%d',
        saved['enabled'],
        saved.get('daily_digest_enabled'),
        len(saved['recipients']),
        len(saved['role_overrides']),
    )
    return saved


@router.post('/role-catalog/notify/test')
async def test_notify_settings(body: NotifyTestBody | None = Body(default=None)):
    from module import role_notify
    pid = (body.pid if body else '').strip()
    role_label = ''
    if pid:
        if not profiles.PATTERN.fullmatch(pid):
            raise HTTPException(400, '无效角色标识')
        try:
            row = profiles.get(pid)
        except KeyError:
            raise HTTPException(404, '角色不存在')
        display_name = row.get('manual_name') or row.get('name') or pid[:6]
        zone = row.get('zone') or ''
        role_label = f'{zone} · {display_name}'.strip(' ·')
    try:
        return await asyncio.to_thread(role_notify.send_test_alert, pid=pid, role_label=role_label)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(502, str(exc))


@router.post('/role-catalog/notify/daily-digest')
async def trigger_daily_digest_email(body: DailyDigestSendBody | None = Body(default=None)):
    from module import role_notify
    target_date = (body.date if body else '').strip()
    if target_date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', target_date):
        raise HTTPException(400, '无效日期格式，应为 YYYY-MM-DD')
    try:
        return await asyncio.to_thread(
            role_notify.send_daily_digest,
            date=target_date,
            force=True,
            sync=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(502, str(exc))


@router.get('/role-catalog/dokan-report')
def get_dokan_report(days: int = 14, pid: str = '', date: str = ''):
    from module import role_digest
    clean_pid = str(pid or '').strip()
    clean_date = str(date or '').strip()
    if clean_pid and not profiles.PATTERN.fullmatch(clean_pid):
        raise HTTPException(400, '无效角色')
    if clean_date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', clean_date):
        raise HTTPException(400, '无效日期格式')
    eff_days = max(1, min(60, int(days or 14)))
    return role_digest.build_dokan_report(days=eff_days, pid=clean_pid, date=clean_date)


@router.get('/role-catalog/daily-digest')
def get_daily_digest(date: str = ''):
    from module import role_digest
    clean_date = str(date or '').strip()
    if clean_date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', clean_date):
        raise HTTPException(400, '无效日期格式')
    return role_digest.build_daily_yield_digest(date=clean_date)


@router.get('/role-catalog/resource-trends')
def get_resource_trends(days: int = 30, pid: str = ''):
    from module import role_resources
    clean_pid = str(pid or '').strip()
    if clean_pid and not profiles.PATTERN.fullmatch(clean_pid):
        raise HTTPException(400, '无效角色')
    eff_days = max(1, min(90, int(days or 30)))
    return role_resources.build_resource_trends(days=eff_days, pid=clean_pid)


def _read_int_file(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding='utf-8').strip()
        if not raw or raw.lower() == 'max':
            return None
        return int(raw)
    except (OSError, ValueError):
        return None


def _read_memory_metrics(
    *,
    proc_status_path: Path | None = None,
    cgroup_root: Path | None = None,
) -> dict[str, float | None]:
    rss_mb: float | None = None
    status_path = proc_status_path if proc_status_path is not None else Path('/proc/self/status')
    try:
        for line in status_path.read_text(encoding='utf-8', errors='replace').splitlines():
            if line.startswith('VmRSS:'):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    rss_mb = round(int(parts[1]) / 1024.0, 1)
                break
    except OSError:
        pass

    if rss_mb is None:
        try:
            import resource
            ru_max = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            if ru_max > 0:
                divisor = (1024.0 * 1024.0) if sys.platform == 'darwin' else 1024.0
                rss_mb = round(ru_max / divisor, 1)
        except Exception:
            rss_mb = None

    cg_base = cgroup_root if cgroup_root is not None else Path('/sys/fs/cgroup')
    # cgroup v2 first, then cgroup v1 fallback
    cur_bytes = _read_int_file(cg_base / 'memory.current')
    if cur_bytes is None:
        cur_bytes = _read_int_file(cg_base / 'memory' / 'memory.usage_in_bytes')
    container_mb = round(cur_bytes / 1048576.0, 1) if (cur_bytes is not None and cur_bytes >= 0) else None

    limit_bytes = _read_int_file(cg_base / 'memory.max')
    if limit_bytes is None:
        limit_bytes = _read_int_file(cg_base / 'memory' / 'memory.limit_in_bytes')
    # Ignore kernel sentinel values (~2^63) that represent "unlimited" in cgroup v1
    limit_mb = (
        round(limit_bytes / 1048576.0, 1)
        if (limit_bytes is not None and 0 < limit_bytes < (1 << 50))
        else None
    )

    return {
        'rss_mb': rss_mb,
        'container_mb': container_mb,
        'limit_mb': limit_mb,
    }


def _collect_system_health(
    *,
    rotation_dir: Path | None = None,
    proc_status_path: Path | None = None,
    cgroup_root: Path | None = None,
) -> dict[str, Any]:
    rot_dir = Path(rotation_dir) if rotation_dir is not None else Path(getattr(role_store, 'D', Path('config/rotation')))
    ok = True

    # 1. OCR server & cloud usage (pure Python, zero subprocesses)
    ocr_enabled = False
    ocr_alive = False
    try:
        from module.ocr import rpc as ocr_rpc
        st = ocr_rpc.ocr_server_status()
        ocr_enabled = bool(st.get('enabled') or st.get('start_enabled'))
        ocr_alive = bool(st.get('alive'))
    except Exception:
        pass

    cloud_enabled = False
    cloud_limit = 900
    try:
        from module.ocr.cloud_ocr import load_baidu_ocr_config
        cloud_cfg = load_baidu_ocr_config(rot_dir / 'ocr_cloud.json')
        cloud_enabled = bool(cloud_cfg.configured)
        cloud_limit = int(cloud_cfg.monthly_limit)
    except Exception:
        pass

    cloud_month = ''
    cloud_count = 0
    usage_path = rot_dir / 'ocr_cloud_usage.json'
    try:
        if usage_path.is_file():
            raw_usage = json.loads(usage_path.read_text(encoding='utf-8'))
            if isinstance(raw_usage, dict):
                cloud_month = str(raw_usage.get('month') or '')
                cloud_count = max(0, int(raw_usage.get('count') or 0))
    except Exception:
        pass

    if ocr_enabled and ocr_alive:
        ocr_mode = 'rpc'
    elif ocr_enabled:
        ocr_mode = 'fallback'
    else:
        ocr_mode = 'local'

    # 2. Process & container memory
    memory = _read_memory_metrics(
        proc_status_path=proc_status_path,
        cgroup_root=cgroup_root,
    )

    # 3. Disk usage
    disk_free_gb = 0.0
    disk_total_gb = 0.0
    disk_used_pct = 0.0
    try:
        disk_target = rot_dir if rot_dir.exists() else Path('.')
        du = shutil.disk_usage(str(disk_target))
        disk_total_gb = round(du.total / (1024 ** 3), 2)
        disk_free_gb = round(du.free / (1024 ** 3), 2)
        disk_used_pct = round((du.used / du.total) * 100.0, 1) if du.total > 0 else 0.0
    except OSError:
        ok = False

    # 4. SQLite DB size
    db_bytes = 0
    db_file = rot_dir / 'accounts.sqlite'
    for candidate in (db_file, rot_dir / 'accounts.sqlite-wal'):
        try:
            if candidate.is_file():
                db_bytes += int(candidate.stat().st_size)
        except OSError:
            pass
    db_size_mb = round(db_bytes / 1048576.0, 3)

    # 5. Maintenance metadata
    last_day = ''
    maint_summary: dict[str, Any] | None = None
    try:
        with role_store.database() as db:
            rows = db.execute(
                "SELECT k, v FROM meta WHERE k IN ('last_maintenance_day', 'last_maintenance_summary')"
            ).fetchall()
        for row in rows:
            k = row[0] if isinstance(row, (tuple, list)) else row['k']
            v = row[1] if isinstance(row, (tuple, list)) else row['v']
            if k == 'last_maintenance_day':
                last_day = str(v or '')
            elif k == 'last_maintenance_summary' and v:
                try:
                    parsed = json.loads(v)
                    if isinstance(parsed, dict):
                        maint_summary = parsed
                except Exception:
                    pass
    except Exception:
        ok = False

    return {
        'ok': ok,
        'ocr': {
            'enabled': ocr_enabled,
            'alive': ocr_alive,
            'mode': ocr_mode,
            'cloud_enabled': cloud_enabled,
            'cloud_month': cloud_month,
            'cloud_count': cloud_count,
            'cloud_limit': cloud_limit,
        },
        'memory': memory,
        'disk': {
            'free_gb': disk_free_gb,
            'total_gb': disk_total_gb,
            'used_pct': disk_used_pct,
        },
        'db': {
            'size_mb': db_size_mb,
        },
        'maintenance': {
            'last_day': last_day,
            'summary': maint_summary,
        },
    }


@router.get('/role-catalog/system-health')
def get_system_health():
    return _collect_system_health()


@router.get('/role-catalog/dokan-shot/{filename}')
def get_dokan_shot(filename: str):
    from module import role_digest
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}_[A-Za-z0-9_-]+\.(jpg|png)', filename or ''):
        raise HTTPException(400, '无效截图文件名')
    path = role_digest.resolve_dokan_shot_path(filename)
    if path is None:
        raise HTTPException(404, '暂无战报截图')
    media = 'image/jpeg' if path.suffix.lower() == '.jpg' else 'image/png'
    return FileResponse(path, media_type=media, headers={'Cache-Control': 'private, no-store'})


def known(pid: str):
    try:
        return profiles.get(pid)
    except KeyError:
        raise HTTPException(404, '角色不在当前列表，请返回选择角色页或查看回收站')


api = APIRouter(prefix='/rp/{pid}', dependencies=[Depends(known)])
for path, method, handler in [
    ('/test', 'GET', native.script_test),
    ('/script_menu', 'GET', native.script_menu),
    ('/home/test', 'GET', home_test),
    ('/home/home_menu', 'GET', home_menu),
    ('/home/additional_translate', 'GET', additional_translate),
]:
    api.add_api_route(path, handler, methods=[method])


@api.get('/config_list')
def instance_list():
    return ['oas1']


@api.get('/config_all')
def instance_all():
    return ['template', 'oas1']


class AckBody(BaseModel):
    action: Literal['ack', 'retry'] = 'ack'
    resume: bool = False
    task: StrictStr | None = None
    notice_id: int | None = None


@api.post('/acknowledge')
def acknowledge(pid: str, body: AckBody | None = Body(default=None)):
    req = body or AckBody()
    try:
        profiles.acknowledge(pid, action=req.action, resume=req.resume, task=req.task, notice_id=req.notice_id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {'ok': True}


@api.get('/diagnostic/{task}')
def diagnostic(pid: str, task: str):
    if not re.fullmatch(r'[A-Za-z0-9_]+', task):
        raise HTTPException(400, '无效任务名称')
    path = profiles.diagnostic_frame_path(pid, task)
    if not path.is_file():
        raise HTTPException(404, '暂无异常现场截图')
    media = 'image/jpeg' if path.suffix.lower() == '.jpg' else 'image/png'
    return FileResponse(path, media_type=media, headers={'Cache-Control': 'private, no-store'})


class ScheduleToggle(BaseModel):
    enabled: bool


@api.post('/schedule')
def set_schedule(pid: str, body: ScheduleToggle):
    # 列表页的调度开关用：与角色面板 WebSocket 起停走同一 profiles.set_enabled。
    # 有问题未核对时开启会被拒（409），先点核验再开。
    try:
        profiles.set_enabled(pid, body.enabled)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {'ok': True}


@api.post('/reauth/start')
def reauth_start(pid: str):
    from module import role_reauth
    try:
        return role_reauth.start_reauth(pid)
    except role_store.Issue as e:
        raise HTTPException(409, str(e))


@api.get('/reauth/status')
def reauth_status(pid: str):
    from module import role_reauth
    return role_reauth.get_status(pid)


@api.get('/reauth/qr')
def reauth_qr(pid: str, full: bool = False):
    from module import role_reauth
    path = role_reauth.qr_image_path(pid, full=full)
    if path is None:
        raise HTTPException(404, '暂无授权二维码')
    return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'private, no-store'})


@api.post('/reauth/refresh')
def reauth_refresh(pid: str):
    from module import role_reauth
    try:
        role_reauth.request_refresh(pid)
        return {'ok': True}
    except role_store.Issue as e:
        raise HTTPException(409, str(e))


@api.post('/reauth/cancel')
def reauth_cancel(pid: str):
    from module import role_reauth
    role_reauth.request_cancel(pid)
    return {'ok': True}


@api.post('/reauth/clear')
def reauth_clear(pid: str):
    from module import role_reauth
    return role_reauth.clear_manual(pid)


@api.get('/info')
def info(pid: str):
    from module import role_quiet
    rows = profiles.available()
    eff_map = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
    row = next((r for r in rows if r['id'] == pid), None) or profiles.get(pid)
    return profiles.public(row, effective_quiet=eff_map.get(pid))


_I18N_PATH = Path('module/config/i18n/zh-CN.json')
_I18N_CACHE: tuple[int | None, dict[str, str]] = (None, {})


def _read_zh_json() -> dict[str, str]:
    """读取并按修改时间缓存 zh-CN.json 基础译文字典。"""
    global _I18N_CACHE
    try:
        mtime = _I18N_PATH.stat().st_mtime_ns
    except OSError:
        return {}
    cached_mtime, cached_data = _I18N_CACHE
    if cached_mtime == mtime and cached_data:
        return cached_data
    try:
        raw = json.loads(_I18N_PATH.read_text(encoding='utf-8'))
    except Exception:
        return cached_data or {}
    data = {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(raw, dict) else {}
    _I18N_CACHE = (mtime, data)
    return data


async def _load_zh_i18n() -> dict[str, str]:
    """合并基础 zh-CN 译文与额外补充译文。"""
    merged = dict(await asyncio.to_thread(_read_zh_json))
    try:
        extra = additional_translate()
        if inspect.isawaitable(extra):
            extra = await extra
        if isinstance(extra, dict):
            zh_extra = extra.get('zh-CN') or extra.get('zh_CN') or {}
            if isinstance(zh_extra, dict):
                for k, v in zh_extra.items():
                    if isinstance(k, str) and isinstance(v, str) and v:
                        merged[k] = v
    except Exception:
        pass
    return merged


@api.get('/i18n')
async def role_i18n(pid: str):
    return await _load_zh_i18n()


@api.get('/tasks_summary')
def tasks_summary(pid: str):
    cfg = Config(pid)
    menu = {cat: list(tasks) for cat, tasks in cfg.gui_menu_list.items() if cat != 'Overview' and tasks}
    summary_fn = getattr(profiles, 'read_task_summaries', None) or getattr(profiles, 'read_kekkai_summaries', None)
    task_sums = summary_fn(pid) if summary_fn else {}
    role_wins = []
    try:
        from module import role_quiet
        rows = profiles.available()
        eff_map = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
        role_wins = eff_map.get(pid, [])
    except Exception:
        role_wins = []
    now_local = now_naive_shanghai()
    tasks = {}
    for task_list in menu.values():
        for task in task_list:
            task_model = getattr(cfg.model, convert_to_underscore(task), None)
            sched = getattr(task_model, 'scheduler', None) if task_model is not None else None
            if sched is not None:
                next_run_val = getattr(sched, 'next_run', None)
                next_run_str = (
                    next_run_val.strftime('%Y-%m-%d %H:%M:%S')
                    if hasattr(next_run_val, 'strftime')
                    else str(next_run_val or '')
                )
                priority_val = getattr(sched, 'priority', None)
                entry = {
                    'has_scheduler': True,
                    'enable': bool(getattr(sched, 'enable', False)),
                    'next_run': next_run_str,
                    'priority': int(priority_val) if priority_val is not None else None,
                }
                if entry['enable'] and next_run_str and role_wins:
                    try:
                        from module import role_quiet
                        dt = datetime.fromisoformat(next_run_str)
                        eff_dt, q_def, q_label = role_quiet.project_task_due(dt, now_local, role_wins, task)
                        if q_def:
                            entry['effective_next_run'] = eff_dt.strftime('%Y-%m-%d %H:%M:%S')
                            entry['quiet_label'] = q_label
                    except Exception:
                        pass
            else:
                entry = {'has_scheduler': False, 'enable': None, 'next_run': '', 'priority': None}
            if task in task_sums and task_sums[task][1]:
                entry['summary'] = task_sums[task][1]
            tasks[task] = entry
    return {
        'server_now': now_naive_shanghai().strftime('%Y-%m-%d %H:%M:%S'),
        'menu': menu,
        'tasks': tasks,
    }


def visible(task, group, key=None):
    if task == 'script':
        if group in {'desktop', 'device'}:
            return False
        if group == 'optimization' and key is not None:
            return key in {'screenshot_interval', 'combat_screenshot_interval', 'schedule_rule'}
    if task == 'restart' and group == 'login_character_config':
        return False
    return True


def form(pid, task):
    cfg = Config(pid)
    if not any(task in values for values in cfg.gui_menu_list.values()):
        raise HTTPException(404, '未知任务')
    data = cfg.model.script_task(task)
    return {
        g: [f for f in fields if visible(convert_to_underscore(task), g, f['name'])]
        for g, fields in data.items()
        if visible(convert_to_underscore(task), g)
    }


@api.get('/oas1/{task}/args')
def task_args(pid: str, task: str):
    return form(pid, task)


class SetValueBody(BaseModel):
    types: StrictStr
    value: Any


@api.put('/oas1/{task}/{group}/{argument}/value')
async def set_value(
    pid: str,
    task: str,
    group: str,
    argument: str,
    types: str | None = None,
    value: str | None = None,
    body: SetValueBody | None = Body(default=None),
):
    if body is not None:
        eff_types = body.types
        eff_value = body.value
    else:
        eff_types = types
        eff_value = value

    if not isinstance(eff_types, str) or eff_types not in _ALLOWED_VALUE_TYPES:
        raise HTTPException(400, '不支持的参数类型')
    if eff_value is None:
        raise HTTPException(400, '参数值不能为空')
    if isinstance(eff_value, str) and len(eff_value) > 16384:
        raise HTTPException(400, '参数值超出长度限制')

    task_form = await asyncio.to_thread(form, pid, task)
    fields = task_form.get(convert_to_underscore(group), [])
    if not any(f['name'] == convert_to_underscore(argument) for f in fields):
        raise HTTPException(404, '此参数不属于该角色面板')

    is_welfare_weekdays_edit = (
        convert_to_underscore(task) == 'dokan'
        and convert_to_underscore(group) == 'welfare_dokan_config'
        and convert_to_underscore(argument) == 'patrol_weekdays'
    )
    if is_welfare_weekdays_edit:
        from tasks.Dokan.welfare_logic import normalize_patrol_weekdays_str
        eff_value = normalize_patrol_weekdays_str(eff_value)

    logged_val = '<redacted>' if _is_sensitive_arg(group, argument) else eff_value
    _log.info('role %s set %s.%s.%s (%s) = %r', pid, task, group, argument, eff_types, logged_val)

    setter = getattr(native, 'set_script_task_value', None) or native.script_task
    res = await setter(pid, task, group, argument, eff_types, eff_value)
    if is_welfare_weekdays_edit:
        def _realign_welfare_dokan_next_run():
            from tasks.Dokan.welfare_logic import (
                compute_welfare_patrol_next_run,
                parse_hm,
                parse_patrol_weekdays,
            )
            cfg = Config(pid)
            dokan_cfg = getattr(cfg.model, 'dokan', None)
            wcfg = getattr(dokan_cfg, 'welfare_dokan_config', None)
            sched = getattr(dokan_cfg, 'scheduler', None)
            if not (wcfg and sched and getattr(wcfg, 'enable', False) and getattr(sched, 'enable', False)):
                return
            now_local = now_naive_shanghai()
            allowed = parse_patrol_weekdays(getattr(wcfg, 'patrol_weekdays', None))
            start_hm = parse_hm(getattr(wcfg, 'patrol_start_time', None), (20, 25))
            end_hm = parse_hm(getattr(wcfg, 'patrol_end_time', None), (21, 20))
            interval_min = int(getattr(wcfg, 'patrol_interval_minutes', 2) or 2)
            acfg = getattr(dokan_cfg, 'attack_count_config', None)
            today_str = now_local.strftime('%Y-%m-%d')
            done_today = bool(
                acfg is not None
                and str(getattr(acfg, 'attack_date', '')) == today_str
                and int(getattr(acfg, 'remain_attack_count', 2)) <= 0
            )
            aligned_dt, _, _ = compute_welfare_patrol_next_run(
                now_local,
                start_hm=start_hm,
                end_hm=end_hm,
                interval_min=interval_min,
                completed_today=done_today,
                allowed_weekdays=allowed,
            )
            cur_next = getattr(sched, 'next_run', None)
            if not isinstance(cur_next, datetime) or cur_next.isoweekday() not in allowed or cur_next.date() > aligned_dt.date():
                cfg.task_delay(task='Dokan', success=None, server=False, target=aligned_dt)

        try:
            await asyncio.to_thread(_realign_welfare_dokan_next_run)
        except Exception as exc:
            _log.warning('realign Dokan next_run after patrol_weekdays update failed: %s', exc)
    return res


@api.put('/oas1/{task}/sync_next_run')
def sync_next(pid: str, task: str, target_dt: str = ''):
    if 'scheduler' not in form(pid, task):
        raise HTTPException(400, '此模块没有定时任务')
    raw_dt = (target_dt or '').strip()
    if raw_dt:
        try:
            date = datetime.strptime(raw_dt, '%Y-%m-%d %H:%M:%S')
        except ValueError:
            raise HTTPException(400, '时间格式无效，应为 YYYY-MM-DD HH:MM:SS')
        Config(pid).task_delay(task=task, success=None, server=False, target=date)
    else:
        Config(pid).task_delay(task=task, success=True, target=None)
    return True


class CopyTaskReq(BaseModel):
    if _PydanticField is not None:
        targets: list[StrictStr] = _PydanticField(..., min_length=1, max_length=MAX_COPY_TARGETS)
    else:
        targets: list[StrictStr]


@api.post('/oas1/{task}/copy_to')
def copy_task_to(pid: str, task: str, body: CopyTaskReq):
    if not re.fullmatch(r'[A-Za-z0-9_]+', task):
        raise HTTPException(400, '无效任务名称')
    targets = body.targets if body is not None else None
    if not isinstance(targets, list) or not targets:
        raise HTTPException(400, '请选择至少一个目标角色')
    if len(targets) > MAX_COPY_TARGETS:
        raise HTTPException(400, f'单次最多复制到 {MAX_COPY_TARGETS} 个目标角色')
    src_form = form(pid, task)
    patch = {}
    for grp, fields in src_form.items():
        if grp == 'scheduler' or not fields:
            continue
        patch[grp] = {f['name']: f['value'] for f in fields}
    if not patch:
        raise HTTPException(400, '该任务没有可复制的业务参数')
    task_key = convert_to_underscore(task)
    copied = []
    skipped = []
    seen = set()
    for target_pid in targets:
        tpid = str(target_pid or '').strip()
        if not tpid or tpid == pid or tpid in seen:
            continue
        seen.add(tpid)
        if not profiles.PATTERN.fullmatch(tpid):
            skipped.append({'pid': tpid[:32], 'reason': '无效角色编号'})
            continue
        try:
            profiles.get(tpid)
            profiles.copy_task_groups(tpid, task_key, patch)
            copied.append(tpid)
        except KeyError:
            skipped.append({'pid': tpid, 'reason': '目标角色不存在或不可用'})
        except FileNotFoundError:
            skipped.append({'pid': tpid, 'reason': '目标角色配置文件不存在'})
        except ValueError:
            skipped.append({'pid': tpid, 'reason': '参数格式不兼容'})
        except Exception:
            _log.exception('Failed copying task %s from %s to %s', task_key, pid, tpid)
            skipped.append({'pid': tpid, 'reason': '写入目标角色配置失败'})
    return {'ok': True, 'task': task, 'copied': copied, 'skipped': skipped, 'groups': list(patch.keys())}


def _recent_header(pid: str) -> str:
    with role_store.database() as db:
        row = profiles.get(pid)
        history = list(
            db.execute(
                'SELECT task,status,stamp FROM history WHERE a=? AND zone=? ORDER BY rowid DESC LIMIT 8',
                (row['account'], row['zone']),
            )
        )
    header = ' · '.join([row['zone'], row['name']]) + '\n'
    header += '\n'.join(f"{local_stamp(x['stamp'])}  {x['task']}  {x['status']}" for x in history) + '\n\n'
    return header


@api.get('/oas1/recent-log')
async def recent(pid: str):
    header = await asyncio.to_thread(_recent_header, pid)
    native_log = await native.recent_log(pid)
    body_text = native_log.body.decode('utf-8', errors='replace')
    rendered_body = await asyncio.to_thread(readable, body_text)
    return PlainTextResponse(header + rendered_body, headers={'Cache-Control': 'private, no-store'})


def schedule(pid, row):
    cfg = Config(pid)
    cfg.update_scheduler()
    entry = lambda t: {'name': t.command, 'next_run': str(t.next_run)}
    return {
        'running': {'name': row['running'], 'next_run': row['due']} if row['running'] else {},
        'pending': [entry(t) for t in cfg.pending_task if t.command != row['running']],
        'waiting': [entry(t) for t in cfg.waiting_task],
    }


def _trim_incomplete_utf8(data: bytes) -> tuple[bytes, bytes]:
    """Split off up to 3 trailing incomplete UTF-8 sequence bytes."""
    if not data:
        return b'', b''
    end = len(data)
    # Walk back at most 3 bytes looking for a multibyte start byte
    for back in range(1, min(4, end) + 1):
        b = data[end - back]
        if b < 0x80:
            return data, b''
        if (b & 0xC0) != 0x80:
            # Start byte of a multi-byte sequence
            if (b & 0xE0) == 0xC0:
                expected = 2
            elif (b & 0xF0) == 0xE0:
                expected = 3
            elif (b & 0xF8) == 0xF0:
                expected = 4
            else:
                return data, b''
            if back < expected:
                return data[: end - back], data[end - back :]
            return data, b''
    return data, b''


class _LogTailer:
    """UTF-8 line-aligned incremental file tailer with truncation recovery."""

    def __init__(self, initial_bytes: int = 3500, read_chunk: int = 16384, max_pending: int = 4096):
        self.initial_bytes = initial_bytes
        self.read_chunk = read_chunk
        self.max_pending = max_pending
        self.log_file: Path | None = None
        self.offset: int = 0
        self.pending: bytes = b''

    def read_next(self, path: Path) -> str:
        try:
            size = path.stat().st_size
        except OSError:
            return ''

        initial_seek = False
        if path != self.log_file:
            self.log_file = path
            self.pending = b''
            if size > self.initial_bytes:
                self.offset = size - self.initial_bytes
                initial_seek = True
            else:
                self.offset = 0
        elif size < self.offset:
            # File truncated / rotated in place
            self.offset = 0
            self.pending = b''

        if size <= self.offset:
            return ''

        try:
            with path.open('rb') as f:
                f.seek(self.offset)
                read_len = max(self.read_chunk, self.initial_bytes) if initial_seek else self.read_chunk
                chunk = f.read(read_len)
                self.offset = f.tell()
        except OSError:
            return ''

        if not chunk:
            return ''

        if initial_seek:
            nl = chunk.find(b'\n')
            if nl == -1:
                # Single very long line without newline yet; skip partial head safely
                return ''
            chunk = chunk[nl + 1 :]
            if not chunk:
                return ''

        buf = self.pending + chunk
        if b'\n' in buf:
            complete, self.pending = buf.rsplit(b'\n', 1)
            return complete.decode('utf-8', errors='replace')

        if len(buf) > self.max_pending:
            safe_part, self.pending = _trim_incomplete_utf8(buf)
            return safe_part.decode('utf-8', errors='replace')

        self.pending = buf
        return ''


def _ws_snapshot(pid: str):
    row = profiles.get(pid)
    try:
        stamp = (profiles.CONFIG / (pid + '.json')).stat().st_mtime_ns
    except OSError:
        stamp = 0
    return row, stamp


@api.websocket('/ws/oas1')
async def ws(websocket: WebSocket, pid: str):
    if len(_active_ws_clients) >= MAX_WS_CLIENTS:
        await websocket.close(code=1013)
        return
    await websocket.accept()
    _active_ws_clients.add(websocket)
    previous = None
    tailer = _LogTailer()
    try:
        while True:
            row, stamp = await asyncio.to_thread(_ws_snapshot, pid)
            # 到期时需要刷新等待队列，即使配置文件未改。
            now_sh = now_naive_shanghai()
            key = (stamp, row['enabled'], row['running'], row['problem'], int(now_sh.timestamp()) // 5)
            if key != previous:
                await websocket.send_json({'state': 2 if row['problem'] else (1 if row['enabled'] else 0)})
                data = await asyncio.to_thread(schedule, pid, row)
                await websocket.send_json({'schedule': data})
                previous = key
            path = Path('log') / (now_sh.strftime('%Y-%m-%d') + '_' + pid + '.txt')
            raw_text = await asyncio.to_thread(tailer.read_next, path)
            if raw_text:
                rendered = await asyncio.to_thread(readable, raw_text.strip())
                if rendered:
                    await websocket.send_text(rendered)
            try:
                msg = await asyncio.wait_for(websocket.receive_text(), 2)
            except asyncio.TimeoutError:
                continue
            if msg in {'start', 'stop'}:
                try:
                    await asyncio.to_thread(profiles.set_enabled, pid, msg == 'start')
                except ValueError as e:
                    await websocket.send_text(str(e))
            previous = None
    except (WebSocketDisconnect, RuntimeError, KeyError):
        pass
    finally:
        _active_ws_clients.discard(websocket)


router.include_router(api)
