"""在新角色接单前恢复模拟器界面。这个阶段不执行任何角色业务。"""
import json
import re
import subprocess
import time

from module.exception import GamePageUnknownError, GameStuckError, GameTooManyClickError
from module import role_board as board
from module.role_displacement import EntryUnavailable, cooling
from module.role_store import database
from module.role_vision import RotationError, adb, initial_page, wait
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main


RELAUNCH_ENTRY_TIMEOUT = 240
DIRTY_META_KEY = 'emulator_needs_relaunch'
_DIRTY_MAX_AGE_SECONDS = 3600
_ONMYOJI_ACTIVITY_RE = re.compile(
    rb'(?:topResumedActivity|mResumedActivity|mCurrentFocus)\s*[:=][^\r\n]*\bcom\.netease\.onmyoji/[^\s\}]+'
)


class HandoffUnavailable(EntryUnavailable):
    """模拟器是各角色共用的，未接手时不应把下一角色停用。"""


def mark_emulator_dirty(reason: str, db=None) -> None:
    """显式标记模拟器画面已被异常打断，允许下一次交接重启一次游戏恢复入口。"""
    payload = json.dumps(
        {'at': int(time.time()), 'reason': str(reason or '上一任务异常结束')[:200]},
        ensure_ascii=False,
        separators=(',', ':'),
    )

    def _write(conn):
        conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (DIRTY_META_KEY, payload))
        conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")

    if db is not None:
        _write(db)
        return
    with database() as conn:
        _write(conn)


def clear_emulator_dirty(db=None) -> None:
    """清除显式脏画面标记。"""
    if db is not None:
        db.execute("DELETE FROM meta WHERE k=?", (DIRTY_META_KEY,))
        return
    with database() as conn:
        conn.execute("DELETE FROM meta WHERE k=?", (DIRTY_META_KEY,))


def _best_effort_post_relaunch_cleanup() -> None:
    try:
        ctx = database()
        if ctx is None:
            return
        with ctx as db:
            db.execute("DELETE FROM meta WHERE k=?", (DIRTY_META_KEY,))
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
    except Exception:
        pass


def _dirty_is_fresh(raw_val: str, now_ts: float) -> bool:
    if not raw_val:
        return False
    try:
        parsed = json.loads(raw_val)
        if isinstance(parsed, dict) and parsed.get('at') is not None:
            age = now_ts - float(parsed['at'])
            return -60 <= age <= _DIRTY_MAX_AGE_SECONDS
    except (ValueError, TypeError):
        pass
    return True


def reserve_relaunch():
    # 只有自动任务刚留下异常界面或显式标记脏画面时才允许重开游戏。每次异常最多重开一次。
    try:
        activity = adb('shell', 'dumpsys', 'activity', 'activities')
    except (OSError, subprocess.SubprocessError):
        return False
    if isinstance(activity, str):
        activity = activity.encode('utf-8', errors='replace')
    if not _ONMYOJI_ACTIVITY_RE.search(activity):
        return False
    cooldowns = cooling()
    now_ts = time.time()
    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if owner and owner[0] in cooldowns:
            return False

        # 优先消费显式脏画面标记（如 watchdog/pause/crash/cleanup error 后置位）
        dirty = db.execute("SELECT v FROM meta WHERE k=?", (DIRTY_META_KEY,)).fetchone()
        if dirty and dirty[0]:
            db.execute("DELETE FROM meta WHERE k=?", (DIRTY_META_KEY,))
            if _dirty_is_fresh(dirty[0], now_ts):
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
                return True

        # 兼容既有基于 schedule_events 的异常重开授权
        if not owner:
            return False
        event = db.execute("""SELECT id,at,phase,level,detail FROM schedule_events
            WHERE phase IN ('结束', '切号重试') OR (phase IN ('执行任务','收尾') AND level='异常')
            ORDER BY id DESC LIMIT 1""").fetchone()
        if not event or now_ts - event['at'] > _DIRTY_MAX_AGE_SECONDS:
            return False
        if event['level'] != '异常' and event['phase'] != '切号重试' and '收尾未完成' not in event['detail']:
            return False
        old = db.execute("SELECT v FROM meta WHERE k='handoff_relaunch_event'").fetchone()
        if old and old[0] == str(event['id']):
            return False
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('handoff_relaunch_event',?)", (str(event['id']),))
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
    return True


def return_from_known_page(config, device):
    """只从已识别的页面回庭院，未知画面留给交接流程处理。"""
    game = GameUi(config, device)
    if not game.get_current_page(skip_first_screenshot=False, fallback=True):
        return False
    device.stuck_record_clear()
    device.click_record_clear()
    game.goto_page(page_main, timeout=60)
    return True


def _initial_page_with_frame():
    import module.role_vision as role_vision

    fn = getattr(role_vision, 'initial_page_with_frame', None)
    if callable(fn):
        return fn()
    return initial_page(), None


def _abort_if_resource_updating(im=None):
    from module.login_notices import is_resource_updating
    if im is None:
        from module.role_vision import frame
        im = frame()
    if is_resource_updating(im):
        raise HandoffUnavailable('模拟器交接等待：游戏正在更新资源，当前任务尚未开始')


def _handle_client_restart_update(pid, command, device, im=None) -> bool:
    from module.login_notices import client_restart_update_prompt, is_resource_updating
    from module.role_vision import frame, tap

    if im is None:
        im = frame()
    prompt = client_restart_update_prompt(im)
    if prompt is None:
        return False
    _, point = prompt
    board.record(pid, command, '交接', '提醒', '检测到客户端需要重启下载更新，自动确认并重启游戏')
    tap(*point)
    time.sleep(1.8)
    if is_resource_updating(frame()):
        raise HandoffUnavailable('模拟器交接等待：游戏正在更新资源，当前任务尚未开始')
    device.app_stop()
    _best_effort_post_relaunch_cleanup()
    time.sleep(1.2)
    device.app_start()
    try:
        wait({'title', 'yard', 'login', 'center', 'list', 'role_confirm', 'profile'}, RELAUNCH_ENTRY_TIMEOUT)
    except RotationError as exc:
        if is_resource_updating(frame()):
            raise HandoffUnavailable('模拟器交接等待：游戏正在更新资源，当前任务尚未开始') from exc
        raise HandoffUnavailable('模拟器交接等待：重启下载更新后尚未回到登录入口') from exc
    return True


def prepare_switch_surface(pid, command, config, device):
    page, im = _initial_page_with_frame()
    if page != 'other':
        return
    _abort_if_resource_updating(im=im)
    if _handle_client_restart_update(pid, command, device, im=im):
        return
    try:
        if return_from_known_page(config, device):
            return
    except (GamePageUnknownError, GameStuckError, GameTooManyClickError) as exc:
        board.record(pid, command, '交接', '提醒', f'退出上一游戏页面未完成：{board.reason(exc)}')
    page, im = _initial_page_with_frame()
    if page != 'other':
        return
    _abort_if_resource_updating(im=im)
    if not reserve_relaunch():
        raise HandoffUnavailable('模拟器交接等待：上一游戏画面未恢复，当前任务尚未开始')
    board.record(pid, command, '交接', '提醒', '上一任务留下未知游戏画面，重新打开游戏一次，等待登录入口')
    device.app_stop()
    _best_effort_post_relaunch_cleanup()
    device.app_start()
    try:
        wait({'title', 'yard', 'login', 'center', 'list', 'role_confirm', 'profile'}, RELAUNCH_ENTRY_TIMEOUT)
    except RotationError as exc:
        raise HandoffUnavailable('模拟器交接等待：重新打开游戏后尚未回到登录入口') from exc
