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
    "GENERAL BATTLE START": "开始战斗",
    "Start battle process": "进入战斗流程",
    "Prepare stage finish": "已进入战斗",
    "Battle completion process": "战斗结算完成",
    "Win battle": "战斗胜利",
    "Lose battle": "战斗失败",
    "Get all reward": "已领取战斗奖励",
    "Lock team.": "已锁定阵容",
    "Unlock team.": "已解锁阵容",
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
