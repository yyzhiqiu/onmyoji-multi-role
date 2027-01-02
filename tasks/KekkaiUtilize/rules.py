"""Pure-Python rule, ranking, and OCR text parsing helpers for KekkaiUtilize."""
from __future__ import annotations

import re
from typing import Mapping
import unicodedata


RESOURCE_PRESETS: dict[str, list[int]] = {
    "斗鱼": [151, 143, 134, 126, 101, 84],
    "太鼓": [76, 76, 67, 67, 59, 50],
}
MAX_RESOURCE_INDEX = 99


def is_taiko_first_rule(rule: object) -> bool:
    val = getattr(rule, "value", rule)
    return str(val) == "taiko_first"


_IGNORED_CARD_MARKERS = ("金币", "随机奖励", "经验", "达摩", "碎片")


def is_ignored_card_text(raw_text: object) -> bool:
    """Return True for known non-target realm cards (e.g. 伞室内 金币+, 活动卡 随机奖励+, 太阴 经验+)."""
    text = unicodedata.normalize("NFKC", str(raw_text or "")).strip()
    if not text:
        return False
    if any(ch in text for ch in ("体", "カ", "力", "勾", "玉")):
        return False
    return any(marker in text for marker in _IGNORED_CARD_MARKERS)


def parse_card_num_text(raw_text: object) -> tuple[str, int]:
    """Parse card type ('斗鱼' / '太鼓' / 'unknown') and hourly/total bonus value.

    Handles star prefixes such as ``"6星体力+151"`` or ``"6★勾玉+76"`` without
    mistaking the leading star count for the bonus value.
    """
    text = unicodedata.normalize("NFKC", str(raw_text or "")).strip()
    if any(ch in text for ch in ("体", "カ", "力")):
        card_type = "斗鱼"
    elif any(ch in text for ch in ("勾", "玉")):
        card_type = "太鼓"
    else:
        return ("unknown", 0)

    # Prefer explicit "+<number>" rate/bonus tokens (take the last one if multiple).
    plus_matches = re.findall(r"\+\s*(\d+)", text)
    if plus_matches:
        try:
            value = int(plus_matches[-1])
        except ValueError:
            value = 0
        return (card_type, value if value > 0 else 0)

    # Otherwise strip leading/inline star markers like "6星" / "5★" and pick the last number.
    stripped = re.sub(r"[1-6]\s*[星★]", "", text)
    nums = re.findall(r"\d+", stripped)
    if not nums:
        return (card_type, 0)
    try:
        value = int(nums[-1])
    except ValueError:
        value = 0
    return (card_type, value if value > 0 else 0)


def choose_foster_candidate(
    preferred: int,
    states: Mapping[int, str],
    *,
    total_slots: int = 7,
) -> int | None:
    """Select an available slot preferring ``preferred``, scanning downwards then wrapping."""
    order = list(range(preferred, 0, -1)) + list(range(total_slots, preferred, -1))
    return next((slot for slot in order if states.get(slot) == "available"), None)


def order_targets(
    rule: object,
    *,
    fish_6: object,
    fish_5: object,
    taiko_6: object,
    taiko_5: object,
) -> list[object]:
    """Return ordered card matching templates for the configured UtilizeRule."""
    val = str(getattr(rule, "value", rule))
    if val == "default":
        return [fish_6, taiko_6, fish_5, taiko_5]
    if val == "taiko_first":
        return [taiko_6, fish_6, taiko_5, fish_5]
    if val == "fish":
        return [fish_6, fish_5]
    if val == "kaiko":
        return [taiko_6, taiko_5]
    raise ValueError("未知的结界卡筛选规则")


