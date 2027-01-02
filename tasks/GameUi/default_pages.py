from __future__ import annotations

from tasks.ActivityShikigami.assets import ActivityShikigamiAssets
from tasks.Component.Costume.config import MainType
from tasks.Component.GeneralInvite.assets import GeneralInviteAssets
from tasks.Component.SwitchAccount.assets import SwitchAccountAssets
from tasks.Exploration.assets import ExplorationAssets
from tasks.GameUi.action import conditional_action, sequence
from typing import Union

"""GameUi 全局页面定义。"""

import random

from module.atom.click import RuleClick
from tasks.Component.GeneralBattle.assets import GeneralBattleAssets
from tasks.GlobalGame.assets import GlobalGameAssets
from tasks.GameUi.assets import GameUiAssets
from module.atom.image import RuleImage
from tasks.Component.ReplaceShikigami.assets import ReplaceShikigamiAssets
from tasks.GameUi.matcher import any_of, all_of, not_
from tasks.GameUi.courtyard_hud import courtyard_actions, courtyard_controls, town_landmarks
from tasks.GameUi.page_definition import Page
from tasks.Hunt.assets import HuntAssets
from tasks.KekkaiUtilize.assets import KekkaiUtilizeAssets
from tasks.Restart.assets import RestartAssets
from tasks.RyouToppa.assets import RyouToppaAssets
from tasks.WeeklyTrifles.assets import WeeklyTriflesAssets


def random_click(
    low: int | None = None,
    high: int | None = None,
    ltrb: tuple = (True, False, True, False),
) -> Union[RuleClick | list[RuleClick]]:
    """从常用结算点击区域中随机选择安全点击点。

    Args:
        low: 当需要返回点击序列时，序列长度的最小值。
        high: 当需要返回点击序列时，序列长度的最大值。
        ltrb: 允许参与随机的区域开关，依次对应左、上、右、下区域。

    Returns:
        单个 `RuleClick`，或一个由多个 `RuleClick` 组成的列表。
    """

    click_area_list = [GeneralBattleAssets.C_RANDOM_LEFT, GeneralBattleAssets.C_RANDOM_TOP,
                       GeneralBattleAssets.C_RANDOM_RIGHT, GeneralBattleAssets.C_RANDOM_BOTTOM]
    click = random.choice([item for item, enabled in zip(click_area_list, ltrb) if enabled])
    click.name = "SAFE_RANDOM_CLICK"
    if low is None or high is None:
        return click
    return [click for _ in range(random.randint(low, high))]


def click_courtyard_sign(task, sign) -> bool:
    if task.config.global_game.costume_config.costume_main_type == MainType.COSTUME_MAIN:
        # 庭院镜头会缩放探索灯笼和町中木牌，始终沿用各自资源的阈值及命中位置。
        return task.appear_then_click_multi_scale(sign, interval=0.8, scales=[0.9, 1.0])
    return task.appear_then_click(sign, interval=0.8)


def open_exploration(task) -> bool:
    return click_courtyard_sign(task, task.I_MAIN_GOTO_EXPLORATION)


def open_town(task) -> bool:
    return click_courtyard_sign(task, GameUiAssets.I_MAIN_GOTO_TOWN)


def enter_realworld_if_prompted(task) -> bool:
    # 同一町中入口可能直达现世地图，也可能先出现现世／彼世选择页。
    if task.appear(GameUiAssets.I_CHECK_DEMON_ENCOUNTER_2):
        return task.appear_then_click(GameUiAssets.I_DEMON_ENCOUNTER_REALWORLD_GOTO, interval=6)
    if not task.appear(ActivityShikigamiAssets.I_SKIP_BUTTON):
        return False
    # 只跳过首次进入时的彼世介绍，避免在其他对白或玩法中点击跳过。
    from module.ocr.models import get_ocr_model
    from module.ocr.vision_ocr import prepare_bgr_crop
    crop = prepare_bgr_crop(task.device.image, (742, 410, 1059, 495), color='rgb')
    if crop is None:
        return False
    words = get_ocr_model().detect_and_ocr(crop)
    if any(w.score >= .85 and w.ocr_text.strip() == '开启「彼世逢魔」' for w in words):
        return task.appear_then_click(ActivityShikigamiAssets.I_SKIP_BUTTON, interval=6)
    return False


def leave_realworld_if_prompted(task) -> bool:
    if task.appear(GameUiAssets.I_CHECK_DEMON_ENCOUNTER_2):
        return task.appear_then_click(GlobalGameAssets.I_UI_BACK_YELLOW, interval=6)
    if not (task.appear(GameUiAssets.I_CHECK_DEMON_ENCOUNTER_REALWORLD)
            and task.appear(GlobalGameAssets.I_UI_CONFIRM_SAMLL)):
        return False
    # 只确认当前导航操作触发的退出弹窗，不能把购买等其他确认按钮当成退出。
    from module.ocr.models import get_ocr_model
    from module.ocr.vision_ocr import prepare_bgr_crop
    from module.logger import logger
    crop = prepare_bgr_crop(task.device.image, (480, 299, 809, 338), color='rgb')
    if crop is None:
        return False
    text, score = get_ocr_model().ocr_single_line(crop)
    text = text.replace(' ', '').strip('？?')
    if score < .90 or text != '确认退出集结场景吗':
        return False
    logger.info('已核实退出集结场景提示，确认返回町中')
    return task.appear_then_click(GlobalGameAssets.I_UI_CONFIRM_SAMLL, interval=6)


