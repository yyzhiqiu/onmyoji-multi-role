"""Pure-Python OCR decision logic for Store Gift Room free daily gift claiming.

Safety invariant:
Only clicks a card whose exact title is ``每日礼包`` and whose bottom action button
text is strictly ``领取`` / ``免费领取`` with ZERO numeric price / currency markers in
the button band, preventing any accidental click on paid jade / S-jade packs.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Sequence

_CLAIMED_MARKERS = ('已领取', '明日可领', '已领完', '已签到')
_FREE_CLAIM_LABELS = ('领取', '免费领取', '免费')
_FORBIDDEN_BUTTON_CHARS = re.compile(r'[0-9¥￥元折]|魂玉|勾玉|限购')


@dataclass(frozen=True)
class OcrToken:
    text: str
    cx: float
    cy: float
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    score: float = 1.0


def normalize_token_text(raw: str) -> str:
    return re.sub(r'\s+', '', str(raw or ''))


def extract_ocr_tokens(words: Iterable[object], *, min_score: float = 0.65) -> list[OcrToken]:
    """Convert raw OCR result objects into normalized OcrToken items."""
    out: list[OcrToken] = []
    for w in words or ():
        score = float(getattr(w, 'score', 1.0))
        if score < min_score:
            continue
        text = normalize_token_text(getattr(w, 'ocr_text', getattr(w, 'text', '')))
        if not text:
            continue
        box = getattr(w, 'box', None)
        if box is not None and len(box) >= 4:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        else:
            cx = float(getattr(w, 'cx', 0.0))
            cy = float(getattr(w, 'cy', 0.0))
            x1 = float(getattr(w, 'x1', cx))
            y1 = float(getattr(w, 'y1', cy))
            x2 = float(getattr(w, 'x2', cx))
            y2 = float(getattr(w, 'y2', cy))
        out.append(OcrToken(text=text, cx=cx, cy=cy, x1=x1, y1=y1, x2=x2, y2=y2, score=score))
    return out


def find_gift_room_daily_tab(tokens: Sequence[OcrToken]) -> tuple[int, int] | None:
    """Locate the right-side vertical ``日常`` tab in Gift Room (x in [1145, 1265]).

    When ``限时`` is expanded, OCR reads ``日常`` cleanly around (1208, 402).
    When ``限时`` is collapsed, OCR frequently merges the two adjacent vertical circles
    ``日常`` (y≈230) and ``特权`` (y≈335) into one box like ``日常二持权`` whose center
    (y≈284) falls onto ``特权``! Aim at the upper quarter of any merged box so we hit ``日常``.
    """
    best: OcrToken | None = None
    for tok in tokens:
        if not (1145 <= tok.cx <= 1265 and 110 <= tok.cy <= 540):
            continue
        if tok.text == '日常':
            return int(tok.cx), int(tok.cy)
        if '日常' in tok.text and best is None:
            best = tok
    if best is not None:
        if any(ch in best.text for ch in ('特', '持', '权')):
            if best.y2 > best.y1 + 20:
                target_y = int(best.y1 + (best.y2 - best.y1) * 0.25)
            else:
                target_y = max(180, int(best.cy) - 48)
            return int(best.cx), target_y
        return int(best.cx), int(best.cy)
    return None


def find_gift_room_subtab(tokens: Sequence[OcrToken], names: Sequence[str] = ('全部', '推荐')) -> tuple[int, int] | None:
    """Locate a top filter sub-tab (y in [65, 125]) inside Gift Room's Daily view."""
    for target in names:
        for tok in tokens:
            if 110 <= tok.cx <= 1120 and 65 <= tok.cy <= 125 and tok.text == target:
                return int(tok.cx), int(tok.cy)
    return None


def is_in_gift_room_daily_view(tokens: Sequence[OcrToken]) -> bool:
    """Return True when Gift Room's Daily sub-tabs or 每日礼包 card are visible."""
    top_tabs = {tok.text for tok in tokens if 110 <= tok.cx <= 1120 and 65 <= tok.cy <= 125}
    if len(top_tabs & {'推荐', '召唤', '体力', '金币', '全部'}) >= 2:
        return True
    return any(tok.text == '每日礼包' and 120 <= tok.cx <= 1080 and 110 <= tok.cy <= 560 for tok in tokens)


def find_free_daily_gift_action(tokens: Sequence[OcrToken]) -> tuple[str, tuple[int, int] | None]:
    """Inspect Gift Room Daily page and decide whether free ``每日礼包`` can be claimed.

    Returns:
        ('claim', (x, y))       — verified free ``每日礼包`` with clean ``领取`` button.
        ('already_claimed', None) — ``每日礼包`` card present and already claimed today.
        ('not_found', None)     — ``每日礼包`` card not visible on current screen.
        ('unsafe', None)        — card visible but button failed anti-payment verification.
    """
    title_tok: OcrToken | None = None
    for tok in tokens:
        if tok.text == '每日礼包' and 120 <= tok.cx <= 1080 and 110 <= tok.cy <= 520:
            title_tok = tok
            break
    if title_tok is None:
        return 'not_found', None

    # Card region: centered horizontally around title (±110 px), vertical span [title_y, title_y + 215].
    card_x1 = title_tok.cx - 110
    card_x2 = title_tok.cx + 110
    card_y1 = title_tok.cy - 10
    card_y2 = title_tok.cy + 215

    card_tokens = [
        tok for tok in tokens
        if card_x1 <= tok.cx <= card_x2 and card_y1 <= tok.cy <= card_y2 and tok is not title_tok
    ]

    # Button band sits at the bottom of the card (~135..195 px below title center).
    btn_y1 = title_tok.cy + 135
    btn_y2 = title_tok.cy + 205
    button_tokens = [tok for tok in card_tokens if btn_y1 <= tok.cy <= btn_y2]

    # Check already-claimed status anywhere inside the lower card half.
    for tok in card_tokens:
        if tok.cy >= title_tok.cy + 90 and any(m in tok.text for m in _CLAIMED_MARKERS):
            return 'already_claimed', None

    # After today's free 每日礼包 is claimed, the same card immediately transitions from
    # "领取" to the 3魂玉 paid upgrade tier while retaining the "X天后领御行达摩" countdown.
    # Recognize that post-claim paid tier cleanly as already_claimed (and NEVER click it!).
    has_daruma_countdown = any(
        (title_tok.cy + 70) <= tok.cy <= (title_tok.cy + 145)
        and ('领御行达摩' in tok.text or '天后领' in tok.text)
        for tok in card_tokens
    )
    has_free_label = any(tok.text in _FREE_CLAIM_LABELS for tok in button_tokens)
    if has_daruma_countdown and not has_free_label:
        if not button_tokens or all(re.fullmatch(r'[1-9]\d*', tok.text) for tok in button_tokens):
            return 'already_claimed', None

    # Anti-payment hard lock: any digit / currency symbol / discount / purchase-limit in button band aborts!
    for tok in button_tokens:
        if _FORBIDDEN_BUTTON_CHARS.search(tok.text):
            return 'unsafe', None

    for tok in button_tokens:
        if tok.text in _FREE_CLAIM_LABELS:
            return 'claim', (int(tok.cx), int(tok.cy))

    return 'unsafe', None
