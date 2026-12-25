"""Pure-Python OCR parsing and smart ticket allocation for Ebisu's Touch Fish (惠比寿的摸鱼行动).

Solves the real-device edge case where current tickets < "全部储存" total cost
(e.g. 13/14 tickets vs 14 total cost): instead of exiting with 0 stored, selects
the highest-value storable weekly activity that fits within available tickets.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Sequence

_TICKET_COUNTER_RE = re.compile(r'(\d+)\s*/\s*(\d+)')
_REMAIN_SAVES_RE = re.compile(r'可存(\d+)次')


@dataclass(frozen=True)
class TouchFishToken:
    text: str
    cx: float
    cy: float


def extract_touch_fish_tokens(words: Iterable[object], *, min_score: float = 0.65) -> list[TouchFishToken]:
    out: list[TouchFishToken] = []
    for w in words or ():
        if float(getattr(w, 'score', 1.0)) < min_score:
            continue
        text = re.sub(r'\s+', '', str(getattr(w, 'ocr_text', getattr(w, 'text', '')) or ''))
        if not text:
            continue
        box = getattr(w, 'box', None)
        if box is not None and len(box) >= 4:
            cx = (min(float(p[0]) for p in box) + max(float(p[0]) for p in box)) / 2.0
            cy = (min(float(p[1]) for p in box) + max(float(p[1]) for p in box)) / 2.0
        else:
            cx = float(getattr(w, 'cx', 0.0))
            cy = float(getattr(w, 'cy', 0.0))
        out.append(TouchFishToken(text=text, cx=cx, cy=cy))
    return out


OcrToken = TouchFishToken


@dataclass(frozen=True)
class TouchFishActivitySpec:
    key: str
    display_name: str
    aliases: tuple[str, ...]
    unit_cost: int


# Priority order when tickets are insufficient for "全部储存":
# 1. 阴界之门 (3x black daruma shards, 2 tickets)
# 2. 阴阳寮宴会 (mystery amulet / black shard chance, only 1 ticket!)
# 3. 首领退治 (2 tickets)
# 4. 真·八岐大蛇 (2 tickets)
TOUCH_FISH_PRIORITY: tuple[TouchFishActivitySpec, ...] = (
    TouchFishActivitySpec('netherworld', '阴界之门', ('阴界之门', '阴界'), 2),
    TouchFishActivitySpec('guild_banquet', '阴阳寮宴会', ('阴阳寮宴会', '寮宴会'), 1),
    TouchFishActivitySpec('demon_retreat', '首领退治', ('首领退治',), 2),
    TouchFishActivitySpec('true_orochi', '真·八岐大蛇', ('真·八岐大蛇', '真八岐大蛇', '八岐大蛇'), 2),
)


@dataclass(frozen=True)
class VisibleTouchFishRow:
    spec: TouchFishActivitySpec
    remain_saves: int
    unit_cost: int
    button_xy: tuple[int, int]


def is_save_dialog_open(tokens: Sequence[OcrToken]) -> bool:
    """Detect the '奖励存储' modal opened after clicking a row's 储存 button."""
    return any('奖励存储' in t.text or '奖励储存' in t.text for t in tokens)


def find_save_dialog_controls(tokens: Sequence[OcrToken]) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """Locate (+ button, 储存 confirm button) inside the '奖励存储' modal."""
    if not is_save_dialog_open(tokens):
        return None, None
    plus_xy: tuple[int, int] | None = None
    confirm_xy: tuple[int, int] | None = None
    for tok in tokens:
        if 675 <= tok.cx <= 745 and 475 <= tok.cy <= 545 and tok.text in ('+', '＋'):
            plus_xy = (int(tok.cx), int(tok.cy))
        if 540 <= tok.cx <= 760 and 580 <= tok.cy <= 660 and ('储存' in tok.text or '存储' in tok.text):
            confirm_xy = (int(tok.cx), int(tok.cy))
    if confirm_xy is None:
        confirm_xy = (642, 619)
    if plus_xy is None:
        plus_xy = (708, 508)
    return plus_xy, confirm_xy


def has_last_week_overlay(tokens: Sequence[OcrToken]) -> bool:
    """Detect ONLY the entry '上周存储' blocking overlay (never the '奖励存储' confirm modal)."""
    if is_save_dialog_open(tokens):
        return False
    texts = [t.text for t in tokens]
    has_blank_close = any('点击空白处关闭' in t for t in texts)
    has_last_save_banner = any('上周存储' in t or '上周储存的奖励' in t for t in texts)
    return has_blank_close or has_last_save_banner


