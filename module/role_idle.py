"""无近期任务时退出自动任务留下的角色，保留网易已保存登录信息。

退出只看当前账号与下一单归属：当前账号 30 分钟内没任务就退；
下一单是别的账号也退（反正下次要切号）；只有下一单就是当前账号、
且 30 分钟内到点，才留在游戏里等它。决策（candidate）与退出过程中的
复查（still_idle）都用同一条判定，不再因别的账号的任务取消退出。
"""
import gc
import json
import time

WINDOW = 30 * 60
WELFARE_DOKAN_STAY_ONLINE_WINDOW = 45 * 60
RETRY = 5 * 60
STOP_GAME_GAP = 5 * 60
MAX_ATTEMPTS = 2
WORKER_TIMEOUT = 240
TASK = "空闲退出"
STATE_KEY = "idle_logout_state"
PACKAGE_NAME = "com.netease.onmyoji"
OFFLINE_PAGES = {"title", "roles", "login", "list", "role_confirm"}

_UNSAFE_ABORT_MARKERS = (
    "当前角色编号与上次任务不一致",
    "未尝试点击未知画面",
)


class UnsafeIdleAbort(RuntimeError):
    """人工正在操作或角色编号不一致，安全中止空闲退出且绝不强杀游戏进程。"""


def next_due(plan):
    """计入其他角色、维护恢复和账号冷却，不只看当前角色的下一项。"""
    service = plan.get("service") or {}
    resume = float(service.get("until", 0))
    times = [
        max(float(item["due"]), resume)
        for group in ("ready", "waiting")
        for item in plan.get(group, [])
        if item.get("due") is not None
    ]
    times.extend(
        max(float(item["until"]), resume)
        for group in ("blocked", "quiet")
        for item in plan.get(group, [])
        if item.get("until") is not None
    )
    return min(times) if times else None


def due_soon(plan, now):
    due = next_due(plan)
    return due is not None and due <= now + WINDOW


def next_task(plan, current_account=None):
    """最早的下一项实际任务，返回 (生效时间, 账号)；没有返回 None。

    仅统计 ready / waiting 的实际任务，以及 blocked 中确有到期任务的项
    （生效时间夹取到 max(due, until, service.until)）。不再把其他账号
    裸露的 quiet.until 或无任务的 blocked.until 误判成“下一单任务”。
    查不到账号的项按当前账号处理（宁可留在游戏里等，也不误删登录状态）。
    """
    from module import role_profiles as profiles

    service = plan.get("service") or {}
    resume = float(service.get("until", 0))
    best = None

    def _consider(when, pid):
        nonlocal best
        try:
            account = profiles.get(pid)["account"] if pid else current_account
        except Exception:
            account = current_account
        if best is None or when < best[0]:
            best = (when, account)

    for group in ("ready", "waiting"):
        for item in plan.get(group, []) or []:
            if item.get("due") is None:
                continue
            _consider(max(float(item["due"]), resume), item.get("pid"))

    for item in plan.get("blocked", []) or []:
        task_due = item.get("due")
        if task_due is None:
            continue
        until = float(item.get("until") or 0)
        _consider(max(float(task_due), until, resume), item.get("pid"))

    return best


def has_upcoming_welfare_dokan(plan, now, current_account, *, window=WELFARE_DOKAN_STAY_ONLINE_WINDOW):
    """当前已登录账号在福利寮道馆巡检/冷却窗口内有近期道馆计划时，保持在线不走空闲退出。"""
    if not current_account or not isinstance(plan, dict):
        return False
    from module import role_profiles as profiles

    service = plan.get("service") or {}
    resume = float(service.get("until", 0))
    for group in ("ready", "waiting"):
        for item in plan.get(group, []) or ():
            if not isinstance(item, dict) or not item.get("welfare_dokan"):
                continue
            due_val = item.get("due")
            if due_val is None:
                continue
            pid = item.get("pid")
            try:
                account = profiles.get(pid)["account"] if pid else current_account
            except Exception:
                account = current_account
            if account != current_account:
                continue
            effective = max(float(due_val), resume)
            if effective <= float(now) + float(window):
                return True
    return False


def still_idle(plan, now, current_account):
    """退出过程中的复查，与 candidate() 用同一条判定：只有下一单是当前
    账号、且 30 分钟内到点，或当前账号处于福利寮道馆巡检保持在线窗口内，
    才算不空闲、取消退出；下一单是别的账号、或当前账号 30 分钟外没任务，
    都继续退。不要用全局 due_soon，否则别的账号的任务会在这里拦住退出。
    """
    if has_upcoming_welfare_dokan(plan, now, current_account):
        return False
    nxt = next_task(plan, current_account)
    if nxt is None:
        return True
    due, account = nxt
    return not (account == current_account and due <= now + WINDOW)


