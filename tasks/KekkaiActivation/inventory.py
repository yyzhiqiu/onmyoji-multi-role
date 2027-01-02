"""Pure-Python Kekkai card inventory tracking, high-star protection, and synthesis recommendations."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping

_TYPE_ALIASES: dict[str, str] = {
    "taiko": "太鼓",
    "kaiko": "太鼓",
    "太鼓": "太鼓",
    "勾玉": "太鼓",
    "fish": "斗鱼",
    "斗鱼": "斗鱼",
    "体力": "斗鱼",
    "moon": "太阴",
    "太阴": "太阴",
    "经验": "太阴",
    "umbrella": "伞室内",
    "伞室内": "伞室内",
    "金币": "伞室内",
}


def normalize_card_type(card_type: object) -> str:
    raw = str(getattr(card_type, "value", card_type) or "").strip()
    if not raw:
        return "未知"
    lowered = raw.lower()
    if lowered in _TYPE_ALIASES:
        return _TYPE_ALIASES[lowered]
    for marker, canonical in _TYPE_ALIASES.items():
        if marker in lowered:
            return canonical
    return raw


@dataclass(frozen=True)
class CardEntry:
    card_type: str
    star: int
    hourly_rate: int = 0
    count: int = 1
    protected: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "card_type", normalize_card_type(self.card_type))
        object.__setattr__(self, "star", max(0, int(self.star)))
        object.__setattr__(self, "hourly_rate", max(0, int(self.hourly_rate)))
        object.__setattr__(self, "count", max(0, int(self.count)))
        object.__setattr__(self, "protected", bool(self.protected))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_protected_card(
    card: CardEntry | Mapping[str, Any],
    *,
    min_protect_star: int = 5,
    protect_moon_high_star: bool = False,
) -> bool:
    """Return True if a card must be protected from synthesis consumption or demounting.

    By default protects all 5★ and 6★ Taiko (太鼓) and Fish (斗鱼) cards.
    """
    if isinstance(card, CardEntry):
        ctype = card.card_type
        star = card.star
        explicit_protected = card.protected
    else:
        ctype = normalize_card_type(card.get("card_type", ""))
        star = int(card.get("star", 0) or 0)
        explicit_protected = bool(card.get("protected", False))

    if explicit_protected:
        return True
    threshold = max(1, int(min_protect_star))
    if star < threshold:
        return False
    if ctype in ("太鼓", "斗鱼"):
        return True
    if protect_moon_high_star and ctype == "太阴":
        return True
    return False


def normalize_card_entries(
    raw_cards: Iterable[CardEntry | Mapping[str, Any] | tuple[Any, ...]],
    *,
    min_protect_star: int = 5,
    protect_moon_high_star: bool = False,
) -> list[CardEntry]:
    """Normalize heterogeneous card items into deduplicated-by-attribute CardEntry records."""
    merged: dict[tuple[str, int, int, bool], int] = {}
    for item in raw_cards or ():
        if isinstance(item, CardEntry):
            ctype = item.card_type
            star = item.star
            rate = item.hourly_rate
            count = item.count
            explicit = item.protected
        elif isinstance(item, Mapping):
            ctype = normalize_card_type(item.get("card_type", ""))
            star = int(item.get("star", 0) or 0)
            rate = int(item.get("hourly_rate", 0) or 0)
            count = int(item.get("count", 1) or 0)
            explicit = bool(item.get("protected", False))
        elif isinstance(item, (tuple, list)) and len(item) >= 3:
            if len(item) == 3:
                ctype = normalize_card_type(item[0])
                star = int(item[1] or 0)
                rate = int(item[2] or 0)
                count = 1
                explicit = False
            else:
                ctype = normalize_card_type(item[0])
                star = int(item[1] or 0)
                rate = int(item[2] or 0)
                count = int(item[3] or 0)
                explicit = bool(item[4]) if len(item) > 4 else False
        else:
            continue

        if count <= 0:
            continue
        temp = CardEntry(ctype, star, rate, count, explicit)
        prot = is_protected_card(
            temp,
            min_protect_star=min_protect_star,
            protect_moon_high_star=protect_moon_high_star,
        )
        key = (temp.card_type, temp.star, temp.hourly_rate, prot)
        merged[key] = merged.get(key, 0) + count

    entries = [
        CardEntry(card_type=k[0], star=k[1], hourly_rate=k[2], count=v, protected=k[3])
        for k, v in merged.items()
    ]
    entries.sort(key=lambda c: (-c.star, c.card_type, -c.hourly_rate))
    return entries


def filter_synthesizable_cards(
    cards: Iterable[CardEntry | Mapping[str, Any] | tuple[Any, ...]],
    *,
    min_protect_star: int = 5,
    protect_moon_high_star: bool = False,
) -> list[CardEntry]:
    """Return only non-protected cards eligible for synthesis."""
    normalized = normalize_card_entries(
        cards,
        min_protect_star=min_protect_star,
        protect_moon_high_star=protect_moon_high_star,
    )
    return [
        c
        for c in normalized
        if not is_protected_card(
            c,
            min_protect_star=min_protect_star,
            protect_moon_high_star=protect_moon_high_star,
        )
    ]


def evaluate_inventory_alert(
    cards: Iterable[CardEntry | Mapping[str, Any] | tuple[Any, ...]],
    *,
    min_reserve: int = 2,
    min_protect_star: int = 5,
    scanned_types: Iterable[str] | None = None,
    scan_complete: bool = True,
) -> dict[str, Any]:
    """Compute high-star Taiko/Fish counts and low-stock warning metadata.

    When ``scanned_types`` is provided (e.g. ``["太鼓"]``), uninspected card tabs
    are reported as ``None`` instead of a misleading ``0``. When ``scan_complete``
    is False (e.g. card selection stopped early on page 1), ``low_stock`` is never
    raised from a partial lower-bound count.
    """
    normalized = normalize_card_entries(cards, min_protect_star=min_protect_star)
    star_floor = max(1, int(min_protect_star))
    scanned_set = {
        normalize_card_type(t)
        for t in (scanned_types or ())
        if normalize_card_type(t) in ("太鼓", "斗鱼")
    }
    raw_taiko = sum(c.count for c in normalized if c.card_type == "太鼓" and c.star >= star_floor)
    raw_fish = sum(c.count for c in normalized if c.card_type == "斗鱼" and c.star >= star_floor)
    if scanned_set:
        high_taiko: int | None = raw_taiko if "太鼓" in scanned_set else None
        high_fish: int | None = raw_fish if "斗鱼" in scanned_set else None
    else:
        high_taiko = raw_taiko
        high_fish = raw_fish
    total = (high_taiko or 0) + (high_fish or 0)
    reserve = max(0, int(min_reserve))
    low_stock = bool(scan_complete) and reserve > 0 and total < reserve
    if low_stock:
        if high_taiko is not None and high_fish is not None:
            message = (
                f"高星结界卡库存不足（{star_floor}★+ 太鼓 {high_taiko} 张，"
                f"斗鱼 {high_fish} 张，低于预警阈值 {reserve} 张）"
            )
        elif high_taiko is not None:
            message = f"高星太鼓库存不足（{star_floor}★+ 太鼓 {high_taiko} 张，低于预警阈值 {reserve} 张）"
        else:
            message = f"高星斗鱼库存不足（{star_floor}★+ 斗鱼 {high_fish or 0} 张，低于预警阈值 {reserve} 张）"
    else:
        message = ""
    return {
        "low_stock": low_stock,
        "high_star_taiko": high_taiko,
        "high_star_fish": high_fish,
        "high_star_total": total,
        "min_reserve": reserve,
        "message": message,
    }


def _card_label(card: CardEntry) -> str:
    if card.hourly_rate > 0:
        return f"{card.star}★{card.card_type}(+{card.hourly_rate}/h)"
    return f"{card.star}★{card.card_type}"


def recommend_card_synthesis(
    cards: Iterable[CardEntry | Mapping[str, Any] | tuple[Any, ...]],
    target_preference: str = "taiko",
    *,
    min_protect_star: int = 5,
    protect_moon_high_star: bool = False,
    max_recommendations: int = 5,
) -> list[dict[str, Any]]:
    """Recommend concrete 3-card synthesis batches using only unprotected 1★–4★ / fodder cards.

    Never includes protected 5★/6★ Taiko or Fish cards in any batch.
    """
    pref = normalize_card_type(target_preference)
    eligible = filter_synthesizable_cards(
        cards,
        min_protect_star=min_protect_star,
        protect_moon_high_star=protect_moon_high_star,
    )
    # Expand pool into individual card units for deterministic greedy matching
    pool: list[CardEntry] = []
    for entry in eligible:
        for _ in range(entry.count):
            pool.append(CardEntry(entry.card_type, entry.star, entry.hourly_rate, 1, False))

    recommendations: list[dict[str, Any]] = []

    def _take_one(predicate) -> CardEntry | None:
        for idx, item in enumerate(pool):
            if predicate(item):
                return pool.pop(idx)
        return None

    def _record_batch(batch: list[CardEntry], strategy: str, reason: str) -> None:
        recommendations.append(
            {
                "strategy": strategy,
                "target_preference": pref,
                "batch": [
                    {"card_type": c.card_type, "star": c.star, "hourly_rate": c.hourly_rate}
                    for c in batch
                ],
                "labels": [_card_label(c) for c in batch],
                "reason": reason,
            }
        )

    # 1. Mutation batches: 4★太阴 + two low-star (1★/2★) fodder cards -> try mutating to 4★-6★ Taiko/Fish
    while len(recommendations) < max_recommendations:
        lead = _take_one(lambda c: c.card_type == "太阴" and c.star == 4)
        if lead is None:
            break
        lows: list[CardEntry] = []
        for _ in range(2):
            fodder = _take_one(lambda c: c.card_type == "太阴" and c.star in (1, 2))
            if fodder is None:
                fodder = _take_one(lambda c: c.star in (1, 2) and c.card_type != pref)
            if fodder is None:
                break
            lows.append(fodder)
        if len(lows) == 2:
            _record_batch(
                [lead, *lows],
                "变异升档合成",
                f"保留 4★太阴 搭配低星卡洗练变异，冲刺高星{pref}卡且零消耗受保护高星卡",
            )
        else:
            pool.extend([lead, *lows])
            break

    # 2. Same-star upgrade batches for unprotected 1★..4★ Moon/low-tier cards (star ascending: 1★ -> 2★ -> 3★ -> 4★)
    for star_level in (1, 2, 3, 4):
        while len(recommendations) < max_recommendations:
            moon_same = [c for c in pool if c.card_type == "太阴" and c.star == star_level]
            if len(moon_same) >= 3:
                batch = [_take_one(lambda c, s=star_level: c.card_type == "太阴" and c.star == s) for _ in range(3)]
                batch = [b for b in batch if b is not None]
                if len(batch) == 3:
                    _record_batch(
                        batch,
                        "低星升星合成",
                        f"3 张 {star_level}★太阴 升星合成，逐步垫高星级以备高星变异",
                    )
                    continue
            # Also allow mixing unprotected 1★-4★ non-target low-rate cards of the same star level
            fodder_same = [c for c in pool if c.star == star_level]
            if len(fodder_same) >= 3:
                batch = [_take_one(lambda c, s=star_level: c.star == s) for _ in range(3)]
                batch = [b for b in batch if b is not None]
                if len(batch) == 3:
                    _record_batch(
                        batch,
                        "同星洗卡合成",
                        f"3 张未受保护 {star_level}★ 卡合成洗练，尝试转化为高星{pref}卡",
                    )
                    continue
            break

    # 3. Cross-star leftover Moon/low-rate cleanup (e.g. 3★ + 2★ + 1★)
    while len(recommendations) < max_recommendations and len(pool) >= 3:
        pool.sort(key=lambda c: (-c.star, c.card_type != "太阴", c.hourly_rate))
        top = pool.pop(0)
        low1 = _take_one(lambda c: c.star <= top.star)
        low2 = _take_one(lambda c: c.star <= top.star)
        if low1 is not None and low2 is not None:
            _record_batch(
                [top, low1, low2],
                "余卡洗练合成",
                f"清理富余低星非保护卡，尝试转化为{pref}收益卡",
            )
        else:
            if low1 is not None:
                pool.append(low1)
            if low2 is not None:
                pool.append(low2)
            pool.append(top)
            break

    return recommendations


def _is_usable_previous_inventory(prev: Mapping[str, Any] | None) -> bool:
    """Return True if a prior snapshot carries real scanned stock rather than legacy fast-path fake zeros."""
    if not isinstance(prev, Mapping):
        return False
    if prev.get("inventory_scanned") is False:
        return False
    cards = prev.get("cards")
    if isinstance(cards, list) and len(cards) > 0:
        return True
    return False


def build_inventory_snapshot(
    *,
    pid: str,
    date_str: str,
    at_str: str,
    card_type: str,
    cards: Iterable[CardEntry | Mapping[str, Any] | tuple[Any, ...]],
    active_card: Mapping[str, Any] | None = None,
    min_reserve: int = 2,
    min_protect_star: int = 5,
    protect_moon_high_star: bool = False,
    target_preference: str = "taiko",
    depleted: bool = False,
    inventory_scanned: bool = True,
    scan_complete: bool = True,
    scanned_types: Iterable[str] | None = None,
    previous_snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build structured inventory/activation payload matching M1 digest contract."""
    entries = normalize_card_entries(
        cards,
        min_protect_star=min_protect_star,
        protect_moon_high_star=protect_moon_high_star,
    )
    merged_active = dict(active_card) if active_card else None
    if (
        merged_active
        and not depleted
        and isinstance(previous_snapshot, Mapping)
        and isinstance(previous_snapshot.get("active_card"), Mapping)
    ):
        prev_act = previous_snapshot["active_card"]
        if str(prev_act.get("status") or "").lower() != "depleted":
            cur_type = str(merged_active.get("card_type") or "").strip()
            if cur_type in ("", "未知") and str(prev_act.get("card_type") or "").strip() not in ("", "未知"):
                merged_active["card_type"] = prev_act["card_type"]
            if not int(merged_active.get("star") or 0) and int(prev_act.get("star") or 0) > 0:
                merged_active["star"] = int(prev_act["star"])
            if not int(merged_active.get("hourly_rate") or 0) and int(prev_act.get("hourly_rate") or 0) > 0:
                merged_active["hourly_rate"] = int(prev_act["hourly_rate"])

    norm_scanned_types = sorted({
        normalize_card_type(t)
        for t in (scanned_types or ())
        if normalize_card_type(t) in ("太鼓", "斗鱼")
    })

    if not inventory_scanned and not depleted:
        prev_ok = _is_usable_previous_inventory(previous_snapshot)
        prev = previous_snapshot if prev_ok and isinstance(previous_snapshot, Mapping) else {}
        return {
            "kind": "activation" if merged_active else "inventory",
            "pid": str(pid),
            "date": str(date_str),
            "at": str(at_str),
            "card_type": normalize_card_type(card_type),
            "active_card": merged_active,
            "inventory_scanned": False,
            "scan_complete": False,
            "scanned_types": list(prev.get("scanned_types") or []),
            "high_star_taiko": prev.get("high_star_taiko") if prev_ok else None,
            "high_star_fish": prev.get("high_star_fish") if prev_ok else None,
            "high_star_total": prev.get("high_star_total") if prev_ok else None,
            "low_stock": bool(prev.get("low_stock")) if prev_ok else False,
            "alert_message": str(prev.get("alert_message") or "") if prev_ok else "",
            "cards": list(prev.get("cards") or []) if prev_ok else [],
            "synthesis_recommendations": list(prev.get("synthesis_recommendations") or []) if prev_ok else [],
        }

    effective_complete = bool(scan_complete or depleted)
    alert = evaluate_inventory_alert(
        entries,
        min_reserve=min_reserve,
        min_protect_star=min_protect_star,
        scanned_types=norm_scanned_types or None,
        scan_complete=effective_complete,
    )
    if depleted and not alert["low_stock"]:
        alert["low_stock"] = True
        alert["message"] = alert["message"] or "未找到符合条件的可激活高星结界卡，请注意补卡"
    recs = recommend_card_synthesis(
        entries,
        target_preference=target_preference,
        min_protect_star=min_protect_star,
        protect_moon_high_star=protect_moon_high_star,
    )
    return {
        "kind": "activation" if merged_active else "inventory",
        "pid": str(pid),
        "date": str(date_str),
        "at": str(at_str),
        "card_type": normalize_card_type(card_type),
        "active_card": merged_active,
        "inventory_scanned": bool(inventory_scanned),
        "scan_complete": effective_complete,
        "scanned_types": norm_scanned_types,
        "high_star_taiko": alert["high_star_taiko"],
        "high_star_fish": alert["high_star_fish"],
        "high_star_total": alert["high_star_total"],
        "low_stock": bool(alert["low_stock"]),
        "alert_message": alert["message"],
        "cards": [c.to_dict() for c in entries],
        "synthesis_recommendations": recs,
    }
