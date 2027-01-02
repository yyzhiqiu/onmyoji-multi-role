"""Pure-Python layer battle, gold buff, OCR layer parser, and schedule planner for Secret."""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any, Iterable

_LAYER_CHAR_MAP = {
    "壹": 1, "一": 1,
    "贰": 2, "貳": 2, "武": 2, "二": 2,
    "叁": 3, "參": 3, "三": 3,
    "肆": 4, "四": 4,
    "伍": 5, "五": 5,
    "陆": 6, "陸": 6, "六": 6,
    "柒": 7, "七": 7,
    "捌": 8, "八": 8,
    "玖": 9, "九": 9,
    "拾": 10, "十": 10,
}

_CLEAR_TIME_RE = re.compile(r"\d{1,2}\s*[:：]\s*\d{2}")
_JADE_DIGIT_RE = re.compile(r"\b(\d{1,2})\b")
_GOLD_DIGIT_RE = re.compile(r"\b(\d{4,6})\b")


def decide_secret_action(
    layer: int,
    *,
    layer_9: bool,
    layer_10: bool,
    gold_50: bool,
    gold_100: bool,
    first_battle: bool,
) -> dict[str, Any]:
    """Decide whether to battle ``layer``, which gold buffs to toggle, and whether to stop."""
    layer_num = int(layer)
    next_first = bool(first_battle)
    if layer_num >= 6:
        next_first = False

    if first_battle and layer_num <= 5:
        buffs: list[str] = []
        if gold_50:
            buffs.append("gold_50")
        if gold_100:
            buffs.append("gold_100")
        return {
            "action": "battle",
            "next_first_battle": False,
            "buff_mode": "open" if buffs else "none",
            "buffs": buffs,
            "stop_after_battle": False,
            "reason": "early_layer_open_buff",
        }

    if not next_first and layer_num == 6:
        buffs = []
        if gold_50:
            buffs.append("gold_50_close")
        if gold_100:
            buffs.append("gold_100_close")
        return {
            "action": "battle",
            "next_first_battle": False,
            "buff_mode": "close" if buffs else "none",
            "buffs": buffs,
            "stop_after_battle": False,
            "reason": "layer_6_close_buff",
        }

    if layer_num == 9 and not layer_9:
        return {
            "action": "stop",
            "next_first_battle": next_first,
            "buff_mode": "none",
            "buffs": [],
            "stop_after_battle": True,
            "reason": "layer_9_disabled",
        }

    if layer_num == 10 and not layer_10:
        return {
            "action": "stop",
            "next_first_battle": next_first,
            "buff_mode": "none",
            "buffs": [],
            "stop_after_battle": True,
            "reason": "layer_10_disabled",
        }

    return {
        "action": "battle",
        "next_first_battle": next_first,
        "buff_mode": "none",
        "buffs": [],
        "stop_after_battle": layer_num == 10,
        "reason": "battle_layer_10" if layer_num == 10 else "battle_layer",
    }


def is_monday_maintenance_window(now_dt: datetime) -> tuple[bool, datetime | None]:
    """Return (True, 09:00 target) during Monday 00:00–07:59 Shanghai time."""
    if now_dt.weekday() == 0 and now_dt.hour < 8:
        return True, now_dt.replace(hour=9, minute=0, second=0, microsecond=0)
    return False, None


def next_monday_secret_target(now_dt: datetime, *, hour: int = 10, minute: int = 0) -> datetime:
    """Return next Monday's Secret run target (naive Shanghai datetime)."""
    days_ahead = 7 - now_dt.weekday()
    return (now_dt + timedelta(days=days_ahead)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )


def parse_secret_total_time_cleared(text: object) -> bool:
    """Return True ONLY when total-time OCR positively proves all 10 floors are cleared.

    Rejects empty strings, garbled OCR without a ``MM:SS`` duration, and any ``尚未`` / ``未通``
    / ``未解锁`` text (fixing the false-positive ``'尚未' not in ''`` bug).
    """
    cleaned = str(text or "").strip().replace(" ", "")
    if not cleaned:
        return False
    if any(marker in cleaned for marker in ("尚未", "未通", "未解锁", "尚末")):
        return False
    return bool(_CLEAR_TIME_RE.search(cleaned))


def parse_layer_numeral(text: object) -> int | None:
    """Extract Secret floor number 1..10 from a row title such as ``妖刀·贰式`` or ``拾·隐去``."""
    raw = str(text or "").strip()
    if not raw:
        return None
    # Prefer traditional Chinese numerals (壹..拾) first so stray digits/characters don't collide
    for ch in ("拾", "玖", "捌", "柒", "陆", "陸", "伍", "肆", "叁", "參", "贰", "貳", "武", "壹"):
        if ch in raw:
            return _LAYER_CHAR_MAP[ch]
    # Also support 「十」..「一」 when preceded/followed by 式/层/·
    m = re.search(r"[·•.\s]?([一二三四五六七八九十])[式层]", raw)
    if m:
        return _LAYER_CHAR_MAP.get(m.group(1))
    return None


