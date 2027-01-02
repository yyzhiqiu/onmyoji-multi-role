"""Pure-Python card planning and preview validation helpers for KekkaiActivation."""
from __future__ import annotations

from datetime import timedelta
import re


_STAR_RULE_LABELS: dict[str, str] = {
    "6_only": "仅挂 6★",
    "6_then_5": "先 6★ 后 5★",
    "5_then_6": "先 5★ 后 6★",
    "5_only": "仅挂 5★",
}


def card_search_plan(card_type: object, card_type_enum: object = None) -> list:
    """Expand a CardType setting into an ordered list of single card types to search."""
    val = str(getattr(card_type, "value", card_type))
    taiko = getattr(card_type_enum, "TAIKO", "太鼓") if card_type_enum is not None else "太鼓"
    fish = getattr(card_type_enum, "FISH", "斗鱼") if card_type_enum is not None else "斗鱼"
    if val == "太鼓":
        return [taiko]
    if val == "斗鱼":
        return [fish]
    if val == "taiko_then_fish":
        return [taiko, fish]
    if val == "fish_then_taiko":
        return [fish, taiko]
    raise ValueError("未知的结界卡筛选规则")


def star_search_plan(star_rule: object) -> list[int]:
    """Expand a CardStarRule setting into an ordered list of target star levels."""
    val = str(getattr(star_rule, "value", star_rule))
    if val == "6_only":
        return [6]
    if val == "6_then_5":
        return [6, 5]
    if val == "5_then_6":
        return [5, 6]
    if val == "5_only":
        return [5]
    raise ValueError("未知的结界卡星级规则")


def star_rule_label(star_rule: object) -> str:
    """Human-readable Chinese label for a CardStarRule."""
    val = str(getattr(star_rule, "value", star_rule))
    return _STAR_RULE_LABELS.get(val, val)


def parse_preview_hours(text: str | None) -> int | None:
    """Extract duration hours from card preview OCR text (e.g. '19小时' or '18:59:56')."""
    if not text:
        return None
    m = re.search(r"(\d{1,2})\s*小时", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{1,2}):\d{2}:\d{2}", text)
    return int(m.group(1)) if m else None


def parse_preview_exp(text: str | None) -> int | None:
    """Extract hourly shikigami EXP rate from card preview OCR text."""
    if not text:
        return None
    m = re.search(r"经验\D{0,3}(\d{3,4})", text)
    return int(m.group(1)) if m else None


def parse_active_card_detail(text: str | None) -> dict[str, object]:
    """Parse active realm card type, star (via hourly EXP), and hourly rate from detail OCR text."""
    raw = str(text or "").replace(" ", "")
    if not raw:
        return {}
    card_type = ""
    rate = 0
    m_jade = re.search(r"勾玉\D{0,6}(\d{1,2})(?!\d)", raw)
    m_ap = re.search(r"体[力カ]\D{0,6}(\d{1,2})(?!\d)", raw)
    if "太鼓" in raw or m_jade:
        card_type = "太鼓"
        if m_jade:
            rate = int(m_jade.group(1))
    elif "斗鱼" in raw or m_ap:
        card_type = "斗鱼"
        if m_ap:
            rate = int(m_ap.group(1))
    elif "太阴" in raw:
        card_type = "太阴"
    elif "伞室内" in raw:
        card_type = "伞室内"
    if not card_type:
        return {}

    star = 0
    exp = parse_preview_exp(raw)
    if exp is not None:
        if exp >= 2200:
            star = 6
        elif exp >= 1800:
            star = 5
        elif exp >= 1400:
            star = 4
        elif exp >= 1000:
            star = 3
        elif exp >= 600:
            star = 2
        elif exp > 0:
            star = 1

    return {
        "card_type": card_type,
        "star": star,
        "hourly_rate": rate,
    }


def duration_matches_star(delta: timedelta, target_star: int) -> bool:
    """Verify preview card duration is consistent with ``target_star``."""
    if target_star == 6:
        return delta >= timedelta(hours=25)
    if target_star == 5:
        return timedelta(hours=16) <= delta < timedelta(hours=25)
    return True


def exp_matches_star(exp: int, target_star: int) -> bool:
    """Verify preview hourly EXP rate is consistent with ``target_star``."""
    if target_star == 6:
        return exp >= 2200
    if target_star == 5:
        return exp >= 1800
    return True


def is_high_star_demount_protected(
    star: int | None,
    card_type: object = "",
    *,
    min_protect_star: int = 5,
) -> bool:
    """Return True when an active/preview card meets high-star protection rules."""
    if star is None:
        return True
    s = int(star)
    if s < max(1, int(min_protect_star)):
        return False
    val = str(getattr(card_type, "value", card_type) or "").lower()
    return any(k in val for k in ("太鼓", "斗鱼", "taiko", "fish", "勾玉", "体力")) or not val