def parse_lucky_tickets(tokens: Sequence[OcrToken]) -> tuple[int, int] | None:
    """Parse top-right lucky ticket counter (e.g. ``13/14`` at x in [1090, 1265], y in [8, 60])."""
    for tok in tokens:
        if 1090 <= tok.cx <= 1265 and 8 <= tok.cy <= 60:
            m = _TICKET_COUNTER_RE.search(tok.text)
            if m:
                return int(m.group(1)), int(m.group(2))
    return None


def find_save_all_button(tokens: Sequence[OcrToken]) -> tuple[int, int] | None:
    """Locate bottom-right ``全部储存`` button (x > 1080, y in [560, 680])."""
    hits = [
        tok for tok in tokens
        if tok.cx >= 1080 and 560 <= tok.cy <= 685 and (tok.text in ('全部', '储存', '全部储存') or '全部储存' in tok.text)
    ]
    if not hits:
        return None
    if not any('全部' in t.text for t in hits):
        return None
    cx = int(sum(t.cx for t in hits) / len(hits))
    cy = int(sum(t.cy for t in hits) / len(hits))
    return cx, cy


def parse_touch_fish_rows(tokens: Sequence[OcrToken]) -> list[VisibleTouchFishRow]:
    """Parse the 4 right-side activity rows, remaining save counts, and individual 储存 button points."""
    rows: list[VisibleTouchFishRow] = []
    for spec in TOUCH_FISH_PRIORITY:
        title_tok = None
        for tok in tokens:
            if 860 <= tok.cx <= 1120 and 180 <= tok.cy <= 580:
                if any(a in tok.text for a in spec.aliases):
                    title_tok = tok
                    break
        if title_tok is None:
            continue

        row_y = title_tok.cy
        # Remaining save count sits ~15..45 px below title ("可存2次")
        remain_saves = 0
        for tok in tokens:
            if 860 <= tok.cx <= 1120 and (row_y - 10) <= tok.cy <= (row_y + 52):
                m = _REMAIN_SAVES_RE.search(tok.text)
                if m:
                    remain_saves = int(m.group(1))
                    break

        # Individual "储存" button sits to the right of title (x in [1075, 1215], y within ±30 px)
        btn_xy: tuple[int, int] | None = None
        for tok in tokens:
            if 1075 <= tok.cx <= 1215 and abs(tok.cy - row_y) <= 32 and ('储存' in tok.text or '存储' in tok.text):
                btn_xy = (int(tok.cx), int(tok.cy))
                break

        if remain_saves > 0 and btn_xy is not None:
            rows.append(
                VisibleTouchFishRow(
                    spec=spec,
                    remain_saves=remain_saves,
                    unit_cost=spec.unit_cost,
                    button_xy=btn_xy,
                )
            )
    return rows


def plan_touch_fish_action(
    current_tickets: int,
    rows: Sequence[VisibleTouchFishRow],
    *,
    save_all_xy: tuple[int, int] | None = None,
    save_all_cost: int | None = None,
) -> tuple[str, tuple[int, int] | None, str, int]:
    """Decide next Touch Fish action.

    Returns:
        (action, click_xy, label, batch_count) where action is one of:
        - 'save_all': enough tickets to click 全部储存
        - 'save_one': insufficient for all, click highest-priority affordable row's 储存
          (batch_count = max affordable saves for that row in one 奖励存储 dialog!)
        - 'done': no remaining storable rows
        - 'insufficient': tickets too low for any remaining row
    """
    if not rows:
        return 'done', None, '本周可存次数已全部存完', 0

    computed_total = sum(r.remain_saves * r.unit_cost for r in rows)
    effective_total = computed_total
    if isinstance(save_all_cost, int) and 0 < save_all_cost <= 30:
        effective_total = save_all_cost

    if save_all_xy is not None and effective_total > 0 and current_tickets >= effective_total:
        return 'save_all', save_all_xy, f'全部储存(消耗{effective_total})', 1

    # Partial smart fallback: pick highest-priority row we can afford right now
    priority_rank = {spec.key: idx for idx, spec in enumerate(TOUCH_FISH_PRIORITY)}
    ordered = sorted(rows, key=lambda r: priority_rank.get(r.spec.key, 99))
    for row in ordered:
        if row.remain_saves > 0 and current_tickets >= row.unit_cost:
            batch = min(row.remain_saves, current_tickets // max(1, row.unit_cost))
            return 'save_one', row.button_xy, f'储存{row.spec.display_name}×{batch}(消耗{batch * row.unit_cost})', batch

    return 'insufficient', None, f'福运御守不足({current_tickets})', 0
