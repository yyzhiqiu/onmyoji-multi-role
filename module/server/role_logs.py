"""角色面板的人类可读日志；保留未识别的底层诊断原文。"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MAX_READABLE_LEN = 65536
_SHANGHAI = ZoneInfo('Asia/Shanghai')

PHRASES = {
    "Ocr remaining time error": "未能识别寄养剩余时间",
    "Utilize remaining time:": "寄养剩余时间：",
    "Utilize failed, exit": "未进入好友寄养页面",
    "Exist max level shikigami and replace it": "发现满级式神，开始替换",
    "No max level shikigami": "没有需要替换的满级式神",
    "There are no any shikigami grow room": "没有可用的式神育成位置",
    "appear_click guild_ap success": "已点击阴阳寮体力",
    "appear_click reward success": "已领取阴阳寮奖励",
    "Reward box": "发现奖励盒",
    "Extract ap box timeout": "领取体力盒超时",
    "Extract AP box finished": "体力盒处理完毕",
    "No exp box": "未发现经验盒",
    "No cancel button": "未找到取消按钮",
    "Exp box reach max do not collect": "经验盒已达上限，跳过领取",
    "Extract exp box timeout": "领取经验盒超时",
    "No utilize harvest": "暂无可领取的寄养收益",
    "Enter shikigami grown": "已进入式神育成",
    "No utilize add": "未找到寄养空位",
    "Enter utilize": "已进入寄养页面",
    "Unknown utilize rule": "未知的结界卡筛选规则",
    "Start utilize": "开始蹭卡（好友寄养）",
    "Cannot find enter realm button": "未找到进入好友结界按钮",
    "The best reason is that the swipe is wrong": "请核对好友列表是否停在目标位置",
    "Appear enter friend realm button": "已识别好友结界入口",
    "Appear friend realm timeout": "等待好友结界加载超时",
    "Click too fast to enter the friend's realm pool": "好友结界尚未就绪，稍后重试",
    "Enter friend realm": "已进入好友结界",
    "Right side has one": "好友有一个可用寄养位",
    "Right side has two": "好友有两个可用寄养位",
    "Start activation": "开始上卡（激活结界卡）",
    "Now in the animation": "正在等待结界卡动画结束",
    "Now there is no card": "当前卡槽为空",
    "Card is using": "已有结界卡生效，读取剩余时间",
    "Card is selected but not using": "结界卡已选中，准备激活",
    "Card is activated": "游戏已显示邀请按钮，结界卡已激活",
    "Card is not selected also not using": "卡槽空闲，开始选卡",
    "Enter card page": "已进入结界卡页面",
    "Unknown card effect": "等待识别卡片的激活状态",
    "OCR error": "未识别到卡片剩余时间",
    "The remaining time detected for this card is 0": "识别到卡片剩余时间为零",
    "This may be due to the fact that the card has not yet been collected": "请检查结界卡收益是否尚未领取",
    "Unknown card rule": "未知的上卡规则",
    "Appear card class: ": "出现卡片类型：",
    "Selected card class: ": "已选卡片类型：",
    "Page switch: ": "切换页面：",
    "Page arrived ": "已到达",
    "Current page: ": "当前页面：",
    "Following path:": "导航路径如下",
    "Try switch to a supported page": "正在识别画面并尝试返回已知页面",
    "Unknown ui page or navigation stalled": "无法识别画面或导航长时间无进展",
    "Page detect miss": "暂未识别到页面",
    "Transition cannot reach ": "转场后未能确认",
    "GamePageUnknownError": "无法识别游戏页面",
    "GameStuckError": "游戏画面等待超时",
    "RotationError": "切号核验异常",
    "Wait too long": "等待画面超时",
    "Waiting for ": "正在等待",
    "Select task": "选择任务",
    "already connected to ": "已连接模拟器 ",
    "Here are the available devices, copy to Alas.Emulator.Serial to use it or set": "已发现可用安卓设备",
    "Alas.Emulator.Serial=\"auto\"": "",
    "Screenshot interval set to ": "截图间隔为 ",
    "Current task: ": "当前任务：",
    "Target page: ": "目标页面：",
    "Allowed categories: ": "检测范围：",
    "Current task category: ": "当前任务类别：",
    "Current page checks: ": "当前页面识别结果：",
    "Last path signature: ": "最近尝试的路线：",
    "Last repeated-failure close result: ": "最后一次关闭操作：",
    "Edge penalties: ": "转场失败计数：",
    "Unknown close history: ": "未知页面回退记录：",
    "Repeated transition failure: ": "连续转场失败：",
    "Cannot goto page": "无法进入页面",
    "CURRENT TASK": "当前任务",
    "DETECT DEVICE": "检测安卓设备",
    "UI GOTO ": "前往",
    "Landscape": "横屏",
    "Normal": "默认方向",
    "[Device Orientation]": "[屏幕方向]",
    "[Package_name]": "[游戏包名]",
    "[PackageName]": "[游戏包名]",
    "[Screen_size]": "[画面大小]",
    "CARD_ALL_TIME": "结界卡剩余时长",
    "CHECK_CARD_NUMBER": "识别卡片收益",
    "UI_UI_CONFIRM": "确定按钮",
    "UI_UI_BACK_RED": "红色返回按钮",
    "UI_UI_BACK_YELLOW": "返回按钮",
    "A_A_ACTIVATE_YELLOW": "激活结界卡",
    "KU_GUILD_REALM": "阴阳寮的结界入口",
    "PAGE_MAIN_GOTO_GUILD": "庭院里的阴阳寮入口",
    "PAGE_MAIN_SCROLL_CLOSE": "庭院菜单卷轴",
    "page_guild": "阴阳寮",
    "page_main": "庭院",
    "page_delegation": "式神委派",
    "kekkai_activation": "上卡",
    "kekkai_utilize": "蹭卡",
    "KekkaiActivation": "上卡",
    "KekkaiUtilize": "蹭卡",
    "Delegation": "式神委派",
    "same_server": "同区好友",
    "different_server": "跨区好友",
    "GameTooManyClickError": "同一按钮连续点击过多",
    "Too many click for a button: ": "停止操作：同一按钮连续点击过多，按钮为 ",
    "History click: ": "最近点击记录：",
    "Set shikigami: ": "已选式神位置：",
    "Select shikigami class: ": "已选择式神稀有度：",
    "position has stabilized": "位置已稳定",
    "position stable": "位置稳定",
    "Animation Stable @ ": "动画已稳定 · ",
    "UI_UI_BACK_BLUE": "育成页返回",
    "shikigami_switch_1": "式神稀有度筛选",
    "select_card": "选择结界卡",
    "RS_RS_N": "N 卡",
    "UTILIZE_UTILIZE_ADD": "打开好友寄养列表",
    "UTILIZE_UTILIZE_ZONES_GROUP": "跨区好友标签",
    "UTILIZE_UTILIZE_FRIEND_GROUP": "同区好友标签",
    "UTILIZE_U_ENTER_REALM": "进入好友结界",
    "REALM_SHI_GROWN": "式神育成入口",
    "A_A_CARD_KAIKO": "太鼓分类",
    "tmpclick": "所选卡片",
    "[AdbDevice]": "[安卓设备]",
    "[CARD_NUM": "[结界卡收益",
    "TaskEnd": "任务结束",
    "page_exploration": "探索",
    "page_realm_raid": "结界突破",
    "page_kekkai_toppa": "寮突破",
    "page_own_realm": "我的结界",
    "page_own_growth": "式神育成",
    "page_shikigami_records": "式神录",
    "page_dokan": "道馆",
    "page_area_boss": "地域鬼王",
    "page_hunt": "狩猎战",
    "page_demon_encounter": "逢魔之时",
    "page_secret_zones": "秘闻副本",
    "page_secret": "秘闻副本",
    "page_kekkai": "结界",
    "page_mall": "商店",
    "page_town": "町中",
    "GENERAL BATTLE START": "开始战斗",
    "Start battle process": "进入战斗流程",
    "Start battle": "开始战斗",
    "Prepare stage finish": "已进入战斗",
    "Battle completion process": "战斗结算完成",
    "Battle success reward dismiss timeout": "战斗胜利奖励关闭超时",
    "Battle soul reward dismiss timeout": "御魂奖励关闭超时",
    "Battle activity reward dismiss timeout": "活动奖励关闭超时",
    "Battle result is win": "战斗结果：胜利",
    "Battle result is false": "战斗结果：失败",
    "Reconfirm the results of the battle": "再次确认战斗结果",
    "There is no reward, Exit battle": "无结算奖励，退出战斗",
    "Win battle": "战斗胜利",
    "Battle win": "战斗胜利",
    "Lose battle": "战斗失败",
    "False battle": "战斗失败",
    "Battle done": "战斗结束",
    "Get all reward": "已领取战斗奖励",
    "Lock team.": "已锁定阵容",
    "Unlock team.": "已解锁阵容",
    "Preset is disable": "未启用预设阵容",
    "Preset is enable": "已启用预设阵容",
    "Green is enable": "已启用绿标",
    "Fallback timer expired": "兜底等待超时",
    "Boss marked": "已标记首领",
    "Boss mark skipped due to maybe no boss": "未发现首领，跳过标记",
    "RyouToppa reached 100% during battle loop": "战斗过程中寮突破已达 100% 攻破",
    "RyouToppa is 100%": "今日寮突破已 100% 攻破",
    "We have no chance to attack. Try again after 1 hour.": "当前无进攻机会，1 小时后重试",
    "We have no chance to attack": "当前无进攻机会",
    "All areas are not available, it will flush the area cache": "当前屏结界均不可进攻，下滑刷新列表",
    "All areas are not available": "当前屏结界均不可进攻",
    "We have attacked the limit count.": "已达到本轮进攻次数上限",
    "We have attacked the limit time.": "已达到本轮进攻时长上限",
    "Execute round failed, no ticket": "进攻次数不足，本轮结束",
    "As the manager of the ryou, try to start ryou toppa.": "作为寮管理尝试开启今日寮突破",
    "The ryou toppa is not open and you are a ryou member.": "今日寮突破尚未开启",
    "RyouToppa enter state check timeout (60s)": "进入寮突破界面检测超时（60秒）",
    "There is no boss could be challenged": "当前没有可挑战的地域鬼王",
    "Open area boss detail timeout": "打开地域鬼王详情超时",
    "Cannot switch difficulty": "无法切换地鬼难度",
    "Cannot switch to normal difficulty": "无法切换到普通难度",
    "Switch to level 60": "切换地鬼等级至 60 级",
    "Switch to floor 1": "切换地鬼难度至 1 级",
    "Switch to floor 10": "切换地鬼难度至 10 级",
    "The number of challenges is enough": "今日地域鬼王挑战次数已满",
    "Swipe to top": "滑动返回列表顶部",
    "Today is the Kirin day": "今日狩猎为麒麟",
    "Today is the Netherworld day": "今日狩猎为阴界之门",
    "Tomorrow is the Kirin day": "明日狩猎为麒麟",
    "Tomorrow is the Netherworld day": "明日狩猎为阴界之门",
    "Today have already challenged the Kirin": "今日已完成麒麟挑战",
    "Today have already challenged the Netherworld": "今日已完成阴界之门挑战",
    "Kirin enter battle timeout (90s)": "麒麟进入战斗超时（90秒）",
    "Netherworld enter battle timeout (90s)": "阴界之门进入战斗超时（90秒）",
    "Hunt battle_wait reached 20min hard deadline": "狩猎战等待已达 20 分钟上限",
    "Netherworld click prepare after maybe failed": "阴界之门点击准备可能未生效",
    "Touch fish start": "开始每周摸鱼",
    "Touch fish save all success": "摸鱼奖励已全部领取",
    "Touch fish save all timeout, exit!": "摸鱼一键领取超时，退出",
    "Touch fish fold window timeout": "摸鱼折叠窗口展开超时",
    "Touch fish finished": "每周摸鱼完成",
    "Share collect": "开始每周图鉴分享",
    "Share area boss": "开始地域鬼王每周分享",
    "Share secret": "开始秘闻每周分享",
    "This week area boss share has been obtained": "本周地域鬼王分享奖励已领取",
    "This week secret share has been obtained": "本周秘闻分享奖励已领取",
    "Secret zone not cleared this week, skip share": "本周秘闻尚未通关，跳过分享",
    "Share weekly badge cleared after click": "点击分享后每周徽标已清除",
    "Share weekly badge cleared": "每周分享徽标已清除",
    "Get reward directly on share click": "点击分享后直接领取奖励",
    "Wait share reward/QR timeout": "等待分享奖励弹窗超时",
    "No broken amulet": "没有可用的破碎符咒",
    "Enter broken amulet": "进入破碎符咒召唤",
    "Exit broken amulet": "退出破碎符咒召唤",
    "Switch to 50 amulet": "切换为 50 连抽",
    "Switch to 10 amulet": "切换为 10 连抽",
    "Time is not right": "当前不在逢魔开放时段",
    "Open jade box timeout": "打开逢魔勾玉宝箱超时",
    "Jade box buy timeout, closing": "逢魔宝箱购买超时，关闭窗口",
    "Buy a mystery amulet for 50 jade": "花费 50 勾玉购买神秘的符咒",
    "Buy one hundred sushi for 50 jade": "花费 50 勾玉购买 100 体力",
    "Boss already killed": "逢魔首领已被击杀",
    "Lantern boss open timeout": "打开逢魔首领弹窗超时",
    "Before 17:00, wait to 17:00": "未到 17:00，排至今日 17:00",
    "After 23:00, wait to 17:00": "已过 23:00，排至明日 17:00",
    "DemonEncounter battle win settled": "逢魔战斗胜利已结算",
    "Appear [demon encounter] win button": "出现逢魔胜利结算界面",
    "Appear win button": "出现胜利结算界面",
    "GB_WIN": "战斗胜利结算",
    "GB_PREPARE_HIGHLIGHT": "准备开战",
    "RES_FIRE": "进攻",
    "RES_RYOU_TOPPA": "阴阳寮突破",
}

WORDS = re.compile('|'.join(re.escape(k) for k in sorted(PHRASES, key=len, reverse=True)))
_CLICK_RE = re.compile(r'\bClick\s+\(\s*(\d+),\s*(\d+)\)\s*@\s*')
_DELAY_RE = re.compile(r'Delay task `([^\x60]+)` to ([\d: -]+)')
_UI_GOTO_RE = re.compile(r'(?i)UI GOTO PAGE_([A-Z_]+)')
_SWITCH_FRIEND_RE = re.compile(r'Switch friend list to ([^\s,\n]+)')
_SWIPE_RE = re.compile(r'Swipe ([^\n]+?) -> ([^\n]+?), ([\d.]+)S\b')
_TRY_CLICK_FIRE_RE = re.compile(r'Try click fire,\s*remain times\[(\d+)\]')
_START_ATTACK_AREA_RE = re.compile(r'Start atta(?:ch|ck) area \[(\d+)\]')
_CURRENT_COUNT_RE = re.compile(r'\bCurrent count:\s*(\d+)')
_AREA_FINISHED_RE = re.compile(r'Area \[(\d+)\] is already finished, skip\.?')
_AREA_FUTILE_RE = re.compile(r'Area \[(\d+)\] is futile attack, skip\.?')
_AREA_CLICK_FAIL_RE = re.compile(r'Click failure, dismiss popup and skip area \[(\d+)\]')
_AREA_TIMEOUT_RE = re.compile(r'Attack area \[(\d+)\] timed out \((\d+s)\), dismiss popup and skip')
_DE_BOSS_REENTER_RE = re.compile(r'Boss not found, re-enter demon encounter map \(round (\d+)/(\d+)\)')
_BROKEN_AMULET_COUNT_RE = re.compile(r'Broken amulet:\s*Count\[(\d+)\],\s*Remain\[(\d+)\]')
_CHECK_LANTERN_RE = re.compile(r'\bCheck lantern (\d+)\b')
_LANTERN_TYPE_MAP = {
    'box': '宝箱',
    'letter': '密信',
    'mystery task': '神秘任务',
    'realm': '结界',
    'empty': '空',
    'boss': '首领',
    'battle': '战斗',
}
_LANTERN_STATUS_RE = re.compile(r'\bLantern (\d+) is (mystery task|box|letter|realm|empty|boss|battle)\b')
_LEVEL_MAP = {
    'INFO': '信息',
    'WARNING': '提醒',
    'ERROR': '错误',
    'CRITICAL': '严重错误',
    'DEBUG': '调试',
}
_LEVEL_RE = re.compile(
    r'(?<![A-Za-z0-9_/.-])(INFO|WARNING|ERROR|CRITICAL|DEBUG)(?![A-Za-z0-9_/.-])'
)


def readable(text: str | None) -> str:
    if not text:
        return ''
    if not isinstance(text, str):
        text = str(text)
    if len(text) > MAX_READABLE_LEN:
        text = text[-MAX_READABLE_LEN:]
    text = _CLICK_RE.sub(r'点击 (\1, \2) · ', text)
    text = _DELAY_RE.sub(r'已安排 \1 下次执行时间：\2', text)
    text = _UI_GOTO_RE.sub(lambda m: '前往 page_' + m.group(1).lower(), text)
    text = _SWITCH_FRIEND_RE.sub(r'切换好友列表：\1', text)
    text = _SWIPE_RE.sub(r'滑动 \1 → \2，耗时 \3 秒', text)
    text = _TRY_CLICK_FIRE_RE.sub(r'尝试点击进攻，剩余次数：\1', text)
    text = _START_ATTACK_AREA_RE.sub(r'开始进攻第 \1 号结界', text)
    text = _CURRENT_COUNT_RE.sub(r'当前第 \1 场战斗', text)
    text = _AREA_FINISHED_RE.sub(r'第 \1 号结界已攻破，跳过', text)
    text = _AREA_FUTILE_RE.sub(r'第 \1 号结界挑战失败过，跳过', text)
    text = _AREA_CLICK_FAIL_RE.sub(r'点击第 \1 号结界失败，关闭弹窗并跳过', text)
    text = _AREA_TIMEOUT_RE.sub(r'进攻第 \1 号结界超时（\2），关闭弹窗并跳过', text)
    text = _DE_BOSS_REENTER_RE.sub(r'未找到首领，重新进入逢魔地图（第 \1/\2 轮）', text)
    text = _BROKEN_AMULET_COUNT_RE.sub(r'破碎符咒召唤：已抽 \1 次，剩余 \2 张', text)
    text = _CHECK_LANTERN_RE.sub(r'检查第 \1 盏灯笼', text)
    text = _LANTERN_STATUS_RE.sub(
        lambda m: f'第 {m.group(1)} 盏灯笼为{_LANTERN_TYPE_MAP.get(m.group(2), m.group(2))}',
        text,
    )
    text = WORDS.sub(lambda m: PHRASES[m.group()], text)
    text = _LEVEL_RE.sub(lambda m: _LEVEL_MAP[m.group(1)], text)
    return text


def local_stamp(stamp: str | None) -> str:
    if stamp is None:
        return ''
    raw = str(stamp).strip()
    if not raw:
        return ''
    try:
        iso = raw[:-1] + '+00:00' if raw.endswith(('Z', 'z')) else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_SHANGHAI).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError, OverflowError):
        return raw
