"""同一台模拟器，一次执行一个已核验身份的角色任务。"""
import copy
from module import role_board as board
import functools
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from filelock import FileLock,Timeout
from module import role_profiles as profiles
from module.role_store import database,device_lock
from module.config.config import Config
from module.config.anti_ban import AntiBanGuard

ROTATION_RETRY_LIMIT = 2
ROTATION_HARD_STOP_MARKERS = (
    '角色身份二次核对不一致',
    '登录确认页显示的账号与所选账号不一致',
    '出现重复角色卡片',
    '有重复的账号显示名称',
    '没有可用于核验的角色名',
    '角色勾选标记缺失',
)
SOFT_DEFER_MINUTES = {
    'KekkaiUtilize': 15,
    'KekkaiActivation': 15,
    'AreaBoss': 30,
    'Delegation': 30,
    'DailyTrifles': 30,
    'DemonEncounter': 30,
    'WeeklyTrifles': 30,
    'RichMan': 30,
}
TASK_SOFT_FAIL_LIMIT = 2


class RotationRetryPending(RuntimeError):
    """切号/核验阶段（任务尚未执行）可安全重启游戏并延迟重试。"""


def is_recoverable_rotation_error(exc) -> bool:
    text = str(exc)
    return not any(marker in text for marker in ROTATION_HARD_STOP_MARKERS)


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


ENTRY_PAGES = {'title', 'yard', 'login', 'center', 'list', 'role_confirm', 'profile'}
LAUNCH_ENTRY_TIMEOUT = 240
HARD_STOP_EXIT_CODE = 78


def is_hard_stop_error(exc) -> bool:
    from module.role_vision import RotationError
    return isinstance(exc, RotationError) and not is_recoverable_rotation_error(exc)


def _advance_skipped_task(pid: str, command: str, due: str = '') -> str:
    now = datetime.now()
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
            updated.task_delay(task=command, success=True, target=fallback_dt)
            after_next = fallback_dt
        except Exception:
            after_next = before_next or fallback_dt
    return after_next.strftime('%m-%d %H:%M') if hasattr(after_next, 'strftime') else str(after_next)


def _skip_task_with_notice(pid, row, command, due, job, config, device, exc):
    from module.logger import logger
    from module.role_handoff import return_from_known_page
    from module.role_vision import frame, kind, wait as wait_login_pages
    reason_text = board.reason(exc)
    shot = getattr(exc, 'screenshot', None)
    if shot is not None:
        save_task_frame(shot[:, :, ::-1], pid, command)
    elif device is not None and getattr(device, 'image', None) is not None:
        save_task_frame(device.image, pid, command)
    elif device is not None:
        try:
            save_task_frame(frame()[:, :, ::-1], pid, command)
        except Exception:
            pass
    next_str = _advance_skipped_task(pid, command, due)
    status_text = f'已跳过：{reason_text}'
    with database() as db:
        reset_task_soft_fail(db, pid, command)
        clear_rotation_retry(db, pid)
        db.execute("INSERT OR REPLACE INTO history(task,due,a,zone,status) VALUES(?,?,?,?,?)",
                   (*job, status_text))
        profiles.add_notice(pid, command, reason_text, kind='skipped', next_run=next_str, db=db)
    summary = f'已跳过本轮（{reason_text}），下次计划 {next_str}'
    display_name = row.get('manual_name') or row.get('name')
    logger.warning(f'角色任务 | {row["zone"]} · {display_name} | {command} | {summary}')
    if device is not None:
        try:
            if kind(frame()) == 'other' and not return_from_known_page(config, device):
                relaunch_to_entry(device, wait_login_pages, LAUNCH_ENTRY_TIMEOUT)
        except Exception as cleanup_exc:
            logger.warning(f'跳过任务后恢复模拟器画面未完成：{cleanup_exc}')
    return '提醒', summary


def relaunch_to_entry(device, wait_fn, limit: int = LAUNCH_ENTRY_TIMEOUT) -> bool:
    """在持有设备锁期间重启游戏并等待回到可识别登录入口，避免把启动黑屏留给下一角色。"""
    from module.logger import logger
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
    config=Config(pid)
    config.update_scheduler()
    return config,config.pending_task,config.waiting_task

