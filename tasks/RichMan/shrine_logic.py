"""Pure-Python OCR & layout helpers for skin-agnostic Summon Room & Shrine (神龛).

Handles:
1. Recognizing ``page_summon`` across default, collaboration-event, and custom-skinned
   Summon Rooms (where ``I_CHECK_SUMMON`` template matching against the 100-Jade icon fails).
2. Locating the ``召唤`` lantern from courtyard and the ``神龛`` shrine entrance inside any
   skinned Summon Room (including PaddleOCR variants of vertical calligraphy ``神龛`` such
   as ``神念`` / ``神笼`` / ``神盒``).
3. Recognizing arrival in Shrine, parsing 御札 balance (exact integers and ``万`` notation),
   detecting tilted ``已兑换`` / ``色兑换`` stamps, locating top-shelf Daruma slots by price
   anchors (1500 / 1200 / 200), and matching Buy / Confirm modal buttons regardless of
   8-折 discount price changes (e.g. 1500 vs 1200).
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Sequence

# Standard top-shelf Daruma column centers & price bands on 1280x720 Shrine screen.
# Columns across top shelf: [0]=SR/SSR (~280), [1]=SR (~455), [2]=Black (~640),
# [3]=5-star White (~820), [4]=4-star White (~995).
SHRINE_ITEM_SPECS: dict[str, dict[str, object]] = {
    'black_daruma': {
        'label': '黑蛋',
        'base_cost': 1500,
        'valid_prices': (1500, 1200, 1350),
        'x_range': (545, 725),
        'default_tap': (635, 200),
    },
    'white_daruma_five': {
        'label': '五星白蛋',
        'base_cost': 1200,
        'valid_prices': (1200, 960, 1080),
        'x_range': (726, 905),
        'default_tap': (815, 200),
    },
    'white_daruma_four': {
        'label': '四星白蛋',
        'base_cost': 200,
        'valid_prices': (200, 160, 180),
        'x_range': (906, 1090),
        'default_tap': (995, 200),
    },
}

_SUMMON_BOTTOM_MARKERS = ('普通召唤', '神秘召唤', '勾玉召唤', '现世召唤')
_SUMMON_AUX_MARKERS = ('召唤屋', '神龛', '神念', '神笼', '返场', '今忆', '商店', '赠予', '赠子')
_SHRINE_ENTRY_EXACT = ('神龛', '神念', '神笼', '神盒', '神仓', '神合', '神会')
_SHRINE_PAGE_MARKERS = ('下期预览', '下期', '下架时间', '换取', '返魂')
_BOUGHT_STAMP_MARKERS = ('已兑换', '色兑换', '兑换', '已获得', '已售罄', '已兑完', '售罄')


@dataclass(frozen=True)
class ShrineToken:
    text: str
    cx: float
    cy: float
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0


def normalize_shrine_text(raw: str | None) -> str:
    return re.sub(r'\s+', '', str(raw or ''))


def extract_shrine_tokens(
    words: Iterable[object],
    *,
    min_score: float = 0.45,
    offset: tuple[float, float] = (0.0, 0.0),
) -> list[ShrineToken]:
    ox, oy = offset
    out: list[ShrineToken] = []
    for w in words or ():
        if float(getattr(w, 'score', 1.0)) < min_score:
            continue
        text = normalize_shrine_text(getattr(w, 'ocr_text', getattr(w, 'text', '')))
        if not text:
            continue
        box = getattr(w, 'box', None)
        if box is not None and len(box) >= 4:
            xs = [float(p[0]) + ox for p in box]
            ys = [float(p[1]) + oy for p in box]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        else:
            cx = float(getattr(w, 'cx', 0.0)) + ox
            cy = float(getattr(w, 'cy', 0.0)) + oy
            x1 = float(getattr(w, 'x1', cx)) + ox
            y1 = float(getattr(w, 'y1', cy)) + oy
            x2 = float(getattr(w, 'x2', cx)) + ox
            y2 = float(getattr(w, 'y2', cy)) + oy
        out.append(ShrineToken(text=text, cx=cx, cy=cy, x1=x1, y1=y1, x2=x2, y2=y2))
    return out


def is_shrine_slot_bought_text(raw: str | None) -> bool:
    """Return True when OCR text inside a Shrine item diamond indicates already exchanged."""
    text = normalize_shrine_text(raw)
    if not text:
        return False
    if any(m in text for m in _BOUGHT_STAMP_MARKERS):
        return True
    return '已' in text and ('兑' in text or '换' in text or '获' in text)


def is_summon_room_tokens(tokens: Sequence[ShrineToken]) -> bool:
    """Return True if OCR tokens clearly belong to Summon Room (any skin or event theme)."""
    if not tokens:
        return False
    bottom_hits = 0
    has_top_summon = False
    has_aux = False
    for tok in tokens:
        txt = tok.text
        if tok.cy >= 630 and any(m in txt for m in _SUMMON_BOTTOM_MARKERS):
            bottom_hits += 1
        if tok.cx <= 300 and tok.cy <= 85 and '召唤' in txt and '神龛' not in txt:
            has_top_summon = True
        if any(m in txt for m in _SUMMON_AUX_MARKERS):
            has_aux = True
    # Guard against Shrine itself (top-left says 神龛/神笼, not 召唤)
    if is_shrine_page_tokens(tokens):
        return False
    return bottom_hits >= 1 or (has_top_summon and has_aux)


def find_yard_summon_lantern(tokens: Sequence[ShrineToken]) -> tuple[int, int] | None:
    """Locate the courtyard '召唤' lantern on the right half when skinned courtyard misses template."""
    for tok in tokens:
        if 580 <= tok.cx <= 1220 and 85 <= tok.cy <= 460:
            if tok.text == '召唤' or ('召唤' in tok.text and len(tok.text) <= 4):
                return int(round(tok.cx)), int(round(tok.cy))
    return None


def find_summon_shrine_entry(tokens: Sequence[ShrineToken]) -> tuple[int, int] | None:
    """Locate clickable Shrine (神龛) entrance inside any skinned Summon Room.

    Handles both single-box vertical OCR ('神龛', '神念', '神笼', ...) and split
    two-character vertical OCR ('神' directly above '龛'/'念'/'笼').
    Excludes top marquee announcements (y < 110) and bottom-right 商店 (y > 625).
    """
    # 1. Single token matching multi-char 神龛 or known PaddleOCR calligraphy variants on right side
    candidates: list[tuple[int, int, int]] = []
    for tok in tokens:
        if not (700 <= tok.cx <= 1275 and 115 <= tok.cy <= 620):
            continue
        txt = tok.text
        if '神龛' in txt:
            candidates.append((0, int(round(tok.cx)), int(round(tok.cy))))
        elif any(v == txt or (v in txt and len(txt) <= 3) for v in _SHRINE_ENTRY_EXACT):
            candidates.append((1, int(round(tok.cx)), int(round(tok.cy))))
    if candidates:
        candidates.sort(key=lambda item: item[0])
        _, cx, cy = candidates[0]
        # When vertical label hugs far-right edge (x >= 1220), nudge slightly left onto shrine structure
        tap_x = min(cx, 1215) if cx >= 1220 else cx
        return tap_x, cy

    # 2. Split two-character vertical label ('神' above '龛'/'念'/'笼')
    shen_toks = [t for t in tokens if t.text == '神' and 700 <= t.cx <= 1275 and 115 <= t.cy <= 560]
    bot_toks = [t for t in tokens if t.text in ('龛', '念', '笼', '盒', '仓') and 700 <= t.cx <= 1275 and 140 <= t.cy <= 620]
    for st in shen_toks:
        for bt in bot_toks:
            if abs(st.cx - bt.cx) <= 45 and 10 <= (bt.cy - st.cy) <= 90:
                cx = int(round((st.cx + bt.cx) / 2.0))
                cy = int(round((st.cy + bt.cy) / 2.0))
                tap_x = min(cx, 1215) if cx >= 1220 else cx
                return tap_x, cy

    # 3. Single-char '龛' fallback on right half
    for tok in tokens:
        if 700 <= tok.cx <= 1275 and 115 <= tok.cy <= 620 and '龛' in tok.text and len(tok.text) <= 3:
            cx, cy = int(round(tok.cx)), int(round(tok.cy))
            return (min(cx, 1215) if cx >= 1220 else cx), cy
    return None


def is_shrine_page_tokens(tokens: Sequence[ShrineToken]) -> bool:
    """Return True if OCR tokens clearly belong to the Shrine exchange shelf page."""
    if not tokens:
        return False
    has_header = any(
        tok.cx <= 300 and tok.cy <= 90 and (tok.text in _SHRINE_ENTRY_EXACT or '神龛' in tok.text or '神笼' in tok.text)
        for tok in tokens
    )
    has_marker = any(any(m in tok.text for m in _SHRINE_PAGE_MARKERS) for tok in tokens)
    has_bottom_preview = any(tok.cx >= 1020 and tok.cy >= 540 and ('下期' in tok.text or '预览' in tok.text) for tok in tokens)
    return has_bottom_preview or (has_header and has_marker)


def parse_shrine_balance(tokens: Sequence[ShrineToken]) -> int | None:
    """Extract 御札 balance from top-right bar (x in [1095, 1270], y in [5, 58])."""
    best: tuple[float, int] | None = None
    for tok in tokens:
        if not (1095 <= tok.cx <= 1270 and 5 <= tok.cy <= 58):
            continue
        cleaned = tok.text.replace(',', '').replace('+', '')
        val: int | None = None
        if cleaned.isdigit():
            val = int(cleaned)
        else:
            m = re.fullmatch(r'(\d+(?:\.\d+)?)万', cleaned)
            if m:
                val = int(round(float(m.group(1)) * 10000))
        if val is not None:
            # Prefer rightmost numeric token on top bar (御札 sits to the right of 金御札 & SP皮肤券)
            if best is None or tok.cx > best[0]:
                best = (tok.cx, val)
    return best[1] if best is not None else None


def inspect_shrine_slot(
    tokens: Sequence[ShrineToken],
    item_key: str,
) -> tuple[str, tuple[int, int] | None, int | None]:
    """Inspect a top-shelf Shrine item slot via OCR tokens.

    Returns ``(status, tap_xy, detected_price)`` where status is:
    - ``'bought'``: slot diamond carries an ``已兑换`` / ``色兑换`` stamp
    - ``'available'``: slot price tag found on top shelf and no bought stamp
    - ``'unknown'``: price tag not visible in OCR
    """
    spec = SHRINE_ITEM_SPECS.get(item_key)
    if spec is None:
        return 'unknown', None, None
    x_lo, x_hi = spec['x_range']  # type: ignore[misc]
    valid_prices: tuple[int, ...] = spec['valid_prices']  # type: ignore[assignment]
    default_tap: tuple[int, int] = spec['default_tap']  # type: ignore[assignment]

    # 1. Locate top-shelf price label under this column (y in [300, 365])
    anchor_x: int | None = None
    detected_price: int | None = None
    for tok in tokens:
        if not (x_lo <= tok.cx <= x_hi and 300 <= tok.cy <= 365):
            continue
        cleaned = tok.text.replace(',', '')
        if cleaned.isdigit():
            num = int(cleaned)
            if num in valid_prices:
                anchor_x = int(round(tok.cx))
                detected_price = num
                break

    col_x = anchor_x if anchor_x is not None else default_tap[0]
    # 2. Check diagonal stamp inside the item diamond (y in [130, 275], ±85 px horizontally)
    for tok in tokens:
        if (col_x - 85) <= tok.cx <= (col_x + 85) and 130 <= tok.cy <= 275:
            if is_shrine_slot_bought_text(tok.text):
                return 'bought', None, detected_price

    if detected_price is not None:
        return 'available', (col_x, default_tap[1]), detected_price
    return 'unknown', None, None


def _token_matches_price_or_action(text: str, valid_prices: Sequence[int], action_words: Sequence[str]) -> bool:
    if any(w in text for w in action_words):
        return True
    cleaned = text.replace(',', '')
    if cleaned.isdigit() and int(cleaned) in valid_prices:
        return True
    # Sometimes OCR fuses icon artifact + digits like "魂1500" or "x1500"
    m = re.search(r'(\d{3,4})', cleaned)
    if m and int(m.group(1)) in valid_prices:
        return True
    return False


def find_shrine_buy_button(tokens: Sequence[ShrineToken], item_key: str, *, price: int | None = None) -> tuple[int, int] | None:
    """Find the right-side detail panel exchange button (x in [740, 995], y in [480, 590])."""
    spec = SHRINE_ITEM_SPECS.get(item_key)
    valid_prices = list(spec['valid_prices']) if spec else []  # type: ignore[arg-type]
    if isinstance(price, int) and price > 0 and price not in valid_prices:
        valid_prices.insert(0, price)
    for tok in tokens:
        if 740 <= tok.cx <= 995 and 480 <= tok.cy <= 590:
            if _token_matches_price_or_action(tok.text, valid_prices, ('兑换', '换取')):
                return int(round(tok.cx)), int(round(tok.cy))
    return None


def find_shrine_confirm_button(tokens: Sequence[ShrineToken], item_key: str, *, price: int | None = None) -> tuple[int, int] | None:
    """Find the center confirmation modal button (x in [495, 765], y in [445, 610]).

    Works for BOTH full price (1500) and 8-折 discounted price (1200), avoiding the
    legacy ``shrine_s_confirm_black.png`` hardcoded-1200 template failure.
    """
    spec = SHRINE_ITEM_SPECS.get(item_key)
    valid_prices = list(spec['valid_prices']) if spec else []  # type: ignore[arg-type]
    if isinstance(price, int) and price > 0 and price not in valid_prices:
        valid_prices.insert(0, price)
    for tok in tokens:
        if 495 <= tok.cx <= 765 and 445 <= tok.cy <= 610:
            if _token_matches_price_or_action(tok.text, valid_prices, ('确定', '确认', '兑换')):
                return int(round(tok.cx)), int(round(tok.cy))
    return None
