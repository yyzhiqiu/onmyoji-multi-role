"""Pure-Python Asia/Shanghai scheduling helpers for GuildBanquet."""
from __future__ import annotations

from datetime import datetime, time, timedelta

WEEKDAY_NAMES: dict[int, str] = {
    0: "星期一",
    1: "星期二",
    2: "星期三",
    3: "星期四",
    4: "星期五",
    5: "星期六",
    6: "星期日",
}
_NAME_TO_WEEKDAY: dict[str, int] = {v: k for k, v in WEEKDAY_NAMES.items()}


def weekday_to_index(day: object) -> int:
    """Convert weekday int (0..6), Weekday enum, or Chinese weekday name to 0..6."""
    if isinstance(day, int) and not isinstance(day, bool) and 0 <= day <= 6:
        return day
    val = str(getattr(day, "value", day) or "").strip()
    if val in _NAME_TO_WEEKDAY:
        return _NAME_TO_WEEKDAY[val]
    raise ValueError(f"未知星期设置: {day!r}")


def _to_time(val: object) -> time:
    if isinstance(val, time):
        return val
    return time(
        hour=int(getattr(val, "hour", 19)),
        minute=int(getattr(val, "minute", 0)),
        second=int(getattr(val, "second", 0)),
    )


def plan_next_banquet_run(
    now_dt: datetime,
    day_1: object,
    run_time_1: object,
    day_2: object,
    run_time_2: object,
) -> tuple[datetime, time, int]:
    """Compute the earliest next banquet datetime (fixing weekday wraparound when day_1 > day_2).

    Returns ``(next_target_datetime, chosen_run_time, delta_days)``.
    """
    candidates: list[tuple[datetime, time]] = []
    for day_val, time_val in ((day_1, run_time_1), (day_2, run_time_2)):
        target_wd = weekday_to_index(day_val)
        t = _to_time(time_val)
        delta_days = (target_wd - now_dt.weekday()) % 7
        cand = now_dt.replace(
            hour=t.hour,
            minute=t.minute,
            second=t.second,
            microsecond=0,
        ) + timedelta(days=delta_days)
        if cand <= now_dt:
            cand += timedelta(days=7)
        candidates.append((cand, t))

    chosen_dt, chosen_time = min(candidates, key=lambda item: item[0])
    actual_delta_days = (chosen_dt.date() - now_dt.date()).days
    return chosen_dt, chosen_time, actual_delta_days


def compute_banquet_start_time_from_end(end_dt: datetime) -> time:
    """Estimate banquet start time (~15m before observed end)."""
    adjusted = (end_dt - timedelta(minutes=14, seconds=55)).replace(second=0, microsecond=0)
    return adjusted.time()


def is_banquet_window_expired(now_dt: datetime, cutoff_hour: int = 22) -> bool:
    """Return True when current Shanghai hour is past the daily banquet cutoff."""
    return int(now_dt.hour) >= int(cutoff_hour)