def attempt_allowed(state, event_id, now):
    if state.get("event_id") != event_id:
        return True
    if state.get("status") in {"done", "skipped"}:
        return False
    return (
        state.get("attempts", 0) < MAX_ATTEMPTS
        and now >= state.get("retry_after", 0)
    )


def candidate(plan, now=None):
    from module import role_profiles as profiles
    from module.role_displacement import cooling
    from module.role_store import database

    now = time.time() if now is None else now
    with database() as db:
        if db.execute("SELECT 1 FROM workspace WHERE running<>'' LIMIT 1").fetchone():
            return None
        # 未结束或失败的任务留现场核对，不替用户处理未知进度。
        event = db.execute("""SELECT id,pid,phase,level FROM schedule_events
            WHERE phase IN ('准备','结束') ORDER BY id DESC LIMIT 1""").fetchone()
        if not event or event["phase"] != "结束" or event["level"] == "异常":
            return None
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        saved = db.execute("SELECT v FROM meta WHERE k=?", (STATE_KEY,)).fetchone()
        try:
            cooled = cooling(db=db)
        except TypeError:
            cooled = cooling()
    state = json.loads(saved[0]) if saved else {}
    if not attempt_allowed(state, event["id"], now):
        return None
    try:
        row = profiles.get(event["pid"])
    except KeyError:
        return None
    if row["problem"] or not owner or owner[0] != row["account"] or owner[0] in cooled:
        return None
    if has_upcoming_welfare_dokan(plan, now, owner[0]):
        return None
    # 退出判定只看当前账号与下一单归属，不再因别的账号 30 分钟内有任务就留着：
    # 下一单是别的账号 -> 反正下次要切号，现在就退；
    # 当前账号 30 分钟内没任务 -> 也退；
    # 只有下一单就是当前账号、且 30 分钟内到点，才留在游戏里等它。
    nxt = next_task(plan, owner[0])
    if nxt is not None:
        due, account = nxt
        if account == owner[0] and due <= now + WINDOW:
            return None
        reason = "下一单是别的账号" if account != owner[0] else "当前账号 30 分钟内没有任务"
    else:
        reason = "未来 30 分钟内没有后续调度"
    return dict(event_id=event["id"], pid=row["id"], row=row, reason=reason)


def save_state(item, status, detail="", *, reserve=False):
    from module.role_store import database

    with database() as db:
        saved = db.execute("SELECT v FROM meta WHERE k=?", (STATE_KEY,)).fetchone()
        previous = json.loads(saved[0]) if saved else {}
        attempts = previous.get("attempts", 0) if previous.get("event_id") == item["event_id"] else 0
        state = dict(
            event_id=item["event_id"], pid=item["pid"], status=status,
            attempts=attempts + int(reserve), detail=detail,
            retry_after=time.time() + RETRY,
        )
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (STATE_KEY, json.dumps(state)))


_IDLE_CONFIG_CACHE: dict = {}


def fresh_plan():
    from module.role_clock import now_naive_shanghai
    from module.role_dispatcher import schedule_plan

    if len(_IDLE_CONFIG_CACHE) > 256:
        _IDLE_CONFIG_CACHE.clear()
    return schedule_plan(now_naive_shanghai(), {}, _IDLE_CONFIG_CACHE)[1]


def exit_current_role(row, still_idle, vision, recover=None, reason=None):
    """仅从已核实的当前角色进入切换账号页，不选择或重新登录任何账号。"""
    page = vision.kind(vision.frame())
    if page in OFFLINE_PAGES:
        return "角色已在登录界面，无需再次退出"
    if page == "other" and recover is not None and recover():
        page = vision.kind(vision.frame())
    if page == "yard":
        vision.open_profile()
    elif page != "profile":
        raise UnsafeIdleAbort("当前不是庭院或角色设置页，未尝试点击未知画面")
    _, uid = vision.wait_profile_identity(
        row["recognized_name"], row.get("manual_name"), row.get("ocr_at_edit")
    )
    if not row.get("uid") or str(uid) != str(row["uid"]):
        raise UnsafeIdleAbort("当前角色编号与上次任务不一致，保留当前登录状态")
    if not still_idle():
        return None
    # 复用现有已验证的切号入口，只走到账号列表，不调用 select_account。
    image = vision.enter_list()
    if vision.kind(image) not in {"list", "login"}:
        raise RuntimeError("未能确认已返回账号登录界面")
    why = reason or "未来 30 分钟内没有后续调度"
    return f"{why}，已退出当前角色；下次任务将自动登录"


