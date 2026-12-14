"""在新角色接单前恢复模拟器界面。这个阶段不执行任何角色业务。"""
import re
import time
import subprocess

from module.exception import GamePageUnknownError, GameStuckError, GameTooManyClickError
from module import role_board as board
from module.role_displacement import EntryUnavailable, cooling
from module.role_store import database
from module.role_vision import RotationError, adb, initial_page, wait
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main


RELAUNCH_ENTRY_TIMEOUT = 240


class HandoffUnavailable(EntryUnavailable):
    """模拟器是各角色共用的，未接手时不应把下一角色停用。"""


def reserve_relaunch():
    # 只有自动任务刚留下异常界面时才允许重开游戏。每次异常最多重开一次。
    try:
        activity = adb('shell', 'dumpsys', 'activity', 'activities')
    except (OSError, subprocess.SubprocessError):
        return False
    if not re.search(rb'topResumedActivity=[^\r\n]* com\.netease\.onmyoji/\.Client\b', activity):
        return False
    cooldowns = cooling()
    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if not owner or owner[0] in cooldowns:
            return False
        event = db.execute("""SELECT id,at,phase,level,detail FROM schedule_events
            WHERE phase IN ('结束', '切号重试') OR (phase IN ('执行任务','收尾') AND level='异常')
            ORDER BY id DESC LIMIT 1""").fetchone()
        if not event or time.time()-event['at'] > 3600:
            return False
        if event['level'] != '异常' and event['phase'] != '切号重试' and '收尾未完成' not in event['detail']:
            return False
        old = db.execute("SELECT v FROM meta WHERE k='handoff_relaunch_event'").fetchone()
        if old and old[0] == str(event['id']):
            return False
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('handoff_relaunch_event',?)",(str(event['id']),))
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


def _abort_if_resource_updating():
    from module.login_notices import is_resource_updating
    from module.role_vision import frame
    if is_resource_updating(frame()):
        raise HandoffUnavailable('模拟器交接等待：游戏正在更新资源，当前任务尚未开始')


def _handle_client_restart_update(pid, command, device) -> bool:
    from module.login_notices import client_restart_update_prompt, is_resource_updating
    from module.role_vision import frame, tap

    prompt = client_restart_update_prompt(frame())
    if prompt is None:
        return False
    _, point = prompt
    board.record(pid, command, '交接', '提醒', '检测到客户端需要重启下载更新，自动确认并重启游戏')
    tap(*point)
    time.sleep(3)
    if is_resource_updating(frame()):
        raise HandoffUnavailable('模拟器交接等待：游戏正在更新资源，当前任务尚未开始')
    device.app_stop()
    time.sleep(2)
    device.app_start()
    try:
        wait({'title','yard','login','center','list','role_confirm','profile'}, RELAUNCH_ENTRY_TIMEOUT)
    except RotationError as exc:
        if is_resource_updating(frame()):
            raise HandoffUnavailable('模拟器交接等待：游戏正在更新资源，当前任务尚未开始') from exc
        raise HandoffUnavailable('模拟器交接等待：重启下载更新后尚未回到登录入口') from exc
    return True


def prepare_switch_surface(pid, command, config, device):
    if initial_page() != 'other':
        return
    _abort_if_resource_updating()
    if _handle_client_restart_update(pid, command, device):
        return
    try:
        if return_from_known_page(config, device):
            return
    except (GamePageUnknownError, GameStuckError, GameTooManyClickError) as exc:
        board.record(pid, command, '交接', '提醒', f'退出上一游戏页面未完成：{board.reason(exc)}')
    if initial_page() != 'other':
        return
    _abort_if_resource_updating()
    if not reserve_relaunch():
        raise HandoffUnavailable('模拟器交接等待：上一游戏画面未恢复，当前任务尚未开始')
    board.record(pid, command, '交接', '提醒', '上一任务留下未知游戏画面，重新打开游戏一次，等待登录入口')
    device.app_stop()
    device.app_start()
    try:
        wait({'title','yard','login','center','list','role_confirm','profile'}, RELAUNCH_ENTRY_TIMEOUT)
    except RotationError as exc:
        raise HandoffUnavailable('模拟器交接等待：重新打开游戏后尚未回到登录入口') from exc
