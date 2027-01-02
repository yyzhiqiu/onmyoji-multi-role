"""Pure-Python layer battle, gold buff, and Monday maintenance window planner for Secret."""
from __future__ import annotations

from datetime import datetime
from typing import Any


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