def open_courtyard_scroll_entry(task, target, label: str, sibling_checks=()) -> bool:
    import time

    def toolbar_open():
        if not task.appear(target):
            return False
        if sibling_checks and not any(task.appear(s) for s in sibling_checks):
            return False
        return True

    def target_center():
        x, y, w, h = target.roi_front
        return x + w // 2, y + h // 2

    opened_now = False
    if not toolbar_open():
        if not task.appear_then_click(GameUiAssets.I_MAIN_SCROLL_CLOSE, interval=8):
            return False
        opened_now = True
        # 展开动画期间仍可能匹配到旧的收起图标。再次点击会把刚打开的卷轴合上。
        end = time.monotonic() + 11
        while time.monotonic() < end:
            task.screenshot()
            if toolbar_open():
                break
        else:
            return False
    time.sleep(1.0 if opened_now else 0.8)
    task.screenshot()
    if not toolbar_open():
        return False
    cx, cy = target_center()
    if opened_now:
        # 软渲染环境下卷轴展开可能仍在滑动，确认按钮位置稳定后再点击，避免点击落空。
        for _ in range(3):
            time.sleep(0.35)
            task.screenshot()
            if not toolbar_open():
                return False
            nx, ny = target_center()
            if abs(nx - cx) <= 6 and abs(ny - cy) <= 6:
                cx, cy = nx, ny
                break
            cx, cy = nx, ny
    task.device.click(x=cx, y=cy, control_name=label)
    try:
        task._courtyard_scroll_retry_at = time.monotonic() + 14.0
    except Exception:
        pass
    return True


