"""Pure-Python decision, OCR parsing, geometry, and safety helpers for 千物宝库 (ThousandThings).

Kept free of OpenCV/device imports so every edge case (sold-out detection,
modal title safety lock, affordable quantity math, borrow slot selection, and
summary note formatting) is directly unit-testable in CI.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class TTItemSpec:
    key: str
    display_name: str
    unit_price: int
    weekly_limit: int
    title_keywords: tuple[str, ...]
    asset_attr: str


TT_ITEMS: dict[str, TTItemSpec] = {
    "mystery_amulet": TTItemSpec(
        key="mystery_amulet",
        display_name="神秘的符咒",
        unit_price=2000,
        weekly_limit=1,
        title_keywords=("神秘的符咒", "神秘的符", "符咒"),
        asset_attr="I_TT_TICKET_BULE",
    ),
    "black_daruma_fragment": TTItemSpec(
        key="black_daruma_fragment",
        display_name="御行达摩(碎片)",
        unit_price=350,
        weekly_limit=1,
        title_keywords=("御行达摩", "碎片", "辟片"),
        asset_attr="I_TT_BLACK",
    ),
    "ap": TTItemSpec(
        key="ap",
        display_name="体力",
        unit_price=300,
        weekly_limit=2,
        title_keywords=("体力",),
        asset_attr="I_TT_AP",
    ),
}

# Row 1 shikigami card geometry in 唤妖借处 (1280x720)
BORROW_ROW1_COL_XS: tuple[int, ...] = (350, 475, 600, 724, 849, 974)
BORROW_ROW1_Y: int = 290
BORROW_LENDING_BANNER_ROI: tuple[int, int, int, int] = (280, 205, 1050, 255)
MODAL_HEADER_ROI: tuple[int, int, int, int] = (430, 115, 850, 225)
MODAL_COST_ROI: tuple[int, int, int, int] = (545, 505, 745, 595)

_SOLD_OUT_MARKERS: tuple[str, ...] = ("售罄", "售馨", "售空", "已售", "售完")
_WEEKLY_LIMIT_RE = re.compile(r"(?:每周)?限购\s*(\d+)")
_REMAINING_RE = re.compile(r"剩余\s*(\d+)")


def is_card_sold_out(ribbon_text: str | None) -> bool:
    """Detect sold-out card ribbon text (including common RapidOCR variants like '本周已售馨')."""
    text = re.sub(r"\s+", "", str(ribbon_text or ""))
    if not text:
        return False
    return any(marker in text for marker in _SOLD_OUT_MARKERS)


def parse_weekly_limit(ribbon_text: str | None) -> int | None:
    """Parse remaining weekly limit from a 千物宝库 card ribbon.

    Returns 0 when sold out, positive int when '每周限购N' matches, or None if unreadable.
    """
    text = re.sub(r"\s+", "", str(ribbon_text or ""))
    if not text:
        return None
    if is_card_sold_out(text):
        return 0
    m = _WEEKLY_LIMIT_RE.search(text)
    if m:
        return int(m.group(1))
    return None


def parse_modal_remaining(modal_text: str | None) -> int | None:
    """Parse '（剩余N个）' from an opened 千物宝库 purchase modal."""
    text = re.sub(r"\s+", "", str(modal_text or ""))
    if not text:
        return None
    m = _REMAINING_RE.search(text)
    if m:
        return int(m.group(1))
    return None


def parse_modal_title_matches(modal_text: str | None, item_key: str) -> bool:
    """Safety interlock: confirm opened purchase modal title matches the intended item."""
    spec = TT_ITEMS.get(item_key)
    if spec is None:
        return False
    text = re.sub(r"\s+", "", str(modal_text or ""))
    if not text:
        return False
    return any(kw in text for kw in spec.title_keywords)


def parse_modal_cost(cost_text: str | None) -> int | None:
    """Parse integer token price inside the golden purchase confirm button."""
    digits = re.findall(r"\d+", str(cost_text or ""))
    if not digits:
        return None
    try:
        return int(digits[-1])
    except ValueError:
        return None


def compute_purchase_qty(balance: int | None, unit_price: int, remaining_limit: int) -> int:
    """Return affordable purchase quantity in [0, remaining_limit]."""
    if balance is None or balance < 0 or unit_price <= 0 or remaining_limit <= 0:
        return 0
    return min(remaining_limit, balance // unit_price)


def price_bar_click_point(icon_roi: tuple[int, int, int, int]) -> tuple[int, int]:
    """Compute click center of the red price bar directly below a matched 千物宝库 icon."""
    x, y, w, _h = icon_roi
    cx = max(20, min(1260, int(x + w // 2)))
    cy = max(20, min(700, int(y + 157)))
    return cx, cy


def card_ribbon_roi(icon_roi: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Compute (x1, y1, x2, y2) OCR crop for the '每周限购N' / '本周已售罄' ribbon under a card icon."""
    x, y, w, _h = icon_roi
    cx = int(x + w // 2)
    x1 = max(0, cx - 95)
    y1 = max(0, int(y + 96))
    x2 = min(1280, cx + 95)
    y2 = min(720, int(y + 140))
    return (x1, y1, x2, y2)


def detect_lending_columns(
    words_with_centers: list[tuple[str, float]],
    col_xs: tuple[int, ...] = BORROW_ROW1_COL_XS,
    max_dx: float = 55.0,
) -> set[int]:
    """Map OCR '正在借出' banner x-centers onto Row 1 column indices (0..len(col_xs)-1)."""
    lending: set[int] = set()
    for raw_text, cx in words_with_centers:
        text = re.sub(r"\s+", "", str(raw_text or ""))
        if not text:
            continue
        if "正在借" in text or "借出" in text or "正在供" in text:
            best_idx = min(range(len(col_xs)), key=lambda idx: abs(col_xs[idx] - cx))
            if abs(col_xs[best_idx] - cx) <= max_dx:
                lending.add(best_idx)
    return lending


def choose_borrow_candidate_slot(
    lending_cols: set[int],
    col_xs: tuple[int, ...] = BORROW_ROW1_COL_XS,
) -> tuple[int, int]:
    """Choose click (x, y) of the first Row 1 shikigami card NOT currently lending.

    Falls back to Col 3 (the 4th card, x=724) if all 6 columns appear marked or none detected
    and at least 3 slots are assumed occupied.
    """
    for idx, cx in enumerate(col_xs):
        if idx not in lending_cols:
            return (cx, BORROW_ROW1_Y)
    fallback_idx = 3 if len(col_xs) > 3 else 0
    return (col_xs[fallback_idx], BORROW_ROW1_Y)


def format_tt_note(
    *,
    earned_status: str | None,
    bought_items: list[str],
    shop_checked: bool,
) -> str:
    """Format a concise Chinese RichMan summary segment for 千物宝库."""
    parts: list[str] = []
    if earned_status == "claimed":
        parts.append("千物宝库领500代币")
    elif earned_status == "already_claimed":
        parts.append("千物宝库本周代币已领")
    if bought_items:
        if parts:
            parts.append(f"买{len(bought_items)}项")
        else:
            parts.append(f"千物宝库买{len(bought_items)}项")
    elif shop_checked and not parts:
        parts.append("千物宝库已巡检")
    return " · ".join(parts)
