"""Shared weekly share click & navigation helpers for AreaBoss, Secret, and WeeklyTrifles.

Centralizes:
- Weibo-first click handling (works in headless cloud phones without WeChat installed);
- Post-click settle verification so temporary share-poster capture animations (where both
  share bar and jade badge vanish for ~2s before the bar returns without the jade badge)
  are handled accurately;
- ISO-week per-role deduplication via ``module.weekly_share``.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import time
from typing import Optional

from module.base.timer import Timer
from module.logger import logger

try:
    from module.weekly_share import (
        has_shared_this_week,
        mark_shared_this_week,
        resolve_task_pid,
    )
except ImportError:
    _ws_spec = importlib.util.spec_from_file_location(
        "_weekly_share_fallback",
        Path(__file__).resolve().parents[2] / "module" / "weekly_share.py",
    )
    _ws_mod = importlib.util.module_from_spec(_ws_spec)
    sys.modules[_ws_spec.name] = _ws_mod
    _ws_spec.loader.exec_module(_ws_mod)
    has_shared_this_week = _ws_mod.has_shared_this_week
    mark_shared_this_week = _ws_mod.mark_shared_this_week
    resolve_task_pid = _ws_mod.resolve_task_pid

from tasks.GameUi.page import page_area_boss, page_main, page_secret_zones
from tasks.WeeklyTrifles.assets import WeeklyTriflesAssets


def _asset(task, name: str, assets=WeeklyTriflesAssets):
    val = getattr(task, name, None)
    if val is not None:
        return val
    return getattr(assets, name, None)


def _appear_opt(task, asset) -> bool:
    return bool(asset is not None and task.appear(asset))


def click_weekly_share(
    task,
    button,
    *,
    check_badge=None,
    bar_anchor=None,
    assets=WeeklyTriflesAssets,
) -> bool:
    """Click a weekly share target (preferring Weibo) and wait for reward or badge clear.

    When ``check_badge`` is supplied (e.g. ``I_WT_AB_JADE`` or ``I_WT_SE_JADE``), we wait
    for either:
    1. A direct reward popup (``ui_reward_appear_click()``),
    2. The QR share dialog (clicking ``C_WT_WECHAT`` until reward / badge clear), or
    3. The weekly jade badge disappearing once the share bar has settled back (or after the
       share-capture animation finishes).
    """
    qr_asset = _asset(task, "I_WT_QR_CODE", assets)
    qr_click = _asset(task, "C_WT_WECHAT", assets)

    wait_timer = Timer(15).start()
    clicked = False
    clicked_at = 0.0
    saw_bar_hidden = False
    entered_qr = False
    while not wait_timer.reached():
        task.screenshot()
        if task.ui_reward_appear_click():
            logger.info("Get reward directly on share click")
            return True
        if _appear_opt(task, qr_asset):
            entered_qr = True
            break
        if clicked and check_badge is not None:
            badge_visible = bool(task.appear(check_badge))
            anchor_visible = bool(task.appear(bar_anchor)) if bar_anchor is not None else True
            if bar_anchor is not None and not anchor_visible:
                saw_bar_hidden = True
            elapsed = time.monotonic() - clicked_at
            if not badge_visible:
                if bar_anchor is None or anchor_visible or (saw_bar_hidden and elapsed >= 3.5) or elapsed >= 4.0:
                    logger.info("Share weekly badge cleared after click")
                    return True
        if not clicked:
            if button is not None and task.appear_then_click(button, interval=3.5):
                clicked = True
                clicked_at = time.monotonic()
                continue
        elif bar_anchor is not None and task.appear(bar_anchor) and (time.monotonic() - clicked_at) >= 5.0:
            if check_badge is None or task.appear(check_badge):
                if button is not None and task.appear_then_click(button, interval=5.0):
                    clicked_at = time.monotonic()
                    continue

    if not entered_qr:
        if clicked and check_badge is not None and not task.appear(check_badge):
            logger.info("Share weekly badge absent at timeout after click")
            return True
        if clicked and check_badge is None:
            logger.info("Share button clicked without QR popup (may already be obtained)")
            return False
        logger.warning("Wait share reward/QR timeout")
        return False

    logger.info("Click share")
    get_timer = Timer(8).start()
    while not get_timer.reached():
        task.screenshot()
        if task.ui_reward_appear_click():
            logger.info("Get reward")
            return True
        if check_badge is not None and not task.appear(check_badge):
            logger.info("Share weekly badge cleared")
            return True
        if qr_asset is not None and qr_click is not None and task.appear_then_click(qr_asset, qr_click, interval=3.5):
            continue
    logger.warning("Share timeout. The reward may have been obtained")
    return False


def share_area_boss_inline(
    task,
    *,
    pid: str = "",
    force_goto: bool = False,
    assets=WeeklyTriflesAssets,
) -> tuple[bool, str]:
    """Perform AreaBoss weekly share once per ISO week.

    Returns ``(claimed_now, status_text)``.
    - If already recorded in SQLite for this ISO week, returns immediately with 0 clicks.
    - If ``I_WT_AB_JADE`` is already absent (e.g. shared manually earlier this week), marks
      the week done in SQLite so subsequent daily runs skip immediately.
    """
    role_pid = str(pid or "").strip() or resolve_task_pid(task)
    if role_pid and has_shared_this_week(role_pid, "area_boss"):
        logger.info(f"地鬼每周分享：本周已记录完成 ({role_pid})，跳过")
        return False, "地鬼本周已分享(跳过)"

    i_day_battle = _asset(task, "I_WT_DAY_BATTLE", assets)
    i_no_day = _asset(task, "I_WT_NO_DAY", assets)
    i_share_ab = _asset(task, "I_WT_SHARE_AB", assets)
    i_ab_jade = _asset(task, "I_WT_AB_JADE", assets)
    i_ab_weibo = _asset(task, "I_WT_AB_WEIBO", assets)
    i_ab_wechat = _asset(task, "I_WT_AB_WECHAT", assets)
    c_ab_click = _asset(task, "C_WT_AB_CLICK", assets)

    def back_boss():
        back_timer = Timer(20).start()
        while not back_timer.reached():
            task.screenshot()
            if _appear_opt(task, i_day_battle) or _appear_opt(task, getattr(task, "I_CHECK_EXPLORATION", None)):
                logger.info("Back to boss")
                return
            if task.appear_then_click(task.I_UI_BACK_RED, interval=1):
                continue
            if task.appear_then_click(task.I_UI_BACK_BLUE, interval=1):
                continue
            if task.appear_then_click(task.I_UI_BACK_YELLOW, interval=1):
                continue
        logger.warning("Back to boss timeout, fallback to page_main")
        task.goto_page(page_main)

    logger.hr("Share area boss")
    if force_goto:
        task.goto_page(page_area_boss)

    not_battled = False
    opened_day_list = False
    entered_share = False
    enter_timer = Timer(25).start()
    while not enter_timer.reached():
        task.screenshot()
        if _appear_opt(task, i_ab_weibo) or _appear_opt(task, i_ab_wechat):
            entered_share = True
            break
        if _appear_opt(task, i_no_day):
            not_battled = True
            break
        if i_share_ab is not None and task.appear_then_click(i_share_ab, interval=1.5):
            continue
        if not opened_day_list:
            if i_day_battle is not None and task.appear_then_click(i_day_battle, interval=2):
                opened_day_list = True
                continue
        else:
            if i_day_battle is not None and task.appear_then_click(i_day_battle, interval=5):
                continue
            if c_ab_click is not None and task.click(c_ab_click, interval=2.5):
                continue

    if not_battled:
        back_boss()
        return False, "地鬼今日未打"
    if not entered_share:
        logger.warning("Enter share area boss timeout")
        back_boss()
        return False, "地鬼超时"

    time.sleep(1.0)
    task.screenshot()
    if not _appear_opt(task, i_ab_jade):
        logger.warning("This week area boss share has been obtained")
        if role_pid:
            mark_shared_this_week(role_pid, "area_boss", detail="badge_absent")
        back_boss()
        return False, "地鬼本周已领"

    share_btn = i_ab_weibo if _appear_opt(task, i_ab_weibo) else i_ab_wechat
    got = click_weekly_share(
        task,
        share_btn,
        check_badge=i_ab_jade,
        bar_anchor=share_btn,
        assets=assets,
    )
    if got and role_pid:
        mark_shared_this_week(role_pid, "area_boss", detail="claimed")
    back_boss()
    return (True, "地鬼已领") if got else (False, "地鬼未弹奖")


def share_secret_inline(
    task,
    *,
    pid: str = "",
    already_inside: bool = False,
    exit_to_main: bool = True,
    assets=WeeklyTriflesAssets,
) -> tuple[bool, str]:
    """Perform Secret weekly share once per ISO week ONLY when Secret is cleared.

    When ``already_inside=True`` (called directly from ``Secret`` right after confirming full
    clear), skips navigating to ``page_secret_zones`` and clicking ``进入``.
    Returns ``(claimed_now, status_text)``.
    """
    role_pid = str(pid or "").strip() or resolve_task_pid(task)
    if role_pid and has_shared_this_week(role_pid, "secret"):
        logger.info(f"秘闻每周分享：本周已记录完成 ({role_pid})，跳过")
        return False, "秘闻本周已分享(跳过)"

    i_enter_se = _asset(task, "I_WT_ENTER_SE", assets)
    i_se_share = _asset(task, "I_WT_SE_SHARE", assets)
    i_se_weibo = _asset(task, "I_WT_SE_WEIBO", assets)
    i_se_wechat = _asset(task, "I_WT_SE_WECHAT", assets)
    i_se_jade = _asset(task, "I_WT_SE_JADE", assets)
    i_se_rank = _asset(task, "I_WT_SE_RANK", assets)

    def _finish_exit(result: tuple[bool, str]) -> tuple[bool, str]:
        if exit_to_main:
            task.goto_page(page_main)
        else:
            # Return cleanly from share popup to the Secret Zone screen (or outer list)
            close_deadline = time.monotonic() + 12.0
            while time.monotonic() < close_deadline:
                task.screenshot()
                if _appear_opt(task, i_se_share) or _appear_opt(task, i_se_rank) or _appear_opt(task, getattr(task, "I_SE_FIRE", None)):
                    break
                if task.appear_then_click(task.I_UI_BACK_BLUE, interval=1.5):
                    continue
                if task.appear_then_click(task.I_UI_BACK_RED, interval=1.5):
                    continue
                if task.appear_then_click(task.I_UI_BACK_YELLOW, interval=1.5):
                    break
                time.sleep(0.5)
        return result

    logger.hr("Share secret")
    if not already_inside:
        task.goto_page(page_secret_zones)

    valid = False
    entered_popup = False
    enter_clicks = 0
    inside_no_share_timer: Optional[Timer] = None
    enter_timer = Timer(25).start()
    while not enter_timer.reached():
        task.screenshot()
        if _appear_opt(task, i_se_weibo) or _appear_opt(task, i_se_wechat):
            anchor = i_se_weibo if _appear_opt(task, i_se_weibo) else i_se_wechat
            task.wait_until_stable(anchor, skip_first_screenshot=True)
            entered_popup = True
            break
        if not already_inside:
            # 最多点 2 次「进入」（周一首次可能先关横幅），避免与「挑战」重叠误开战
            if enter_clicks < 2 and not _appear_opt(task, getattr(task, "I_UI_BACK_RED", None)) and not _appear_opt(task, i_se_rank):
                if i_enter_se is not None and task.appear_then_click(i_enter_se, interval=3.5):
                    enter_clicks += 1
                    continue
        if i_se_share is not None and task.appear_then_click(i_se_share, interval=5):
            valid = True
            inside_no_share_timer = None
            continue
        if _appear_opt(task, i_se_rank) and (not valid):
            # 出现排行但未出现分享 -> 本周未通关，绝不分享
            if i_se_share is not None:
                task.wait_until_stable(i_se_share, skip_first_screenshot=True)
                if task.appear(i_se_share):
                    continue
            logger.warning("Secret zone not cleared this week, skip share")
            return _finish_exit((False, "秘闻未打"))
        if (already_inside or (enter_clicks > 0 and (_appear_opt(task, getattr(task, "I_UI_BACK_RED", None)) or enter_clicks >= 2))) and not valid:
            if inside_no_share_timer is None:
                inside_no_share_timer = Timer(8).start()
            elif inside_no_share_timer.reached():
                logger.warning("No secret share button found in current UI, exiting safely")
                return _finish_exit((False, "秘闻暂无分享入口"))

    if not entered_popup:
        logger.warning("Enter share secret timeout")
        return _finish_exit((False, "秘闻超时"))

    logger.info("Enter secret share popup")
    time.sleep(0.6)
    task.screenshot()
    if not _appear_opt(task, i_se_jade):
        logger.warning("This week secret share has been obtained")
        if role_pid:
            mark_shared_this_week(role_pid, "secret", detail="badge_absent")
        return _finish_exit((False, "秘闻本周已领"))

    share_btn = i_se_weibo if _appear_opt(task, i_se_weibo) else i_se_wechat
    got = click_weekly_share(
        task,
        share_btn,
        check_badge=i_se_jade,
        bar_anchor=share_btn,
        assets=assets,
    )
    if got and role_pid:
        mark_shared_this_week(role_pid, "secret", detail="claimed")
    return _finish_exit((True, "秘闻已领") if got else (False, "秘闻未弹奖"))