def retry_courtyard_scroll_entry_if_stalled(task, target, label: str, sibling_checks=()) -> bool:
    """导航等待期间若 14 秒后仍停留在已展开的庭院卷轴，补点一次目标入口，避免 35 秒干等超时。"""
    import time

    if time.monotonic() < getattr(task, '_courtyard_scroll_retry_at', 0.0):
        return False
    if not task.appear(target):
        return False
    if sibling_checks and not any(task.appear(s) for s in sibling_checks):
        return False
    x, y, w, h = target.roi_front
    task.device.click(x=x + w // 2, y=y + h // 2, control_name=label)
    try:
        task._courtyard_scroll_retry_at = time.monotonic() + 14.0
    except Exception:
        pass
    return True


_GUILD_SCROLL_SIBLINGS = (
    GameUiAssets.I_MAIN_GOTO_TEAM,
    GameUiAssets.I_MAIN_GOTO_COLLECTION,
    GameUiAssets.I_MAIN_GOTO_MALL,
)


def open_guild(task) -> bool:
    return open_courtyard_scroll_entry(
        task,
        GameUiAssets.I_MAIN_GOTO_GUILD,
        '打开庭院卷轴中的阴阳寮',
        _GUILD_SCROLL_SIBLINGS,
    )


def retry_open_guild_if_stalled(task) -> bool:
    return retry_courtyard_scroll_entry_if_stalled(
        task,
        GameUiAssets.I_MAIN_GOTO_GUILD,
        '重试打开庭院卷轴中的阴阳寮',
        _GUILD_SCROLL_SIBLINGS,
    )


def open_team(task) -> bool:
    return open_courtyard_scroll_entry(
        task,
        GameUiAssets.I_MAIN_GOTO_TEAM,
        '打开庭院卷轴中的组队',
    )


def retry_open_team_if_stalled(task) -> bool:
    return retry_courtyard_scroll_entry_if_stalled(
        task,
        GameUiAssets.I_MAIN_GOTO_TEAM,
        '重试打开庭院卷轴中的组队',
    )


def open_collection(task) -> bool:
    return open_courtyard_scroll_entry(
        task,
        GameUiAssets.I_MAIN_GOTO_COLLECTION,
        '打开庭院卷轴中的图鉴',
    )


def open_mall(task) -> bool:
    return open_courtyard_scroll_entry(
        task,
        GameUiAssets.I_MAIN_GOTO_MALL,
        '打开庭院卷轴中的商店',
    )


def open_travel(task) -> bool:
    return open_courtyard_scroll_entry(
        task,
        GameUiAssets.I_MAIN_GOTO_TRAVEL,
        '打开庭院卷轴中的游历',
    )


def handle_login_page(task) -> bool:
    from tasks.Restart.login import LoginHandler
    return LoginHandler(config=task.config, device=task.device).app_handle_login()


# 登录页。
page_login = Page(SwitchAccountAssets.I_CHECK_LOGIN_FORM, category="global")
page_login.add_enter_success_hooks(handle_login_page)

# 庭院主页(此处通过提高阈值来处理部分探索章节会识别成原始庭院的问题, 后续有其他更好方法需改善)
page_main = Page(all_of(not_(town_landmarks), any_of(GameUiAssets.I_CHECK_MAIN, courtyard_controls)), category="global")
page_main.add_enter_success_hooks(
    GameUiAssets.I_AD_CLOSE_RED, GlobalGameAssets.I_UI_BACK_RED, GlobalGameAssets.I_UI_CANCEL_SAMLL,
    conditional_action(RestartAssets.I_LOGIN_COURTYARD, RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA),
)

def dismiss_courtyard_actions(task) -> bool:
    """收起误点庭院人物弹出的菱形菜单（闲庭模式/观察/切换角色/姿度配饰）。
    浮层出现时庭院背景会被压暗且底部卷轴可能已处于展开态，不能依赖 I_MAIN_SCROLL_CLOSE
    模板匹配；点击左上空白天空区 (250, 200)（远离头像/加成/人物/菜单/底部栏）可一次安全收起。"""
    if not courtyard_actions(task):
        return False
    task.device.click(x=250, y=200, control_name='收起庭院人物操作菜单')
    return True


# 误点庭院人物会出现“切换角色/闲庭模式”菱形浮层。点击左上空白天空区安全收起。
page_courtyard_actions = Page(courtyard_actions, category="global", priority=85)
page_courtyard_actions.connect(page_main, dismiss_courtyard_actions,
                               key="page_courtyard_actions->page_main", arrival_timeout=35.0)

# 首次进入町中会提示如何修改画面设置。只处理已核对的说明正文和继续提示。
town_settings_text = RuleImage((454, 290, 405, 93), (440, 277, 437, 121), "Template matching", .90,
                              "./tasks/GameUi/page/town_settings_text.png")
town_settings_continue = RuleImage((537, 458, 206, 38), (525, 447, 230, 60), "Template matching", .85,
                                  "./tasks/GameUi/page/town_settings_continue.png")
page_town_settings_hint = Page(all_of(town_settings_text, town_settings_continue), category="global", priority=90)
page_town_settings_hint.connect(page_main, town_settings_continue, key="page_town_settings_hint->page_main",
                                arrival_timeout=35.0)

# 庭院区域页面。
page_main_or_courtyard = any_of(GameUiAssets.I_CHECK_MAIN, courtyard_controls)

def _dismiss_expansion_modal_hook(ui) -> bool:
    dismiss = getattr(ui, "_dismiss_optional_expansion_modal", None)
    return bool(dismiss()) if callable(dismiss) else False


page_shikigami_records = Page(GameUiAssets.I_CHECK_RECORDS, category="global")
page_shikigami_records.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                                  action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_shikigami_records.add_enter_success_hooks(
    _dismiss_expansion_modal_hook,
    GlobalGameAssets.I_UI_CANCEL_SAMLL,
)
page_shikigami_records.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_shikigami_records->page_main")
page_main.connect(page_shikigami_records, GameUiAssets.I_MAIN_GOTO_SHIKIGAMI_RECORDS, key="page_main->page_shikigami_records")

page_onmyodo = Page(GameUiAssets.I_CHECK_ONMYODO, category="global")
page_onmyodo.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                        action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_onmyodo.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_onmyodo->page_main")
page_main.connect(page_onmyodo, GameUiAssets.I_MAIN_GOTO_ONMYODO, key="page_main->page_onmyodo")

page_friends = Page(GameUiAssets.I_CHECK_FRIENDS, category="global")
page_friends.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                        action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_friends.connect(page_main, GlobalGameAssets.I_UI_BACK_RED, key="page_friends->page_main")
page_friends.add_leave_failure_hooks(GlobalGameAssets.I_UI_BACK_RED)
page_main.connect(page_friends, GameUiAssets.I_MAIN_GOTO_FRIENDS, key="page_main->page_friends")

page_daily = Page(GameUiAssets.I_CHECK_DAILY, category="global")
page_daily.add_enter_failure_hooks(
    conditional_action(condition=page_main_or_courtyard, action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA),
    conditional_action(condition=lambda task: not page_main_or_courtyard.evaluate(task),
                       action=lambda task: task.ui_click(click=random_click(ltrb=(False, False, False, True)),
                                                         stop=GlobalGameAssets.I_UI_BACK_YELLOW,
                                                         timeout=15)))
page_daily.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_daily->page_main")
page_main.connect(page_daily, GameUiAssets.I_MAIN_GOTO_DAILY, key="page_main->page_daily")

page_mall = Page(any_of(GameUiAssets.I_CHECK_MALL, GameUiAssets.I_CHECK_MALL_PURPLE), category="global")
page_mall.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                     action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_mall.add_enter_success_hooks(GameUiAssets.I_AD_CLOSE_RED, GlobalGameAssets.I_UI_BACK_RED, GlobalGameAssets.I_UI_CANCEL_SAMLL)
page_mall.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_mall->page_main")

page_mall_recommend = Page(GameUiAssets.I_CHECK_MALL_RECOMMEND, category="global")
page_mall_recommend.add_enter_success_hooks(GameUiAssets.I_AD_CLOSE_RED, GlobalGameAssets.I_UI_BACK_RED,
                                            GlobalGameAssets.I_UI_CANCEL_SAMLL)
page_mall_recommend.connect(page_mall, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_mall_recommend->page_mall")
page_main.connect(page_mall_recommend, open_mall, key="page_main->page_mall_recommend", arrival_timeout=35.0)

page_guild = Page(GameUiAssets.I_CHECK_GUILD, category="global")
page_guild.add_enter_success_hooks(KekkaiUtilizeAssets.I_PLANT_TREE_CLOSE)
page_guild.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_guild->page_main", arrival_timeout=35.0)
page_main.connect(page_guild, open_guild, key="page_main->page_guild", arrival_timeout=35.0,
                  while_waiting=retry_open_guild_if_stalled)

# 自己的结界、自己的育成页，以及好友的结界共用部分图标。各自用独立标志确认。
my_foster_title = RuleImage(roi_front=(1068,48,30,100), roi_back=(1053,20,61,145),
                            threshold=0.85, method="Template matching",
                            file="./tasks/KekkaiUtilize/utilize/my_foster_title.png")
friend_foster_list = any_of(KekkaiUtilizeAssets.I_UTILIZE_FRIEND_GROUP, KekkaiUtilizeAssets.I_UTILIZE_ZONES_GROUP,
                            KekkaiUtilizeAssets.I_U_ENTER_REALM)
# 自家神社与返回键用于识别外景；育成木牌随镜头缩放，只用于定位点击。
page_own_realm = Page(all_of(KekkaiUtilizeAssets.I_REALM_SHIN, GlobalGameAssets.I_UI_BACK_YELLOW),
                      category="global", priority=80)
page_own_growth = Page(all_of(my_foster_title, ReplaceShikigamiAssets.I_RS_RECORDS_SHIKI, not_(friend_foster_list)),
                       category="global", priority=80)
def friend_realm_title(task) -> bool:
    from module.ocr.models import get_ocr_model
    from module.ocr.vision_ocr import prepare_bgr_crop
    title = prepare_bgr_crop(task.device.image, (450, 12, 835, 59), color='rgb')
    if title is None:
        return False
    text, score = get_ocr_model().ocr_single_line(title)
    return score >= .72 and '的结界' in text


def enter_realm_growth(task) -> bool:
    return task.appear_then_click_multi_scale(KekkaiUtilizeAssets.I_SHI_GROWN, interval=.8)


def close_friend_list(task) -> bool:
    if not friend_foster_list.evaluate(task):
        return False
    task.device.click(x=65, y=394, control_name='收起寄养好友列表')
    return True


# 好友结界也有“式神育成”。顶部的“某某的结界”和返回按钮区分外景与育成页。
# 外景靠返回钮和“某某的结界”标题确认；不同皮肤的育成入口图案只影响进入，不影响退出。
page_friend_realm = Page(all_of(GlobalGameAssets.I_UI_BACK_YELLOW, not_(KekkaiUtilizeAssets.I_REALM_SHIN),
                                friend_realm_title), category="global", priority=75)
page_friend_growth = Page(all_of(ReplaceShikigamiAssets.I_RS_RECORDS_SHIKI, GlobalGameAssets.I_UI_BACK_BLUE,
                                 not_(my_foster_title), not_(friend_foster_list),
                                 any_of(KekkaiUtilizeAssets.I_CHECK_FRIEND_REALM_1,
                                        KekkaiUtilizeAssets.I_CHECK_FRIEND_REALM_3, friend_realm_title)),
                          category="global", priority=75)
page_foster_list = Page(all_of(ReplaceShikigamiAssets.I_RS_RECORDS_SHIKI, friend_foster_list),
                        category="global", priority=75)
page_friend_realm.connect(page_friend_growth, enter_realm_growth, arrival_timeout=35)
page_friend_growth.connect(page_friend_realm, GlobalGameAssets.I_UI_BACK_BLUE, arrival_timeout=35)
page_friend_realm.connect(page_own_realm, GlobalGameAssets.I_UI_BACK_YELLOW, arrival_timeout=35)
page_foster_list.connect(page_own_growth, close_friend_list, arrival_timeout=35)

page_guild.connect(page_own_realm, KekkaiUtilizeAssets.I_GUILD_REALM, arrival_timeout=35)
page_own_realm.connect(page_guild, GlobalGameAssets.I_UI_BACK_YELLOW, arrival_timeout=35)
page_own_realm.connect(page_own_growth, enter_realm_growth, arrival_timeout=35)
page_own_growth.connect(page_own_realm, GlobalGameAssets.I_UI_BACK_BLUE, arrival_timeout=35)

# 摸鱼行动页面。
page_touch_fish = Page(WeeklyTriflesAssets.I_CHECK_TOUCH_FISH, category="global")
page_guild.connect(
    page_touch_fish,
    WeeklyTriflesAssets.I_GUILD_GOTO_TF,
    key="page_guild->page_touch_fish",
)
page_touch_fish.connect(
    page_main,
    WeeklyTriflesAssets.I_WT_TF_GOTO_MAIN,
    key="page_touch_fish->page_main",
)

page_shirin = Page(GameUiAssets.I_CHECK_SHRIN, category="global")
page_guild.connect(page_shirin, GameUiAssets.I_GUILD_TO_SHRIN, key="page_guild->page_shirin")
page_shirin.connect(page_guild, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_shirin->page_guild")

page_team = Page(GameUiAssets.I_CHECK_TEAM, category="global")
page_team.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                     action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_team.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_team->page_main")
page_main.connect(page_team, open_team, key="page_main->page_team", arrival_timeout=35.0,
                  while_waiting=retry_open_team_if_stalled)

page_collection = Page(GameUiAssets.I_CHECK_COLLECTION, category="global")
page_collection.add_enter_success_hooks(GlobalGameAssets.I_UI_CANCEL_SAMLL)
page_collection.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                           action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_collection.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_collection->page_main")
page_main.connect(page_collection, open_collection, key="page_main->page_collection", arrival_timeout=35.0)

page_travel = Page(GameUiAssets.I_CHECK_TRAVEL, category="global")
page_travel.add_enter_failure_hooks(conditional_action(condition=page_main_or_courtyard,
                                                       action=RestartAssets.C_LOGIN_SCROLL_CLOSE_AREA))
page_travel.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_travel->page_main")
page_main.connect(page_travel, open_travel, key="page_main->page_travel", arrival_timeout=35.0)

# 活动列表页。
page_act_list = Page(GameUiAssets.I_CHECK_ACT_LIST, category="global", priority=25)
page_act_list.add_enter_success_hooks(GameUiAssets.I_PAPER_DOLL_CLOSE)
page_main.connect(page_act_list, GameUiAssets.I_ACT_LIST_EXPAND, key="page_main->page_act_list")
page_act_list.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_act_list->page_main")

# 召唤页（兼容带皮肤召唤屋与联动活动召唤屋：模板匹配优先，OCR 兜底识别/进入/退出）。
def _ocr_summon_tokens(task, roi=None):
    try:
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import prepare_bgr_crop
        from tasks.RichMan.shrine_logic import extract_shrine_tokens

        img = getattr(getattr(task, "device", None), "image", None)
        if img is None:
            return []
        crop = prepare_bgr_crop(img, roi=roi, color="rgb")
        if crop is None:
            return []
        ox, oy = (float(roi[0]), float(roi[1])) if roi is not None else (0.0, 0.0)
        words = get_ocr_model().detect_and_ocr(crop) or []
        return extract_shrine_tokens(words, min_score=0.5, offset=(ox, oy))
    except Exception:
        return []


def check_summon_page(task) -> bool:
    if task.appear(GameUiAssets.I_CHECK_SUMMON):
        return True
    # Only run lightweight OCR fallback when not clearly in courtyard (saves OCR latency on every other page)
    if task.appear(GameUiAssets.I_CHECK_MAIN):
        return False
    from tasks.RichMan.shrine_logic import is_summon_room_tokens

    # Check bottom summon bar + top-left title + right-side shrine/store area
    tokens = _ocr_summon_tokens(task, roi=(0, 625, 1280, 720))
    if is_summon_room_tokens(tokens):
        return True
    top_tokens = _ocr_summon_tokens(task, roi=(0, 0, 320, 95))
    if any("召唤" in t.text for t in top_tokens):
        full_tokens = top_tokens + tokens + _ocr_summon_tokens(task, roi=(700, 110, 1280, 720))
        return is_summon_room_tokens(full_tokens)
    return False


def open_summon(task) -> bool:
    if click_courtyard_sign(task, GameUiAssets.I_MAIN_GOTO_SUMMON):
        return True
    from tasks.RichMan.shrine_logic import find_yard_summon_lantern

    tokens = _ocr_summon_tokens(task, roi=(580, 80, 1240, 470))
    pt = find_yard_summon_lantern(tokens)
    if pt is not None:
        task.device.click(x=pt[0], y=pt[1], control_name="yard_ocr_summon")
        return True
    return False


def exit_summon(task) -> bool:
    if task.appear_then_click(GlobalGameAssets.I_UI_BACK_YELLOW, interval=1.5):
        return True
    if task.appear_then_click(GlobalGameAssets.I_UI_BACK_BLUE, interval=1.5):
        return True
    if task.appear_then_click(GameUiAssets.I_SUMMON_GOTO_MAIN, interval=1.5):
        return True
    # Skinned summon rooms may replace the top-left back arrow art while keeping its position
    task.device.click(x=50, y=42, control_name="summon_back_fallback")
    return True


page_summon = Page(any_of(GameUiAssets.I_CHECK_SUMMON, check_summon_page), category="global")
page_summon.connect(page_main, exit_summon, key="page_summon->page_main")
page_main.connect(page_summon, open_summon, key="page_main->page_summon", arrival_timeout=25.0)

# 町中主页。
page_town = Page(town_landmarks, category="global")
# 从町中返回庭院需要重新加载场景，慢速设备可能超过默认等待时间。
page_town.connect(page_main, GameUiAssets.I_TOWN_GOTO_MAIN, key="page_town->page_main", arrival_timeout=50.0)
page_main.connect(page_town, open_town, key="page_main->page_town")

# 町中区域页面。
page_entertainment = Page(GameUiAssets.I_CHECK_ENTERTAINMENT, category="global")
page_town.connect(
    page_entertainment,
    GameUiAssets.I_TOWN_GOTO_ENTERTAINMENT,
    key="page_town->page_entertainment",
)
page_entertainment.connect(
    page_town,
    GlobalGameAssets.I_UI_BACK_YELLOW,
    key="page_entertainment->page_town",
)

page_duel = Page(GameUiAssets.I_CHECK_DUEL, category="global")
page_duel.connect(page_town, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_duel->page_town")
page_town.connect(page_duel, GameUiAssets.I_TOWN_GOTO_DUEL, key="page_town->page_duel")

page_demon_encounter = Page(GameUiAssets.I_CHECK_DEMON_ENCOUNTER_2, category="global")
page_demon_encounter.connect(page_town, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_demon_encounter->page_town")
page_town.connect(page_demon_encounter, GameUiAssets.I_TOWN_GOTO_DEMON_ENCOUNTER, key="page_town->page_demon_encounter")

# 现世逢魔页面。
page_demon_encounter_realworld = Page(GameUiAssets.I_CHECK_DEMON_ENCOUNTER_REALWORLD, category="global")
page_demon_encounter_realworld.connect(page_demon_encounter, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_demon_encounter_realworld->page_demon_encounter")
page_demon_encounter.connect(page_demon_encounter_realworld, GameUiAssets.I_DEMON_ENCOUNTER_REALWORLD_GOTO, key="page_demon_encounter->page_demon_encounter_realworld")
# 当前客户端可从町中直接进入现世逢魔，地图返回键回到同一町中。
page_town.connect(page_demon_encounter_realworld, GameUiAssets.I_TOWN_GOTO_DEMON_ENCOUNTER,
                  key="page_town->page_demon_encounter_realworld", arrival_timeout=50.0,
                  while_waiting=enter_realworld_if_prompted)
page_demon_encounter_realworld.connect(page_town, GlobalGameAssets.I_UI_BACK_YELLOW,
                                       key="page_demon_encounter_realworld->page_town", arrival_timeout=50.0,
                                       while_waiting=leave_realworld_if_prompted)

# 狩猎/麒麟页（含打完后的「已挑战/集结」界面）可能同时命中小角阴阳寮标识，
# 优先级高于默认 50 的 page_guild，避免打完麒麟退回庭院时误判为 page_guild 白等 35 秒超时。
page_hunt = Page(any_of(GameUiAssets.I_CHECK_HUNT, HuntAssets.I_NW_DONE), category="global", priority=65)
page_hunt.connect(page_town, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_hunt->page_town")
page_town.connect(page_hunt, GameUiAssets.I_TOWN_GOTO_HUNT, key="page_town->page_hunt")

page_hunt_kirin = Page(
    any_of(GameUiAssets.I_CHECK_HUNT_KIRIN, HuntAssets.I_KIRIN_END, HuntAssets.I_KIRIN_GATHER),
    category="global",
    priority=65,
)
page_hunt_kirin.connect(page_town, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_hunt_kirin->page_town")
page_town.connect(page_hunt_kirin, GameUiAssets.I_TOWN_GOTO_HUNT, key="page_town->page_hunt_kirin")

page_draft_duel = Page(GameUiAssets.I_CHECK_DRAFT_DUEL, category="global")
page_draft_duel.connect(page_town, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_draft_duel->page_town")
page_town.connect(page_draft_duel, GameUiAssets.I_TOWN_GOTO_DRAFT_DUEL, key="page_town->page_draft_duel")

page_hyakkiyakou = Page(GameUiAssets.I_CHECK_KYAKKIYAKOU, category="global")
page_hyakkiyakou.connect(page_town, GlobalGameAssets.I_UI_BACK_RED, key="page_hyakkiyakou->page_town")
page_town.connect(page_hyakkiyakou, GameUiAssets.I_TOWN_GOTO_HYAKKIYAKOU, key="page_town->page_hyakkiyakou")


# 探索主页。
page_exploration = Page(GameUiAssets.I_CHECK_EXPLORATION, category="global")
page_exploration.connect(page_main, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_exploration->page_main")
page_exploration.add_enter_failure_hooks(ExplorationAssets.I_E_OPEN_FOLDER)
page_main.connect(page_exploration, open_exploration, key="page_main->page_exploration")

# 探索区域页面。
page_awake_zones = Page(GameUiAssets.I_CHECK_AWAKE, category="global")
page_awake_zones.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_awake_zones->page_exploration")
page_exploration.connect(page_awake_zones, GameUiAssets.I_EXPLORATION_GOTO_AWAKE_ZONE, key="page_exploration->page_awake_zones")

page_soul_zones = Page(GameUiAssets.I_CHECK_SOUL_ZONES, category="global")
page_soul_zones.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_soul_zones->page_exploration")
page_exploration.connect(page_soul_zones, GameUiAssets.I_EXPLORATION_GOTO_SOUL_ZONE, key="page_exploration->page_soul_zones")

page_realm_raid = Page(GameUiAssets.I_CHECK_REALM_RAID, category="global")
page_realm_raid.connect(page_exploration, GlobalGameAssets.I_UI_BACK_RED, key="page_realm_raid->page_exploration")
page_realm_raid.connect(page_shikigami_records, GameUiAssets.I_REALM_RAID_GOTO_SHIKIGAMI_RECORDS, key="page_realm_raid->page_shikigami_records")
page_exploration.connect(page_realm_raid, GameUiAssets.I_EXPLORATION_GOTO_REALM_RAID, key="page_exploration->page_realm_raid")

page_kekkai_toppa = Page(GameUiAssets.I_KEKKAI_TOPPA, category="global")
page_kekkai_toppa.connect(page_exploration, GlobalGameAssets.I_UI_BACK_RED, key="page_kekkai_toppa->page_exploration")
page_kekkai_toppa.connect(page_shikigami_records, GameUiAssets.I_REALM_RAID_GOTO_SHIKIGAMI_RECORDS, key="page_kekkai_toppa->page_shikigami_records")
page_realm_raid.connect(page_kekkai_toppa, RyouToppaAssets.I_RYOU_TOPPA, key="page_realm_raid->page_kekkai_toppa")
page_kekkai_toppa.connect(page_realm_raid, GameUiAssets.I_RYOUTOPPA_GOTO_REALMRAID, key="page_kekkai_toppa->page_realm_raid")

page_goryou_realm = Page(GameUiAssets.I_CHECK_GORYOU, category="global")
page_goryou_realm.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_goryou_realm->page_exploration")
page_exploration.connect(page_goryou_realm, GameUiAssets.I_EXPLORATION_GOTO_GORYOU_REALM, key="page_exploration->page_goryou_realm")

page_delegation = Page(GameUiAssets.I_CHECK_DELEGATION, category="global")
# 领奖详情同时显示聊天图标、完成任务、返回。交接只走“返回”，不领取前一个角色的奖励。
def delegation_result_return(task):
    from tasks.Delegation.reward_screen import detail_back
    point = detail_back(task)
    if point is None:
        return False
    x, y = point
    task.device.click(x=x, y=y, control_name='返回委派列表')
    return True


def delegation_result_visible(task):
    from tasks.Delegation.reward_screen import detail_back
    return detail_back(task) is not None


page_delegation_result = Page(delegation_result_visible, category="global", priority=85)
page_delegation_result.connect(page_delegation, delegation_result_return, arrival_timeout=45)
page_delegation.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_delegation->page_exploration")
page_exploration.connect(page_delegation, GameUiAssets.I_EXPLORATION_GOTO_DELEGATION, key="page_exploration->page_delegation")

page_secret_zones = Page(GameUiAssets.I_CHECK_SECRET_ZONES, category="global")
page_secret_zones.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_secret_zones->page_exploration")
page_exploration.connect(page_secret_zones, GameUiAssets.I_EXPLORATION_GOTO_SECRET_ZONES, key="page_exploration->page_secret_zones")

page_area_boss = Page(GameUiAssets.I_CHECK_AREA_BOSS, category="global")
page_area_boss.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_area_boss->page_exploration")
page_exploration.connect(page_area_boss, GameUiAssets.I_EXPLORATION_GOTO_AREA_BOSS, key="page_exploration->page_area_boss")

# I_CHECK_HEIAN_KITAN 为平安奇谭左上角返回箭头图标 (27,48,47,39)，兼具页标与返回按钮作用。
page_heian_kitan = Page(GameUiAssets.I_CHECK_HEIAN_KITAN, category="global")
page_heian_kitan.connect(page_exploration, GameUiAssets.I_CHECK_HEIAN_KITAN, key="page_heian_kitan->page_exploration")
page_exploration.connect(page_heian_kitan, GameUiAssets.I_EXPLORATION_GOTO_HEIAN_KITAN, key="page_exploration->page_heian_kitan")


def exploration_to_six_gates(task) -> bool:
    """探索前往六道之门, 处理不同入口情况"""
    if task.appear_then_click(GameUiAssets.I_EXPLORATION_TO_MOON_SEA) or \
            task.appear_then_click(GameUiAssets.I_EXPLORATION_TO_INCENSE_REALM) or \
            task.appear_then_click(GameUiAssets.I_EXPLORATION_TO_SEASONRIFT_FOREST) or \
            task.appear_then_click(GameUiAssets.I_EXPLORATION_TO_PURE_BUDDHA_REALM) or \
            task.appear_then_click(GameUiAssets.I_EXPLORATION_TO_MANTRA_TOWER) or \
            task.appear_then_click(GameUiAssets.I_EXPLORATION_TO_PEACOCK_KINGDOM):
        return True
    return False

page_six_gates = Page(any_of(GameUiAssets.I_CHECK_MOON_SEA, GameUiAssets.I_CHECK_INCENSE_REALM,
                             GameUiAssets.I_CHECK_SEASONRIFT_FOREST, GameUiAssets.I_CHECK_PURE_BUDDHA_REALM,
                             GameUiAssets.I_CHECK_MANTRA_TOWER, GameUiAssets.I_CHECK_PEACOCK_KINGDOM),
                      category="global", priority=25)
page_six_gates.connect(page_exploration, GlobalGameAssets.I_UI_BACK_BLUE, key="page_six_gates->page_exploration")
page_exploration.connect(page_six_gates, action=exploration_to_six_gates, key="page_exploration->page_six_gates")

page_bondling_fairyland = Page(GameUiAssets.I_CHECK_BONDLING_FAIRYLAND, category="global")
page_bondling_fairyland.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_bondling_fairyland->page_exploration")
page_exploration.connect(
    page_bondling_fairyland,
    GameUiAssets.I_EXPLORATION_GOTO_BONDLING_FAIRYLAND,
    key="page_exploration->page_bondling_fairyland",
)

page_hero_test = Page(GameUiAssets.I_CHECK_HERO_TEST, category="global")
page_hero_test.connect(page_exploration, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_hero_test->page_exploration")
page_exploration.connect(page_hero_test, GameUiAssets.I_EXPLORATION_GOTO_HERO_TEST, key="page_exploration->page_hero_test")


def handle_battle_page(task) -> bool:
    """处理进入战斗中页面后的默认 hook。

    Args:
        task: 当前触发页面 hook 的任务实例。

    Returns:
        bool: 通用战斗执行结果。
    """
    from tasks.Component.GeneralBattle.general_battle import run_task_or_default_general_battle
    return run_task_or_default_general_battle(task)


# 战斗相关页面
page_battle_prepare = Page(
    any_of(
        GeneralBattleAssets.I_BUFF,
        GeneralBattleAssets.I_PREPARE_HIGHLIGHT,
        GeneralBattleAssets.I_PREPARE_DARK,
        GeneralBattleAssets.I_PRESET,
        GeneralBattleAssets.I_PRESET_WIT_NUMBER,
    ),
    category="global",
    priority=25
)
page_battle_prepare.add_enter_success_hooks(handle_battle_page)

page_battle = Page(GeneralBattleAssets.I_BATTLE_INFO, category="global", priority=25)
page_battle.add_enter_success_hooks(handle_battle_page)

page_battle_result = Page(
    any_of(
        GeneralBattleAssets.I_WIN,
        GeneralBattleAssets.I_DE_WIN,
        GeneralBattleAssets.I_FALSE,
        GeneralBattleAssets.I_BATTLE_STATE_INFO
    ),
    category="global",
    priority=25
)
page_battle_result.add_enter_success_hooks(lambda _task: random_click())

page_reward = Page(
    any_of(
        GeneralBattleAssets.I_REWARD,
        GeneralBattleAssets.I_GB_SKIN_CONFIRM,
        GeneralBattleAssets.I_OVER_GHOST,
        GeneralBattleAssets.I_REWARD_STATISTICS,
        GeneralBattleAssets.I_REWARD_GOLD,
        GeneralBattleAssets.I_REWARD_EXP_SOUL_4,
        GeneralBattleAssets.I_REWARD_GOLD_SNAKE_SKIN,
        GeneralBattleAssets.I_REWARD_PURPLE_SNAKE_SKIN,
        GeneralBattleAssets.I_REWARD_SOUL_5,
        GeneralBattleAssets.I_REWARD_SOUL_6,
        GlobalGameAssets.I_UI_REWARD,
    ),
    category="global",
    priority=25
)

def handle_battle_reward_page(task) -> bool:
    """处理战斗奖励页面(页面跳转才会使用该逻辑)

    Args:
        task: 当前触发页面 hook 的任务实例。

    Returns:
        bool: 执行结果
    """
    if task.appear_then_click(GeneralBattleAssets.I_OVER_GHOST, interval=0.8):
        return True
    return task.click(random_click(), interval=0.8)

page_reward.add_enter_success_hooks(handle_battle_reward_page)

page_battle_team_exit = Page(GeneralBattleAssets.I_GB_CHECK_TEAM_EXIT, priority=75)
page_battle_team = Page(any_of(GeneralInviteAssets.I_GI_EMOJI_1, GeneralInviteAssets.I_GI_EMOJI_2,
                               GeneralInviteAssets.I_FIRE),
                        category="global", priority=25)
page_battle_team_exit.connect(page_battle_team, GlobalGameAssets.I_UI_CANCEL, key="page_battle_team_exit->page_battle_team")
page_battle_team.connect(page_battle_team_exit, GlobalGameAssets.I_UI_BACK_YELLOW, key="page_battle_team->page_battle_team_exit")