def should_stop_game(plan, now):
    due = next_due(plan)
    return due is None or due > now + STOP_GAME_GAP


def stop_game_if_long_idle(plan, now, vision):
    if not should_stop_game(plan, now):
        return False
    try:
        vision.adb("shell", "am", "force-stop", PACKAGE_NAME)
    except Exception as exc:
        from module.logger import logger
        logger.warning("空闲退出 | 关闭游戏进程失败（不影响已退出角色）: %s", exc)
        return False
    try:
        from module.role_store import database
        with database() as db:
            db.execute("DELETE FROM meta WHERE k IN ('emulator_login_account', 'verified_yard_role')")
    except Exception as exc:
        from module.logger import logger
        logger.warning("空闲退出 | 清理登录归属状态失败: %s", exc)
    return True


def _is_unsafe_abort(exc: Exception) -> bool:
    if isinstance(exc, UnsafeIdleAbort):
        return True
    text = str(exc)
    return any(marker in text for marker in _UNSAFE_ABORT_MARKERS)


def perform(event_id, pid):
    from module import role_board as board
    from module import role_vision as vision
    from module.logger import logger, set_file_logger
    from module.role_store import database, device_lock, Issue

    item = None
    try:
        # 识别账号/其他任务持有设备时立即让路，不在锁内排队等半天。
        with device_lock():
            item = candidate(fresh_plan())
            if not item or (item["event_id"], item["pid"]) != (event_id, pid):
                return
            set_file_logger(pid)
            save_state(item, "running", reserve=True)
            board.record(pid, TASK, "空闲退出", "信息", f"{item.get('reason', '未来 30 分钟无任务')}，核对当前角色后退出登录")
            logger.info("空闲退出 | " + item.get("reason", "未来 30 分钟无任务") + "，准备核对角色并退出登录")

            def recheck():
                return still_idle(fresh_plan(), time.time(), item["row"]["account"])

            def recover():
                from script import Script
                from module.role_handoff import return_from_known_page
                owner = Script(config_name=pid)
                return return_from_known_page(owner.config, owner.device)

            detail = exit_current_role(item["row"], recheck, vision, recover, item.get("reason"))
            if detail is None:
                save_state(item, "retry", "检测到新的近期任务，取消退出")
                board.record(pid, TASK, "空闲退出", "信息", "检测到新的近期任务，取消退出，交回调度器")
                return
            with database() as db:
                db.execute("DELETE FROM meta WHERE k='emulator_login_account' AND v=?",
                           (item["row"]["account"],))
                db.execute("DELETE FROM meta WHERE k='verified_yard_role'")
            if stop_game_if_long_idle(fresh_plan(), time.time(), vision):
                detail = f"{detail}（已关闭游戏进程以节省资源）"
            save_state(item, "done", detail)
            board.record(pid, TASK, "空闲退出", "信息", detail)
            logger.info("空闲退出 | " + detail)
    except Issue:
        return
    except Exception as exc:
        if item:
            detail = "退出未完成，保留正常调度：" + board.reason(exc)
            # 安全中止（UID 不一致或未知人工操作画面）绝不强杀游戏进程，防止踢掉正在手玩的玩家。
            if _is_unsafe_abort(exc):
                save_state(item, "retry", detail)
                board.record(pid, TASK, "空闲退出", "提醒", detail)
                logger.warning("空闲退出 | " + detail)
                return
            # 优雅退出失败时也别让游戏一直占着 CPU：下一单在 5 分钟开外就
            # 直接关掉游戏进程（调度器下次有任务会重拉游戏并重新登录）。
            stopped = False
            try:
                stopped = stop_game_if_long_idle(fresh_plan(), time.time(), vision)
            except Exception:
                stopped = False
            if stopped:
                detail = detail + "；下一单在 5 分钟开外，已直接关闭游戏进程以节省资源"
                save_state(item, "done", detail)
                board.record(pid, TASK, "空闲退出", "信息", detail)
                logger.info("空闲退出 | " + detail)
            else:
                save_state(item, "retry", detail)
                board.record(pid, TASK, "空闲退出", "提醒", detail)
                logger.warning("空闲退出 | " + detail)
    finally:
        gc.collect()


def timeout(item):
    from module import role_board as board

    detail = "退出登录等待超时，已释放模拟器，正常任务仍按原计划执行"
    save_state(item, "retry", detail)
    board.record(item["pid"], TASK, "空闲退出", "提醒", detail)


if __name__ == "__main__":
    import sys

    perform(int(sys.argv[1]), sys.argv[2])
