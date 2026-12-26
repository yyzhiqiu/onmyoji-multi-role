from tasks.DailyTrifles.assets import DailyTriflesAssets
from tasks.GameUi.page import Page, page_mall
from tasks.GlobalGame.assets import GlobalGameAssets


def _retry_leave_gift_room(task) -> bool:
    """领完每日礼包退出时偶发首下返回被过场吞掉，3 秒后自动补点避免白等 15 秒惩罚。"""
    if task.appear(DailyTriflesAssets.I_GIFT_RECOMMEND):
        return bool(task.appear_then_click(GlobalGameAssets.I_UI_BACK_YELLOW, interval=3.0))
    return False


# 商店礼包屋页面
page_store_gift_room = Page(DailyTriflesAssets.I_GIFT_RECOMMEND)
page_store_gift_room.connect(
    page_mall,
    GlobalGameAssets.I_UI_BACK_YELLOW,
    key="page_store_gift_room->page_mall",
    while_waiting=_retry_leave_gift_room,
)
page_mall.connect(page_store_gift_room, DailyTriflesAssets.I_ROOM_GIFT, key="page_mall->page_store_gift_room")
