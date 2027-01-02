"""Pure-Python cross-role KekkaiUtilize priority, slot claim coordination, and yield record builders."""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Iterable, Mapping

try:
    from tasks.KekkaiUtilize.rules import MAX_RESOURCE_INDEX, is_taiko_first_rule, tier_index_for_card
except ImportError:  # pragma: no cover - direct file loading fallback
    import importlib.util
    from pathlib import Path

    _ru_spec = importlib.util.spec_from_file_location(
        "_kekkai_utilize_rules_cross_role",
        Path(__file__).resolve().parent / "rules.py",
    )
    _ru_mod = importlib.util.module_from_spec(_ru_spec)
    _ru_spec.loader.exec_module(_ru_mod)
    MAX_RESOURCE_INDEX = _ru_mod.MAX_RESOURCE_INDEX
    is_taiko_first_rule = _ru_mod.is_taiko_first_rule
    tier_index_for_card = _ru_mod.tier_index_for_card


@dataclass(frozen=True)
class UtilizePolicy:
    pid: str
    role_priority: int = 10  # Smaller value = higher priority (matching OAS Scheduler.priority)
    prefer_rule: str = "default"
    min_star: int = 5
    reserve_top_for_priority: bool = False


def normalize_utilize_card_type(card_type: object) -> tuple[str, str]:
    """Return (cn_name, en_name) for Taiko/Fish card types."""
    raw = str(getattr(card_type, "value", card_type) or "").strip()
    low = raw.lower()
    if raw in ("太鼓", "勾玉") or low in ("taiko", "kaiko"):
        return ("太鼓", "taiko")
    if raw in ("斗鱼", "体力") or low in ("fish",):
        return ("斗鱼", "fish")
    return ("未知", "unknown")


def infer_star_from_rate(card_type: object, hourly_rate: int) -> int:
    cn_name, _ = normalize_utilize_card_type(card_type)
    rate = int(hourly_rate or 0)
    if rate <= 0:
        return 0
    if cn_name == "斗鱼":
        if rate >= 126:
            return 6
        if rate >= 84:
            return 5
        return 4
    if cn_name == "太鼓":
        if rate >= 67:
            return 6
        if rate >= 50:
            return 5
        return 4
    return 0


def is_top_tier_card(card_type: object, hourly_rate: int, star: int = 0) -> bool:
    """Return True for top-tier 6★ cards (Taiko >= 76/h or Fish >= 151/h)."""
    cn_name, _ = normalize_utilize_card_type(card_type)
    rate = int(hourly_rate or 0)
    st = int(star or 0)
    if st > 0 and st < 6:
        return False
    if cn_name == "太鼓":
        return rate >= 76
    if cn_name == "斗鱼":
        return rate >= 151
    return False


def _coerce_policy(pid: str, raw: UtilizePolicy | Mapping[str, Any] | None) -> UtilizePolicy:
    if isinstance(raw, UtilizePolicy):
        return raw
    if isinstance(raw, Mapping):
        return UtilizePolicy(
            pid=str(raw.get("pid") or pid),
            role_priority=int(raw.get("role_priority", 10) or 10),
            prefer_rule=str(getattr(raw.get("prefer_rule", "default"), "value", raw.get("prefer_rule", "default"))),
            min_star=int(raw.get("min_star", 5) or 5),
            reserve_top_for_priority=bool(raw.get("reserve_top_for_priority", False)),
        )
    return UtilizePolicy(pid=pid)


def _normalize_policies(
    all_policies: Mapping[str, UtilizePolicy | Mapping[str, Any]] | Iterable[UtilizePolicy] | None,
) -> dict[str, UtilizePolicy]:
    out: dict[str, UtilizePolicy] = {}
    if all_policies is None:
        return out
    if isinstance(all_policies, Mapping):
        for pid, val in all_policies.items():
            out[str(pid)] = _coerce_policy(str(pid), val)
        return out
    for item in all_policies:
        if isinstance(item, UtilizePolicy):
            out[item.pid] = item
        elif isinstance(item, Mapping) and item.get("pid"):
            pid = str(item["pid"])
            out[pid] = _coerce_policy(pid, item)
    return out


def _active_claimed_keys(
    active_claims: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None,
    *,
    role_pid: str,
    now_ts: float,
    claim_ttl_seconds: float,
) -> set[str]:
    blocked: set[str] = set()
    if not active_claims:
        return blocked
    items: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(active_claims, Mapping):
        for fkey, meta in active_claims.items():
            if isinstance(meta, Mapping):
                items.append((str(fkey), meta))
    else:
        for meta in active_claims:
            if isinstance(meta, Mapping) and meta.get("friend_key"):
                items.append((str(meta["friend_key"]), meta))

    for fkey, meta in items:
        owner = str(meta.get("pid") or "")
        if not owner or owner == role_pid:
            continue
        expires_at = meta.get("expires_at")
        if expires_at is not None:
            if float(expires_at) > now_ts:
                blocked.add(fkey)
            continue
        claimed_at = float(meta.get("claimed_at", 0.0) or 0.0)
        ttl = float(meta.get("ttl_seconds", claim_ttl_seconds) or claim_ttl_seconds)
        if claimed_at > 0 and 0 <= (now_ts - claimed_at) < ttl:
            blocked.add(fkey)
    return blocked


