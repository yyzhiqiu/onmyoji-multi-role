import time

from tasks.DailyTrifles.assets import DailyTriflesAssets
from tasks.GameUi.page import Page, page_mall
from tasks.GlobalGame.assets import GlobalGameAssets

GIFT_ROOM_LEAVE_RETRY_DELAY = 4.0


def _leave_gift_room(task) -> bool:
    """点击礼包屋返回键并记录补点冷静期，避免等待期间间隔计时器重置导致 0.5 秒双点返回。"""
    if not task.appear_then_click(GlobalGameAssets.I_UI_BACK_YELLOW, interval=0.8):
        return False
    try:
        task._gift_room_leave_retry_at = time.monotonic() + GIFT_ROOM_LEAVE_RETRY_DELAY
    except Exception:
        pass
    return True


def _retry_leave_gift_room(task) -> bool:
    """领完每日礼包退出时偶发首下返回被过场吞掉；至少等待 4 秒后若仍在礼包屋才补点一次，
    避免与首下返回相隔不足 1 秒连点两下越过商店直接退回庭院。"""
    now = time.monotonic()
    retry_at = getattr(task, "_gift_room_leave_retry_at", None)
    if retry_at is None:
        try:
            task._gift_room_leave_retry_at = now + GIFT_ROOM_LEAVE_RETRY_DELAY
        except Exception:
            pass
        return False
    if now < retry_at:
        return False
    if task.appear(DailyTriflesAssets.I_GIFT_RECOMMEND):
        clicked = bool(task.appear_then_click(GlobalGameAssets.I_UI_BACK_YELLOW, interval=0.8))
        if clicked:
            try:
                task._gift_room_leave_retry_at = now + GIFT_ROOM_LEAVE_RETRY_DELAY
            except Exception:
                pass
        return clicked
    return False


# 商店礼包屋页面
page_store_gift_room = Page(DailyTriflesAssets.I_GIFT_RECOMMEND)
page_store_gift_room.connect(
    page_mall,
    _leave_gift_room,
    key="page_store_gift_room->page_mall",
    while_waiting=_retry_leave_gift_room,
)
page_mall.connect(page_store_gift_room, DailyTriflesAssets.I_ROOM_GIFT, key="page_mall->page_store_gift_room")
