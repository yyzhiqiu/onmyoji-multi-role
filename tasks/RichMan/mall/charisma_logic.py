"""Pure-Python decision, parsing, and safety-interlock logic for Lineup Helper
Seimei Fan gifting and Charisma Shop purchases.

Kept strictly free of cv2/numpy/device imports so every rule and anti-jade
interlock is 100% unit-testable in pure Python CI.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Sequence, Tuple

SEIMEI_FAN_PRICE = 24000
SEIMEI_FAN_CHARISMA = 20
WEEKLY_CHARISMA_CAP = 1460
MAX_GIFT_QTY = 99

BLACK_SCRAP_PRICE = 320
BLACK_SCRAP_WEEKLY_MAX = 2
BLUE_AMULET_PRICE = 400
BLUE_AMULET_WEEKLY_MAX = 1

# Exact 1280x720 card border bounding boxes in the Lineup Helper gift drawer.
SEIMEI_FAN_CARD_BOX = (1113, 93, 1260, 276)
OTHER_GIFT_CARD_BOXES = (
    (803, 93, 950, 276),    # 鬼火烧 (gold)
    (958, 93, 1105, 276),   # 神乐铃 (gold)
    (803, 281, 950, 464),   # 绵绵冰 (jade - NEVER click)
    (958, 281, 1105, 464),  # 迷你红达摩 (jade - NEVER click)
    (1113, 281, 1260, 464), # 妖狐面具 (jade - NEVER click)
)


@dataclass(frozen=True)
class WeeklyCharismaCap:
    earned: int
    gain: int | None
    cap: int

    @property
    def remaining(self) -> int:
        return max(0, self.cap - self.earned)

    @property
    def is_capped(self) -> bool:
        return self.cap > 0 and self.earned >= self.cap


@dataclass(frozen=True)
class SendButtonState:
    cost: int | None
    has_send: bool


def _join_texts(texts_or_str: str | Iterable[str]) -> str:
    if isinstance(texts_or_str, str):
        return texts_or_str
    return " ".join(str(t or "") for t in texts_or_str)


def _normalize_digit_ocr(text: str) -> str:
    """Fix common PaddleOCR digit confusions (e.g. 'O(+1460)/1460' -> '0(+1460)/1460')."""
    s = str(text or "")
    s = s.replace("（", "(").replace("）", ")").replace("／", "/").replace("＋", "+")
    # Convert standalone or leading O/o right before '(' or '/' into '0'
    s = re.sub(r"(?<![A-Za-z])[Oo](?=\s*[\(/])", "0", s)
    # Also fix O inside (+O)
    s = re.sub(r"\(\+\s*[Oo]\s*\)", "(+0)", s)
    return s


def parse_weekly_charisma(texts_or_str: str | Iterable[str]) -> WeeklyCharismaCap | None:
    """Parse weekly charisma progress such as ``0/1460`` or ``O(+1460)/1460``."""
    raw = _normalize_digit_ocr(_join_texts(texts_or_str))
    m = re.search(r"(\d{1,5})\s*(?:\(\s*\+?\s*(\d{1,5})\s*\))?\s*/\s*(\d{1,5})", raw)
    if not m:
        return None
    earned = int(m.group(1))
    gain = int(m.group(2)) if m.group(2) is not None else None
    cap = int(m.group(3))
    if cap <= 0:
        return None
    return WeeklyCharismaCap(earned=earned, gain=gain, cap=cap)


def parse_send_button(texts_or_str: str | Iterable[str]) -> SendButtonState:
    """Parse the bottom-right send button text such as ``1752000 赠送``."""
    raw = _join_texts(texts_or_str)
    has_send = "赠送" in raw or "赠" in raw
    cleaned = raw.replace(",", "").replace(" ", "")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    cost = max(nums) if nums else None
    return SendButtonState(cost=cost, has_send=has_send)


def parse_gift_quantity(texts_or_str: str | Iterable[str]) -> int | None:
    """Parse the gift quantity input between [-] and [+], expecting 1..99."""
    raw = _normalize_digit_ocr(_join_texts(texts_or_str))
    nums = [int(x) for x in re.findall(r"\d+", raw)]
    for n in nums:
        if 1 <= n <= MAX_GIFT_QTY:
            return n
    return None


def compute_needed_charisma(
    want_black: bool,
    black_remain: int,
    want_blue: bool,
    blue_remain: int,
) -> int:
    """Compute total charisma still needed to buy remaining enabled weekly items."""
    needed = 0
    if want_black and black_remain > 0:
        needed += min(int(black_remain), BLACK_SCRAP_WEEKLY_MAX) * BLACK_SCRAP_PRICE
    if want_blue and blue_remain > 0:
        needed += min(int(blue_remain), BLUE_AMULET_WEEKLY_MAX) * BLUE_AMULET_PRICE
    return needed


def should_gift_seimei_fan(
    gift_enabled: bool,
    want_black: bool,
    black_remain: int,
    want_blue: bool,
    blue_remain: int,
    current_charisma: int | None,
) -> bool:
    """Decide whether to navigate to Lineup Helper to gift Seimei Fans.

    - Disabled -> False.
    - Enabled with neither shop item checked -> True (user explicitly wants to farm weekly charisma).
    - Enabled with shop items checked -> True ONLY when at least one item still has remaining
      stock AND current charisma is insufficient (or unreadable).
    """
    if not gift_enabled:
        return False
    if not want_black and not want_blue:
        return True
    needed = compute_needed_charisma(want_black, black_remain, want_blue, blue_remain)
    if needed <= 0:
        return False
    if current_charisma is None:
        return True
    return int(current_charisma) < needed


def verify_seimei_fan_send_safety(
    qty: int | None,
    send_state: SendButtonState,
    weekly: WeeklyCharismaCap | None,
    *,
    fan_selected: bool,
    other_selected: bool,
    gold_icon_ok: bool,
) -> Tuple[bool, str]:
    """Four-layer anti-jade safety interlock before clicking ``赠送``.

    Returns ``(ok, reason)``. If ``ok`` is False, caller MUST NOT tap ``赠送``.
    """
    if not fan_selected:
        return False, "未检测到晴明扇选中高亮边框"
    if other_selected:
        return False, "检测到其他礼物卡片处于选中状态，已中止以防误耗勾玉"
    if not gold_icon_ok:
        return False, "赠送按钮未匹配到金币图标，已中止以防误耗勾玉"
    if not send_state.has_send:
        return False, "未识别到赠送按钮文字"
    if weekly is not None:
        if weekly.is_capped:
            return False, "本周魅力值已达上限"
        if weekly.gain is not None and weekly.gain <= 0:
            return False, "本次赠送可获魅力为 0"
    if qty is None or qty <= 0 or qty > MAX_GIFT_QTY:
        return False, f"赠送数量异常: {qty}"
    expected_cost = qty * SEIMEI_FAN_PRICE
    if send_state.cost != expected_cost:
        return (
            False,
            f"赠送花费校验不匹配(实读={send_state.cost}, 预期={qty}*{SEIMEI_FAN_PRICE}={expected_cost})，已中止",
        )
    return True, f"校验通过({qty}把晴明扇={expected_cost}金币)"


def is_tutorial_overlay(texts: Sequence[str]) -> bool:
    joined = _join_texts(texts)
    return (
        "点击任意位置继续" in joined
        or "新增「社区」功能" in joined
        or "新增社区功能" in joined
        or "点击赠送礼物按钮" in joined
    )


def is_reward_popup(texts: Sequence[str]) -> bool:
    joined = _join_texts(texts)
    return "获得奖励" in joined


def is_gift_drawer_open(texts: Sequence[str]) -> bool:
    joined = _join_texts(texts)
    return ("晴明扇" in joined) and ("本周获得" in joined or "赠送对象" in joined or "赠送" in joined)


def is_community_list_ready(texts: Sequence[str]) -> bool:
    joined = _join_texts(texts)
    return "斗技社区" in joined and ("计算" in joined or "投稿" in joined)


def is_lineup_helper_page(texts: Sequence[str]) -> bool:
    joined = _join_texts(texts)
    if "斗技社区" in joined or ("阵容助手" in joined and not any(k in joined for k in ("觉醒", "传记", "式神录", "返魂"))):
        return True
    return ("推荐阵容" in joined or "我的阵容" in joined) and "社区" in joined


def find_lineup_helper_entry(words: Iterable[object] | None, *, min_score: float = 0.60) -> tuple[int, int] | None:
    """Locate the top-bar 阵容助手 entry on 式神录 via OCR when template matching misses."""
    from module.ocr.vision_ocr import box_bounds, normalize_ocr_text

    fallback_pt: tuple[int, int] | None = None
    for word in words or ():
        try:
            score = float(getattr(word, "score", 0.0))
        except (TypeError, ValueError):
            continue
        if score < min_score:
            continue
        text = normalize_ocr_text(getattr(word, "ocr_text", ""))
        if not text:
            continue
        bounds = box_bounds(getattr(word, "box", None))
        if bounds is None:
            continue
        _, _, _, _, cx, cy = bounds
        if not (110 <= cx <= 960 and 0 <= cy <= 95):
            continue
        if "阵容助手" in text:
            return (int(round(cx)), int(round(cy)))
        if text in ("阵容", "预设") and fallback_pt is None:
            fallback_pt = (int(round(cx)), int(round(cy)))
    return fallback_pt


def has_insufficient_gold_hint(texts: Sequence[str]) -> bool:
    joined = _join_texts(texts)
    return "金币不足" in joined
