"""同一台模拟器，一次执行一个已核验身份的角色任务。"""
import copy
from datetime import datetime, time as dt_time, timedelta, timezone
import functools
import gc
import inspect
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from filelock import FileLock, Timeout

from module import role_board as board
from module import role_maintenance
from module import role_profiles as profiles
from module.config.anti_ban import AntiBanGuard
from module.config.config import Config
from module.role_clock import (
    TZ,
    from_timestamp_shanghai,
    now_naive_shanghai,
    parse_naive_shanghai_iso,
    shanghai_timestamp,
)
from module.role_store import database, device_lock

ROTATION_RETRY_LIMIT = 2
ROTATION_HARD_STOP_MARKERS = (
    '角色身份二次核对不一致',
    '登录确认页显示的账号与所选账号不一致',
    '出现重复角色卡片',
    '有重复的账号显示名称',
    '没有可用于核验的角色名',
    '角色勾选标记缺失',
    '角色编号改变',
)
SOFT_DEFER_MINUTES = {
    'KekkaiUtilize': 15,
    'KekkaiActivation': 15,
    'AreaBoss': 30,
    'Delegation': 30,
    'DemonEncounter': 30,
    'Hunt': 20,
    'Dokan': 15,
    'WeeklyTrifles': 30,
    'RichMan': 30,
    'Secret': 30,
}
_NARROW_WINDOW_TASKS = frozenset({'DemonEncounter', 'Hunt', 'Dokan'})
_NON_PREEMPTABLE_TASKS = frozenset({'Dokan', 'KekkaiActivation', 'RichMan', 'Hunt', 'DemonEncounter'})
_FORCE_QUIT_PREVIEW_TASKS = frozenset({'DemonEncounter', 'Hunt', 'Dokan'})
WELFARE_DOKAN_HOLD_WINDOW_SECONDS = 6 * 60
WELFARE_DOKAN_PREEMPT_DEFER_MINUTES = 15
TASK_SOFT_FAIL_LIMIT = 2
_DISPATCHER_CACHE_MAX = 256

ENTRY_PAGES = {'title', 'yard', 'login', 'center', 'list', 'role_confirm', 'profile'}
LAUNCH_ENTRY_TIMEOUT = 240
HARD_STOP_EXIT_CODE = 78

KEKKAI_TASK_TIMEOUT_SECONDS = 25 * 60
DOKAN_TASK_TIMEOUT_SECONDS = 115 * 60
RYOU_TOPPA_TASK_TIMEOUT_SECONDS = 130 * 60
DEFAULT_TASK_TIMEOUT_SECONDS = 45 * 60
SAME_ROLE_FAST_RELAY_SECONDS = 10 * 60
SAME_ROLE_LOOKAHEAD_SECONDS = 90
LOOKAHEAD_MAX_OTHER_OVERDUE_SECONDS = 10 * 60
VERIFIED_YARD_META_KEY = 'verified_yard_role'
NOOP_BACKOFF_STEPS = (30, 60, 120, 300)
_PRE_EXEC_SKIP_MARKERS = ('本轮跳过', '到期时间已变', '免打扰时段', '该角色已暂停')
_SCRATCH_ROTATION_IMAGES = frozenset({'now.png', 'now2.png'})

_DEFAULT_IDEMPOTENT_TASKS = frozenset({'KekkaiActivation', 'KekkaiUtilize', 'Delegation'})


class RotationRetryPending(RuntimeError):
    """切号/核验阶段（任务尚未执行）可安全重启游戏并延迟重试。"""


def _idempotent_tasks():
    return getattr(profiles, 'IDEMPOTENT_TASKS', _DEFAULT_IDEMPOTENT_TASKS)


def task_timeout_seconds(command: str) -> int:
    if command in ('KekkaiActivation', 'KekkaiUtilize'):
        return KEKKAI_TASK_TIMEOUT_SECONDS
    if command == 'Dokan':
        return DOKAN_TASK_TIMEOUT_SECONDS
    if command == 'RyouToppa':
        return RYOU_TOPPA_TASK_TIMEOUT_SECONDS
    return DEFAULT_TASK_TIMEOUT_SECONDS


def _hard_stop_error_cls():
    try:
        from module.exception import HardStopError
        if isinstance(HardStopError, type) and issubclass(HardStopError, BaseException):
            return HardStopError
    except ImportError:
        pass
    return None


def is_recoverable_rotation_error(exc) -> bool:
    hard_cls = _hard_stop_error_cls()
    if hard_cls is not None and isinstance(exc, hard_cls):
        return False
    text = str(exc)
    return not any(marker in text for marker in ROTATION_HARD_STOP_MARKERS)


def is_hard_stop_error(exc) -> bool:
    hard_cls = _hard_stop_error_cls()
    if hard_cls is not None and isinstance(exc, hard_cls):
        return True
    from module.role_vision import RotationError
    return isinstance(exc, RotationError) and not is_recoverable_rotation_error(exc)


def _mark_emulator_dirty(reason: str, db=None) -> None:
    try:
        from module import role_handoff as handoff
        fn = getattr(handoff, 'mark_emulator_dirty', None)
        if callable(fn):
            fn(reason, db=db)
            return
    except Exception:
        pass
    clear_verified_yard_role(db=db)


def _clear_emulator_dirty(db=None) -> None:
    try:
        from module import role_handoff as handoff
        fn = getattr(handoff, 'clear_emulator_dirty', None)
        if callable(fn):
            fn(db=db)
            return
    except Exception:
        pass


def _role_display_label(db, pid: str) -> str:
    """Resolve human-readable ``区服 · 角色名`` from workspace/role/role_preferences safely."""
    try:
        row = db.execute(
            """SELECT w.zone, COALESCE(p.manual_name, r.name, '') AS display_name
               FROM workspace w
               LEFT JOIN role r ON r.a=w.account AND r.zone=w.zone
               LEFT JOIN role_preferences p ON p.a=w.account AND p.zone=w.zone
               WHERE w.id=?""",
            (pid,),
        ).fetchone()
        if row:
            zone = str(row['zone'] or '').strip()
            name = str(row['display_name'] or '').strip() or pid[:6]
            return f'{zone} · {name}'.strip(' ·')
    except Exception:
        try:
            wrow = db.execute("SELECT zone FROM workspace WHERE id=?", (pid,)).fetchone()
            if wrow and wrow['zone']:
                return f"{wrow['zone']} · {pid[:6]}"
        except Exception:
            pass
    return pid[:6]


def _safe_notify_alert(event_kind: str, **kwargs) -> None:
    """尽力触发异步邮件告警；绝不抛出异常影响正常调度。"""
    try:
        from module import role_notify
        role_notify.send_alert(event_kind, **kwargs)
    except Exception:
        pass


def set_verified_yard_role(db, pid: str, account: str, uid: str, *, at: float | None = None) -> None:
    payload = json.dumps(
        {
            'pid': str(pid),
            'account': str(account),
            'uid': str(uid),
            'at': int(time.time() if at is None else at),
        },
        ensure_ascii=False,
        separators=(',', ':'),
    )
    db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (VERIFIED_YARD_META_KEY, payload))


def clear_verified_yard_role(db=None) -> None:
    if db is not None:
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?, '')", (VERIFIED_YARD_META_KEY,))
        return
    try:
        with database() as conn:
            conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?, '')", (VERIFIED_YARD_META_KEY,))
    except Exception:
        pass


def consume_rotation_retry(db, pid: str, command: str, due: str):
    key = f'rotation_retry:{pid}'
    token = f'{command} {due}'
    row = db.execute('SELECT v FROM meta WHERE k=?', (key,)).fetchone()
    count = 0
    if row and row[0] and '|' in row[0]:
        saved_token, saved_count = row[0].rsplit('|', 1)
        if saved_token == token and saved_count.isdigit():
            count = int(saved_count)
    if count >= ROTATION_RETRY_LIMIT:
        return None
    count += 1
    db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (key, f'{token}|{count}'))
    return count


def clear_rotation_retry(db, pid: str):
    db.execute('DELETE FROM meta WHERE k=?', (f'rotation_retry:{pid}',))


def consume_task_soft_fail(db, pid: str, command: str):
    key = f'task_soft_fail:{pid}:{command}'
    row = db.execute('SELECT v FROM meta WHERE k=?', (key,)).fetchone()
    count = int(row[0]) if (row and row[0] and row[0].isdigit()) else 0
    if count >= TASK_SOFT_FAIL_LIMIT:
        return None
    count += 1
    db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (key, str(count)))
    return count


def reset_task_soft_fail(db, pid: str, command: str):
    db.execute('DELETE FROM meta WHERE k=?', (f'task_soft_fail:{pid}:{command}',))


def _parse_hhmmss(raw, default_hms: tuple[int, int, int]) -> dt_time:
    if isinstance(raw, dt_time):
        return raw
    text = str(raw or '').strip()
    parts = text.split(':')
    try:
        if len(parts) == 3:
            return dt_time(int(parts[0]), int(parts[1]), int(parts[2]))
        if len(parts) == 2:
            return dt_time(int(parts[0]), int(parts[1]), 0)
    except ValueError:
        pass
    return dt_time(*default_hms)