# 同账号粘性：切一次号要走登录、选区、双帧 UID 核验、回庭院，耗时
# 几分钟且多一次顶号/风控风险。用“虚拟到期时间”实现软粘性：刚跑完
# 的账号的任务，到期时间视作提前 STICKY_BONUS 秒参与排序；其他账号
# 逾期远超这个幅度时仍会赢，不会饿死。逢魔之时（DemonEncounter）
# 时间窗口短，其他账号的该任务也给一个小幅提前，避免错过窗口。
STICKY_BONUS_SECONDS = 2 * 60 * 60
STICKY_DEMON_ENCOUNTER_BONUS_SECONDS = 30 * 60

def schedule_plan(now, guards, cache, deferred=None, last_account=None):
    # 同账号粘性：单模拟器切一次号要走登录、选区、双帧 UID 核验、回庭院，
    # 耗时几分钟且多一次顶号/风控风险。刚跑完某账号后，若该账号还有已到点
    # 的任务，优先把它跑完再切号，避免 A -> B -> A 来回切。实现为排序时
    # 的虚拟到期时间加成（见下方），而非硬性置顶：其他账号逾期远超加成
    # 幅度时仍会赢，不会饿死；逢魔之时窗口短，另给小幅加成防错过。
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
    choices=[]; ready=[]; waiting=[]; paused=[]; quiet_roles=[]; idle=[]
    rows = profiles.available()
    eff_windows = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
    for row in rows:
        pid=row['id']
        if row['problem']:
            paused.append(dict(pid=pid,reason=row['problem']))
            continue
        if not row['enabled']:
            continue
        if row['account'] in blocked:
            paused.append(dict(pid=pid,reason='该账号其他设备登录，冷却中',until=int(blocked[row['account']])))
            continue
        if row['account'] in auth_expired:
            info = auth_expired[row['account']]
            paused.append(dict(pid=pid,reason=info.get('reason') or '授权已过期，请重新扫码授权'))
            continue
        delay=(deferred or {}).get(pid,0)-time.monotonic()
        if delay>0:
            paused.append(dict(pid=pid,reason='等待登录页面恢复后重试',until=int(time.time()+delay)))
            continue
        role_wins = eff_windows.get(pid, [])
        if not row['running']:
            q_until, q_label = role_quiet.active_quiet_until(now, role_wins, task=None)
            if q_until:
                quiet_roles.append(dict(pid=pid, reason=q_label or '免打扰时段', until=int(q_until.timestamp())))
                continue
        stamp=(profiles.CONFIG/(pid+'.json')).stat().st_mtime_ns
        if pid not in cache or cache[pid][0]!=stamp:cache[pid]=(stamp,Config(pid))
        cfg=cache[pid][1]
        if not row['running']:
            wake=guards.setdefault(pid,AntiBanGuard()).wake_time(now,cfg.script.anti_ban)
            if wake:
                paused.append(dict(pid=pid,reason='处于角色配置的休息时段',until=int(wake.timestamp())))
                continue
        cfg.update_scheduler()
        picked_for_role = False
        for pending,tasks in [(True,cfg.pending_task),(False,cfg.waiting_task)]:
            for task in tasks:
                if task.command==row['running'] and str(task.next_run)==row['due']:continue
                eff_due, q_deferred, q_label = role_quiet.project_task_due(task.next_run, now, role_wins, task.command)
                if pending and q_deferred:
                    waiting.append(dict(
                        pid=pid, task=task.command, due=int(eff_due.timestamp()),
                        quiet_until=int(eff_due.timestamp()), quiet_label=q_label,
                    ))
                    continue
                entry=dict(pid=pid,task=task.command,due=int(eff_due.timestamp()))
                if q_deferred:
                    entry['quiet_until'] = int(eff_due.timestamp())
                    entry['quiet_label'] = q_label
                if pending and not picked_for_role and not row['running']:
                    key=(task.next_run,task.priority,row['account'],row['zone'],pid,task.command)
                    choices.append((key,entry))
                    picked_for_role = True
                elif pending:
                    ready.append(dict(**entry,behind=True))
                else:waiting.append(entry)
        if not row['running'] and not cfg.pending_task and not cfg.waiting_task:idle.append(pid)
    if last_account:
        def sticky_key(pair):
            key, _ = pair
            when, priority, account, zone, pid, command = key
            if account == last_account:
                effective = when - timedelta(seconds=STICKY_BONUS_SECONDS)
            elif command == 'DemonEncounter':
                effective = when - timedelta(seconds=STICKY_DEMON_ENCOUNTER_BONUS_SECONDS)
            else:
                effective = when
            return (effective, priority, account, zone, pid, command)
        # 按虚拟到期时间排序；返回的 choice 元组本身保持原 6 元形状不变。
        choices.sort(key=sticky_key)
    else:
        choices.sort(key=lambda pair:pair[0])
    # 保留原到期时间和排序，只暂缓领取；开服后仍由唯一调度器逐个执行。
    service_info=dict(until=service[0],reason=service[1]) if service else None
    return (choices[0][0] if choices and not service else None),dict(service=service_info,ready=[e for _,e in choices]+ready,
             waiting=sorted(waiting,key=lambda e:e['due']),blocked=paused,quiet=quiet_roles,idle=idle)

