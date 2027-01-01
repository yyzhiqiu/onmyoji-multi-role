"""Pure-Python recognition, filtering, and patrol scheduling for 鑫鑫子福利寮道馆.

Kept free of ``cv2`` / ``numpy`` imports so unit tests run directly under plain
Python 3.10+ in CI and local environments.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta
import re
from typing import Iterable, Sequence

from module.ocr.vision_ocr import OcrToken, extract_ocr_tokens, normalize_ocr_text

_WAN_RE = re.compile(r"^(\d+)[万萬]+$")
_PANEL_BOUNTY_OCR_FALLBACK_RE = re.compile(r"^(\d{2,3})[力方刀丁7]$")
_PANEL_BARE_BOUNTY_RE = re.compile(r"^(\d{2,3})$")
_WAN_SEARCH_RE = re.compile(r"(\d+)[万萬]")
_PEOPLE_RE = re.compile(r"(\d+)\s*人?")
_WINS_RE = re.compile(r"(\d+)\s*次?")
_ZERO_LIKE_CHARS = frozenset({"0", "o", "O", "〇"})
_ZERO_WINS_RE = re.compile(r"^[0oO〇]次?$")
_REMAIN_INLINE_RE = re.compile(r"可挑战机会[:：]?(\d+)")
_DONE_TODAY_MARKERS = (
    "已挑战成功",
    "今日道馆已",
    "已成功突破",
    "今日已突破",
    "今日已挑战成功",
    "挑战已完成",
    "已攻破今日",
)
_VOTED_WAIT_MARKERS = ("已投票", "等待其他", "等待成员", "等待寮友")
_KEEP_VOTE_TALLY_RE = re.compile(r"保留[:：\s]*(\d+)")
_AGAIN_VOTE_TALLY_RE = re.compile(r"再战[:：\s]*(\d+)")
_KEEP_VOTE_ZERO_RE = re.compile(r"保留[:：\s]*[oO〇]$")
_AGAIN_VOTE_ZERO_RE = re.compile(r"再战[:：\s]*[oO〇]$")
_PURE_DIGIT_RE = re.compile(r"^(\d+)$")
_MASTER_MARKERS = ("馆主", "第一阵容", "第二阵容", "挑战馆主")
_CD_MIN_SEC_RE = re.compile(r"(\d{1,2})\s*分(?:钟)?\s*(\d{1,2})\s*秒")
_CD_MIN_ONLY_RE = re.compile(r"(\d{1,2})\s*分(?:钟)?")
_CD_SEC_ONLY_RE = re.compile(r"(\d{1,3})\s*秒")
_CD_CLOCK_RE = re.compile(r"(?<!\d)(\d{1,2})[:：](\d{2})(?!\d)")

# Create-dokan button saturation thresholds calibrated from real 2026 screenshot:
# greyed-out (already created): mean_sat ~ 0.097, colorful_ratio ~ 0.006
# colored (needs creation):     mean_sat ~ 0.317+, colorful_ratio ~ 0.389+
CREATE_DOKAN_MIN_MEAN_SAT = 0.18
CREATE_DOKAN_MIN_COLORFUL_RATIO = 0.14
# Welfare guilds occasionally have 1-4 stray barrier masters; require total of all 4 masks < 5 (<= 4)
MAX_WELFARE_MASK_TOTAL = 4

# Opened Daruma reward basket bottom-center HSV thresholds calibrated on real
# 2026 Dokan post-member reward screenshot (16:9 1280x720 + direct + wide):
#   positive: warm=0.445..0.547, red=0.180..0.223, gold=0.267..0.324, blue_beads=0.035..0.044
#   negative: warm=0.005..0.061, red=0.000..0.015, gold=0.005..0.042, blue_beads=0.000..0.018
DARUMA_BASKET_MIN_WARM_RATIO = 0.22
DARUMA_BASKET_MIN_RED_RATIO = 0.07
DARUMA_BASKET_MIN_GOLD_RATIO = 0.08
DARUMA_BASKET_MIN_BLUE_RATIO = 0.014
_REWARD_COUNT_TOKEN_RE = re.compile(r"^(?:\d{1,7}|\d{1,4}万)$")
_DARUMA_BASKET_EXCLUDE_MARKERS = ("今日可挑战机会", "防守人数", "防守成功")

_DOKAN_NOTICE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("need_create_dokan", ("未建立道馆", "尚未建立道馆", "先建立道馆", "建立道馆后", "没有建立道馆", "请先建立")),
    ("no_permission", ("权限不足", "没有权限", "无权限", "只有会长", "仅会长", "会长或副会长", "副会长才")),
    ("insufficient_funds", ("资金不足", "寮资金不足", "阴阳寮资金不足")),
    ("insufficient_medals", ("勋章不足", "寮勋章不足", "阴阳寮勋章不足")),
    ("not_open_time", ("未开放", "不在开放", "已过开放", "活动已结束", "今日次数已用完", "挑战次数不足", "没有挑战机会", "机会已用完", "已挑战成功", "今日已突破", "已成功突破")),
    ("abandon_wait", ("后才能放弃", "分钟后可放弃", "秒后可放弃", "暂不可放弃")),
    ("cooldown", ("冷却", "还需等待", "距离下次", "间隔", "分钟后再", "分钟后可", "秒后再", "稍后再试", "操作过于频繁")),
    ("other_activity_busy", ("其他活动", "活动进行中", "已有道馆正在", "已开启道馆")),
    ("target_taken", ("已被他人", "他人击破", "被他人击破", "击破", "挑战其他道馆", "请尝试挑战其他", "正在被其他", "正在被挑战", "已被攻破", "已被其他", "已被挑战", "处于保护", "保护期", "无法挑战", "不可挑战", "已失效")),
)


@dataclass(frozen=True)
class RightPanelCard:
    """Single guild entry parsed from the right-hand recommendation drawer."""

    bounty_wan: int
    guild_name: str
    cx: float
    cy: float
    bounty_top: float
    bounty_bottom: float


@dataclass(frozen=True)
class DokanDetailInfo:
    """Parsed fields from the center dokan detail popup card."""

    anchor_x: float
    anchor_y: float
    defense_people: int | None
    defense_wins: int | None
    challenge_cost_wan: int | None
    master_title: str
    mask_slots: tuple[int | None, int | None, int | None, int | None]
    any_mask_nonzero: bool
    all_masks_zero: bool


@dataclass(frozen=True)
class WelfareCandidate:
    """Strictly verified welfare dokan candidate eligible for ranking."""

    guild_name: str
    bounty_wan: int
    defense_people: int
    challenge_cost_wan: int | None = None
    page_index: int = 0
    card_cx: float = 0.0
    card_cy: float = 0.0


def rank_welfare_candidates(
    candidates: Sequence[WelfareCandidate],
) -> list[WelfareCandidate]:
    """Rank strictly verified welfare guilds: most defense_people first, then highest bounty."""
    return sorted(
        candidates,
        key=lambda c: (-int(c.defense_people), -int(c.bounty_wan), int(c.page_index)),
    )


def tokens_from_ocr_words(
    words: Iterable[object] | None,
    *,
    min_score: float = 0.45,
    offset: tuple[float, float] = (0.0, 0.0),
) -> list[OcrToken]:
    """Convert raw OCR results to typed :class:`OcrToken` objects."""
    return extract_ocr_tokens(words, min_score=min_score, offset=offset)


def parse_remain_attack_count(tokens: Sequence[OcrToken], *, img_height: int = 720) -> int | None:
    """Read remaining daily dokan attack count from bottom banner OCR tokens.

    Returns ``0``, ``1``, ``2``, or ``None`` if unreadable.
    """
    bottom_min_y = max(0.0, float(img_height) - 150.0)
    bottom_tokens = [t for t in tokens if t.cy >= bottom_min_y]
    search_pool = bottom_tokens if bottom_tokens else list(tokens)

    for tok in search_pool:
        txt = normalize_ocr_text(tok.text)
        if any(m in txt for m in _DONE_TODAY_MARKERS):
            return 0
        m = _REMAIN_INLINE_RE.search(txt)
        if m:
            return int(m.group(1))

    # Handle OCR splitting "今日可挑战机会：" and "2次" into adjacent tokens on the same row.
    for tok in search_pool:
        txt = normalize_ocr_text(tok.text)
        if "挑战机会" not in txt and "可挑战" not in txt:
            continue
        for other in search_pool:
            if other is tok:
                continue
            if abs(other.cy - tok.cy) > 28.0:
                continue
            if other.left < tok.left - 10.0 or other.left - tok.right > 160.0:
                continue
            otxt = normalize_ocr_text(other.text)
            m = re.match(r"^(\d+)次?$", otxt)
            if m:
                return int(m.group(1))
            if _ZERO_WINS_RE.match(otxt):
                return 0
    return None


def parse_guild_funds_wan(
    tokens: Sequence[OcrToken],
    *,
    img_width: int = 1280,
    panel_x_min: float | None = None,
) -> int | None:
    """Read current guild funds (e.g. ``200万``) from the top status bar."""
    px_min = float(max(0, img_width - 260)) if panel_x_min is None else float(panel_x_min)
    left_min = float(img_width) * 0.40
    candidates: list[tuple[float, int]] = []
    for tok in tokens:
        if tok.cy > 82.0 or tok.cx < left_min or tok.cx >= px_min:
            continue
        txt = normalize_ocr_text(tok.text)
        m = _WAN_SEARCH_RE.search(txt)
        if m:
            candidates.append((tok.score, int(m.group(1))))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def parse_right_panel_bounty_cards(
    tokens: Sequence[OcrToken],
    *,
    img_width: int = 1280,
    panel_x_min: float | None = None,
) -> list[RightPanelCard]:
    """Extract guild cards visible in the right-hand recommendation panel."""
    px_min = float(max(0, img_width - 260)) if panel_x_min is None else float(panel_x_min)
    panel_tokens = [t for t in tokens if t.cx >= px_min and 40.0 <= t.cy <= 625.0]

    bounty_tokens: list[tuple[OcrToken, int]] = []
    for tok in panel_tokens:
        if not (55.0 <= tok.cy <= 605.0):
            continue
        txt = normalize_ocr_text(tok.text)
        m = _WAN_RE.match(txt)
        if not m:
            continue
        bounty_tokens.append((tok, int(m.group(1))))

    # Deduplicate overlapping bounty reads vertically, keeping highest confidence.
    bounty_tokens.sort(key=lambda item: item[0].cy)
    deduped: list[tuple[OcrToken, int]] = []
    for tok, wan in bounty_tokens:
        if deduped and abs(tok.cy - deduped[-1][0].cy) < 42.0:
            if tok.score > deduped[-1][0].score:
                deduped[-1] = (tok, wan)
        else:
            deduped.append((tok, wan))

    # Salvage cards whose 「万」 glyph was misread by OCR (e.g. "553万" -> "5537" / "553力" or "553")
    # strictly in the bounty pill x-band and only when a guild-name token sits directly beneath it.
    bounty_x_min = float(max(px_min, img_width - 140))
    bounty_x_max = float(img_width - 45)
    for tok in panel_tokens:
        if not (55.0 <= tok.cy <= 605.0) or not (bounty_x_min <= tok.cx <= bounty_x_max):
            continue
        if any(abs(tok.cy - existing_tok.cy) < 42.0 for existing_tok, _ in deduped):
            continue
        txt = normalize_ocr_text(tok.text)
        m_fb = _PANEL_BOUNTY_OCR_FALLBACK_RE.match(txt) or _PANEL_BARE_BOUNTY_RE.match(txt)
        if not m_fb:
            continue
        wan_val = int(m_fb.group(1))
        if wan_val < 50:
            continue
        has_name_below = False
        for other in panel_tokens:
            if other is tok:
                continue
            dy = other.top - tok.bottom
            if not (-8.0 <= dy <= 45.0) or abs(other.cx - tok.cx) > 55.0:
                continue
            otxt = normalize_ocr_text(other.text)
            if not otxt or _WAN_RE.match(otxt) or otxt.isdigit():
                continue
            if otxt in ("推荐", "最强", "刷新", "30"):
                continue
            has_name_below = True
            break
        if has_name_below:
            deduped.append((tok, wan_val))
    deduped.sort(key=lambda item: item[0].cy)

    cards: list[RightPanelCard] = []
    for tok, wan in deduped:
        best_name = ""
        best_dy = 999.0
        for other in panel_tokens:
            if other is tok:
                continue
            dy = other.top - tok.bottom
            if not (-8.0 <= dy <= 55.0):
                continue
            otxt = normalize_ocr_text(other.text)
            if not otxt or _WAN_RE.match(otxt) or otxt.isdigit():
                continue
            if otxt in ("推荐", "最强", "刷新", "30"):
                continue
            if dy < best_dy:
                best_dy = dy
                best_name = otxt
        cards.append(
            RightPanelCard(
                bounty_wan=wan,
                guild_name=best_name,
                cx=tok.cx,
                cy=tok.cy,
                bounty_top=tok.top,
                bounty_bottom=tok.bottom,
            )
        )
    return cards


def _guild_names_compatible(expected_name: str, observed_name: str) -> bool:
    """Return True when two OCR reads plausibly refer to the same guild name.

    Handles rare-character OCR drift across frames (e.g. "时光" vs "时光在尊" for "时光荏苒").
    """
    a = normalize_ocr_text(expected_name)
    b = normalize_ocr_text(observed_name)
    if not a or not b or a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= 2 and shorter in longer:
        return True
    shared = sum(1 for ch in set(shorter) if ch in set(longer))
    if len(shorter) <= 2:
        return shared >= 1 and (shared / max(1, len(set(shorter)))) >= 0.5
    return shared >= 2 and (shared / max(1, len(set(shorter)))) >= 0.5


def match_right_panel_card(
    cards: Sequence[RightPanelCard],
    target_name: str,
    target_bounty: int,
) -> RightPanelCard | None:
    """Match a previously verified guild card on the right panel tolerating rare-char OCR drift."""
    same_bounty = [c for c in cards if int(c.bounty_wan) == int(target_bounty)]
    if not same_bounty:
        return None
    norm_target = normalize_ocr_text(target_name)
    for c in same_bounty:
        norm_obs = normalize_ocr_text(c.guild_name)
        if not norm_target or not norm_obs or norm_obs == norm_target:
            return c
    for c in same_bounty:
        if _guild_names_compatible(norm_target, c.guild_name):
            return c
    return None


def viewport_signature(cards: Sequence[RightPanelCard]) -> tuple[tuple[str, int], ...]:
    """Stable signature of the visible right-panel cards for scroll-end detection."""
    return tuple((c.guild_name, c.bounty_wan) for c in cards)


def parse_card_crop_tokens(
    tokens: Sequence[OcrToken],
    *,
    badge_keyword: str = "鑫",
    min_badge_score: float = 0.70,
) -> tuple[bool, int | None, str]:
    """Inspect OCR tokens from an isolated single right-panel card crop.

    Only accepts ``badge_keyword`` when located in the upper crest zone (strictly
    above the bounty row), so a guild whose *name* happens to contain the keyword
    will not spoof the guild crest.
    """
    kw = normalize_ocr_text(badge_keyword) or "鑫"
    bounty_tok: OcrToken | None = None
    bounty_wan: int | None = None
    for tok in tokens:
        txt = normalize_ocr_text(tok.text)
        m = _WAN_RE.match(txt)
        if m and (bounty_tok is None or tok.score > bounty_tok.score):
            bounty_tok = tok
            bounty_wan = int(m.group(1))

    guild_name = ""
    if bounty_tok is not None:
        best_dy = 999.0
        for tok in tokens:
            if tok is bounty_tok:
                continue
            dy = tok.top - bounty_tok.bottom
            if not (-8.0 <= dy <= 55.0):
                continue
            txt = normalize_ocr_text(tok.text)
            if not txt or _WAN_RE.match(txt) or txt.isdigit():
                continue
            if dy < best_dy:
                best_dy = dy
                guild_name = txt

    badge_max_y = (bounty_tok.cy - 10.0) if bounty_tok is not None else 95.0
    has_badge = False
    for tok in tokens:
        if tok.score < min_badge_score:
            continue
        if tok.cy >= badge_max_y:
            continue
        txt = normalize_ocr_text(tok.text)
        if kw in txt:
            has_badge = True
            break

    return has_badge, bounty_wan, guild_name


def _parse_mask_token_value(text: str) -> tuple[int | None, bool]:
    """Parse a single OCR token inside the 2x2 barrier mask count area.

    Returns ``(value, is_nonzero_digit_seen)``. Fail-closed: any ASCII digit
    ``1-9`` immediately flags ``is_nonzero_digit_seen=True``.
    """
    cleaned = normalize_ocr_text(text)
    if not cleaned:
        return None, False
    if cleaned.isdigit():
        val = int(cleaned)
        return val, val > 0
    if cleaned in _ZERO_LIKE_CHARS:
        return 0, False
    nonzero_match = re.search(r"([1-9]\d*)", cleaned)
    if nonzero_match:
        return int(nonzero_match.group(1)), True
    if cleaned.strip(".,:;'\"`·•-") in _ZERO_LIKE_CHARS:
        return 0, False
    return None, False


def parse_mask_quadrants(
    raw_tokens: Sequence[OcrToken],
    up2_tokens: Sequence[OcrToken],
    *,
    crop_width: float = 205.0,
    crop_height: float = 110.0,
) -> tuple[tuple[int | None, int | None, int | None, int | None], bool]:
    """Merge 1x and 2x-upscaled OCR tokens over the 2x2 mask area.

    Quadrant order: ``(top_left_black, top_right_gold, bottom_left_red, bottom_right_white)``.
    Fail-closed: any positive integer at either scale marks that quadrant nonzero
    and sets ``any_mask_nonzero=True``.
    """
    mid_x = max(1.0, float(crop_width) / 2.0)
    mid_y = max(1.0, float(crop_height) / 2.0)
    slots: list[int | None] = [None, None, None, None]
    any_nonzero = False

    def _consume(tok_list: Sequence[OcrToken], scale: float) -> None:
        nonlocal any_nonzero
        for tok in tok_list:
            val, saw_nz = _parse_mask_token_value(tok.text)
            if val is None and not saw_nz:
                continue
            cx = tok.cx * scale
            cy = tok.cy * scale
            q = (0 if cy < mid_y else 2) + (0 if cx < mid_x else 1)
            if saw_nz or (val is not None and val > 0):
                any_nonzero = True
                if val is not None:
                    prev = slots[q]
                    slots[q] = val if prev is None else max(prev, val)
            elif val == 0:
                if slots[q] is None:
                    slots[q] = 0

    _consume(raw_tokens, 1.0)
    _consume(up2_tokens, 0.5)
    return (slots[0], slots[1], slots[2], slots[3]), any_nonzero


def find_defense_people_anchor(tokens: Sequence[OcrToken]) -> tuple[float, float] | None:
    """Locate the ``防守人数`` label center ``(cx, cy)`` in full-frame OCR tokens."""
    best: OcrToken | None = None
    for tok in tokens:
        txt = normalize_ocr_text(tok.text)
        if "防守人数" in txt:
            if best is None or tok.score > best.score:
                best = tok
    if best is None:
        return None
    return (best.cx, best.cy)


def parse_detail_card(
    full_tokens: Sequence[OcrToken],
    mask_raw_tokens: Sequence[OcrToken],
    mask_up2_tokens: Sequence[OcrToken],
    *,
    anchor_x: float,
    anchor_y: float,
    full_scale: float = 0.5,
    mask_crop_size: tuple[float, float] = (205.0, 110.0),
) -> DokanDetailInfo:
    """Parse defense people, defense wins, challenge cost, master title, and 4 masks.

    ``full_tokens`` may come from a 2x-upscaled detail crop (``full_scale=0.5``)
    or a 1x crop (``full_scale=1.0``). Relative positions are scaled consistently.
    """
    scaled_full = [
        OcrToken(
            text=t.text,
            score=t.score,
            cx=t.cx * full_scale,
            cy=t.cy * full_scale,
            left=t.left * full_scale,
            top=t.top * full_scale,
            right=t.right * full_scale,
            bottom=t.bottom * full_scale,
        )
        for t in full_tokens
    ]

    people_lbl: OcrToken | None = None
    wins_lbl: OcrToken | None = None
    master_title = ""
    for tok in scaled_full:
        txt = normalize_ocr_text(tok.text)
        if "防守人数" in txt and (people_lbl is None or tok.score > people_lbl.score):
            people_lbl = tok
        if "防守成功" in txt and (wins_lbl is None or tok.score > wins_lbl.score):
            wins_lbl = tok
        if "馆主" in txt and (not master_title or len(txt) > len(master_title)):
            master_title = txt

    defense_people: int | None = None
    if people_lbl is not None:
        inline = re.search(r"防守人数[:：]?(\d+)", normalize_ocr_text(people_lbl.text))
        if inline:
            defense_people = int(inline.group(1))
        else:
            best_dy = 999.0
            for tok in scaled_full:
                if tok is people_lbl:
                    continue
                dy = tok.top - people_lbl.bottom
                if not (-10.0 <= dy <= 55.0) or abs(tok.cx - people_lbl.cx) > 75.0:
                    continue
                txt = normalize_ocr_text(tok.text)
                if "防守" in txt:
                    continue
                m = _PEOPLE_RE.match(txt)
                if m and dy < best_dy:
                    best_dy = dy
                    defense_people = int(m.group(1))

    defense_wins: int | None = None
    if wins_lbl is not None:
        inline = re.search(r"防守成功[:：]?(\d+)", normalize_ocr_text(wins_lbl.text))
        if inline:
            defense_wins = int(inline.group(1))
        else:
            best_dy = 999.0
            for tok in scaled_full:
                if tok is wins_lbl:
                    continue
                dy = tok.top - wins_lbl.bottom
                if not (-10.0 <= dy <= 55.0) or abs(tok.cx - wins_lbl.cx) > 75.0:
                    continue
                txt = normalize_ocr_text(tok.text)
                if "防守" in txt or "万" in txt:
                    continue
                m = _WINS_RE.match(txt)
                if m and dy < best_dy:
                    best_dy = dy
                    defense_wins = int(m.group(1))
                elif _ZERO_WINS_RE.match(txt) and dy < best_dy:
                    best_dy = dy
                    defense_wins = 0

    challenge_cost_wan: int | None = None
    ref_x = wins_lbl.cx if wins_lbl is not None else (people_lbl.cx if people_lbl is not None else None)
    ref_y = wins_lbl.cy if wins_lbl is not None else (people_lbl.cy + 65.0 if people_lbl is not None else None)
    # The real challenge cost badge sits directly beneath 「挑战」 (~dx=+84, dy=+67 from 「防守成功」).
    # Rejecting tokens above 「防守成功」 prevents neighboring map guild pins (e.g. 375万) from spoofing cost.
    cost_candidates: list[tuple[float, int]] = []
    for tok in scaled_full:
        txt = normalize_ocr_text(tok.text)
        m = _WAN_RE.match(txt)
        if not m:
            continue
        if ref_x is not None and not (ref_x + 25.0 <= tok.cx <= ref_x + 140.0):
            continue
        if ref_y is not None and tok.cy < ref_y + 25.0:
            continue
        dist = (
            abs(tok.cx - (ref_x + 84.0)) + abs(tok.cy - (ref_y + 67.0))
            if (ref_x is not None and ref_y is not None)
            else 0.0
        )
        cost_candidates.append((dist, int(m.group(1))))
    if cost_candidates:
        cost_candidates.sort(key=lambda item: item[0])
        challenge_cost_wan = cost_candidates[0][1]

    mask_slots, any_mask_nonzero = parse_mask_quadrants(
        mask_raw_tokens,
        mask_up2_tokens,
        crop_width=mask_crop_size[0],
        crop_height=mask_crop_size[1],
    )
    all_masks_zero = (not any_mask_nonzero) and all(v == 0 for v in mask_slots)

    return DokanDetailInfo(
        anchor_x=float(anchor_x),
        anchor_y=float(anchor_y),
        defense_people=defense_people,
        defense_wins=defense_wins,
        challenge_cost_wan=challenge_cost_wan,
        master_title=master_title,
        mask_slots=mask_slots,
        any_mask_nonzero=any_mask_nonzero,
        all_masks_zero=all_masks_zero,
    )


def is_strict_xin_welfare_dokan(
    card_has_xin: bool,
    detail: DokanDetailInfo | None,
    *,
    min_people: int = 0,
    guild_funds_wan: int | None = None,
    max_mask_total: int = MAX_WELFARE_MASK_TOTAL,
) -> tuple[bool, str]:
    """Fail-closed gate for 鑫鑫子福利寮道馆.

    Requires ALL of:
    1. Guild crest contains ``鑫`` (from isolated right-panel card crop).
    2. All 4 barrier mask tiers readable and their sum <= ``max_mask_total``
       (default 4, i.e. strictly < 5, allowing 1-4 stray barrier masters while
       still blocking normal guilds).
       Note: ``防守成功`` is NOT required to be 0 because every guild that farms
       a welfare dokan and abandons at the master increments ``防守成功`` (+1).
    3. Defense people readable and >= ``max(1, min_people)``.
    4. When both guild funds and challenge cost are readable, funds >= cost.
    """
    if not card_has_xin:
        return False, "badge_mismatch"
    if detail is None:
        return False, "detail_missing"
    limit = max(0, int(max_mask_total))
    known_total = sum(int(v) for v in detail.mask_slots if v is not None)
    if known_total > limit:
        return False, f"mask_total={known_total}>{limit}({detail.mask_slots})"
    if any(v is None for v in detail.mask_slots):
        return False, f"mask_incomplete={detail.mask_slots}"
    if detail.defense_people is None:
        return False, "defense_people_unreadable"
    required_people = max(1, int(min_people or 0))
    if detail.defense_people < required_people:
        return False, f"people_too_few={detail.defense_people}<{required_people}"
    if (
        guild_funds_wan is not None
        and detail.challenge_cost_wan is not None
        and guild_funds_wan < detail.challenge_cost_wan
    ):
        return False, f"insufficient_funds={guild_funds_wan}<{detail.challenge_cost_wan}"
    return True, "ok"


ALL_WEEKDAYS = frozenset({1, 2, 3, 4, 5, 6, 7})
_CN_WEEKDAY_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
_WEEKDAY_CN_LABELS = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}


def parse_patrol_weekdays(raw: object) -> frozenset[int]:
    """Parse weekly patrol days into ISO weekday integers ``1..7`` (1=Mon .. 7=Sun).

    Accepts CSV (``'1,3,5'``), compact digits (``'135'``), Chinese separators/names
    (``'一三五'``, ``'周一、周三、周五'``, ``'周日'``), iterables of ints, or empty/``'每天'``
    (all 7 days). Always returns a non-empty subset of ``{1..7}``.
    """
    if raw is None:
        return ALL_WEEKDAYS
    if isinstance(raw, (set, frozenset, list, tuple)):
        days = {int(x) for x in raw if isinstance(x, int) and not isinstance(x, bool) and 1 <= int(x) <= 7}
        return frozenset(days) if days else ALL_WEEKDAYS
    text = str(raw).strip()
    if not text or text.lower() in ("all", "*", "daily", "everyday") or "每天" in text or "每日" in text:
        return ALL_WEEKDAYS
    days: set[int] = set()
    for ch in text:
        if "1" <= ch <= "7":
            days.add(int(ch))
        elif ch in _CN_WEEKDAY_MAP:
            days.add(_CN_WEEKDAY_MAP[ch])
    return frozenset(days) if days else ALL_WEEKDAYS


def normalize_patrol_weekdays_str(raw: object) -> str:
    """Return canonical sorted CSV string like ``'1,3,5'`` or ``'1,2,3,4,5,6,7'``."""
    return ",".join(str(d) for d in sorted(parse_patrol_weekdays(raw)))


def format_patrol_weekdays_cn(raw: object) -> str:
    """Human-readable Chinese weekday summary (``'每天'`` or ``'周一、周三、周五'``)."""
    days = parse_patrol_weekdays(raw)
    if days == ALL_WEEKDAYS:
        return "每天"
    return "、".join(_WEEKDAY_CN_LABELS[d] for d in sorted(days))


def format_weekday_cn(day_or_dt: int | datetime) -> str:
    """Format an ISO weekday (1..7) or datetime into ``'周一'..'周日'``."""
    iso = day_or_dt.isoweekday() if isinstance(day_or_dt, datetime) else int(day_or_dt)
    return _WEEKDAY_CN_LABELS.get(iso, f"周{iso}")


def format_next_patrol_day_label(now_dt: datetime, target_dt: datetime) -> str:
    """Format next patrol target cleanly: ``今日 HH:MM`` / ``明日 HH:MM`` / ``MM-DD HH:MM（周X）``."""
    hm = target_dt.strftime("%H:%M")
    delta_days = (target_dt.date() - now_dt.date()).days
    if delta_days == 0:
        return f"今日 {hm}"
    if delta_days == 1:
        return f"明日 {hm}"
    return f"{target_dt.strftime('%m-%d')} {hm}（{format_weekday_cn(target_dt)}）"


def next_allowed_patrol_start(
    now_dt: datetime,
    start_hm: tuple[int, int],
    *,
    allowed_weekdays: object = None,
    include_today: bool = True,
) -> datetime:
    """Find the earliest date (>= today or >= tomorrow) matching ``allowed_weekdays`` at ``start_hm``."""
    eff = parse_patrol_weekdays(allowed_weekdays) if allowed_weekdays is not None else ALL_WEEKDAYS
    start_offset = 0 if include_today else 1
    for offset in range(start_offset, start_offset + 8):
        cand = (now_dt + timedelta(days=offset)).replace(
            hour=start_hm[0], minute=start_hm[1], second=0, microsecond=0
        )
        if cand.isoweekday() in eff:
            return cand
    return (now_dt + timedelta(days=start_offset)).replace(
        hour=start_hm[0], minute=start_hm[1], second=0, microsecond=0
    )


def parse_hm(raw: object, default_hm: tuple[int, int]) -> tuple[int, int]:
    """Parse ``datetime.time`` or ``'HH:MM[:SS]'`` into ``(hour, minute)``."""
    if isinstance(raw, dt_time):
        return raw.hour, raw.minute
    text = str(raw or "").strip()
    parts = text.split(":")
    try:
        if len(parts) >= 2:
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h, m
    except ValueError:
        pass
    return default_hm


def compute_welfare_patrol_next_run(
    now_dt: datetime,
    *,
    start_hm: tuple[int, int] = (20, 20),
    end_hm: tuple[int, int] = (21, 20),
    interval_min: int = 5,
    peak_start_hm: tuple[int, int] | None = (20, 30),
    peak_interval_min: int | None = 2,
    completed_today: bool = False,
    round2_grace_min: int = 0,
    cooldown_seconds: int | None = None,
    allowed_weekdays: object = None,
) -> tuple[datetime, bool, str]:
    """Compute the next patrol schedule timestamp for welfare dokan.

    Returns ``(next_run_dt, is_in_window_now, reason_code)``.
    - If today's weekday is not in ``allowed_weekdays``: jump directly to the next allowed
      weekday at ``start_hm`` (``in_window=False, reason='weekday_skipped'``).
    - Before ``start_hm``: schedule today ``start_hm`` (``in_window=False``).
    - At/after ``end_hm + round2_grace_min`` or ``completed_today``: schedule next allowed
      weekday ``start_hm`` (tomorrow when every day is allowed).
    - Inside ``[start_hm, effective_end)``:
      - Before ``peak_start_hm`` (default ``20:30``): use ``interval_min`` (default 5m), snapping
        cleanly to ``peak_start_hm`` if the step would overshoot it.
      - At/after ``peak_start_hm``: tighten to ``min(interval_min, peak_interval_min)`` (default 2m)
        for high-frequency welfare guild drops.
      - Always honors ``cooldown_seconds + 15s`` when longer.
    """
    eff_weekdays = parse_patrol_weekdays(allowed_weekdays) if allowed_weekdays is not None else ALL_WEEKDAYS
    today_start = now_dt.replace(hour=start_hm[0], minute=start_hm[1], second=0, microsecond=0)
    today_end = now_dt.replace(hour=end_hm[0], minute=end_hm[1], second=0, microsecond=0)
    if today_end <= today_start:
        today_end = today_start + timedelta(minutes=30)
    grace = max(0, int(round2_grace_min or 0))
    effective_end = today_end + timedelta(minutes=grace)
    next_day_start = next_allowed_patrol_start(
        now_dt, start_hm, allowed_weekdays=eff_weekdays, include_today=False
    )

    if now_dt.isoweekday() not in eff_weekdays:
        return next_day_start, False, "weekday_skipped"
    if completed_today:
        return next_day_start, False, "completed_today"
    if now_dt < today_start:
        return today_start, False, "before_window"
    if now_dt >= effective_end:
        return next_day_start, False, "after_window"

    base_min = max(1, int(interval_min or 5))
    today_peak: datetime | None = None
    if peak_start_hm is not None and peak_interval_min is not None:
        today_peak = now_dt.replace(
            hour=peak_start_hm[0], minute=peak_start_hm[1], second=0, microsecond=0
        )
        eff_min = min(base_min, max(1, int(peak_interval_min))) if now_dt >= today_peak else base_min
    else:
        eff_min = base_min

    step_sec = eff_min * 60
    has_cd = cooldown_seconds is not None and int(cooldown_seconds) > 0
    if has_cd:
        step_sec = max(step_sec, min(3600, int(cooldown_seconds) + 15))
    candidate = (now_dt + timedelta(seconds=step_sec)).replace(microsecond=0)
    if today_peak is not None and not has_cd and now_dt < today_peak < candidate:
        candidate = today_peak
    if candidate < effective_end:
        return candidate, True, "next_patrol"
    return next_day_start, True, "window_ended_next_patrol"


def compute_welfare_wave_wait(
    now_dt: datetime,
    *,
    refresh_start_hm: tuple[int, int] = (20, 30),
    end_hm: tuple[int, int] = (21, 20),
    wave_pause_min: int = 2,
    round2_grace_min: int = 0,
    cooldown_seconds: int | None = None,
    after_wave: bool = False,
) -> tuple[datetime | None, str]:
    """Compute in-place wait target on the Dokan map for pre-stage or between-wave pauses.

    Returns ``(wait_until_dt, action)`` where ``action`` is one of:
    - ``'prestage_wait'``: before ``refresh_start_hm`` (e.g. 20:25..20:30) — stay on map
      until ``refresh_start_hm`` sharp without spending medals, then start refreshing.
    - ``'wave_now'``: ready to scan/refresh immediately.
    - ``'wave_pause'``: after an unsuccessful wave — stay on map for ``max(wave_pause_min*60, cd+15)``
      and run the next 3-refresh wave if still before ``effective_end``.
    - ``'stop_window_ended'``: past ``effective_end`` (or next wave would land at/after ``effective_end``).
    """
    today_refresh = now_dt.replace(
        hour=refresh_start_hm[0], minute=refresh_start_hm[1], second=0, microsecond=0
    )
    today_end = now_dt.replace(hour=end_hm[0], minute=end_hm[1], second=0, microsecond=0)
    if today_end <= today_refresh:
        today_end = today_refresh + timedelta(minutes=30)
    grace = max(0, int(round2_grace_min or 0))
    effective_end = today_end + timedelta(minutes=grace)

    if now_dt >= effective_end:
        return None, "stop_window_ended"

    if not after_wave:
        if now_dt < today_refresh:
            return today_refresh, "prestage_wait"
        return None, "wave_now"

    step_sec = max(1, int(wave_pause_min or 2)) * 60
    if cooldown_seconds is not None and int(cooldown_seconds) > 0:
        step_sec = max(step_sec, min(3600, int(cooldown_seconds) + 15))
    candidate = (now_dt + timedelta(seconds=step_sec)).replace(microsecond=0)
    if candidate < today_refresh:
        candidate = today_refresh
    if candidate < effective_end:
        return candidate, "wave_pause"
    return None, "stop_window_ended"


def should_vote_battle_again(
    *,
    remain_before_round: int | None,
    rounds_completed_before: int,
    daily_max_rounds: int = 2,
) -> bool:
    """Decide post-abandon vote: True -> ``再战道馆``, False -> ``保留赏金``."""
    max_rounds = max(1, int(daily_max_rounds or 1))
    if max_rounds < 2:
        return False
    if rounds_completed_before + 1 >= max_rounds:
        return False
    if remain_before_round is not None and remain_before_round < 2:
        return False
    return True


def is_master_phase_text(tokens: Sequence[OcrToken]) -> bool:
    """Detect any boss/master phase banner text inside an active dokan lobby or battle."""
    for tok in tokens:
        txt = normalize_ocr_text(tok.text)
        if not txt:
            continue
        if any(marker in txt for marker in _MASTER_MARKERS):
            return True
    return False


def find_create_dokan_anchor(
    tokens: Sequence[OcrToken],
    *,
    img_height: int = 720,
) -> tuple[float, float] | None:
    """Locate the bottom-left ``建立道馆`` label center ``(cx, cy)``.

    Handles both standalone ``建立道馆`` tokens and merged bottom-bar tokens
    like ``我的道馆建立道馆`` by interpolating the substring center along
    ``[tok.left, tok.right]``.
    """
    min_y = max(0.0, float(img_height) - 160.0)
    best: tuple[float, float, float] | None = None  # (score, sub_cx, cy)
    for tok in tokens:
        if tok.cy < min_y or tok.left > 640.0:
            continue
        txt = normalize_ocr_text(tok.text)
        idx = txt.find("建立道馆")
        kw_len = 4
        if idx < 0:
            idx = txt.find("建立")
            kw_len = 2
            if idx < 0 or "道馆" not in txt:
                continue
        total_len = max(1, len(txt))
        frac = (idx + kw_len / 2.0) / float(total_len)
        width = max(0.0, tok.right - tok.left)
        sub_cx = tok.left + frac * width if width > 1.0 else tok.cx
        if best is None or tok.score > best[0]:
            best = (tok.score, sub_cx, tok.cy)
    if best is None:
        return None
    return (best[1], best[2])


def is_create_dokan_button_active(mean_sat: float, colorful_ratio: float) -> bool:
    """Return True when the ``建立道馆`` button is colored (guild has NOT built a dokan yet).

    Greyscale/disabled button (already established) yields ``mean_sat ~ 0.10``
    and ``colorful_ratio ~ 0.006``; colored icons yield ``>= 0.30`` and ``>= 0.38``.
    """
    return (
        float(mean_sat) >= CREATE_DOKAN_MIN_MEAN_SAT
        and float(colorful_ratio) >= CREATE_DOKAN_MIN_COLORFUL_RATIO
    )


def classify_dokan_notice(tokens: Sequence[OcrToken]) -> tuple[str | None, str]:
    """Classify any blocking toast or modal text during dokan create/refresh/challenge/abandon.

    Returns ``(category, matched_text)`` or ``(None, "")`` when no known notice is present.
    """
    texts = [normalize_ocr_text(t.text) for t in tokens if normalize_ocr_text(t.text)]
    if not texts:
        return None, ""
    joined = "|".join(texts)
    for category, keywords in _DOKAN_NOTICE_RULES:
        for kw in keywords:
            if kw in joined:
                for raw in texts:
                    if kw in raw:
                        return category, raw
                return category, kw
    return None, ""


def parse_cooldown_seconds(tokens: Sequence[OcrToken]) -> int | None:
    """Parse remaining cooldown duration in seconds from dokan notice OCR tokens.

    Supports ``X分Y秒``, ``X分钟``, ``Y秒``, and ``MM:SS`` forms; returns ``None``
    when no bounded duration (1..3600s) is present.
    """
    texts = [normalize_ocr_text(t.text) for t in tokens if normalize_ocr_text(t.text)]
    if not texts:
        return None
    joined = " ".join(texts)
    m = _CD_MIN_SEC_RE.search(joined)
    if m:
        sec = int(m.group(1)) * 60 + int(m.group(2))
        return sec if 1 <= sec <= 3600 else None
    m = _CD_CLOCK_RE.search(joined)
    if m:
        sec = int(m.group(1)) * 60 + int(m.group(2))
        return sec if 1 <= sec <= 3600 else None
    m = _CD_MIN_ONLY_RE.search(joined)
    if m:
        sec = int(m.group(1)) * 60
        return sec if 1 <= sec <= 3600 else None
    m = _CD_SEC_ONLY_RE.search(joined)
    if m:
        sec = int(m.group(1))
        return sec if 1 <= sec <= 3600 else None
    return None


def is_finding_dokan_map_by_ocr(tokens: Sequence[OcrToken]) -> bool:
    """Fallback map detection when template matching misses on alternate resolutions."""
    texts = [normalize_ocr_text(t.text) for t in tokens]
    joined = "|".join(texts)
    has_map_hint = any(k in joined for k in ("建立道馆", "防守战报", "我的道馆", "今日可挑战机会"))
    has_drawer_hint = ("推荐" in joined) or ("最强" in joined) or any(_WAN_RE.match(t) for t in texts)
    return bool(has_map_hint and has_drawer_hint)


_OWN_DOKAN_INFO_MARKERS = ("已建立", "道馆管理", "阵容配置", "总成员数", "防守阴阳师")
_UNFINISHED_BATTLE_CUES = (
    "未完成的战斗",
    "未完成战斗",
    "战斗未完成",
    "未结束的战斗",
    "上次战斗",
    "继续战斗",
    "返回战斗",
    "重新连接",
    "是否继续",
)
_UNFINISHED_BATTLE_CONFIRM_LABELS = ("是", "确定", "确认", "继续")


def is_own_dokan_info_panel_by_ocr(tokens: Sequence[OcrToken]) -> bool:
    """Detect the post-creation own-dokan management panel (已建立 / 道馆管理 / 阵容配置)."""
    joined = "|".join(normalize_ocr_text(t.text) for t in tokens if normalize_ocr_text(t.text))
    if not joined:
        return False
    hits = sum(1 for marker in _OWN_DOKAN_INFO_MARKERS if marker in joined)
    return hits >= 2


def is_unfinished_battle_prompt(tokens: Sequence[OcrToken]) -> bool:
    """Detect the post-force-close re-login prompt ``有未完成的战斗，是否继续``."""
    joined = "|".join(normalize_ocr_text(t.text) for t in tokens if normalize_ocr_text(t.text))
    if not joined:
        return False
    has_strong_cue = any(
        cue in joined
        for cue in (
            "未完成的战斗",
            "未完成战斗",
            "战斗未完成",
            "未结束的战斗",
            "上次战斗",
            "继续战斗",
            "返回战斗",
        )
    )
    if has_strong_cue:
        return True
    has_battle = "战斗" in joined or "道馆" in joined
    has_unfinished_or_resume = any(k in joined for k in ("未完成", "未结束", "是否继续", "重新连接", "重连"))
    return bool(has_battle and has_unfinished_or_resume)


def find_unfinished_battle_confirm_point(
    tokens: Sequence[OcrToken],
    *,
    min_x: float = 580.0,
    min_y: float = 330.0,
) -> tuple[int, int] | None:
    """Locate the right-side confirm button (``是`` / ``确定`` / ``确认`` / ``继续``) on the resume-battle modal."""
    best: tuple[int, float, int, int] | None = None
    for tok in tokens:
        if tok.cx < min_x or tok.cy < min_y:
            continue
        txt = normalize_ocr_text(tok.text)
        if not txt or len(txt) > 4:
            continue
        if any(neg in txt for neg in ("否", "取消", "放弃", "不")):
            continue
        for prio, kw in enumerate(_UNFINISHED_BATTLE_CONFIRM_LABELS):
            if txt == kw or (len(txt) <= 3 and kw in txt):
                cand = (prio, -tok.score, int(round(tok.cx)), int(round(tok.cy)))
                if best is None or cand < best:
                    best = cand
                break
    if best is None:
        return None
    return (best[2], best[3])


def is_vote_already_cast_text(tokens: Sequence[OcrToken]) -> bool:
    """Return True when the right-side guild vote box indicates we already voted."""
    for tok in tokens:
        txt = normalize_ocr_text(tok.text)
        if any(marker in txt for marker in _VOTED_WAIT_MARKERS):
            return True
    return False


def parse_dokan_vote_tallies(tokens: Sequence[OcrToken]) -> tuple[int | None, int | None]:
    """Parse ``(keep_bounty_votes, battle_again_votes)`` from right-side vote box OCR tokens.

    Handles both combined tokens (``保留0``, ``再战1``) and split same-row tokens
    (``保留`` + ``0``, ``再战`` + ``1``) while ignoring bounty totals (``175万``)
    and button labels (``保留``/``赏金``, ``再战``/``道馆``).
    """
    keep_votes: int | None = None
    again_votes: int | None = None

    def _adjacent_digit(anchor: OcrToken) -> int | None:
        best_dx = 999.0
        best_val: int | None = None
        for other in tokens:
            if other is anchor:
                continue
            if abs(other.cy - anchor.cy) > 18.0:
                continue
            dx = other.left - anchor.right
            if not (-6.0 <= dx <= 40.0):
                continue
            otxt = normalize_ocr_text(other.text)
            m_d = _PURE_DIGIT_RE.match(otxt)
            if m_d and dx < best_dx:
                best_dx = dx
                best_val = int(m_d.group(1))
            elif otxt in _ZERO_LIKE_CHARS and dx < best_dx:
                best_dx = dx
                best_val = 0
        return best_val

    for tok in tokens:
        txt = normalize_ocr_text(tok.text)
        if not txt:
            continue
        m_k = _KEEP_VOTE_TALLY_RE.search(txt)
        if m_k:
            val = int(m_k.group(1))
            keep_votes = val if keep_votes is None else max(keep_votes, val)
        elif _KEEP_VOTE_ZERO_RE.search(txt):
            keep_votes = 0 if keep_votes is None else keep_votes
        elif txt in ("保留", "保留:", "保留："):
            adj = _adjacent_digit(tok)
            if adj is not None:
                keep_votes = adj if keep_votes is None else max(keep_votes, adj)

        m_a = _AGAIN_VOTE_TALLY_RE.search(txt)
        if m_a:
            val = int(m_a.group(1))
            again_votes = val if again_votes is None else max(again_votes, val)
        elif _AGAIN_VOTE_ZERO_RE.search(txt):
            again_votes = 0 if again_votes is None else again_votes
        elif txt in ("再战", "再战:", "再战："):
            adj = _adjacent_digit(tok)
            if adj is not None:
                again_votes = adj if again_votes is None else max(again_votes, adj)

    return keep_votes, again_votes


def is_dokan_vote_box_active(tokens: Sequence[OcrToken]) -> bool:
    """Return True when the right-side guild vote box is still visible/active.

    In 2026 Onmyoji UI, ``今日可挑战机会：1次`` appears at the bottom bar WHILE
    the right-side post-abandon vote box (``保留0 / 再战0``, ``保留赏金 / 再战道馆``)
    is still counting down. Callers must NOT treat the round as settled until
    the vote box closes.
    """
    keep_votes, again_votes = parse_dokan_vote_tallies(tokens)
    if keep_votes is not None or again_votes is not None:
        return True
    if is_vote_already_cast_text(tokens):
        return True
    joined = "|".join(normalize_ocr_text(t.text) for t in tokens if normalize_ocr_text(t.text))
    if not joined:
        return False
    has_post_abandon_vote = ("再战" in joined and ("道馆" in joined or "保留" in joined)) or (
        "保留" in joined and "赏金" in joined
    )
    has_abandon_vote = "放弃" in joined and "继续" in joined
    return bool(has_post_abandon_vote or has_abandon_vote)


def has_my_vote_registered(
    tokens: Sequence[OcrToken],
    *,
    want_second_round: bool,
    baseline_target_votes: int | None = None,
) -> bool:
    """Return True once the post-abandon vote box confirms our vote took effect."""
    if is_vote_already_cast_text(tokens):
        return True
    keep_votes, again_votes = parse_dokan_vote_tallies(tokens)
    target_votes = again_votes if want_second_round else keep_votes
    if target_votes is None:
        return False
    if baseline_target_votes is None:
        return target_votes >= 1
    return target_votes > int(baseline_target_votes)


def find_vote_button_ocr_center(
    tokens: Sequence[OcrToken],
    *,
    button: str,
    min_button_y: float = 245.0,
) -> tuple[int, int] | None:
    """Locate the diamond vote button center from right-side vote box OCR tokens.

    Strictly ignores top-header (``赏金 175万``) and tally labels (``保留0``, ``再战0``)
    above ``min_button_y`` or containing digits.
    """
    if button == "battle_again":
        keywords = ("再战", "道馆")
    elif button == "keep_bounty":
        keywords = ("保留", "赏金")
    elif button == "abandon":
        keywords = ("放弃",)
    else:
        return None

    matched: list[OcrToken] = []
    for tok in tokens:
        if tok.cy < float(min_button_y):
            continue
        txt = normalize_ocr_text(tok.text)
        if not txt or re.search(r"\d", txt):
            continue
        if button == "abandon" and "继续" in txt:
            continue
        if any(kw in txt for kw in keywords):
            matched.append(tok)
    if not matched:
        return None
    cx = sum(t.cx for t in matched) / float(len(matched))
    cy = sum(t.cy for t in matched) / float(len(matched))
    return int(round(cx)), int(round(cy))


def has_opened_daruma_basket_colors(
    warm_ratio: float,
    red_ratio: float,
    gold_ratio: float,
    blue_beads_ratio: float,
) -> bool:
    """Fast HSV gate for the bottom-center opened red/gold/cyan-beads Daruma reward basket."""
    return (
        float(warm_ratio) >= DARUMA_BASKET_MIN_WARM_RATIO
        and float(red_ratio) >= DARUMA_BASKET_MIN_RED_RATIO
        and float(gold_ratio) >= DARUMA_BASKET_MIN_GOLD_RATIO
        and float(blue_beads_ratio) >= DARUMA_BASKET_MIN_BLUE_RATIO
    )


def is_dokan_daruma_basket_screen(
    tokens: Sequence[OcrToken],
    *,
    warm_ratio: float,
    red_ratio: float,
    gold_ratio: float,
    blue_beads_ratio: float,
    img_width: int = 1280,
    img_height: int = 720,
) -> bool:
    """Detect the post-member opened Daruma reward grid (no 「获得奖励」 banner).

    Requires BOTH:
    1. Bottom-center tricolor opened Daruma basket signature (red body + gold treasures + cyan beads).
    2. At least 2 pure-integer / ``X万`` reward quantity badges inside the middle reward grid,
       with no dokan-map / detail-card exclusion text.
    """
    if not has_opened_daruma_basket_colors(warm_ratio, red_ratio, gold_ratio, blue_beads_ratio):
        return False
    min_x = float(img_width) * 0.07
    max_x = float(img_width) * 0.93
    min_y = float(img_height) * 0.15
    max_y = float(img_height) * 0.80
    count_badges = 0
    for tok in tokens:
        txt = normalize_ocr_text(tok.text)
        if not txt:
            continue
        if any(m in txt for m in _DARUMA_BASKET_EXCLUDE_MARKERS):
            return False
        if tok.score < 0.60:
            continue
        if not (min_x <= tok.cx <= max_x and min_y <= tok.cy <= max_y):
            continue
        if _REWARD_COUNT_TOKEN_RE.match(txt):
            count_badges += 1
    return count_badges >= 2


_SETTLEMENT_HINT_KEYWORDS = (
    "赏金", "金币", "勋章", "功勋", "勾玉", "突破", "击破", "排名", "伤害", "资金", "结界卡", "达摩", "符咒", "万"
)


def parse_dokan_settlement_summary(tokens: Sequence[OcrToken]) -> dict:
    """Extract preliminary reward/settlement clues from rank/spoils/reward OCR tokens.

    Designed to preserve clean raw highlights alongside basic numeric hints so
    early runs accumulate labeled training data for future exact reward parsing.
    """
    bounty_wan: list[int] = []
    highlights: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if tok.score < 0.55:
            continue
        txt = normalize_ocr_text(tok.text)
        if not txt or len(txt) > 36:
            continue
        m_wan = _WAN_SEARCH_RE.search(txt)
        if m_wan:
            val = int(m_wan.group(1))
            if val not in bounty_wan:
                bounty_wan.append(val)
        is_interesting = (
            any(k in txt for k in _SETTLEMENT_HINT_KEYWORDS)
            or bool(re.search(r"\d", txt))
        )
        if is_interesting and txt not in seen:
            seen.add(txt)
            highlights.append(txt)
            if len(highlights) >= 18:
                break
    return {
        "bounty_wan": bounty_wan,
        "highlights": highlights,
    }


def build_dokan_record_entry(
    *,
    now_dt: datetime,
    pid: str,
    round_num: int,
    guild_name: str,
    bounty_wan: int | None,
    defense_people: int | None,
    challenge_cost_wan: int | None,
    outcome: str,
    shots: Sequence[dict],
    ocr_extracts: dict,
    force_close_report: dict | None = None,
) -> dict:
    """Build one structured JSONL record for a welfare dokan round."""
    entry = {
        "date": now_dt.strftime("%Y-%m-%d"),
        "at": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "pid": str(pid or ""),
        "round": int(round_num),
        "guild_name": str(guild_name or ""),
        "bounty_wan": bounty_wan,
        "defense_people": defense_people,
        "challenge_cost_wan": challenge_cost_wan,
        "outcome": str(outcome or ""),
        "shots": list(shots or []),
        "ocr_extracts": dict(ocr_extracts or {}),
    }
    if force_close_report:
        entry["force_close"] = dict(force_close_report)
    return entry


def format_force_close_timing_note(report: dict | None) -> str:
    """Format a concise Chinese summary of whether a force-close wait finished all members."""
    if not report or not isinstance(report, dict):
        return ""
    wait_min = int(report.get("wait_minutes") or 10)
    rnum = int(report.get("round") or 1)
    finished = report.get("finished_on_return")
    if finished is True:
        return f"第{rnum}场大退等{wait_min}分钟重进已打完"
    if finished is False:
        extra_sec = int(report.get("extra_finish_seconds") or 0)
        if extra_sec > 0:
            return f"第{rnum}场大退等{wait_min}分钟重进未打完（续打补清{extra_sec}秒）"
        return f"第{rnum}场大退等{wait_min}分钟重进未打完（已续打）"
    return ""


def prune_dokan_record_files(folder, *, max_files: int = 120) -> int:
    """Keep at most ``max_files`` newest ``.jpg``/``.png`` files in ``folder``.

    Returns the number of pruned files. Never touches ``records.jsonl``.
    """
    from pathlib import Path

    root = Path(folder)
    if not root.is_dir():
        return 0
    keep = max(1, int(max_files))
    images = []
    try:
        for entry in root.iterdir():
            if entry.is_file() and entry.suffix.lower() in (".jpg", ".png"):
                try:
                    images.append((entry.stat().st_mtime, entry.name, entry))
                except OSError:
                    continue
    except OSError:
        return 0
    if len(images) <= keep:
        return 0
    images.sort(key=lambda item: (item[0], item[1]), reverse=True)
    removed = 0
    for _, _, path in images[keep:]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed


_POST_FORCE_CLOSE_SKIP_TASKS = frozenset({"dokan", "restart", "script", "globalgame", "global_game"})


def compute_post_force_close_defer_target(
    now_dt: datetime,
    current_next_run: datetime | None,
    *,
    wait_minutes: int = 10,
    extra_buffer_minutes: int = 5,
    min_defer_minutes: int = 15,
) -> datetime | None:
    """Return a safe deferred ``next_run`` for another task on the SAME role after a final-round force-close.

    After Round 2 force-closes, the guild battle finishes in the background on the server for
    roughly ``wait_minutes`` (~10 min). If another task on the same role logs back in before the
    battle settles, ``LoginHandler`` clicks Cancel on "有未完成的战斗，是否继续", aborting the
    background sweep. We therefore defer any same-role enabled task due within
    ``max(min_defer_minutes, wait_minutes + extra_buffer_minutes)`` minutes.
    """
    defer_min = max(int(min_defer_minutes), max(1, int(wait_minutes)) + max(0, int(extra_buffer_minutes)))
    safe_until = (now_dt + timedelta(minutes=defer_min)).replace(microsecond=0)
    if current_next_run is None or current_next_run < safe_until:
        return safe_until
    return None


def collect_same_role_tasks_to_defer_after_force_close(
    tasks: Sequence[tuple[str, datetime | None]],
    now_dt: datetime,
    *,
    wait_minutes: int = 10,
    extra_buffer_minutes: int = 5,
    min_defer_minutes: int = 15,
) -> list[tuple[str, datetime | None, datetime]]:
    """Filter same-role enabled tasks that would log back in prematurely after a final-round force-close.

    Returns a deduplicated list of ``(task_command, old_next_run, new_next_run)``.
    """
    out: list[tuple[str, datetime | None, datetime]] = []
    seen: set[str] = set()
    for cmd, cur_next in tasks:
        name = str(cmd or "").strip()
        low = name.lower()
        if not name or low in _POST_FORCE_CLOSE_SKIP_TASKS or low in seen:
            continue
        seen.add(low)
        target = compute_post_force_close_defer_target(
            now_dt,
            cur_next,
            wait_minutes=wait_minutes,
            extra_buffer_minutes=extra_buffer_minutes,
            min_defer_minutes=min_defer_minutes,
        )
        if target is not None:
            out.append((name, cur_next, target))
    return out