def _norm_token(item: Any) -> dict[str, Any] | None:
    if isinstance(item, dict):
        text = str(item.get("text", "") or "").strip()
        if not text:
            return None
        left = float(item.get("left", item.get("cx", 0.0)))
        top = float(item.get("top", item.get("cy", 0.0)))
        right = float(item.get("right", left))
        bottom = float(item.get("bottom", top))
        cx = float(item.get("cx", (left + right) / 2.0))
        cy = float(item.get("cy", (top + bottom) / 2.0))
        return {"text": text, "left": left, "top": top, "right": right, "bottom": bottom, "cx": cx, "cy": cy}
    text = str(getattr(item, "text", getattr(item, "ocr_text", "")) or "").strip()
    if not text:
        return None
    if hasattr(item, "left") and hasattr(item, "top") and hasattr(item, "right") and hasattr(item, "bottom"):
        left = float(item.left)
        top = float(item.top)
        right = float(item.right)
        bottom = float(item.bottom)
        cx = float(getattr(item, "cx", (left + right) / 2.0))
        cy = float(getattr(item, "cy", (top + bottom) / 2.0))
        return {"text": text, "left": left, "top": top, "right": right, "bottom": bottom, "cx": cx, "cy": cy}
    box = getattr(item, "box", None)
    if box is not None:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        if xs and ys:
            left, right = min(xs), max(xs)
            top, bottom = min(ys), max(ys)
            return {
                "text": text,
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "cx": (left + right) / 2.0,
                "cy": (top + bottom) / 2.0,
            }
    return None


def extract_secret_unpassed_layer(
    tokens: Iterable[Any],
    *,
    frame_w: int = 1280,
    frame_h: int = 720,
) -> tuple[int, tuple[int, int, int, int]] | None:
    """Locate the first unlocked-but-unpassed (``未通关``) Secret layer and its click bbox.

    Strictly rejects ``未解锁`` (locked floors) so Secret never clicks locked rows.
    Resolves layer number via row title Chinese numeral (``壹..拾``) first, then falls back
    to jade reward count (``layer * 7``) or Layer-1 gold reward (``10000``/``18000``).
    """
    normed = [t for t in (_norm_token(item) for item in (tokens or ())) if t is not None]
    if not normed:
        return None

    unpassed_candidates = []
    for t in normed:
        txt = t["text"].replace(" ", "")
        if "解锁" in txt or "锁" in txt:
            continue
        if "未通关" not in txt:
            continue
        # Status column lives on the right half of the left floor panel (x ~ 415..565, y ~ 115..635)
        if not (frame_w * 0.30 <= t["cx"] <= frame_w * 0.46 and frame_h * 0.15 <= t["cy"] <= frame_h * 0.89):
            continue
        unpassed_candidates.append(t)

    if not unpassed_candidates:
        return None

    # Pick the topmost unpassed floor
    unpassed_candidates.sort(key=lambda item: item["cy"])
    target = unpassed_candidates[0]
    ty = target["cy"]

    # 1. Primary: match Chinese floor numeral on row title (left of status, ~30-55px above status)
    title_candidates = []
    for t in normed:
        if frame_w * 0.14 <= t["cx"] <= frame_w * 0.32 and (ty - frame_h * 0.115) <= t["cy"] <= (ty + frame_h * 0.03):
            layer_num = parse_layer_numeral(t["text"])
            if layer_num is not None:
                title_candidates.append((abs(t["cy"] - (ty - 40.0)), layer_num))
    if title_candidates:
        title_candidates.sort(key=lambda x: x[0])
        layer_num = title_candidates[0][1]
        bbox = (
            int(round(target["left"])),
            int(round(target["top"])),
            max(10, int(round(target["right"] - target["left"]))),
            max(10, int(round(target["bottom"] - target["top"]))),
        )
        return layer_num, bbox

    # 2. Fallback: match jade count (7..70, multiple of 7) or Layer-1 gold (10000 / 18000) in same row
    jade_candidates = []
    gold_layer_1 = False
    for t in normed:
        if (ty - frame_h * 0.03) <= t["cy"] <= (ty + frame_h * 0.10):
            if frame_w * 0.22 <= t["cx"] <= frame_w * 0.29:
                m = _JADE_DIGIT_RE.search(t["text"])
                if m:
                    val = int(m.group(1))
                    if 7 <= val <= 70 and val % 7 == 0:
                        jade_candidates.append(val // 7)
            if frame_w * 0.27 <= t["cx"] <= frame_w * 0.34:
                mg = _GOLD_DIGIT_RE.search(t["text"])
                if mg and int(mg.group(1)) in (10000, 18000):
                    gold_layer_1 = True
    if jade_candidates:
        bbox = (
            int(round(target["left"])),
            int(round(target["top"])),
            max(10, int(round(target["right"] - target["left"]))),
            max(10, int(round(target["bottom"] - target["top"]))),
        )
        return jade_candidates[0], bbox
    if gold_layer_1:
        bbox = (
            int(round(target["left"])),
            int(round(target["top"])),
            max(10, int(round(target["right"] - target["left"]))),
            max(10, int(round(target["bottom"] - target["top"]))),
        )
        return 1, bbox

    return None


def should_share_secret(*, cleared_all: bool, already_shared_this_week: bool) -> bool:
    """Only share weekly Secret when full clear is confirmed AND not yet shared this week."""
    return bool(cleared_all and not already_shared_this_week)