def _precheck_fixed_window_target(command: str, config, now_dt: datetime) -> tuple[datetime, str] | None:
    """对固定开放时段的活动任务在切号前预检；未开场或已过时段直接推进 next_run，免去无效切号。"""
    if command == 'DemonEncounter':
        if now_dt.hour < 17:
            target = now_dt.replace(hour=17, minute=0, second=0, microsecond=0)
            return target, '未到 17:00 逢魔时段，已直接排至今日 17:00（免切号）'
        if now_dt.hour >= 23:
            target = (now_dt + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
            return target, '今日逢魔时段已过，已直接排至明日 17:00（免切号）'
        return None

    if command == 'Hunt':
        hunt_cfg = getattr(getattr(config, 'model', None), 'hunt', None)
        hunt_time = getattr(hunt_cfg, 'hunt_time', None)
        kirin_t = _parse_hhmmss(getattr(hunt_time, 'kirin_time', None), (9, 0, 0))
        nw_t = _parse_hhmmss(getattr(hunt_time, 'netherworld_time', None), (17, 0, 0))
        dow = now_dt.weekday()
        today_kirin = 0 <= dow <= 3
        tomorrow_kirin = not (3 <= dow <= 5)
        now_t = now_dt.time()
        if today_kirin:
            if now_t < dt_time(6, 0):
                t_use = kirin_t if kirin_t >= dt_time(6, 0) else dt_time(6, 0)
                target = now_dt.replace(hour=t_use.hour, minute=t_use.minute, second=t_use.second, microsecond=0)
                return target, f'未到 06:00 麒麟时段，已直接排至今日 {t_use.strftime("%H:%M")}（免切号）'
            if now_t > dt_time(23, 0):
                nxt_t = kirin_t if tomorrow_kirin else nw_t
                target = (now_dt + timedelta(days=1)).replace(hour=nxt_t.hour, minute=nxt_t.minute, second=nxt_t.second, microsecond=0)
                return target, f'今日麒麟时段已过，已直接排至明日 {nxt_t.strftime("%H:%M")}（免切号）'
        else:
            if now_t < dt_time(17, 0):
                t_use = nw_t if nw_t >= dt_time(17, 0) else dt_time(17, 0)
                target = now_dt.replace(hour=t_use.hour, minute=t_use.minute, second=t_use.second, microsecond=0)
                return target, f'未到 17:00 阴界之门时段，已直接排至今日 {t_use.strftime("%H:%M")}（免切号）'
            if now_t > dt_time(23, 0):
                nxt_t = kirin_t if tomorrow_kirin else nw_t
                target = (now_dt + timedelta(days=1)).replace(hour=nxt_t.hour, minute=nxt_t.minute, second=nxt_t.second, microsecond=0)
                return target, f'今日阴界之门时段已过，已直接排至明日 {nxt_t.strftime("%H:%M")}（免切号）'
        return None

    if command == 'Dokan':
        dokan_cfg = getattr(getattr(config, 'model', None), 'dokan', None)
        wcfg = getattr(dokan_cfg, 'welfare_dokan_config', None)
        if wcfg is not None and getattr(wcfg, 'enable', False):
            from tasks.Dokan.welfare_logic import (
                compute_welfare_patrol_next_run,
                format_next_patrol_day_label,
                format_patrol_weekdays_cn,
                format_weekday_cn,
                parse_hm,
                parse_patrol_weekdays,
            )
            patrol_weekdays = parse_patrol_weekdays(getattr(wcfg, 'patrol_weekdays', None))
            start_hm = parse_hm(getattr(wcfg, 'patrol_start_time', None), (20, 25))
            end_hm = parse_hm(getattr(wcfg, 'patrol_end_time', None), (21, 20))
            interval_min = int(getattr(wcfg, 'patrol_interval_minutes', 2) or 2)
            daily_max = max(1, min(2, int(getattr(wcfg, 'daily_max_rounds', 2) or 2)))
            acfg = getattr(dokan_cfg, 'attack_count_config', None)
            today_str = now_dt.strftime('%Y-%m-%d')
            r2_grace = (
                25
                if (
                    daily_max >= 2
                    and acfg is not None
                    and str(getattr(acfg, 'attack_date', '')) == today_str
                    and int(getattr(acfg, 'remain_attack_count', 2)) == 1
                )
                else 0
            )
            target, in_window, reason = compute_welfare_patrol_next_run(
                now_dt,
                start_hm=start_hm,
                end_hm=end_hm,
                interval_min=interval_min,
                round2_grace_min=r2_grace,
                allowed_weekdays=patrol_weekdays,
            )
            if not in_window:
                next_lbl = format_next_patrol_day_label(now_dt, target)
                if reason == 'weekday_skipped':
                    return (
                        target,
                        f'今日（{format_weekday_cn(now_dt)}）不在福利寮道馆计划日（{format_patrol_weekdays_cn(patrol_weekdays)}）内，'
                        f'已直接排至 {next_lbl}（免切号）',
                    )
                if reason == 'before_window':
                    return (
                        target,
                        f'未到 {start_hm[0]:02d}:{start_hm[1]:02d} 福利寮巡检时段，'
                        f'已直接排至 {next_lbl}（免切号）',
                    )
                return (
                    target,
                    f'今日 {end_hm[0]:02d}:{end_hm[1]:02d} 福利寮巡检时段已过，'
                    f'已直接排至 {next_lbl}（免切号）',
                )
        return None

    return None


def _call_task_delay_target(cfg, task: str, target_dt: datetime) -> None:
    sig = inspect.signature(cfg.task_delay)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_var_kw or 'server' in params:
        cfg.task_delay(task=task, success=None, server=False, target=target_dt)
    else:
        cfg.task_delay(task=task, success=True, target=target_dt)


def _call_prepare(interrupt, row, app_running: bool | None) -> None:
    prepare_fn = interrupt.prepare
    try:
        sig = inspect.signature(prepare_fn)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_var_kw or 'app_running' in params:
            prepare_fn(row, app_running=app_running)
            return
    except (TypeError, ValueError):
        pass
    prepare_fn(row)


def _advance_skipped_task(pid: str, command: str, due: str = '') -> str:
    now = now_naive_shanghai()
    cfg = Config(pid)
    cfg.update_scheduler()
    before_next = next((t.next_run for t in cfg.pending_task + cfg.waiting_task if t.command == command), None)
    try:
        cfg.task_delay(task=command, success=False)
    except Exception:
        pass
    updated = Config(pid)
    updated.update_scheduler()
    after_next = next((t.next_run for t in updated.pending_task + updated.waiting_task if t.command == command), None)
    if after_next is None or after_next <= now or (due and str(after_next) == due):
        fallback_dt = now + timedelta(hours=1)
        try:
            _call_task_delay_target(updated, command, fallback_dt)
            after_next = fallback_dt
        except Exception:
            after_next = before_next or fallback_dt
    return after_next.strftime('%m-%d %H:%M') if hasattr(after_next, 'strftime') else str(after_next)


def _capture_diagnostic_frame(pid: str, command: str, exc, device=None) -> None:
    shot = getattr(exc, 'screenshot', None)
    if shot is not None:
        save_task_frame(shot[:, :, ::-1], pid, command)
        return
    if device is not None and getattr(device, 'image', None) is not None:
        save_task_frame(device.image, pid, command)
        return
    try:
        from module.role_vision import frame
        im = frame()
        if im is not None:
            save_task_frame(im[:, :, ::-1], pid, command)
    except Exception:
        pass


def _skip_task_with_notice(pid, row, command, due, job, config, device, exc):
    from module.logger import logger
    from module.role_handoff import return_from_known_page
    from module.role_vision import frame, kind, wait as wait_login_pages

    reason_text = board.reason(exc)
    if device is not None or getattr(exc, 'screenshot', None) is not None:
        _capture_diagnostic_frame(pid, command, exc, device)
    next_str = _advance_skipped_task(pid, command, due)
    status_text = f'已跳过：{reason_text}'
    with database() as db:
        reset_task_soft_fail(db, pid, command)
        clear_rotation_retry(db, pid)
        clear_verified_yard_role(db=db)
        db.execute(
            "INSERT OR REPLACE INTO history(task,due,a,zone,status) VALUES(?,?,?,?,?)",
            (*job, status_text),
        )
        profiles.add_notice(pid, command, reason_text, kind='skipped', next_run=next_str, db=db)
    summary = f'已跳过本轮（{reason_text}），下次计划 {next_str}'
    display_name = row.get('manual_name') or row.get('name')
    logger.warning(f'角色任务 | {row["zone"]} · {display_name} | {command} | {summary}')
    _safe_notify_alert(
        'task_skipped',
        pid=pid,
        role_label=f'{row["zone"]} · {display_name}',
        task=command,
        detail=reason_text,
        next_run=next_str,
        attach_diagnostic=True,
        sync=True,
    )
    if device is not None:
        try:
            if kind(frame()) == 'other' and not return_from_known_page(config, device):
                if not relaunch_to_entry(device, wait_login_pages, LAUNCH_ENTRY_TIMEOUT):
                    _mark_emulator_dirty(f'跳过 {command} 后重启回登录入口未完成')
        except Exception as cleanup_exc:
            logger.warning(f'跳过任务后恢复模拟器画面未完成：{cleanup_exc}')
            _mark_emulator_dirty(f'跳过 {command} 后恢复画面异常：{cleanup_exc}')
    return '提醒', summary


def relaunch_to_entry(device, wait_fn, limit: int = LAUNCH_ENTRY_TIMEOUT) -> bool:
    """在持有设备锁期间重启游戏并等待回到可识别登录入口，避免把启动黑屏留给下一角色。"""
    from module.logger import logger
    clear_verified_yard_role()
    try:
        device.app_stop()
        time.sleep(2)
        device.app_start()
        wait_fn(ENTRY_PAGES, limit)
        return True
    except Exception as exc:
        logger.warning(f'重启游戏等待登录入口未完成：{exc}')
        return False


def due_tasks(pid):
    config = Config(pid)
    config.update_scheduler()
    return config, config.pending_task, config.waiting_task


def _record_noop_backoff(noop_backoff: dict, key: tuple[str, str, str], now_mono: float | None = None) -> float:
    now_m = time.monotonic() if now_mono is None else now_mono
    prev_streak, _ = noop_backoff.get(key, (0, 0.0))
    streak = prev_streak + 1
    wait_sec = NOOP_BACKOFF_STEPS[min(streak - 1, len(NOOP_BACKOFF_STEPS) - 1)]
    noop_backoff[key] = (streak, now_m + wait_sec)
    return float(wait_sec)


def _is_noop_backed_off(noop_backoff: dict | None, key: tuple[str, str, str], now_mono: float | None = None) -> float:
    if not noop_backoff:
        return 0.0
    entry = noop_backoff.get(key)
    if not entry:
        return 0.0
    now_m = time.monotonic() if now_mono is None else now_mono
    remaining = entry[1] - now_m
    if remaining <= 0:
        noop_backoff.pop(key, None)
        return 0.0
    return remaining


def _prune_noop_backoff(noop_backoff: dict, now_mono: float | None = None) -> None:
    now_m = time.monotonic() if now_mono is None else now_mono
    for k, (_, until_m) in list(noop_backoff.items()):
        if until_m <= now_m:
            noop_backoff.pop(k, None)


def _is_pre_exec_skip_detail(detail: str | None) -> bool:
    text = str(detail or '')
    return any(marker in text for marker in _PRE_EXEC_SKIP_MARKERS)


def _should_apply_noop_backoff(pid: str, command: str, due_str: str, *, end_detail: str = '') -> tuple[bool, str]:
    """判定返回 0 的子进程是否需要进入退避，防止因配置缓存偏差或未执行跳过触发高频空转。"""
    if _task_due_unchanged(pid, command, due_str):
        return True, 'next_run_unchanged'
    if _is_pre_exec_skip_detail(end_detail):
        return True, 'pre_exec_skip'
    return False, ''


def _recent_end_detail(pid: str, command: str, since_epoch: float) -> str:
    try:
        with database() as db:
            row = db.execute(
                """SELECT at, detail FROM schedule_events
                WHERE pid=? AND task=? AND phase='结束'
                ORDER BY id DESC LIMIT 1""",
                (pid, command),
            ).fetchone()
        if row and float(row['at']) >= since_epoch - 2:
            return str(row['detail'] or '')
    except Exception:
        pass
    return ''


def _parse_verified_yard_pid(raw: str, account: str | None = None, *, now_epoch: float | None = None) -> str:
    raw = str(raw or '').strip()
    if not raw:
        return ''
    try:
        marker = json.loads(raw)
    except (ValueError, TypeError):
        return ''
    if not isinstance(marker, dict):
        return ''
    pid = str(marker.get('pid') or '').strip()
    m_acct = str(marker.get('account') or '').strip()
    try:
        m_at = float(marker.get('at') or 0)
    except (ValueError, TypeError):
        return ''
    cur = float(time.time() if now_epoch is None else now_epoch)
    if not pid or (cur - m_at) > SAME_ROLE_FAST_RELAY_SECONDS:
        return ''
    if account and m_acct and m_acct != account:
        return ''
    return pid


def _current_emulator_state(*, expected_account: str | None = None, now_epoch: float | None = None) -> tuple[str, str]:
    """单次 SQLite 查询同时读取当前登录账号与未过期的庭院核验角色 pid。"""
    try:
        with database() as db:
            rows = db.execute(
                "SELECT k, v FROM meta WHERE k IN ('emulator_login_account', ?)",
                (VERIFIED_YARD_META_KEY,),
            ).fetchall()
    except Exception:
        return '', ''
    acct = ''
    yard_raw = ''
    for row in rows:
        k = row[0] if isinstance(row, (tuple, list)) else row['k']
        v = row[1] if isinstance(row, (tuple, list)) else row['v']
        if k == 'emulator_login_account':
            acct = str(v or '')
        elif k == VERIFIED_YARD_META_KEY:
            yard_raw = str(v or '')
    check_acct = expected_account if expected_account is not None else acct
    warm_pid = _parse_verified_yard_pid(yard_raw, check_acct, now_epoch=now_epoch) if check_acct else ''
    return acct, warm_pid


def _current_emulator_account() -> str:
    acct, _ = _current_emulator_state()
    return acct


def _current_verified_yard_pid(account: str | None = None, *, now_epoch: float | None = None) -> str:
    """Return the active verified-yard role pid if still fresh within fast-relay window."""
    try:
        with database() as db:
            row = db.execute("SELECT v FROM meta WHERE k=?", (VERIFIED_YARD_META_KEY,)).fetchone()
        raw = str(row[0] or '').strip() if row else ''
        return _parse_verified_yard_pid(raw, account, now_epoch=now_epoch)
    except Exception:
        return ''


def _get_cached_config(cache: dict, pid: str):
    """按文件 mtime 复用 Config(pid)，避免窄窗预检等路径重复反序列化 JSON。"""
    path = profiles.CONFIG / (pid + '.json')
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        cache.pop(pid, None)
        return Config(pid)
    cached = cache.get(pid)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    cfg = Config(pid)
    if len(cache) >= _DISPATCHER_CACHE_MAX:
        try:
            cache.pop(next(iter(cache)), None)
        except StopIteration:
            pass
    cache[pid] = (stamp, cfg)
    return cfg


def _guard_fingerprint(guard: dict) -> tuple:
    if not guard:
        return ()
    return tuple(
        (
            pid,
            getattr(g, '_active_date', None),
            getattr(g, '_active_seconds_today', 0.0),
            getattr(g, '_rest_until', None),
        )
        for pid, g in sorted(guard.items())
    )


def _snapshot_guards(guard: dict, snapshot_state: dict | None = None) -> dict:
    """仅在 AntiBanGuard 状态发生实际变化时复制，避免高频 6s 看板刷新重复 deepcopy。"""
    if not guard:
        return {}
    fp = _guard_fingerprint(guard)
    if snapshot_state is not None:
        cached_fp = snapshot_state.get('fp')
        cached_copy = snapshot_state.get('copy')
        if cached_fp == fp and cached_copy is not None and _guard_fingerprint(cached_copy) == fp:
            return cached_copy
    cloned = {pid: copy.copy(g) for pid, g in guard.items()}
    if snapshot_state is not None:
        snapshot_state['fp'] = fp
        snapshot_state['copy'] = cloned
    return cloned


def _is_welfare_dokan_task(cfg, command: str, *, due_dt: datetime | None = None) -> bool:
    if command != 'Dokan' or cfg is None:
        return False
    dokan_cfg = getattr(getattr(cfg, 'model', None), 'dokan', None)
    wcfg = getattr(dokan_cfg, 'welfare_dokan_config', None)
    if not (wcfg is not None and getattr(wcfg, 'enable', False)):
        return False
    if due_dt is not None:
        from tasks.Dokan.welfare_logic import parse_patrol_weekdays
        allowed = parse_patrol_weekdays(getattr(wcfg, 'patrol_weekdays', None))
        if due_dt.isoweekday() not in allowed:
            return False
    return True


def welfare_dokan_hold_seconds(
    now_epoch: float,
    plan: dict | None,
    choice,
    *,
    hold_window_seconds: int = WELFARE_DOKAN_HOLD_WINDOW_SECONDS,
) -> float:
    """若福利寮道馆即将在短窗口（默认 6 分钟）内到期，暂缓启动其他低优先级任务以防霸占模拟器。"""
    if not isinstance(plan, dict) or plan.get('service') or hold_window_seconds <= 0:
        return 0.0
    if choice is not None:
        _, _, _, _, choice_pid, choice_cmd = choice
        # 选中的本身就是福利寮道馆：立刻放行
        for item in plan.get('ready') or ():
            if (
                isinstance(item, dict)
                and item.get('welfare_dokan')
                and item.get('pid') == choice_pid
                and item.get('task') == choice_cmd
            ):
                return 0.0
    best_wait = None
    for item in plan.get('waiting') or ():
        if not isinstance(item, dict) or not item.get('welfare_dokan') or item.get('noop_backoff'):
            continue
        due_ts = item.get('due')
        if not isinstance(due_ts, (int, float)):
            continue
        wait_sec = float(due_ts) - float(now_epoch)
        if 0.0 < wait_sec <= float(hold_window_seconds):
            if best_wait is None or wait_sec < best_wait:
                best_wait = wait_sec
    return float(best_wait) if best_wait is not None else 0.0


def should_preempt_for_welfare_dokan(
    running_pid: str,
    running_cmd: str,
    live_plan: dict | None,
    now_epoch: float,
) -> dict | None:
    """高优先级福利寮道馆已到期且当前运行的是可安全让路的普通任务时，返回该道馆条目以触发让路。"""
    if running_cmd in _NON_PREEMPTABLE_TASKS or not isinstance(live_plan, dict) or live_plan.get('service'):
        return None
    for item in live_plan.get('ready') or ():
        if not isinstance(item, dict) or not item.get('welfare_dokan'):
            continue
        if item.get('pid') == running_pid and item.get('task') == running_cmd:
            continue
        due_ts = item.get('due')
        if isinstance(due_ts, (int, float)) and float(due_ts) <= float(now_epoch):
            return item
    return None


def same_role_lookahead_wait_seconds(
    now_epoch: float,
    plan: dict | None,
    last_account: str | None,
    choice,
    *,
    account_by_pid: dict[str, str] | None = None,
    last_pid: str | None = None,
    max_wait_seconds: int = SAME_ROLE_LOOKAHEAD_SECONDS,
) -> float:
    """若当前已登录角色（优先精确匹配在庭院内的 last_pid）在短窗口（默认 90s）内即将有新任务到期，
    且无其他高优/久等任务，返回需等待的秒数以便就地接力（~7s），避免先切走再切回浪费 ~155s。"""
    if not last_account or not isinstance(plan, dict) or plan.get('service') or max_wait_seconds <= 0:
        return 0.0
    if choice is not None:
        when, _, choice_acct, _, choice_pid, choice_cmd = choice
        if last_pid and choice_pid == last_pid:
            return 0.0
        if not last_pid and choice_acct == last_account:
            return 0.0
        if choice_cmd in _NARROW_WINDOW_TASKS:
            return 0.0
        if (now_epoch - shanghai_timestamp(when)) > LOOKAHEAD_MAX_OTHER_OVERDUE_SECONDS:
            return 0.0

    acct_map = account_by_pid or {}
    best_wait = None
    for item in plan.get('waiting') or ():
        if not isinstance(item, dict) or item.get('noop_backoff'):
            continue
        pid = item.get('pid')
        if last_pid:
            if pid != last_pid:
                continue
        elif acct_map.get(pid) != last_account:
            continue
        due_ts = item.get('due')
        if not isinstance(due_ts, (int, float)):
            continue
        wait_sec = float(due_ts) - float(now_epoch)
        if 0.0 < wait_sec <= float(max_wait_seconds):
            if best_wait is None or wait_sec < best_wait:
                best_wait = wait_sec
    return float(best_wait) if best_wait is not None else 0.0


# 同账号/同角色粘性：切一次号要走登录、选区、双帧 UID 核验、回庭院，耗时
# 几分钟且多一次顶号/风控风险。当前仍在庭院中的角色（last_pid）给予更高
# 粘性以原地 7s 接力，避免同账号跨区来回切；逢魔与狩猎时间窗口短，其他账号
# 的该任务也给一个小幅提前，避免错过窗口。
STICKY_SAME_ROLE_BONUS_SECONDS = 2 * 60 * 60 + 30 * 60
STICKY_BONUS_SECONDS = 2 * 60 * 60
STICKY_DEMON_ENCOUNTER_BONUS_SECONDS = 30 * 60


def schedule_plan(now, guards, cache, deferred=None, last_account=None, noop_backoff=None, last_pid=None):
    from module.role_displacement import cooling, service_pause
    from module import role_quiet

    blocked = cooling()
    service = service_pause()
    reauth_active = None
    auth_expired = {}
    try:
        from module import role_reauth
        reauth_active = role_reauth.active_reauth()
        auth_expired = role_reauth.expired_accounts()
    except Exception:
        pass
    if reauth_active and not service:
        service = (
            int(reauth_active.get('expires_at') or (time.time() + 180)),
            f"正在为 {reauth_active.get('label', '账号')} 重新授权，等待扫码完成",
        )

    choices = []
    welfare_choice_keys = set()
    followups_by_pid = {}
    running_preview = []
    running_meta = None
    waiting = []
    paused = []
    quiet_roles = []
    idle = []
    rows = profiles.available()
    active_pids = {r['id'] for r in rows}
    # 清理已下线/回收站角色在内存中的配置缓存，避免长期驻留泄漏。
    for stale_pid in list(cache.keys()):
        if stale_pid not in active_pids:
            cache.pop(stale_pid, None)
    for stale_pid in list(guards.keys()):
        if stale_pid not in active_pids:
            guards.pop(stale_pid, None)
    while len(cache) > _DISPATCHER_CACHE_MAX:
        cache.pop(next(iter(cache)), None)
    while len(guards) > _DISPATCHER_CACHE_MAX:
        guards.pop(next(iter(guards)), None)

    eff_windows = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
    now_mono = time.monotonic()
    now_epoch = time.time()

    for row in rows:
        pid = row['id']
        if row['running']:
            running_meta = (pid, row['account'], row['running'])
        if row['problem']:
            paused.append(dict(pid=pid, reason=row['problem']))
            continue
        if not row['enabled']:
            continue
        if row['account'] in blocked:
            paused.append(dict(pid=pid, reason='该账号其他设备登录，冷却中', until=int(blocked[row['account']])))
            continue
        if row['account'] in auth_expired:
            info = auth_expired[row['account']]
            paused.append(dict(pid=pid, reason=info.get('reason') or '授权已过期，请重新扫码授权'))
            continue
        delay = (deferred or {}).get(pid, 0) - now_mono
        if delay > 0:
            paused.append(dict(pid=pid, reason='等待登录页面恢复后重试', until=int(now_epoch + delay)))
            continue
        role_wins = eff_windows.get(pid, [])
        if not row['running']:
            q_until, q_label = role_quiet.active_quiet_until(now, role_wins, task=None)
            if q_until:
                quiet_roles.append(dict(pid=pid, reason=q_label or '免打扰时段', until=int(shanghai_timestamp(q_until))))
                continue
        try:
            stamp = (profiles.CONFIG / (pid + '.json')).stat().st_mtime_ns
            if pid not in cache or cache[pid][0] != stamp:
                cache[pid] = (stamp, Config(pid))
            cfg = cache[pid][1]
            if not row['running']:
                wake = guards.setdefault(pid, AntiBanGuard()).wake_time(now, cfg.script.anti_ban)
                if wake:
                    paused.append(dict(pid=pid, reason='处于角色配置的休息时段', until=int(shanghai_timestamp(wake))))
                    continue
            cfg.update_scheduler()
        except Exception as exc:
            from module.logger import logger
            logger.warning(f'角色配置加载异常，已隔离该角色 ({pid}): {exc}')
            cache.pop(pid, None)
            paused.append(dict(pid=pid, reason=f'角色配置文件异常：{board.reason(exc)}'))
            continue

        picked_for_role = False
        ordered_pending = sorted(
            cfg.pending_task,
            key=lambda t: 0 if _is_welfare_dokan_task(cfg, t.command) else 1,
        )
        for pending, tasks in [(True, ordered_pending), (False, cfg.waiting_task)]:
            for task in tasks:
                task_due_str = str(task.next_run)
                if task.command == row['running'] and task_due_str == row['due']:
                    continue
                raw_ts = int(shanghai_timestamp(task.next_run))
                eff_due, q_deferred, q_label = role_quiet.project_task_due(task.next_run, now, role_wins, task.command)
                eff_ts = int(shanghai_timestamp(eff_due))
                if pending and q_deferred:
                    waiting.append(dict(
                        pid=pid,
                        task=task.command,
                        due=eff_ts,
                        raw_due=raw_ts,
                        quiet_until=eff_ts,
                        quiet_label=q_label,
                    ))
                    continue
                if pending:
                    rem = _is_noop_backed_off(noop_backoff, (pid, task.command, task_due_str), now_mono)
                    if rem > 0:
                        waiting.append(dict(
                            pid=pid,
                            task=task.command,
                            due=max(eff_ts, int(now_epoch + rem)),
                            raw_due=raw_ts,
                            noop_backoff=True,
                        ))
                        continue
                entry = dict(pid=pid, task=task.command, due=eff_ts, raw_due=raw_ts)
                is_welfare = _is_welfare_dokan_task(cfg, task.command, due_dt=eff_due)
                if is_welfare:
                    entry['welfare_dokan'] = True
                if q_deferred:
                    entry['quiet_until'] = eff_ts
                    entry['quiet_label'] = q_label
                if pending and not picked_for_role and not row['running']:
                    key = (task.next_run, task.priority, row['account'], row['zone'], pid, task.command)
                    choices.append((key, entry))
                    if is_welfare:
                        welfare_choice_keys.add((pid, task.command))
                    picked_for_role = True
                elif pending and not picked_for_role and row['running']:
                    key = (task.next_run, task.priority, row['account'], row['zone'], pid, task.command)
                    running_preview.append((key, entry))
                    if is_welfare:
                        welfare_choice_keys.add((pid, task.command))
                    picked_for_role = True
                elif pending:
                    followups_by_pid.setdefault(pid, []).append(dict(**entry, behind=True))
                    if is_welfare:
                        welfare_choice_keys.add((pid, task.command))
                else:
                    waiting.append(entry)
        if not row['running'] and not cfg.pending_task and not cfg.waiting_task:
            idle.append(pid)

    def _make_sticky_key(eff_last_acct, eff_last_pid):
        def _key(pair):
            key, _ = pair
            when, priority, account, zone, pid, command = key
            # 福利寮道馆拥有最高绝对调度层级（tier=0），压过其他角色的同号粘性与常规任务
            tier = 0 if (pid, command) in welfare_choice_keys else 1
            if eff_last_pid and pid == eff_last_pid:
                effective = when - timedelta(seconds=STICKY_SAME_ROLE_BONUS_SECONDS)
            elif eff_last_acct and account == eff_last_acct:
                effective = when - timedelta(seconds=STICKY_BONUS_SECONDS)
            elif command in _NARROW_WINDOW_TASKS:
                effective = when - timedelta(seconds=STICKY_DEMON_ENCOUNTER_BONUS_SECONDS)
            else:
                effective = when
            return (tier, effective, priority, account, zone, pid, command)
        return _key

    if last_account or last_pid or welfare_choice_keys:
        # 按虚拟到期时间排序；返回的 choice 元组本身保持原 6 元形状不变。
        choices.sort(key=_make_sticky_key(last_account, last_pid))
    else:
        choices.sort(key=lambda pair: pair[0])

    # 构建看板展示队列：反映真实的「同角色连续接力 -> 再切下个角色」执行顺序；
    # 若当前运行中的任务属于大退托管类（逢魔/狩猎/道馆），完结后不会留在庭院，
    # 其后续任务不再抢占第 1 位，而是标记 after_force_quit 排在队列末尾以便一眼看懂。
    preview_ready = []
    if running_meta is not None:
        run_pid, run_acct, run_cmd = running_meta
        will_force_quit = run_cmd in _FORCE_QUIT_PREVIEW_TASKS
        if will_force_quit:
            preview_leaders = list(choices)
            preview_leaders.sort(key=_make_sticky_key(None, None))
            for key, ent in preview_leaders:
                preview_ready.append(ent)
                preview_ready.extend(followups_by_pid.get(key[4], ()))
            for key, ent in running_preview:
                preview_ready.append(dict(**ent, behind=True, after_force_quit=True))
                for fu in followups_by_pid.get(key[4], ()):
                    preview_ready.append(dict(**fu, after_force_quit=True))
        else:
            preview_leaders = list(choices) + [
                (key, dict(**ent, relay_next=True))
                for key, ent in running_preview
            ]
            preview_leaders.sort(key=_make_sticky_key(run_acct, run_pid))
            for key, ent in preview_leaders:
                preview_ready.append(ent)
                preview_ready.extend(followups_by_pid.get(key[4], ()))
    else:
        for key, ent in choices:
            preview_ready.append(ent)
            preview_ready.extend(followups_by_pid.get(key[4], ()))

    # 保留原到期时间和排序，只暂缓领取；开服后仍由唯一调度器逐个执行。
    service_info = dict(until=service[0], reason=service[1]) if service else None
    return (
        choices[0][0] if choices and not service else None,
        dict(
            service=service_info,
            ready=preview_ready,
            waiting=sorted(waiting, key=lambda e: e['due']),
            blocked=paused,
            quiet=quiet_roles,
            idle=idle,
        ),
    )


def save_task_frame(image, pid, command):
    """按角色和任务保留最近一次异常画面（默认 JPEG 压缩节省 ~85% 体积），后续切号不会覆盖其他角色的现场。"""
    import cv2
    from tempfile import NamedTemporaryFile
    from module.role_store import D

    if image is None:
        return
    tmp_name = None
    try:
        bgr = image[:, :, ::-1]
        ext = '.jpg'
        params = [int(getattr(cv2, 'IMWRITE_JPEG_QUALITY', 1)), 82]
        try:
            ok, data = cv2.imencode('.jpg', bgr, params)
        except TypeError:
            ok, data = cv2.imencode('.jpg', bgr)
        if not ok:
            ext = '.png'
            ok, data = cv2.imencode('.png', bgr)
        if ok:
            folder = D / 'diagnostics'
            folder.mkdir(mode=0o700, exist_ok=True)
            with NamedTemporaryFile(dir=folder, delete=False) as tmp:
                tmp_name = tmp.name
                os.fchmod(tmp.fileno(), 0o600)
                tmp.write(data.tobytes())
            target = folder / f'{pid}-{command}{ext}'
            os.replace(tmp_name, target)
            tmp_name = None
            other_ext = '.png' if ext == '.jpg' else '.jpg'
            stale = folder / f'{pid}-{command}{other_ext}'
            try:
                if stale.is_file():
                    stale.unlink()
            except OSError:
                pass
            from module.logger import logger
            logger.info(f'任务异常现场已保存：{target}')
    except (OSError, cv2.error) as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        from module.logger import logger
        logger.warning(f'任务排障截图未保存：{exc}')


def foster_recheck_minutes(db, job):
    command, due, account, zone = job
    rows = db.execute("""
        SELECT status FROM history WHERE task=? AND a=? AND zone=? AND due<>?
        ORDER BY stamp DESC, rowid DESC LIMIT 2
    """, (command, account, zone, due))
    consecutive = 0
    for row in rows:
        if not row[0].startswith('寄养位待复查'):
            break
        consecutive += 1
    return (5, 15, 30)[consecutive]


def _same_role_in_yard(pid, row, *, observed_page=None):
    """满足“同账号已登录 + 最近结束任务为同一角色 + 当前仍在庭院/设置页”时返回页面名，否则返回 None。"""
    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if not owner or owner[0] != row['account']:
            return None
        last_end = db.execute(
            "SELECT pid, level FROM schedule_events WHERE phase='结束' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not last_end or last_end[0] != pid or last_end[1] == '异常':
            return None
    if isinstance(observed_page, tuple) and observed_page:
        page = observed_page[0]
    elif isinstance(observed_page, str) and observed_page:
        page = observed_page
    else:
        from module.role_vision import initial_page
        page = initial_page()
    if page in ('yard', 'profile'):
        return page
    return None


def _can_fast_relay_in_yard(pid, row, page, *, now=None, require_marker: bool = False) -> bool:
    """同角色 10 分钟内连续任务且已在庭院、已有绑定 UID、无穿插事件且庭院核验标记有效时，可免开设置页直接接力。"""
    if page != 'yard':
        return False
    stored_uid = str(row.get('uid') or '').strip()
    expected_name = row.get('recognized_name') or row.get('name')
    if not stored_uid or not expected_name:
        return False
    from module.role_displacement import cooling
    if row['account'] in (cooling() or {}):
        return False
    cur_ts = float(time.time() if now is None else now)
    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if not owner or owner[0] != row['account']:
            return False
        marker_row = db.execute("SELECT v FROM meta WHERE k=?", (VERIFIED_YARD_META_KEY,)).fetchone()
        if marker_row is not None:
            raw_marker = marker_row[0] or ''
            if not raw_marker:
                return False
            try:
                marker = json.loads(raw_marker)
                if not isinstance(marker, dict):
                    return False
                if (
                    marker.get('pid') != pid
                    or marker.get('account') != row['account']
                    or str(marker.get('uid') or '') != stored_uid
                ):
                    return False
                marker_age = cur_ts - float(marker.get('at'))
                if marker_age < 0 or marker_age > SAME_ROLE_FAST_RELAY_SECONDS:
                    return False
            except (ValueError, TypeError):
                return False
        elif require_marker:
            return False

        try:
            last_end = db.execute(
                "SELECT id, at, pid, level FROM schedule_events WHERE phase='结束' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        except Exception:
            return False
        if not last_end or last_end['pid'] != pid or last_end['level'] == '异常':
            return False
        try:
            elapsed = cur_ts - float(last_end['at'])
        except (TypeError, ValueError):
            return False
        if elapsed < 0 or elapsed > SAME_ROLE_FAST_RELAY_SECONDS:
            return False
        intervening = db.execute(
            "SELECT 1 FROM schedule_events WHERE id > ? AND phase <> '窗口预检' AND (pid <> ? OR task = '空闲退出') LIMIT 1",
            (last_end['id'], pid),
        ).fetchone()
        if intervening is not None:
            return False
    return True


def _verify_current_role_in_yard(row, page, *, before_verify=None):
    """不走账号切换，直接在庭院/设置页核对当前登录角色身份并返回庭院。"""
    from module.role_vision import (
        RotationError,
        frame,
        kind,
        open_profile,
        tap,
        wait_profile_identity,
    )

    expected_name = row.get('recognized_name') or row.get('name')
    corrected_name = row.get('manual_name')
    ocr_at_edit = row.get('ocr_at_edit')
    if not expected_name:
        raise RotationError('没有可用于核验的角色名，请先重新识别账号')

    if before_verify:
        before_verify()
    if page == 'yard':
        open_profile()
    elif page != 'profile':
        raise RotationError(f'当前页面({page})不支持庭院快速核对')

    name, uid = wait_profile_identity(expected_name, corrected_name, ocr_at_edit)
    stored_uid = row.get('uid')
    if (stored_uid and str(stored_uid) != str(uid)) or (
        not stored_uid and name not in (expected_name, corrected_name, ocr_at_edit)
    ):
        raise RotationError('庭院快速核对角色身份不一致')

    end = time.monotonic() + 65
    next_tap = 0
    while time.monotonic() < end:
        cur_page = kind(frame())
        if cur_page == 'yard':
            return name, uid
        if cur_page == 'profile' and time.monotonic() >= next_tap:
            tap(1107, 100)
            next_tap = time.monotonic() + 5
        time.sleep(0.5)
    raise RotationError('已核实角色，但设置页未能返回庭院')


def _effective_quiet_windows_for_pid(pid: str, row: dict) -> list[dict]:
    try:
        from module import role_quiet
        rows = profiles.available()
        stored = role_quiet.load_windows_map()
        return role_quiet.effective_windows_by_role(rows, stored).get(pid, [])
    except Exception:
        return []


def run_job(pid, command, due):
    from module.logger import logger, set_file_logger
    from script import Script, load_module
    from tasks.GameUi.game_ui import GameUi
    from tasks.GameUi.page import page_main
    from module.exception import (
        FosterPreflightUnclear,
        GamePageUnknownError,
        GameStuckError,
        GameTooManyClickError,
        TaskEnd,
    )
    import module.role_vision as _rv_mod
    from module.role_vision import FrameUnavailable, RotationError, activate, frame, kind

    AuthExpiredError = getattr(_rv_mod, 'AuthExpiredError', None)
    if not (isinstance(AuthExpiredError, type) and issubclass(AuthExpiredError, BaseException)):
        class _DummyAuthExpiredError(Exception):
            pass
        AuthExpiredError = _DummyAuthExpiredError

    from module.role_handoff import HandoffUnavailable, prepare_switch_surface, return_from_known_page
    from module.role_store import verified

    set_file_logger(pid)
    with device_lock(wait=True):
        from module import role_displacement as interrupt
        from module import role_quiet

        row = profiles.get(pid)
        board.record(pid, command, "切号", "信息", "检查登录状态，准备切换角色")
        config = None
        device = None
        job = (command, due, row['account'], row['zone'])
        try:
            config, pending, _ = due_tasks(pid)
            now_dt = now_naive_shanghai()
            role_wins = _effective_quiet_windows_for_pid(pid, row)
            q_until, q_label = role_quiet.active_quiet_until(now_dt, role_wins, task=None)
            if q_until:
                return '信息', f'角色已进入免打扰时段（{q_label or "免打扰"}），本轮跳过'

            runnable_pending = []
            for task_obj in pending or []:
                _, q_def, _ = role_quiet.project_task_due(task_obj.next_run, now_dt, role_wins, task_obj.command)
                if not q_def:
                    runnable_pending.append(task_obj)

            try:
                due_dt = parse_naive_shanghai_iso(due)
                _, cmd_q_def, cmd_q_label = role_quiet.project_task_due(due_dt, now_dt, role_wins, command)
                if cmd_q_def:
                    return '信息', f'任务已进入免打扰时段（{cmd_q_label or "免打扰"}），本轮跳过'
            except ValueError:
                pass

            matched_task = next(
                (t for t in runnable_pending if t.command == command and str(t.next_run) == due),
                None,
            )
            if not row['enabled'] or matched_task is None:
                return '信息', '任务设置或到期时间已变，本轮跳过'

            with database() as db:
                previous = db.execute(
                    'SELECT status FROM history WHERE task=? AND due=? AND a=? AND zone=?',
                    job,
                ).fetchone()
            if previous and previous[0] not in ('允许重试', interrupt.INTERRUPTED, interrupt.OFFLINE_INTERRUPTED):
                raise ValueError('这个执行时间已有运行记录，请核对记录并调整下次时间')

            try:
                from module.role_vision import ensure_adb_connected
                ensure_adb_connected()
            except Exception:
                pass
            owner = Script(config_name=pid)
            config.task = matched_task
            owner.__dict__['config'] = config
            device = owner.device
            app_running = bool(device.app_is_running())

            # 先探测游戏是否存活再做异地弹窗准备，避免进程已死时 pending=1 导致 DialogInWay 死锁。
            _call_prepare(interrupt, row, app_running)
            interrupt.arm(row)

            def home():
                device.stuck_record_clear()
                device.click_record_clear()
                GameUi(config, device).goto_page(page_main)

            display_name = row.get('manual_name') or row['name']
            logger.info(f"角色任务 | {row['zone']} · {display_name} | {command} | 核对角色")
            if not device.app_is_running():
                from module.role_vision import wait as wait_login_pages
                clear_verified_yard_role()
                device.app_start()
                try:
                    wait_login_pages(ENTRY_PAGES, LAUNCH_ENTRY_TIMEOUT)
                except RotationError as exc:
                    raise HandoffUnavailable('模拟器交接等待：启动游戏后尚未回到登录入口，本轮任务尚未开始') from exc

            surface_page = prepare_switch_surface(pid, command, config, device)

            def verify_stage():
                board.record(pid, command, "核对身份", "信息", "已进入庭院，核对游戏内角色身份")

            verified_identity = None
            reuse_page = _same_role_in_yard(pid, row, observed_page=surface_page)
            if reuse_page:
                if _can_fast_relay_in_yard(pid, row, reuse_page, require_marker=True):
                    verify_stage()
                    verified_identity = (row.get('recognized_name') or row['name'], str(row['uid']))
                    logger.info(
                        f"角色任务 | {row['zone']} · {display_name} | 同角色 10 分钟内连续任务且已在庭院，直接复用已核实身份"
                    )
                else:
                    logger.info(f"角色任务 | {row['zone']} · {display_name} | 同角色连续任务且已在庭院，跳过切号直接核对身份")
                    try:
                        verified_identity = _verify_current_role_in_yard(row, reuse_page, before_verify=verify_stage)
                    except FrameUnavailable:
                        raise
                    except Exception as exc:
                        logger.warning(f"角色任务 | 同角色庭院快速核对未通过，回落完整切号流程: {exc}")
            if verified_identity is not None:
                name, uid = verified_identity
            else:
                name, uid = activate(row['login'], row['zone'], row['uid'], before_verify=verify_stage)
        except FrameUnavailable as exc:
            # 还在切号或核对身份，尚未执行角色任务，可以保留原到期时间排队重试。
            raise HandoffUnavailable(f'模拟器交接等待：{board.reason(exc)}，本轮任务尚未开始') from exc
        except AuthExpiredError as exc:
            shot = getattr(exc, 'screenshot', None)
            if shot is not None:
                save_task_frame(shot[:, :, ::-1], pid, command)
            reason_text = board.reason(exc) or '账号登录授权已过期，请重新扫码授权'
            with database() as db:
                clear_rotation_retry(db, pid)
                clear_verified_yard_role(db=db)
                try:
                    from module import role_reauth
                    role_reauth.mark_account_auth_expired(
                        row['account'],
                        provider=getattr(exc, 'provider', ''),
                        reason=reason_text,
                        db=db,
                    )
                except Exception:
                    pass
                profiles.add_notice(pid, command, reason_text, kind='auth_expired', next_run='', db=db)
                board.add(db, pid, command, '授权过期', '异常', reason_text)
                db.execute("DELETE FROM meta WHERE k='emulator_login_account' AND v=?", (row['account'],))
            if device is not None:
                try:
                    device.app_stop()
                except Exception as stop_exc:
                    logger.warning(f'授权过期后停止游戏未完成：{stop_exc}')
            logger.warning(f"角色任务 | {row['zone']} · {row['name']} | {command} | {reason_text}")
            _safe_notify_alert(
                'auth_expired',
                pid=pid,
                role_label=f"{row['zone']} · {row.get('manual_name') or row['name']}",
                task=command,
                detail=reason_text,
                attach_diagnostic=True,
                sync=True,
            )
            return '提醒', reason_text
        except Exception as exc:
            if is_hard_stop_error(exc):
                _capture_diagnostic_frame(pid, command, exc, device)
                clear_verified_yard_role()
                raise
            if isinstance(exc, RotationError):
                with database() as db:
                    attempt = consume_rotation_retry(db, pid, command, due)
                if attempt is not None:
                    # 尚未执行角色任务，在设备锁内重启游戏并等到登录入口后再释放锁重试。
                    if device is not None:
                        from module.role_vision import wait as wait_login_pages
                        relaunch_to_entry(device, wait_login_pages, LAUNCH_ENTRY_TIMEOUT)
                    raise RotationRetryPending(
                        f'切号核验异常（{board.reason(exc)}），已重启游戏，稍后自动重试（第 {attempt}/{ROTATION_RETRY_LIMIT} 次）'
                    ) from exc
                return _skip_task_with_notice(pid, row, command, due, job, config, device, exc)
            raise

        with database() as db:
            clear_rotation_retry(db, pid)
        try:
            verified(row['account'], row['zone'], name, uid)
        except Exception as exc:
            if is_hard_stop_error(exc):
                _capture_diagnostic_frame(pid, command, exc, device)
                clear_verified_yard_role()
            raise
        interrupt.set_owner(row['account'])

        if previous and previous[0] in (interrupt.INTERRUPTED, interrupt.OFFLINE_INTERRUPTED):
            if command not in _idempotent_tasks():
                # 不可查询单次成败的任务不能在掉线后盲目重放，保留后续正常计划。
                config.task_delay(command, success=False)
                with database() as db:
                    db.execute(
                        "UPDATE history SET status='进度不可确认，已安排下轮' WHERE task=? AND due=? AND a=? AND zone=?",
                        job,
                    )
                logger.warning('中断前的游戏进度不可安全核实，跳过本轮，已安排下次调度')
                return '提醒', '中断前的进度无法确认，已安排下轮'
            logger.info('重新登录且角色已核对，先检查在用卡、寄养倒计时或可委派列表，再处理未完成项')

        if not profiles.get(pid)['enabled']:
            return '信息', '该角色已暂停，本轮结束'

        module_path = Path(__file__).resolve().parents[1] / 'tasks' / command / 'script_task.py'
        if not module_path.is_file():
            module_path = Path.cwd() / 'tasks' / command / 'script_task.py'
        task_class = load_module('script_task', str(module_path)).ScriptTask
        with database() as db:
            db.execute("INSERT OR REPLACE INTO history(task,due,a,zone,status) VALUES(?,?,?,?,'待核对')", job)
        board.record(pid, command, "执行任务", "信息", "身份已核对，开始执行")
        logger.info(f"角色任务 | 身份核对成功，开始 {command}")

        scheduled_failure = False
        original_delay = config.task_delay
        script_task = None
        recorded_result = None
        preflight_recheck = False
        soft_deferred = False
        cleanup_errors = []
        navigation_errors = (GamePageUnknownError, GameStuckError, GameTooManyClickError, FrameUnavailable)

        def delay(*args, **kw):
            nonlocal scheduled_failure, recorded_result
            raw_task = args[0] if args else kw.get('task')
            effective_task = command if not raw_task else raw_task
            this_task = effective_task == command
            if this_task and kw.get('success') is False:
                scheduled_failure = True
            value = original_delay(*args, **kw)
            # 任务核验游戏内结果后会先安排下轮，再整理奖励或回庭院。
            # 在这个边界即刻保存业务结果（覆盖全部任务），收尾失败不能再把它显示成“待核对”。
            result = getattr(script_task, 'result_message', None)
            if this_task and result and result != recorded_result:
                with database() as db:
                    db.execute(
                        "UPDATE history SET status=?,stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=?",
                        (result, *job),
                    )
                    phase = '等待复查' if (preflight_recheck or soft_deferred) else '收尾'
                    board.add(
                        db,
                        pid,
                        command,
                        phase,
                        '提醒' if (preflight_recheck or soft_deferred or scheduled_failure) else '信息',
                        result,
                    )
                recorded_result = result
            return value

        config.task_delay = delay
        device.stuck_record_clear()
        device.click_record_clear()
        script_task = task_class(config=config, device=device)
        if command == 'DemonEncounter':
            # 当天补跑仅继承同一账号、区服最近一次明确完成的探索（跳过软延后、已跳过与中断记录）；次日从头执行。
            with database() as db:
                prior = db.execute(
                    """SELECT status FROM history WHERE task=? AND a=? AND zone=?
                    AND due>=? AND due<?
                    AND status NOT LIKE '%已延后%分钟重试%'
                    AND status NOT LIKE '已跳过%'
                    AND status NOT IN (
                        '待核对', '允许重试',
                        '其他设备登录，等待核对', '普通断线，等待核对',
                        '服务重启中断，待确认', '手动暂停中断，待确认',
                        '进度不可确认，已安排下轮'
                    )
                    ORDER BY due DESC LIMIT 1""",
                    (command, row['account'], row['zone'], due[:10] + ' 00:00:00', due),
                ).fetchone()
            if prior:
                script_task.resume_unstarted_boss(prior[0])

        passthrough_errors = tuple(
            err for err in (
                getattr(interrupt, 'SessionDisplaced', None),
                getattr(interrupt, 'DialogInWay', None),
                getattr(interrupt, 'GameOffline', None),
                getattr(interrupt, 'EntryUnavailable', None),
            ) if isinstance(err, type) and issubclass(err, BaseException)
        )
        skipped_exc = None
        try:
            script_task.run()
        except TaskEnd:
            pass
        except FosterPreflightUnclear as exc:
            if command != 'KekkaiUtilize' or recorded_result:
                raise
            preflight_recheck = True
            save_task_frame(device.image, pid, command)
            with database() as db:
                minutes = foster_recheck_minutes(db, job)
            script_task.result_message = f'寄养位待复查：{board.reason(exc)}。尚未提交，{minutes} 分钟后重查'
            logger.warning(script_task.result_message)
            script_task.set_next_run(task=command, target=now_naive_shanghai() + timedelta(minutes=minutes), server=False)
        except Exception as exc:
            if passthrough_errors and isinstance(exc, passthrough_errors):
                clear_verified_yard_role()
                raise
            if is_hard_stop_error(exc):
                _capture_diagnostic_frame(pid, command, exc, device)
                clear_verified_yard_role()
                raise
            save_task_frame(device.image, pid, command)
            # 只有游戏结果和下一轮时间都已保存，才把此处归为收尾异常。
            if not recorded_result:
                if isinstance(exc, navigation_errors):
                    minutes = SOFT_DEFER_MINUTES.get(command)
                    if minutes:
                        with database() as db:
                            attempt = consume_task_soft_fail(db, pid, command)
                        if attempt is not None:
                            soft_deferred = True
                            script_task.result_message = f'{board.reason(exc)}，已延后 {minutes} 分钟重试（第 {attempt}/{TASK_SOFT_FAIL_LIMIT} 次）'
                            logger.warning(script_task.result_message)
                            script_task.set_next_run(
                                task=command,
                                target=now_naive_shanghai() + timedelta(minutes=minutes),
                                server=False,
                            )
                if not soft_deferred:
                    skipped_exc = exc
            else:
                cleanup_errors.append(board.reason(exc))
        finally:
            config.task_delay = original_delay

        if skipped_exc is not None:
            return _skip_task_with_notice(pid, row, command, due, job, config, device, skipped_exc)

        updated = Config(pid)
        updated.update_scheduler()
        if any(t.command == command and str(t.next_run) == due for t in updated.pending_task + updated.waiting_task):
            return _skip_task_with_notice(
                pid, row, command, due, job, config, device,
                ValueError('任务返回后执行时间未推进，已跳过本轮'),
            )

        result = getattr(script_task, 'result_message', '') or ('失败，按配置重试' if scheduled_failure else '完成')
        card_depleted = bool(
            command == 'KekkaiActivation'
            and getattr(script_task, 'card_depleted_alert', False)
            and not preflight_recheck
            and not soft_deferred
        )
        card_activated_ok = bool(
            command == 'KekkaiActivation'
            and getattr(script_task, 'card_activated_ok', False)
            and not preflight_recheck
            and not soft_deferred
        )
        card_depleted_next = ''
        if card_depleted:
            card_depleted_next = str(getattr(script_task, 'card_depleted_next_run', '') or '')
            if not card_depleted_next:
                nxt_task = next(
                    (t for t in updated.pending_task + updated.waiting_task if t.command == command),
                    None,
                )
                if nxt_task is not None and hasattr(nxt_task.next_run, 'strftime'):
                    card_depleted_next = nxt_task.next_run.strftime('%m-%d %H:%M')
            # 在回庭院（home()）前抓拍当前结界卡空列表画面，供告警邮件与核对弹窗展示。
            if device is not None and getattr(device, 'image', None) is not None:
                try:
                    save_task_frame(device.image, pid, command)
                except Exception:
                    pass

        force_quit_handoff = bool(
            getattr(script_task, 'force_quit_handoff', False)
            and not preflight_recheck
            and not soft_deferred
        )
        passthrough_exc = None
        final_in_yard = False
        if force_quit_handoff:
            display_name = row.get('manual_name') or row.get('recognized_name') or name
            logger.info(
                f"角色任务 | {row['zone']} · {display_name} | {command} | "
                f"战斗已启动，执行大退交接（直接结束游戏进程，保留后台战斗）"
            )
            try:
                device.app_stop()
                time.sleep(1.0)
            except Exception as exc:
                cleanup_errors.append(f'大退停止游戏失败：{board.reason(exc)}')
        else:
            try:
                cur_page = kind(frame())
                if cur_page == 'other':
                    if preflight_recheck or soft_deferred:
                        # 延后重试时也要安全释放模拟器；未知页面不盲点，软延后时直接在锁内重开回登录页。
                        if not return_from_known_page(config, device):
                            if soft_deferred:
                                from module.role_vision import wait as wait_login_pages
                                if not relaunch_to_entry(device, wait_login_pages, LAUNCH_ENTRY_TIMEOUT):
                                    _mark_emulator_dirty(f'{command} 软延后重启回登录入口未完成')
                            cleanup_errors.append(
                                '异常延后时未识别到可安全退出的页面' if soft_deferred else '寄养复查时未识别到可安全退出的页面'
                            )
                        else:
                            final_in_yard = True
                    else:
                        home()
                        final_in_yard = True
                elif cur_page == 'yard':
                    final_in_yard = True
            except Exception as exc:
                if passthrough_errors and isinstance(exc, passthrough_errors):
                    passthrough_exc = exc
                    cleanup_errors.append(board.reason(exc))
                elif isinstance(exc, (*navigation_errors, RotationError)):
                    # 执行至此说明下次调度时间已推进，收尾回庭院异常统一记入提醒并交由下次交接恢复，不再锁死角色。
                    cleanup_errors.append(board.reason(exc))
                else:
                    raise

        if (
            final_in_yard
            and not force_quit_handoff
            and not preflight_recheck
            and not soft_deferred
            and not cleanup_errors
            and passthrough_exc is None
        ):
            try:
                from module.role_resource_collector import maybe_capture_daily_resources
                cap_res = maybe_capture_daily_resources(pid, config, device, row=row)
                if isinstance(cap_res, dict) and cap_res.get("exited_to_yard") is False:
                    cleanup_errors.append("资源盘点后退出纳物库回庭院未完成")
            except Exception as exc:
                logger.warning(f"资源盘点 | 顺路采集调用异常: {exc}")

        if cleanup_errors:
            result += '；收尾未完成：' + '，'.join(dict.fromkeys(cleanup_errors))
            logger.warning(result)

        needs_attention = (
            scheduled_failure
            or preflight_recheck
            or soft_deferred
            or cleanup_errors
            or card_depleted
            or getattr(script_task, 'cleanup_warning', False)
        )
        level = '提醒' if needs_attention else '信息'
        with database() as db:
            if not soft_deferred:
                reset_task_soft_fail(db, pid, command)
            db.execute(
                "UPDATE history SET status=?,stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=?",
                (result, *job),
            )
            if recorded_result != result and passthrough_exc is not None:
                board.add(db, pid, command, "收尾", level, result)
            if card_depleted:
                profiles.add_notice(
                    pid,
                    command,
                    result,
                    kind='card_depleted',
                    next_run=card_depleted_next,
                    db=db,
                )
            elif card_activated_ok:
                db.execute(
                    "UPDATE role_notices SET acked=1 WHERE pid=? AND task=? AND kind='card_depleted' AND acked=0",
                    (pid, command),
                )
            if force_quit_handoff and not cleanup_errors and passthrough_exc is None:
                clear_verified_yard_role(db=db)
                db.execute("DELETE FROM meta WHERE k='emulator_login_account' AND v=?", (row['account'],))
                _clear_emulator_dirty(db=db)
            elif final_in_yard and not cleanup_errors and not preflight_recheck and not soft_deferred and passthrough_exc is None:
                set_verified_yard_role(db, pid, row['account'], uid)
            else:
                clear_verified_yard_role(db=db)
                if cleanup_errors:
                    _mark_emulator_dirty(f'{command} 收尾未完成', db=db)

        if card_depleted:
            display_name = row.get('manual_name') or row.get('recognized_name') or name
            _safe_notify_alert(
                'card_depleted',
                pid=pid,
                role_label=f"{row['zone']} · {display_name}",
                task=command,
                detail=result,
                next_run=card_depleted_next,
                attach_diagnostic=True,
                sync=True,
            )

        if passthrough_exc is not None:
            raise passthrough_exc

        logger.info(f"角色任务 | {row['zone']} · {row['manual_name'] or row.get('recognized_name') or name} | {command} | 结束")
        gc.collect()
        return level, result


def container_oom_kills():
    """读取脚本容器的累计计数，系统未提供时不推测进程死因。"""
    try:
        for line in Path('/sys/fs/cgroup/memory.events').read_text().splitlines():
            key, value = line.split()
            if key == 'oom_kill':
                return int(value)
    except (OSError, ValueError):
        pass
    return None


def killed_during_oom(code, before):
    if code != -signal.SIGKILL or before is None:
        return False
    after = container_oom_kills()
    return after is not None and after > before


def record_oom_interruption(db, pid, command, due, phase):
    # 子进程先登记 history 再执行游戏动作。仅阶段与记录均证明未开始时才允许重试。
    note = f'切号期间脚本容器内存不足，本轮尚未执行游戏任务，将按原计划 {due} 自动重试一次'
    if phase in ('准备', '切号', '核对身份'):
        history = db.execute("""SELECT 1 FROM history AS h JOIN workspace AS w
            ON w.account=h.a AND w.zone=h.zone WHERE w.id=?
            AND ((h.task=? AND h.due=?) OR h.status='待核对') LIMIT 1""",
            (pid, command, due)).fetchone()
        if not history:
            retried = db.execute("""SELECT 1 FROM schedule_events
                WHERE pid=? AND task=? AND phase='排队重试' AND detail=? LIMIT 1""",
                (pid, command, note)).fetchone()
            if not retried:
                board.add(db, pid, command, '排队重试', '提醒', note)
                return ''
            reason = '切号时脚本容器再次内存不足，本轮已自动重试一次，请核对后恢复'
        else:
            reason = '脚本容器内存不足，发现待核对的运行记录，请核对游戏进度后恢复'
    else:
        reason = '执行期间脚本容器内存不足，任务进程已终止，请核对游戏进度后恢复'
    board.add(db, pid, command, phase, '异常', reason)
    return reason


LOG_RETENTION_DAYS = 30
LOG_PRUNE_INTERVAL = 24 * 60 * 60


def prune_old_logs(log_dir=None, keep_days: int = LOG_RETENTION_DAYS):
    """定期清理超过保留天数的旧日志文件、孤立 CLI 临时日志与卡住截图，不触碰配置与当日日志。"""
    base = Path(log_dir) if log_dir is not None else Path('log')
    now_ts = time.time()
    cutoff = now_ts - max(1, int(keep_days)) * 86400
    stray_cutoff = now_ts - 86400
    removed_logs = 0
    removed_shots = 0
    if base.is_dir():
        for entry in base.glob('*.txt'):
            try:
                is_stray = entry.name.endswith(('_-.txt', '_-c.txt', '_-m.txt'))
                entry_cutoff = max(cutoff, stray_cutoff) if is_stray else cutoff
                if entry.is_file() and not entry.is_symlink() and entry.stat().st_mtime < entry_cutoff:
                    entry.unlink()
                    removed_logs += 1
            except OSError:
                pass
        ss_dir = base / 'screenshots'
        if ss_dir.is_dir():
            for entry in ss_dir.glob('*.png'):
                try:
                    if entry.is_file() and not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                        entry.unlink()
                        removed_shots += 1
                except OSError:
                    pass
        err_dir = base / 'error'
        if err_dir.is_dir():
            for entry in list(err_dir.rglob('*')):
                try:
                    if entry.is_file() and not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                        entry.unlink()
                        removed_logs += 1
                except OSError:
                    pass
            for sub in sorted((p for p in err_dir.rglob('*') if p.is_dir()), reverse=True):
                try:
                    if not any(sub.iterdir()):
                        sub.rmdir()
                except OSError:
                    pass
    return {'logs': removed_logs, 'screenshots': removed_shots}


def prune_old_diagnostics(rotation_dir=None, keep_days: int = LOG_RETENTION_DAYS):
    """定期清理过期的任务排障截图与遗留的临时调试图片，保留最近排障现场与必要状态图。"""
    base = Path(rotation_dir) if rotation_dir is not None else Path(profiles.D)
    now_ts = time.time()
    cutoff = now_ts - max(1, int(keep_days)) * 86400
    scratch_cutoff = now_ts - 86400
    removed_diag = 0
    removed_scratch = 0
    if base.is_dir():
        diag_dir = base / 'diagnostics'
        if diag_dir.is_dir():
            for pat in ('*.png', '*.jpg'):
                for entry in diag_dir.glob(pat):
                    try:
                        if entry.is_file() and not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                            entry.unlink()
                            removed_diag += 1
                    except OSError:
                        pass
        for name in _SCRATCH_ROTATION_IMAGES:
            entry = base / name
            try:
                if entry.is_file() and not entry.is_symlink() and entry.stat().st_mtime < scratch_cutoff:
                    entry.unlink()
                    removed_scratch += 1
            except OSError:
                pass
    return {'diagnostics': removed_diag, 'scratch': removed_scratch}


def prune_old_db_records(keep_days: int = LOG_RETENTION_DAYS):
    """定期清理超过保留天数的已完成 history 记录与过期每日缓存（签到/礼包/补领时段），保持 SQLite 轻量。"""
    days = max(1, int(keep_days))
    now_utc = datetime.now(timezone.utc)
    history_cutoff = (now_utc - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    checkin_cutoff = (now_utc + timedelta(hours=8) - timedelta(days=7)).strftime('%Y-%m-%d')
    with database() as db:
        removed_history = db.execute(
            "DELETE FROM history WHERE stamp < ? AND COALESCE(status, '') <> '待核对'",
            (history_cutoff,),
        ).rowcount
        removed_checkin = db.execute(
            """DELETE FROM meta
            WHERE (
                k LIKE 'daily_checkin_done:%'
                OR k LIKE 'gift_room_free_done:%'
                OR k LIKE 'mail_claim_done:%'
                OR k LIKE 'daily_checkin_slot:%'
            ) AND substr(v, 1, 10) < ?""",
            (checkin_cutoff,),
        ).rowcount
        notify_cutoff_ts = int(time.time()) - 7 * 86400
        db.execute(
            "DELETE FROM meta WHERE k LIKE 'notify_sent:%' AND CAST(v AS INTEGER) < ?",
            (notify_cutoff_ts,),
        )
        try:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    return {
        'history': max(0, removed_history),
        'checkin_meta': max(0, removed_checkin),
    }


def _is_role_enabled(pid: str) -> bool:
    with database() as db:
        row = db.execute("SELECT enabled FROM workspace WHERE id=?", (pid,)).fetchone()
    return bool(row and row['enabled'])


def _terminate_and_reap(proc, timeout: float = 8.0):
    if proc is None:
        return None
    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        return proc.wait(timeout=5.0)
    except Exception:
        return proc.poll()


def _task_due_unchanged(pid: str, command: str, due: str) -> bool:
    try:
        cfg = Config(pid)
        cfg.update_scheduler()
        return any(t.command == command and str(t.next_run) == due for t in cfg.pending_task)
    except Exception:
        return False


def serve():
    from module.logger import logger
    from module import role_idle

    guard = {}
    guard_snapshot = {}
    cache = {}
    deferred = {}
    noop_backoff = {}
    child = None
    stopping = False
    last_account = None  # 上一个开始执行的任务所属账号，用于同账号粘性排序
    lookahead_logged = None
    idle_check_at = 0.0
    prune_at = 0.0

    def stop(*_):
        nonlocal stopping
        stopping = True
        if child and child.poll() is None:
            try:
                child.terminate()
            except OSError:
                pass

    signal.signal(signal.SIGTERM, stop)
    Path(profiles.D).mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(str(profiles.D / 'dispatcher.lock'), timeout=0):
        profiles.initialize()
        profiles.recover()
        while not stopping:
            try:
                if time.monotonic() >= prune_at:
                    prune_at = time.monotonic() + LOG_PRUNE_INTERVAL
                    pruned = prune_old_logs()
                    diag_pruned = prune_old_diagnostics()
                    db_pruned = prune_old_db_records()
                    _prune_noop_backoff(noop_backoff)
                    if (
                        pruned['logs']
                        or pruned['screenshots']
                        or diag_pruned['diagnostics']
                        or diag_pruned['scratch']
                        or db_pruned['history']
                        or db_pruned['checkin_meta']
                    ):
                        logger.info(
                            f"日志维护 | 已清理过期日志 {pruned['logs']} 个、旧截图 {pruned['screenshots']} 张、"
                            f"排障截图 {diag_pruned['diagnostics'] + diag_pruned['scratch']} 张、"
                            f"旧历史记录 {db_pruned['history']} 条（保留 {LOG_RETENTION_DAYS} 天）"
                        )

                if last_account:
                    active_account, warm_pid = _current_emulator_state(expected_account=last_account)
                    if active_account != last_account:
                        warm_pid = ''
                else:
                    active_account, warm_pid = '', ''
                choice, plan = schedule_plan(
                    now_naive_shanghai(),
                    guard,
                    cache,
                    deferred,
                    last_account,
                    noop_backoff,
                    last_pid=warm_pid or None,
                )
                try:
                    board.publish(plan)
                except Exception:
                    logger.exception('发布调度看板失败')

                lookahead_acct = last_account if (last_account and active_account == last_account) else None
                lookahead_wait = 0.0
                if lookahead_acct and plan.get('waiting'):
                    acct_by_pid = {r['id']: r['account'] for r in profiles.available()}
                    lookahead_wait = same_role_lookahead_wait_seconds(
                        time.time(),
                        plan,
                        lookahead_acct,
                        choice,
                        account_by_pid=acct_by_pid,
                        last_pid=warm_pid or None,
                    )

                dokan_hold_wait = welfare_dokan_hold_seconds(time.time(), plan, choice)
                if dokan_hold_wait > 0 and choice is not None:
                    log_token = ('dokan_hold', choice[4], choice[5])
                    if lookahead_logged != log_token:
                        lookahead_logged = log_token
                        logger.info(
                            f'福利寮道馆优先让路 | 约 {int(round(dokan_hold_wait))}s 后道馆巡检到期，暂缓启动 {choice[5]}，保持模拟器空闲'
                        )
                    time.sleep(2)
                    continue

                if lookahead_wait > 0:
                    log_token = (lookahead_acct, choice[4] if choice else 'idle')
                    if lookahead_logged != log_token:
                        lookahead_logged = log_token
                        logger.info(
                            f'同号顺带等待 | 当前已登录账号约 {int(round(lookahead_wait))}s 后有任务到期，暂缓切号/退出以便直接接力'
                        )
                    time.sleep(2)
                    continue
                lookahead_logged = None

                if not choice:
                    if time.monotonic() >= idle_check_at:
                        idle_check_at = time.monotonic() + 30
                        try:
                            maint = role_maintenance.maybe_run_daily_maintenance()
                            if maint:
                                logger.info(
                                    f"每日自动巡检维护完成 | 日期={maint.get('day')} | "
                                    f"备份={Path(maint['backup_path']).name if maint.get('backup_path') else '无'} | "
                                    f"清理旧备份={maint.get('backups_pruned', 0)} | "
                                    f"清理日志={maint.get('logs_pruned', 0)} | "
                                    f"清理诊断={maint.get('diags_pruned', 0)}"
                                )
                        except Exception:
                            logger.exception('每日自动巡检维护失败')
                        item = role_idle.candidate(plan)
                        if item:
                            try:
                                child = subprocess.Popen([
                                    sys.executable, '-m', 'module.role_idle',
                                    str(item['event_id']), item['pid'],
                                ])
                                deadline = time.monotonic() + role_idle.WORKER_TIMEOUT
                                while child.poll() is None and not stopping and time.monotonic() < deadline:
                                    time.sleep(1)
                                if child.poll() is None:
                                    _terminate_and_reap(child)
                                    if not stopping:
                                        role_idle.timeout(item)
                                else:
                                    idle_code = child.wait()
                                    if idle_code == 0 and not stopping:
                                        with database() as db:
                                            owner_row = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
                                        if not owner_row or not owner_row[0]:
                                            last_account = None
                            finally:
                                _terminate_and_reap(child)
                                child = None
                    gc.collect()
                    time.sleep(2)
                    continue

                when, _, acct_from_choice, _, pid, command = choice
                due_str = str(when)
                if command in _NARROW_WINDOW_TASKS:
                    try:
                        pre_cfg = _get_cached_config(cache, pid)
                        precheck = _precheck_fixed_window_target(command, pre_cfg, now_naive_shanghai())
                    except Exception:
                        precheck = None
                    if precheck is not None:
                        target_dt, pre_reason = precheck
                        try:
                            _call_task_delay_target(pre_cfg, command, target_dt)
                            cache.pop(pid, None)
                            board.record(pid, command, '窗口预检', '信息', pre_reason)
                            logger.info(f'窗口预检免切号 | {pid} | {command} | {pre_reason}')
                            continue
                        except Exception:
                            logger.exception(f'窗口预检推进下次时间失败 | {pid} | {command}')
                if not profiles.select_job(pid, command, due_str):
                    continue
                last_account = acct_from_choice
                try:
                    _, started_plan = schedule_plan(
                        now_naive_shanghai(),
                        _snapshot_guards(guard, guard_snapshot),
                        cache,
                        deferred,
                        last_account,
                        noop_backoff,
                        last_pid=pid,
                    )
                    board.publish(started_plan, force=True)
                except Exception:
                    pass

                started = time.monotonic()
                started_epoch = time.time()
                timeout_sec = task_timeout_seconds(command)
                try:
                    oom_before = container_oom_kills()
                    forced_exit = False
                    over_limit = False
                    preempted_for_dokan = False
                    child = subprocess.Popen([sys.executable, '-m', 'module.role_dispatcher', pid, command, due_str])
                    preview_at = time.monotonic() + 5
                    while child.poll() is None:
                        over_limit = (time.monotonic() - started) > timeout_sec
                        if stopping or over_limit or not _is_role_enabled(pid):
                            forced_exit = True
                            _terminate_and_reap(child)
                            break
                        if time.monotonic() >= preview_at:
                            preview_at = time.monotonic() + 6
                            # 旁观队列时复制休息计时器，不能因刷新看板提前消耗角色的休息状态。
                            try:
                                _, live_plan = schedule_plan(
                                    now_naive_shanghai(),
                                    _snapshot_guards(guard, guard_snapshot),
                                    cache,
                                    deferred,
                                    last_account,
                                    noop_backoff,
                                    last_pid=pid,
                                )
                                board.publish(live_plan)
                                if should_preempt_for_welfare_dokan(pid, command, live_plan, time.time()) is not None:
                                    preempted_for_dokan = True
                                    forced_exit = True
                                    logger.info(
                                        f'福利寮道馆抢占让路 | 道馆已到期，平稳中止当前可中断任务 {pid}/{command} 并顺延重排'
                                    )
                                    _terminate_and_reap(child)
                                    break
                            except Exception:
                                logger.exception('刷新调度看板失败')
                        time.sleep(1)
                    code = child.wait()
                    if code in (75, 76):
                        # 给其他账号让出设备；提示无法安全关闭时避免反复点登录。
                        deferred[pid] = time.monotonic() + (30 if code == 76 else 3)

                    problem = ''
                    role_still_enabled = _is_role_enabled(pid)
                    if preempted_for_dokan:
                        retry_dt = now_naive_shanghai() + timedelta(minutes=WELFARE_DOKAN_PREEMPT_DEFER_MINUTES)
                        try:
                            _call_task_delay_target(Config(pid), command, retry_dt)
                        except Exception:
                            logger.exception(f'道馆让路后顺延任务失败 | {pid} | {command}')
                        with database() as db:
                            phase = board.recent_phase(db, pid)
                            wrow = db.execute("SELECT account, zone FROM workspace WHERE id=?", (pid,)).fetchone()
                            if wrow:
                                db.execute(
                                    "UPDATE history SET status='允许重试' WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                                    (command, due_str, wrow['account'], wrow['zone']),
                                )
                            board.add(
                                db,
                                pid,
                                command,
                                phase,
                                '信息',
                                f'为高优先级福利寮道馆让路，已暂停本轮并顺延至 {retry_dt.strftime("%H:%M")}',
                            )
                            _mark_emulator_dirty('为高优先级福利寮道馆让路，暂停当前任务', db=db)
                    elif stopping:
                        with database() as db:
                            phase = board.recent_phase(db, pid)
                            wrow = db.execute("SELECT account, zone FROM workspace WHERE id=?", (pid,)).fetchone()
                            is_idempotent = command in _idempotent_tasks()
                            new_status = '允许重试' if is_idempotent else '服务重启中断，待确认'
                            updated_hist = 0
                            if wrow:
                                updated_hist = db.execute(
                                    "UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                                    (new_status, command, due_str, wrow['account'], wrow['zone']),
                                ).rowcount
                            msg = (
                                '调度服务正在停止，非幂等任务已标记待确认（未自动重放）'
                                if (not is_idempotent and updated_hist)
                                else '调度服务正在停止，本轮已平滑释放'
                            )
                            board.add(db, pid, command, phase, '提醒', msg)
                            _mark_emulator_dirty('调度服务停止中断子进程', db=db)
                    elif not role_still_enabled:
                        with database() as db:
                            phase = board.recent_phase(db, pid)
                            wrow = db.execute("SELECT account, zone FROM workspace WHERE id=?", (pid,)).fetchone()
                            if wrow:
                                new_status = '允许重试' if command in _idempotent_tasks() else '手动暂停中断，待确认'
                                db.execute(
                                    "UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                                    (new_status, command, due_str, wrow['account'], wrow['zone']),
                                )
                            board.add(db, pid, command, phase, '提醒', '角色调度已关闭，本轮已退出')
                            _mark_emulator_dirty('角色调度手动关闭中断子进程', db=db)
                    elif code == HARD_STOP_EXIT_CODE:
                        with database() as db:
                            phase = board.recent_phase(db, pid)
                            last = db.execute(
                                "SELECT level,detail FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1",
                                (pid,),
                            ).fetchone()
                            why = last[1] if (last and last[0] == '异常') else '身份核验未通过，请核对后恢复'
                            if not last or last[0] != '异常':
                                board.add(db, pid, command, phase, "异常", why)
                            profiles.add_notice(pid, command, why, kind='hard_stop', db=db)
                            _mark_emulator_dirty(f'角色 {pid} 身份核验熔断', db=db)
                            h_label = _role_display_label(db, pid)
                        problem = why
                        _safe_notify_alert(
                            'hard_stop',
                            pid=pid,
                            role_label=h_label,
                            task=command,
                            detail=why,
                            attach_diagnostic=True,
                        )
                    elif over_limit or code not in (0, 75, 76, 77):
                        limit_min = timeout_sec // 60
                        if over_limit:
                            why = (
                                '本次结界卡任务超过25分钟，已释放模拟器'
                                if command in ('KekkaiActivation', 'KekkaiUtilize')
                                else f'本次任务超过{limit_min}分钟，已释放模拟器'
                            )
                        else:
                            why = None
                        oom_skip_notice = False
                        crash_notify_args = None
                        with database() as db:
                            phase = board.recent_phase(db, pid)
                            last = db.execute(
                                "SELECT level,detail FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1",
                                (pid,),
                            ).fetchone()
                            if why is None and not forced_exit and killed_during_oom(code, oom_before):
                                oom_msg = record_oom_interruption(db, pid, command, due_str, phase)
                                if oom_msg:
                                    why = oom_msg
                                    oom_skip_notice = True
                            elif why is None:
                                why = last[1] if (last and last[0] == '异常') else '执行进程意外结束，已跳过本轮'
                                oom_skip_notice = True
                            else:
                                oom_skip_notice = True
                            if oom_skip_notice:
                                next_str = _advance_skipped_task(pid, command, due_str)
                                wrow = db.execute("SELECT account, zone FROM workspace WHERE id=?", (pid,)).fetchone()
                                if wrow:
                                    db.execute(
                                        "UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                                        (f'已跳过：{why}', command, due_str, wrow['account'], wrow['zone']),
                                    )
                                board.add(db, pid, command, phase, '提醒', f'已跳过本轮（{why}），下次计划 {next_str}')
                                profiles.add_notice(pid, command, why, kind='skipped', next_run=next_str, db=db)
                                w_label = _role_display_label(db, pid)
                                crash_notify_args = (
                                    'oom_kill' if '内存不足' in str(why) else 'task_skipped',
                                    w_label,
                                    str(why),
                                    next_str,
                                )
                            _mark_emulator_dirty(why or '子进程异常退出', db=db)
                        if crash_notify_args is not None:
                            ev_kind, w_label, detail_str, next_str = crash_notify_args
                            _safe_notify_alert(
                                ev_kind,
                                pid=pid,
                                role_label=w_label,
                                task=command,
                                detail=detail_str,
                                next_run=next_str,
                                attach_diagnostic=True,
                            )
                    elif code == 0:
                        job_key = (pid, command, due_str)
                        end_detail = _recent_end_detail(pid, command, started_epoch)
                        should_backoff, backoff_reason = _should_apply_noop_backoff(
                            pid, command, due_str, end_detail=end_detail
                        )
                        if should_backoff:
                            backoff_sec = _record_noop_backoff(noop_backoff, job_key)
                            reason_cn = '未推进 next_run' if backoff_reason == 'next_run_unchanged' else f'子进程跳过（{end_detail}）'
                            logger.warning(
                                f'任务无操作退出保护 | {pid} {command} ({due_str}) 返回 0 但{reason_cn}，退避 {int(backoff_sec)}s'
                            )
                        else:
                            noop_backoff.pop(job_key, None)
                        if last_account and not _current_emulator_account():
                            last_account = None

                    cache.pop(pid, None)
                    profiles.release(pid, problem)
                    try:
                        _, done_plan = schedule_plan(now_naive_shanghai(), _snapshot_guards(guard, guard_snapshot), cache, deferred, last_account, noop_backoff)
                        board.publish(done_plan, force=True)
                    except Exception:
                        pass
                except Exception as exc:
                    board.failure(pid, command, exc)
                    why = board.reason(exc)
                    next_str = _advance_skipped_task(pid, command, due_str)
                    profiles.add_notice(pid, command, why, kind='skipped', next_run=next_str)
                    _mark_emulator_dirty(f'调度器监视异常：{why}')
                    profiles.release(pid, '')
                    raise
                finally:
                    _terminate_and_reap(child)
                    child = None
                    if pid in guard:
                        guard[pid].record_active(time.monotonic() - started)
                    gc.collect()
            except Exception:
                logger.exception('角色调度错误')
                time.sleep(4)


def _count_consecutive_handoff_stalls(db, *, window_seconds: int = 1800) -> int:
    """Count consecutive recent '等待模拟器' events within ``window_seconds`` (ignoring normal resource updates)."""
    cutoff = int(time.time()) - int(window_seconds)
    rows = db.execute(
        "SELECT phase, detail FROM schedule_events WHERE at>=? ORDER BY id DESC LIMIT 30",
        (cutoff,),
    ).fetchall()
    count = 0
    for row in rows:
        phase = row[0] if isinstance(row, (tuple, list)) else row['phase']
        detail = str((row[1] if isinstance(row, (tuple, list)) else row['detail']) or '')
        if phase == '等待模拟器':
            if '正在更新资源' in detail:
                continue
            count += 1
        elif phase in ('准备', '切号', '交接'):
            # 同一轮交接失败前产生的过渡阶段，不算恢复成功
            continue
        else:
            break
    return count


def _maybe_notify_handoff_stall(pid: str, command: str, exc: Exception) -> bool:
    """Alert via email with current emulator frame when handoff stalls repeatedly (>= 5 times, non-update)."""
    raw_text = str(exc or '')
    if '正在更新资源' in raw_text:
        return False
    reason_text = board.reason(exc)
    try:
        with database() as db:
            stall_count = _count_consecutive_handoff_stalls(db)
            if stall_count < 5:
                return False
            label = _role_display_label(db, pid)
    except Exception:
        return False
    try:
        from module.role_vision import frame
        im = frame()
        if im is not None:
            save_task_frame(im[:, :, ::-1], pid, command)
    except Exception:
        pass
    return _safe_notify_alert(
        'task_skipped',
        pid=pid,
        role_label=label,
        task=command,
        detail=f'模拟器交接已连续卡住 {stall_count} 次，队列积压中：{reason_text}',
        attach_diagnostic=True,
        sync=True,
    )


if __name__ == '__main__':
    if len(sys.argv) == 1:
        serve()
    else:
        from module.logger import logger
        from module.role_displacement import (
            DialogInWay,
            EntryUnavailable,
            GameOffline,
            INTERRUPTED,
            OFFLINE_INTERRUPTED,
            SessionDisplaced,
            defer_service,
        )
        from module.role_handoff import HandoffUnavailable
        from module.role_vision import RotationError

        pid, command, due = sys.argv[1:]
        try:
            level, detail = run_job(pid, command, due)
            board.record(pid, command, '结束', level, detail)
        except EntryUnavailable as e:
            clean_reason = board.reason(e)
            until = defer_service(clean_reason)
            msg = clean_reason + '，全局等到 ' + from_timestamp_shanghai(until).strftime('%H:%M:%S') + ' 后自动复查'
            phase = '等待模拟器' if isinstance(e, HandoffUnavailable) else '等待游戏服务'
            board.record(pid, command, phase, '提醒', msg)
            logger.warning(msg)
            if isinstance(e, HandoffUnavailable):
                _maybe_notify_handoff_stall(pid, command, e)
            # 全局已经有开服复查时间，不再给这个角色追加单独的 30 秒等待。
            sys.exit(77)
        except GameOffline as e:
            # 普通断线可在下一进程重连。只重试能回游戏核验的卡任务，同一到期时间至多一次。
            row = profiles.get(pid)
            key = 'card_reconnect:' + pid
            token = command + ' ' + due
            with database() as db:
                tried = db.execute('SELECT v FROM meta WHERE k=?', (key,)).fetchone()
                retry = command in ('KekkaiActivation', 'KekkaiUtilize') and (not tried or tried[0] != token)
                if retry:
                    db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (key, token))
                    db.execute(
                        "UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                        (OFFLINE_INTERRUPTED, command, due, row['account'], row['zone']),
                    )
            if retry:
                board.record(pid, command, '网络重连', '提醒', '游戏普通断线，下次先重连并核对当前卡位')
                sys.exit(75)
            board.failure(pid, command, e)
            sys.exit(1)
        except SessionDisplaced as e:
            pid, command, due = sys.argv[1:]
            row = profiles.get(pid)
            from module.config.utils import convert_to_underscore
            saved_task = getattr(Config(pid).model, convert_to_underscore(command), None)
            scheduler = getattr(saved_task, 'scheduler', None)
            status = INTERRUPTED
            if scheduler and str(scheduler.next_run) != due:
                status = '其他设备登录时已记录下次时间，保留原计划'
            with database() as db:
                db.execute(
                    "UPDATE history SET status=?,stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                    (status, command, due, row['account'], row['zone']),
                )
            board.record(pid, command, '账号冷却', '提醒', board.reason(e))
            logger.warning(str(e))
            sys.exit(75)
        except DialogInWay as e:
            board.record(pid, command, '等待重试', '提醒', board.reason(e))
            logger.warning(str(e))
            sys.exit(76)
        except RotationRetryPending as e:
            board.record(pid, command, '切号重试', '提醒', board.reason(e))
            logger.warning(str(e))
            sys.exit(76)
        except RotationError as e:
            board.failure(pid, command, e)
            logger.error(f'角色任务停止 | {type(e).__name__}: {e}')
            sys.exit(HARD_STOP_EXIT_CODE if is_hard_stop_error(e) else 1)
        except Exception as e:
            board.failure(pid, command, e)
            logger.error(f'角色任务停止 | {type(e).__name__}: {e}')
            sys.exit(HARD_STOP_EXIT_CODE if is_hard_stop_error(e) else 1)