def _has_higher_priority_role_due_soon(
    current: UtilizePolicy,
    policies: Mapping[str, UtilizePolicy],
    *,
    now_ts: float,
    due_timestamps: Mapping[str, float] | None,
    reserve_window_minutes: int,
) -> bool:
    if not current.reserve_top_for_priority:
        return False
    window_sec = max(0, int(reserve_window_minutes)) * 60.0
    for pid, other in policies.items():
        if pid == current.pid:
            continue
        if other.role_priority >= current.role_priority:
            continue
        if due_timestamps is None:
            return True
        if pid not in due_timestamps:
            continue
        due_ts = float(due_timestamps[pid])
        if (now_ts - 6 * 3600.0) <= due_ts <= (now_ts + window_sec):
            return True
    return False


def rank_cross_role_candidates(
    candidates: Iterable[Mapping[str, Any] | Any],
    *,
    role_pid: str,
    all_policies: Mapping[str, UtilizePolicy | Mapping[str, Any]] | Iterable[UtilizePolicy] | None = None,
    active_claims: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None = None,
    now_ts: float | None = None,
    due_timestamps: Mapping[str, float] | None = None,
    reserve_window_minutes: int = 30,
    claim_ttl_seconds: float = 3600.0,
) -> list[dict[str, Any]]:
    """Filter and rank friend card candidates across multiple managed roles.

    - Prevents two roles from picking the same claimed friend slot within ``claim_ttl_seconds``.
    - Optionally reserves 6★ top-tier Taiko (>=76/h) / Fish (>=151/h) cards when a higher-priority
      role is due within ``reserve_window_minutes`` (disabled unless ``reserve_top_for_priority`` is True).
    """
    now_val = float(time.time() if now_ts is None else now_ts)
    policies = _normalize_policies(all_policies)
    current = policies.get(str(role_pid)) or UtilizePolicy(pid=str(role_pid))
    blocked_friends = _active_claimed_keys(
        active_claims,
        role_pid=current.pid,
        now_ts=now_val,
        claim_ttl_seconds=claim_ttl_seconds,
    )
    reserve_top = _has_higher_priority_role_due_soon(
        current,
        policies,
        now_ts=now_val,
        due_timestamps=due_timestamps,
        reserve_window_minutes=reserve_window_minutes,
    )

    pref_rule = str(getattr(current.prefer_rule, "value", current.prefer_rule) or "default")
    taiko_first = is_taiko_first_rule(pref_rule)

    ranked: list[dict[str, Any]] = []
    for item in candidates or ():
        if isinstance(item, Mapping):
            fkey = str(item.get("friend_key") or "")
            raw_type = item.get("card_type", "")
            rate = int(item.get("hourly_rate", item.get("rate", 0)) or 0)
            star = int(item.get("star", 0) or 0)
            raw_obj = item.get("raw", item)
        else:
            fkey = str(getattr(item, "friend_key", "") or "")
            raw_type = getattr(item, "card_type", "")
            rate = int(getattr(item, "hourly_rate", getattr(item, "rate", 0)) or 0)
            star = int(getattr(item, "star", 0) or 0)
            raw_obj = getattr(item, "raw", item)

        cn_name, en_name = normalize_utilize_card_type(raw_type)
        if cn_name == "未知" or rate <= 0:
            continue
        if pref_rule == "kaiko" and cn_name != "太鼓":
            continue
        if pref_rule == "fish" and cn_name != "斗鱼":
            continue
        if fkey and fkey in blocked_friends:
            continue
        eff_star = star if star > 0 else infer_star_from_rate(cn_name, rate)
        if eff_star > 0 and eff_star < current.min_star:
            continue
        top_tier = is_top_tier_card(cn_name, rate, eff_star)
        if reserve_top and top_tier:
            continue
        tier_idx = tier_index_for_card(cn_name, rate)
        if tier_idx >= MAX_RESOURCE_INDEX:
            continue

        type_tie = 0 if (taiko_first and cn_name == "太鼓") or (not taiko_first and cn_name == "斗鱼") else 1
        ranked.append(
            {
                "friend_key": fkey,
                "card_type": cn_name,
                "card_type_en": en_name,
                "star": eff_star,
                "hourly_rate": rate,
                "tier_index": tier_idx,
                "top_tier": top_tier,
                "_type_tie": type_tie,
                "raw": raw_obj,
            }
        )

    ranked.sort(key=lambda r: (r["tier_index"], r["_type_tie"], -r["hourly_rate"], -r["star"], r["friend_key"]))
    for r in ranked:
        r.pop("_type_tie", None)
    return ranked


def build_utilize_yield_record(
    *,
    pid: str,
    date_str: str,
    at_str: str,
    card_type: object,
    star: int = 0,
    hourly_rate: int = 0,
    duration_hours: float = 6.0,
    newly_placed: bool = False,
    status: str = "active",
) -> dict[str, Any]:
    """Build structured utilize yield payload matching M1 digest contract."""
    cn_name, en_name = normalize_utilize_card_type(card_type)
    rate = max(0, int(hourly_rate or 0))
    eff_star = int(star or 0) if int(star or 0) > 0 else infer_star_from_rate(cn_name, rate)
    dur = max(0.0, float(duration_hours or 0.0))
    est_total = int(round(rate * dur)) if rate > 0 and dur > 0 else 0
    return {
        "kind": "utilize",
        "pid": str(pid),
        "date": str(date_str),
        "at": str(at_str),
        "card_type": en_name,
        "card_type_cn": cn_name,
        "star": eff_star,
        "hourly_rate": rate,
        "duration_hours": round(dur, 2),
        "estimated_total": est_total,
        "newly_placed": bool(newly_placed),
        "status": str(status),
        "source": "KekkaiUtilize",
    }
