"""Pure-Python Asia/Shanghai scheduling helpers for Hunt (Kirin Mon–Thu, Netherworld Fri–Sun)."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any


def _to_time(val: object, default_hour: int) -> time:
    if isinstance(val, time):
        return val
    return time(
        hour=int(getattr(val, "hour", default_hour)),
        minute=int(getattr(val, "minute", 0)),
        second=int(getattr(val, "second", 0)),
    )


def is_kirin_day(weekday: int) -> bool:
    """Monday (0) through Thursday (3) are Kirin days; Friday–Sunday are Netherworld."""
    return 0 <= int(weekday) <= 3


def is_tomorrow_kirin_day(weekday: int) -> bool:
    return is_kirin_day((int(weekday) + 1) % 7)


def _replace_time(base_dt: datetime, t: time, days: int = 0) -> datetime:
    return (base_dt + timedelta(days=days)).replace(
        hour=t.hour,
        minute=t.minute,
        second=t.second,
        microsecond=0,
    )


def evaluate_hunt_schedule(
    now_dt: datetime,
    kirin_time: object,
    netherworld_time: object,
) -> dict[str, Any]:
    """Evaluate current Hunt window and compute next_run targets in Asia/Shanghai wall-clock time."""
    wd = now_dt.weekday()
    kirin_today = is_kirin_day(wd)
    kirin_tomorrow = is_tomorrow_kirin_day(wd)
    kt = _to_time(kirin_time, 19)
    nt = _to_time(netherworld_time, 17)

    tomorrow_time = kt if kirin_tomorrow else nt
    tomorrow_target = _replace_time(now_dt, tomorrow_time, days=1)

    cur_time = now_dt.time()
    if kirin_today:
        mode = "kirin"
        start_time = time(6, 0)
        end_time = time(23, 0)
        today_time = kt
    else:
        mode = "netherworld"
        start_time = time(17, 0)
        end_time = time(23, 0)
        today_time = nt

    if cur_time < start_time:
        action = "wait_today"
        in_window = False
        next_target = _replace_time(now_dt, today_time, days=0)
    elif cur_time > end_time:
        action = "wait_tomorrow"
        in_window = False
        next_target = tomorrow_target
    else:
        action = "run"
        in_window = True
        next_target = tomorrow_target

    return {
        "mode": mode,
        "kirin_day": kirin_today,
        "tomorrow_kirin_day": kirin_tomorrow,
        "in_window": in_window,
        "action": action,
        "next_target": next_target,
        "tomorrow_target": tomorrow_target,
    }