def tier_index_for_card(card_type: object, value: int) -> int:
    """Return 0-based preset tier index for ``card_type`` ('斗鱼'/'太鼓'), or MAX_RESOURCE_INDEX."""
    ctype = str(getattr(card_type, "value", card_type) or "").strip()
    if ctype in ("fish", "体力"):
        ctype = "斗鱼"
    elif ctype in ("taiko", "kaiko", "勾玉"):
        ctype = "太鼓"
    presets = RESOURCE_PRESETS.get(ctype)
    if not presets or int(value or 0) <= 0:
        return MAX_RESOURCE_INDEX
    val = int(value)
    for idx, floor in enumerate(presets):
        if val >= floor:
            return idx
    return MAX_RESOURCE_INDEX


def decide_optimal_resource(
    rule: object,
    ap_max: int,
    jade_max: int,
    *,
    log: object = None,
) -> tuple[str, int] | None:
    """Rank best observed Fish (AP) vs Taiko (Jade) card by value tier and rule tie-breaker."""

    def get_resource_index(resource_name: str, current_value: int, preset_values: list[int]) -> int:
        if current_value <= 0:
            return MAX_RESOURCE_INDEX
        for idx, val in enumerate(preset_values):
            if current_value >= val:
                if log is not None:
                    log.info(f"📊 {resource_name}区间匹配: {current_value} ≥ {val} (档位{idx})")
                return idx
        if log is not None:
            log.warning(f"⚠️ {resource_name}值[{current_value}]低于所有预设")
        return MAX_RESOURCE_INDEX

    ap_index = get_resource_index("斗鱼", ap_max, RESOURCE_PRESETS["斗鱼"])
    jade_index = get_resource_index("太鼓", jade_max, RESOURCE_PRESETS["太鼓"])
    if ap_index == MAX_RESOURCE_INDEX and jade_index == MAX_RESOURCE_INDEX:
        return None
    if is_taiko_first_rule(rule):
        return ("太鼓", jade_max) if jade_index <= ap_index else ("斗鱼", ap_max)
    return ("斗鱼", ap_max) if ap_index <= jade_index else ("太鼓", jade_max)


def should_early_stop(rule: object, card_type: str, card_value: int, current_max: int) -> bool:
    """Return True if discovering ``card_type`` at ``card_value`` can stop exploration early."""
    if card_value < current_max:
        return False
    if is_taiko_first_rule(rule):
        return card_type == "太鼓"
    return True


def template_card_type(target_name: object) -> str | None:
    """Infer card resource type ('太鼓' / '斗鱼') from a matched template name."""
    s = str(getattr(target_name, "name", target_name) or "").upper()
    if "TAIKO" in s:
        return "太鼓"
    if "FISH" in s:
        return "斗鱼"
    return None


def should_inspect_card_template(
    target_name: object,
    *,
    rule: object,
    selected_card: bool = False,
    best_card_type: str | None = None,
    ap_max: int = 0,
    jade_max: int = 0,
) -> bool:
    """Prune templates that cannot improve or match the current selection target."""
    ctype = template_card_type(target_name)
    if ctype is None:
        return True
    if selected_card and best_card_type:
        return ctype == best_card_type
    rval = str(getattr(rule, "value", rule))
    if rval == "kaiko":
        return ctype == "太鼓"
    if rval == "fish":
        return ctype == "斗鱼"
    if ctype == "斗鱼" and int(ap_max or 0) >= 151:
        return False
    if ctype == "太鼓" and int(jade_max or 0) >= 76:
        return False
    return True


def dedupe_card_rows(cards: list, *, min_y_gap: float = 32.0) -> list:
    """Drop overlapping multi-template matches pointing at the same friend row."""
    kept = []
    kept_ys: list[float] = []
    for item in cards or ():
        if not isinstance(item, (tuple, list)) or len(item) < 3:
            kept.append(item)
            continue
        area = item[2]
        cy = float(area[1]) + float(area[3]) / 2.0
        if any(abs(cy - ky) <= min_y_gap for ky in kept_ys):
            continue
        kept.append(item)
        kept_ys.append(cy)
    return kept