def save_task_frame(image, pid, command):
    """按角色和任务保留最近一次异常画面，后续切号不会覆盖其他角色的现场。"""
    import cv2
    from tempfile import NamedTemporaryFile
    from module.role_store import D
    if image is None:
        return
    try:
        ok, data = cv2.imencode('.png', image[:, :, ::-1])
        if ok:
            folder = D/'diagnostics'
            folder.mkdir(mode=0o700, exist_ok=True)
            with NamedTemporaryFile(dir=folder, delete=False) as tmp:
                tmp.write(data.tobytes())
            target = folder/f'{pid}-{command}.png'
            os.replace(tmp.name, target)
            from module.logger import logger
            logger.info(f'任务异常现场已保存：{target}')
    except (OSError, cv2.error) as exc:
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


SAME_ROLE_FAST_RELAY_SECONDS = 10 * 60


def _same_role_in_yard(pid, row):
    """满足“同账号已登录 + 最近结束任务为同一角色 + 当前仍在庭院/设置页”时返回页面名，否则返回 None。"""
    from module.role_vision import initial_page

    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if not owner or owner[0] != row['account']:
            return None
        last_end = db.execute(
            "SELECT pid, level FROM schedule_events WHERE phase='结束' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not last_end or last_end[0] != pid or last_end[1] == '异常':
            return None
    page = initial_page()
    if page in ('yard', 'profile'):
        return page
    return None


def _can_fast_relay_in_yard(pid, row, page, *, now=None) -> bool:
    """同角色 10 分钟内连续任务且已在庭院、已有绑定 UID、无任何其他角色或空闲退出事件穿插时，可免开设置页直接接力。"""
    if page != 'yard':
        return False
    stored_uid = str(row.get('uid') or '').strip()
    expected_name = row.get('recognized_name') or row.get('name')
    if not stored_uid or not expected_name:
        return False
    from module.role_displacement import cooling
    if row['account'] in cooling():
        return False
    cur_ts = float(time.time() if now is None else now)
    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if not owner or owner[0] != row['account']:
            return False
        last_end = db.execute(
            "SELECT id, at, pid, level FROM schedule_events WHERE phase='结束' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not last_end or last_end['pid'] != pid or last_end['level'] == '异常':
            return False
        try:
            elapsed = cur_ts - float(last_end['at'])
        except (TypeError, ValueError):
            return False
        if elapsed < 0 or elapsed > SAME_ROLE_FAST_RELAY_SECONDS:
            return False
        intervening = db.execute(
            "SELECT 1 FROM schedule_events WHERE id > ? AND (pid <> ? OR task = '空闲退出') LIMIT 1",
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
        time.sleep(0.8)
    raise RotationError('已核实角色，但设置页未能返回庭院')


def run_job(pid,command,due):
    from module.logger import logger,set_file_logger
    from script import Script,load_module
    from tasks.GameUi.game_ui import GameUi
    from tasks.GameUi.page import page_main
    from module.exception import FosterPreflightUnclear, GamePageUnknownError, GameStuckError, GameTooManyClickError, TaskEnd
    import module.role_vision as _rv_mod
    from module.role_vision import activate, frame, kind, FrameUnavailable, RotationError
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
        row=profiles.get(pid)
        board.record(pid,command,"切号","信息","检查登录状态，准备切换角色")
        try:
            interrupt.prepare(row)
            interrupt.arm(row)
            config,pending,_=due_tasks(pid)
            if not row['enabled'] or not pending or pending[0].command!=command or str(pending[0].next_run)!=due:
                return '信息','任务设置或到期时间已变，本轮跳过'
            job=(command,due,row['account'],row['zone'])
            with database() as db:
                previous=db.execute('SELECT status FROM history WHERE task=? AND due=? AND a=? AND zone=?',job).fetchone()
            if previous and previous[0] not in ('允许重试', interrupt.INTERRUPTED, interrupt.OFFLINE_INTERRUPTED):
                raise ValueError('这个执行时间已有运行记录，请核对记录并调整下次时间')
            owner=Script(config_name=pid)
            config.task=pending[0]
            owner.__dict__['config']=config
            device=owner.device
            def home():
                device.stuck_record_clear();device.click_record_clear()
                GameUi(config,device).goto_page(page_main)
            display_name = row.get('manual_name') or row['name']
            logger.info(f"角色任务 | {row['zone']} · {display_name} | {command} | 核对角色")
            if not device.app_is_running():
                from module.role_vision import wait as wait_login_pages
                device.app_start()
                try:
                    wait_login_pages(ENTRY_PAGES, LAUNCH_ENTRY_TIMEOUT)
                except RotationError as exc:
                    raise HandoffUnavailable('模拟器交接等待：启动游戏后尚未回到登录入口，本轮任务尚未开始') from exc
            prepare_switch_surface(pid, command, config, device)
            def verify_stage():
                board.record(pid,command,"核对身份","信息","已进入庭院，核对游戏内角色身份")
            verified_identity = None
            reuse_page = _same_role_in_yard(pid, row)
            if reuse_page:
                if _can_fast_relay_in_yard(pid, row, reuse_page):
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
                name,uid=activate(row['login'],row['zone'],row['uid'],before_verify=verify_stage)
        except FrameUnavailable as exc:
            # 还在切号或核对身份，尚未执行角色任务，可以保留原到期时间排队重试。
            raise HandoffUnavailable(f'模拟器交接等待：{exc}，本轮任务尚未开始') from exc
        except AuthExpiredError as exc:
            shot = getattr(exc, 'screenshot', None)
            if shot is not None:
                save_task_frame(shot[:, :, ::-1], pid, command)
            reason_text = board.reason(exc) or '账号登录授权已过期，请重新扫码授权'
            with database() as db:
                clear_rotation_retry(db, pid)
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
            if 'device' in locals() and device is not None:
                try:
                    device.app_stop()
                except Exception as stop_exc:
                    logger.warning(f'授权过期后停止游戏未完成：{stop_exc}')
            logger.warning(f"角色任务 | {row['zone']} · {row['name']} | {command} | {reason_text}")
            return '提醒', reason_text
        except RotationError as exc:
            if is_recoverable_rotation_error(exc):
                with database() as db:
                    attempt = consume_rotation_retry(db, pid, command, due)
                if attempt is not None:
                    # 尚未执行角色任务，在设备锁内重启游戏并等到登录入口后再释放锁重试。
                    if 'device' in locals() and device is not None:
                        from module.role_vision import wait as wait_login_pages
                        relaunch_to_entry(device, wait_login_pages, LAUNCH_ENTRY_TIMEOUT)
                    raise RotationRetryPending(
                        f'切号核验异常（{exc}），已重启游戏，稍后自动重试（第 {attempt}/{ROTATION_RETRY_LIMIT} 次）'
                    ) from exc
                if 'job' not in locals():
                    job = (command, due, row['account'], row['zone'])
                return _skip_task_with_notice(
                    pid, row, command, due, job,
                    locals().get('config'), locals().get('device'), exc,
                )
            raise
        with database() as db:
            clear_rotation_retry(db, pid)
        verified(row['account'],row['zone'],name,uid)
        interrupt.set_owner(row['account'])
        if previous and previous[0] in (interrupt.INTERRUPTED, interrupt.OFFLINE_INTERRUPTED):
            if command not in {'KekkaiActivation','KekkaiUtilize','Delegation'}:
                # 不可查询单次成败的任务不能在掉线后盲目重放，保留后续正常计划。
                config.task_delay(command,success=False)
                with database() as db:
                    db.execute("UPDATE history SET status='进度不可确认，已安排下轮' WHERE task=? AND due=? AND a=? AND zone=?", job)
                logger.warning('中断前的游戏进度不可安全核实，跳过本轮，已安排下次调度')
                return '提醒','中断前的进度无法确认，已安排下轮'
            logger.info('重新登录且角色已核对，先检查在用卡、寄养倒计时或可委派列表，再处理未完成项')
        if not profiles.get(pid)['enabled']:return '信息','该角色已暂停，本轮结束'
        module_path=Path.cwd()/'tasks'/command/'script_task.py'
        task_class=load_module('script_task',str(module_path)).ScriptTask
        with database() as db:
            db.execute("INSERT OR REPLACE INTO history(task,due,a,zone,status) VALUES(?,?,?,?,'待核对')",job)
        board.record(pid,command,"执行任务","信息","身份已核对，开始执行")
        logger.info(f"角色任务 | 身份核对成功，开始 {command}")
        scheduled_failure=False
        original_delay=config.task_delay
        script_task = None
        recorded_result = None
        preflight_recheck = False
        soft_deferred = False
        cleanup_errors = []
        navigation_errors = (GamePageUnknownError, GameStuckError, GameTooManyClickError, FrameUnavailable)
        def delay(*args,**kw):
            nonlocal scheduled_failure, recorded_result
            this_task = (args[0] if args else kw.get('task')) == command
            if this_task and kw.get('success') is False:
                scheduled_failure=True
            value = original_delay(*args,**kw)
            # 任务核验游戏内结果后会先安排下轮，再整理奖励或回庭院。
            # 在这个边界即刻保存业务结果，收尾失败不能再把它显示成“待核对”。
            result = getattr(script_task,'result_message',None)
            if this_task and command in ('KekkaiUtilize','KekkaiActivation','Delegation','DemonEncounter','AreaBoss','DailyTrifles','WeeklyTrifles','RichMan') and result and result != recorded_result:
                with database() as db:
                    db.execute("UPDATE history SET status=?,stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=?",(result,*job))
                    phase = '等待复查' if (preflight_recheck or soft_deferred) else '收尾'
                    board.add(db,pid,command,phase,'提醒' if (preflight_recheck or soft_deferred or scheduled_failure) else '信息',result)
                recorded_result = result
            return value
        config.task_delay=delay
        device.stuck_record_clear();device.click_record_clear()
        script_task = task_class(config=config,device=device)
        if command == 'DemonEncounter':
            # 当天补跑仅继承同一账号、区服最近一次明确完成的探索（跳过软延后记录）；次日从头执行。
            with database() as db:
                prior = db.execute("""SELECT status FROM history WHERE task=? AND a=? AND zone=?
                    AND due>=? AND due<? AND status NOT LIKE '%已延后%分钟重试%' ORDER BY due DESC LIMIT 1""",
                    (command, row['account'], row['zone'], due[:10]+' 00:00:00', due)).fetchone()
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
            script_task.result_message = f'寄养位待复查：{exc}。尚未提交，{minutes} 分钟后重查'
            logger.warning(script_task.result_message)
            script_task.set_next_run(task=command, target=datetime.now()+timedelta(minutes=minutes), server=False)
        except Exception as exc:
            if passthrough_errors and isinstance(exc, passthrough_errors):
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
                            script_task.set_next_run(task=command, target=datetime.now()+timedelta(minutes=minutes), server=False)
                if not soft_deferred:
                    skipped_exc = exc
            else:
                cleanup_errors.append(board.reason(exc))
        finally:
            config.task_delay = original_delay
        if skipped_exc is not None:
            return _skip_task_with_notice(pid, row, command, due, job, config, device, skipped_exc)
        updated=Config(pid)
        updated.update_scheduler()
        if any(t.command==command and str(t.next_run)==due for t in updated.pending_task+updated.waiting_task):
            return _skip_task_with_notice(
                pid, row, command, due, job, config, device,
                ValueError('任务返回后执行时间未推进，已跳过本轮'),
            )
        result = getattr(script_task, 'result_message', '') or ('失败，按配置重试' if scheduled_failure else '完成')
        try:
            if kind(frame()) == 'other':
                if preflight_recheck or soft_deferred:
                    # 延后重试时也要安全释放模拟器；未知页面不盲点，软延后时直接在锁内重开回登录页。
                    if not return_from_known_page(config, device):
                        if soft_deferred:
                            from module.role_vision import wait as wait_login_pages
                            relaunch_to_entry(device, wait_login_pages, LAUNCH_ENTRY_TIMEOUT)
                        cleanup_errors.append('异常延后时未识别到可安全退出的页面' if soft_deferred else '寄养复查时未识别到可安全退出的页面')
                else:
                    home()
        except (*navigation_errors, RotationError) as exc:
            # 执行至此说明下次调度时间已推进，收尾回庭院异常统一记入提醒并交由下次交接恢复，不再锁死角色。
            cleanup_errors.append(board.reason(exc))
        if cleanup_errors:
            result += '；收尾未完成：' + '，'.join(dict.fromkeys(cleanup_errors))
            logger.warning(result)
        needs_attention = scheduled_failure or preflight_recheck or soft_deferred or cleanup_errors or getattr(script_task, 'cleanup_warning', False)
        level = '提醒' if needs_attention else '信息'
        with database() as db:
            if not soft_deferred:
                reset_task_soft_fail(db, pid, command)
            db.execute("UPDATE history SET status=?,stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=?",(result,*job))
            if recorded_result != result:
                board.add(db,pid,command,"收尾",level,result)
        logger.info(f"角色任务 | {row['zone']} · {row['manual_name'] or row.get('recognized_name') or name} | {command} | 结束")
        return level,result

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
    return {'logs': removed_logs, 'screenshots': removed_shots}


def prune_old_db_records(keep_days: int = LOG_RETENTION_DAYS):
    """定期清理超过保留天数的已完成 history 记录与过期每日签到缓存，保持 SQLite 轻量。"""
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
            "DELETE FROM meta WHERE k LIKE 'daily_checkin_done:%' AND v < ?",
            (checkin_cutoff,),
        ).rowcount
    return {
        'history': max(0, removed_history),
        'checkin_meta': max(0, removed_checkin),
    }


def serve():
    from module.logger import logger
    from module import role_idle
    guard={};cache={};deferred={};child=None;stopping=False
    last_account=None  # 上一个开始执行的任务所属账号，用于同账号粘性排序
    idle_check_at=0.
    prune_at=0.
    def stop(*_):
        nonlocal stopping
        stopping=True
        if child and child.poll() is None:child.terminate()
    signal.signal(signal.SIGTERM,stop)
    with FileLock(str(profiles.D/'dispatcher.lock'),timeout=0):
        profiles.recover()
        while not stopping:
            try:
                if time.monotonic() >= prune_at:
                    prune_at = time.monotonic() + LOG_PRUNE_INTERVAL
                    pruned = prune_old_logs()
                    db_pruned = prune_old_db_records()
                    if pruned['logs'] or pruned['screenshots'] or db_pruned['history'] or db_pruned['checkin_meta']:
                        logger.info(
                            f"日志维护 | 已清理过期日志 {pruned['logs']} 个、旧截图 {pruned['screenshots']} 张、"
                            f"旧历史记录 {db_pruned['history']} 条（保留 {LOG_RETENTION_DAYS} 天）"
                        )
                choice,plan=schedule_plan(datetime.now(),guard,cache,deferred,last_account)
                try:board.publish(plan)
                except Exception:logger.exception('发布调度看板失败')
                if not choice:
                    if time.monotonic() >= idle_check_at:
                        idle_check_at = time.monotonic() + 30
                        item = role_idle.candidate(plan)
                        if item:
                            try:
                                child = subprocess.Popen([
                                    sys.executable, '-m', 'module.role_idle',
                                    str(item['event_id']), item['pid']])
                                deadline = time.monotonic() + role_idle.WORKER_TIMEOUT
                                while child.poll() is None and not stopping and time.monotonic() < deadline:
                                    time.sleep(1)
                                if child.poll() is None:
                                    child.terminate()
                                    try:child.wait(8)
                                    except subprocess.TimeoutExpired:
                                        child.kill();child.wait()
                                    if not stopping:role_idle.timeout(item)
                                else:
                                    child.wait()
                            finally:
                                child = None
                    time.sleep(2);continue
                when,_,_,_,pid,command=choice
                if not profiles.select_job(pid,command,str(when)):continue
                last_account=profiles.get(pid)['account']
                started=time.monotonic()
                try:
                    oom_before = container_oom_kills()
                    forced_exit = False
                    child=subprocess.Popen([sys.executable,'-m','module.role_dispatcher',pid,command,str(when)])
                    over_limit = False
                    preview_at=time.monotonic()+5
                    while child.poll() is None:
                        over_limit = command in ('KekkaiActivation','KekkaiUtilize') and time.monotonic() - started > 25 * 60
                        if stopping or over_limit or not profiles.get(pid)['enabled']:
                            forced_exit = True
                            child.terminate()
                            try:child.wait(8)
                            except subprocess.TimeoutExpired:child.kill()
                            break
                        if time.monotonic() >= preview_at:
                            preview_at=time.monotonic()+6
                            # 旁观队列时复制休息计时器，不能因刷新看板提前消耗角色的休息状态。
                            try:
                                _,plan=schedule_plan(datetime.now(),copy.deepcopy(guard),cache,deferred,last_account)
                                board.publish(plan)
                            except Exception:logger.exception('刷新调度看板失败')
                        time.sleep(1)
                    code=child.wait()
                    if code in (75,76):
                        # 给其他账号让出设备；提示无法安全关闭时避免反复点登录。
                        deferred[pid]=time.monotonic()+(30 if code==76 else 3)
                    problem = ''
                    if stopping:
                        with database() as db:
                            phase=board.recent_phase(db,pid)
                            board.add(db,pid,command,phase,'提醒','调度服务正在停止，本轮已平滑释放')
                            rinfo=profiles.get(pid)
                            db.execute("UPDATE history SET status='允许重试' WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                                       (command,str(when),rinfo['account'],rinfo['zone']))
                    elif not profiles.get(pid)['enabled']:
                        with database() as db:
                            phase=board.recent_phase(db,pid)
                            board.add(db,pid,command,phase,'提醒','角色调度已关闭，本轮已退出')
                    elif code == HARD_STOP_EXIT_CODE:
                        with database() as db:
                            phase=board.recent_phase(db,pid)
                            last=db.execute("SELECT level,detail FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1",(pid,)).fetchone()
                            why=last[1] if (last and last[0]=='异常') else '身份核验未通过，请核对后恢复'
                            if not last or last[0]!='异常':
                                board.add(db,pid,command,phase,"异常",why)
                            profiles.add_notice(pid,command,why,kind='hard_stop',db=db)
                        problem = why
                    elif over_limit or code not in (0,75,76,77):
                        why = '本次结界卡任务超过25分钟，已释放模拟器' if over_limit else None
                        oom_skip_notice = False
                        with database() as db:
                            phase=board.recent_phase(db,pid)
                            last=db.execute("SELECT level,detail FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1",(pid,)).fetchone()
                            if why is None and not forced_exit and killed_during_oom(code, oom_before):
                                oom_msg = record_oom_interruption(db, pid, command, str(when), phase)
                                if oom_msg:
                                    why = oom_msg
                                    oom_skip_notice = True
                            elif why is None:
                                why = last[1] if (last and last[0]=='异常') else '执行进程意外结束，已跳过本轮'
                                oom_skip_notice = True
                            else:
                                oom_skip_notice = True
                            if oom_skip_notice:
                                next_str = _advance_skipped_task(pid, command, str(when))
                                rinfo = profiles.get(pid)
                                db.execute("UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                                           (f'已跳过：{why}', command, str(when), rinfo['account'], rinfo['zone']))
                                board.add(db, pid, command, phase, '提醒', f'已跳过本轮（{why}），下次计划 {next_str}')
                                profiles.add_notice(pid, command, why, kind='skipped', next_run=next_str, db=db)
                    profiles.release(pid,problem)
                except Exception as exc:
                    board.failure(pid,command,exc)
                    why = board.reason(exc)
                    next_str = _advance_skipped_task(pid, command, str(when))
                    profiles.add_notice(pid, command, why, kind='skipped', next_run=next_str)
                    profiles.release(pid,'')
                    raise
                finally:
                    child=None
                    guard[pid].record_active(time.monotonic()-started)
            except Exception:
                logger.exception('角色调度错误');time.sleep(4)

if __name__=='__main__':
    if len(sys.argv)==1:serve()
    else:
        from module.logger import logger
        from module.role_displacement import SessionDisplaced, DialogInWay, GameOffline, EntryUnavailable, defer_service, INTERRUPTED, OFFLINE_INTERRUPTED
        from module.role_handoff import HandoffUnavailable
        from module.role_vision import RotationError
        pid,command,due=sys.argv[1:]
        try:
            level,detail=run_job(pid,command,due)
            board.record(pid,command,'结束',level,detail)
        except EntryUnavailable as e:
            until=defer_service(str(e))
            msg=str(e)+'，全局等到 '+datetime.fromtimestamp(until).strftime('%H:%M:%S')+' 后自动复查'
            phase = '等待模拟器' if isinstance(e, HandoffUnavailable) else '等待游戏服务'
            board.record(pid,command,phase,'提醒',msg)
            logger.warning(msg)
            # 全局已经有开服复查时间，不再给这个角色追加单独的 30 秒等待。
            sys.exit(77)
        except GameOffline as e:
            # 普通断线可在下一进程重连。只重试能回游戏核验的卡任务，同一到期时间至多一次。
            row=profiles.get(pid)
            key='card_reconnect:'+pid
            token=command+' '+due
            with database() as db:
                tried=db.execute('SELECT v FROM meta WHERE k=?',(key,)).fetchone()
                retry=command in ('KekkaiActivation','KekkaiUtilize') and (not tried or tried[0]!=token)
                if retry:
                    db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',(key,token))
                    db.execute("UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                               (OFFLINE_INTERRUPTED,command,due,row['account'],row['zone']))
            if retry:
                board.record(pid,command,'网络重连','提醒','游戏普通断线，下次先重连并核对当前卡位')
                sys.exit(75)
            board.failure(pid,command,e)
            sys.exit(1)
        except SessionDisplaced as e:
            pid,command,due=sys.argv[1:]
            row=profiles.get(pid)
            from module.config.utils import convert_to_underscore
            saved_task = getattr(Config(pid).model, convert_to_underscore(command), None)
            scheduler = getattr(saved_task, 'scheduler', None)
            status = INTERRUPTED
            if scheduler and str(scheduler.next_run) != due:
                status = '其他设备登录时已记录下次时间，保留原计划'
            with database() as db:
                db.execute("UPDATE history SET status=?,stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                           (status,command,due,row['account'],row['zone']))
            board.record(pid,command,'账号冷却','提醒',str(e))
            logger.warning(str(e))
            sys.exit(75)
        except DialogInWay as e:
            board.record(pid,command,'等待重试','提醒',str(e))
            logger.warning(str(e))
            sys.exit(76)
        except RotationRetryPending as e:
            board.record(pid,command,'切号重试','提醒',str(e))
            logger.warning(str(e))
            sys.exit(76)
        except RotationError as e:
            board.failure(pid,command,e)
            logger.error(f'角色任务停止 | {type(e).__name__}: {e}')
            sys.exit(HARD_STOP_EXIT_CODE if is_hard_stop_error(e) else 1)
        except Exception as e:
            board.failure(pid,command,e)
            logger.error(f'角色任务停止 | {type(e).__name__}: {e}')
            sys.exit(1)
