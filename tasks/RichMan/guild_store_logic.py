"""Pure-Python OCR parsing and purchase planning for Guild Merit Store (功勋商店).

Fully compatible with low-level guilds (e.g. Level 1-3):
- Recognizes ``X级寮解锁`` lock banners cleanly and skips locked items without throwing or looping.
- Supports both high-level items (蓝票 / 御行碎片礼包 / 皮肤券) and low-level items
  (随机六星御魂 / 奉为达摩 / 功勋礼包 / 经验手札·中 / 樱饼).
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Sequence

_LOCKED_RE = re.compile(r'(\d+)级寮解锁')
_REMAIN_RE = re.compile(r'(?:本周)?剩余数量[:：]?(\d+)')
_SOLD_OUT_MARKERS = ('已售罄', '已兑完', '已购完', '已兑换')


@dataclass(frozen=True)
class OcrToken:
    text: str
    cx: float
    cy: float


def normalize_token_text(raw: str) -> str:
    return re.sub(r'\s+', '', str(raw or ''))


def extract_ocr_tokens(words: Iterable[object], *, min_score: float = 0.65) -> list[OcrToken]:
    out: list[OcrToken] = []
    for w in words or ():
        if float(getattr(w, 'score', 1.0)) < min_score:
            continue
        text = normalize_token_text(getattr(w, 'ocr_text', getattr(w, 'text', '')))
        if not text:
            continue
        box = getattr(w, 'box', None)
        if box is not None and len(box) >= 4:
            cx = (min(float(p[0]) for p in box) + max(float(p[0]) for p in box)) / 2.0
            cy = (min(float(p[1]) for p in box) + max(float(p[1]) for p in box)) / 2.0
        else:
            cx = float(getattr(w, 'cx', 0.0))
            cy = float(getattr(w, 'cy', 0.0))
        out.append(OcrToken(text=text, cx=cx, cy=cy))
    return out


@dataclass(frozen=True)
class GuildStoreItemSpec:
    key: str
    display_name: str
    aliases: tuple[str, ...]
    unit_price: int
    default_weekly_max: int
    max_cap_from_config: bool = False  # True for int-count options (skin_ticket, sakura_cake)


GUILD_STORE_CATALOG: tuple[GuildStoreItemSpec, ...] = (
    GuildStoreItemSpec('merit_gift_box', '功勋礼包', ('功勋礼包',), 30, 7),
    GuildStoreItemSpec('sakura_cake', '樱饼', ('樱饼',), 5, 50, max_cap_from_config=True),
    GuildStoreItemSpec('exp_handbook', '经验手札·中', ('经验手札·中', '经验手札中', '经验手札'), 90, 2),
    GuildStoreItemSpec('white_daruma', '奉为达摩', ('奉为达摩',), 110, 1),
    GuildStoreItemSpec('random_six_star_soul', '随机六星御魂', ('随机六星御魂', '六星御魂'), 200, 2),
    GuildStoreItemSpec('mystery_amulet', '神秘的符咒', ('神秘的符咒',), 120, 2),
    GuildStoreItemSpec('black_daruma_scrap', '御行碎片礼包', ('御行碎片礼包', '御行达摩碎片礼包', '黑蛋碎片'), 200, 1),
    GuildStoreItemSpec('skin_ticket', '皮肤券', ('皮肤券',), 10, 20, max_cap_from_config=True),
)

GUILD_STORE_SPEC_BY_KEY: dict[str, GuildStoreItemSpec] = {s.key: s for s in GUILD_STORE_CATALOG}


@dataclass(frozen=True)
class VisibleGuildCard:
    spec: GuildStoreItemSpec
    title_x: int
    title_y: int
    tap_x: int
    tap_y: int
    status: str  # 'available' | 'locked' | 'sold_out' | 'unknown'
    remain: int | None
    unlock_level: int | None
    price: int


def parse_guild_merit_balance(tokens: Sequence[OcrToken]) -> int | None:
    """Extract total Guild Merits from top status bar (around x in [920, 1085], y in [8, 52])."""
    for tok in tokens:
        if 920 <= tok.cx <= 1085 and 8 <= tok.cy <= 52:
            cleaned = tok.text.replace(',', '')
            if cleaned.isdigit():
                return int(cleaned)
            m = re.fullmatch(r'(\d+(?:\.\d+)?)万\+?', cleaned)
            if m:
                return int(float(m.group(1)) * 10000)
    return None


def _match_spec(text: str) -> GuildStoreItemSpec | None:
    norm = normalize_token_text(text)
    for spec in GUILD_STORE_CATALOG:
        for alias in spec.aliases:
            if norm == alias or alias in norm:
                return spec
    return None


def parse_guild_store_cards(tokens: Sequence[OcrToken]) -> list[VisibleGuildCard]:
    """Parse all catalog item cards currently visible in the Guild Merit Store grid."""
    cards: list[VisibleGuildCard] = []
    seen_keys: set[str] = set()

    for tok in tokens:
        # Card titles appear inside the central modal [260, 960] x [115, 520]
        if not (260 <= tok.cx <= 960 and 115 <= tok.cy <= 520):
            continue
        spec = _match_spec(tok.text)
        if spec is None or spec.key in seen_keys:
            continue
        seen_keys.add(spec.key)

        tx, ty = int(tok.cx), int(tok.cy)
        # Card interior spans ±105 px horizontally and +30..+195 px vertically below title.
        card_tokens = [
            t for t in tokens
            if (tx - 108) <= t.cx <= (tx + 108) and (ty + 30) <= t.cy <= (ty + 195) and t is not tok
        ]

        status = 'unknown'
        remain: int | None = None
        unlock_level: int | None = None
        price = spec.unit_price

        # Status strip is ~90..150 px below title; price sits ~145..185 px below title.
        for ct in card_tokens:
            rel_y = ct.cy - ty
            if 75 <= rel_y <= 155:
                m_lock = _LOCKED_RE.search(ct.text)
                if m_lock:
                    status = 'locked'
                    unlock_level = int(m_lock.group(1))
                    remain = 0
                    break
                if any(m in ct.text for m in _SOLD_OUT_MARKERS):
                    status = 'sold_out'
                    remain = 0
                    break
                # OCR occasionally misreads '2' as '?' or '？' in "本周剩余数量2"
                fixed = ct.text.replace('？', '2').replace('?', '2')
                m_rem = _REMAIN_RE.search(fixed)
                if m_rem:
                    remain = int(m_rem.group(1))
                    status = 'available' if remain > 0 else 'sold_out'
                    break

        for ct in card_tokens:
            rel_y = ct.cy - ty
            if 145 <= rel_y <= 192 and ct.text.isdigit():
                val = int(ct.text)
                if 1 <= val <= 5000:
                    price = val
                    break

        cards.append(
            VisibleGuildCard(
                spec=spec,
                title_x=tx,
                title_y=ty,
                tap_x=tx,
                tap_y=min(565, ty + 62),
                status=status,
                remain=remain,
                unlock_level=unlock_level,
                price=price,
            )
        )

    cards.sort(key=lambda c: (c.title_y // 120, c.title_x))
    return cards


def build_wanted_guild_items(con) -> dict[str, int]:
    """Return {item_key: max_buy_qty} for all enabled GuildStore config options."""
    wanted: dict[str, int] = {}
    if con is None or not getattr(con, 'enable', False):
        return wanted
    for spec in GUILD_STORE_CATALOG:
        raw = getattr(con, spec.key, False)
        if spec.max_cap_from_config:
            qty = int(raw or 0)
            if qty > 0:
                wanted[spec.key] = min(qty, spec.default_weekly_max)
        elif bool(raw):
            wanted[spec.key] = spec.default_weekly_max
    return wanted


def compute_purchase_quantity(card: VisibleGuildCard, desired_qty: int, balance: int | None) -> int:
    """Compute safe affordable purchase quantity for a visible guild store card."""
    if card.status != 'available' or desired_qty <= 0:
        return 0
    if card.remain is None or card.remain <= 0:
        return 0
    qty = min(desired_qty, card.remain)
    if balance is not None:
        unit = max(1, card.price)
        affordable = balance // unit
        qty = min(qty, affordable)
    return max(0, qty)


def find_guild_purchase_modal_button(
    tokens: Sequence[OcrToken],
    spec: GuildStoreItemSpec,
    expected_price: int | None = None,
) -> tuple[int, int] | None:
    """Locate the centered gold merit-price confirm button in an open Guild Store item modal.

    Verified on 2026 live screenshots:
    - Single-item modal (e.g. 奉为达摩, remain=1): title at (639, 211), gold button [icon 110] at (667, 521)
    - Multi-item modal (e.g. 功勋礼包, remain=7): title at (639, 167), gold button [icon 30] at (665, 565)
    Shelf column 2 sits left-of-center at x≈605 with prices at x≈616, y≈350/598 and shows
    '本周剩余数量' inside x∈[500, 760]; modal strictly sits centered at x≈639 with price digit
    at x∈[640, 705], y∈[500, 582] and covers column 2's '剩余数量' strip completely.
    """
    has_modal_title = any(
        618 <= tok.cx <= 665
        and 150 <= tok.cy <= 235
        and any(alias == tok.text or alias in tok.text for alias in spec.aliases)
        for tok in tokens
    )
    if not has_modal_title:
        return None
    # Guard: on an uncovered shelf, column 2 shows '本周剩余数量' in the center strip.
    if any(
        500 <= tok.cx <= 760
        and 260 <= tok.cy <= 585
        and ('剩余数量' in tok.text or '级寮解锁' in tok.text)
        for tok in tokens
    ):
        return None

    fallback_xy: tuple[int, int] | None = None
    for tok in tokens:
        if 640 <= tok.cx <= 705 and 500 <= tok.cy <= 582 and tok.text.isdigit():
            val = int(tok.text)
            if 1 <= val <= 5000:
                if expected_price is not None and val == expected_price:
                    return 640, int(tok.cy)
                if fallback_xy is None:
                    fallback_xy = (640, int(tok.cy))
    return fallback_xy


def is_any_guild_purchase_modal_open(tokens: Sequence[OcrToken]) -> bool:
    """Return True if any Guild Store item purchase modal is currently covering the shelf."""
    for spec in GUILD_STORE_CATALOG:
        if find_guild_purchase_modal_button(tokens, spec) is not None:
            return True
    return False


def viewport_signature(tokens: Sequence[OcrToken]) -> tuple[str, ...]:
    """Stable signature of visible item titles inside the store modal to detect scroll bottom."""
    titles = [
        tok.text for tok in tokens
        if 260 <= tok.cx <= 960 and 115 <= tok.cy <= 520 and not tok.text.isdigit()
        and '剩余' not in tok.text and '解锁' not in tok.text
    ]
    return tuple(sorted(set(titles)))


def tokens_from_ocr_words(words: Iterable[object], *, min_score: float = 0.65) -> list[OcrToken]:
    return extract_ocr_tokens(words, min_score=min_score)
