"""Central Asia/Shanghai clock utilities to avoid container TZ split-brain.

OAS configuration files persist task ``next_run`` timestamps as naive ISO strings
representing ``Asia/Shanghai`` local wall-clock time. Always use these helpers
instead of bare ``datetime.now()`` or ``naive_dt.timestamp()`` so containers
running under UTC or another system timezone interpret schedules consistently.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def now_shanghai() -> datetime:
    """Return timezone-aware current datetime in Asia/Shanghai."""
    return datetime.now(TZ)


def now_naive_shanghai() -> datetime:
    """Return naive current datetime in Asia/Shanghai wall-clock time."""
    return datetime.now(TZ).replace(tzinfo=None)


def to_shanghai(dt: datetime) -> datetime:
    """Convert an aware datetime to Asia/Shanghai, or attach Asia/Shanghai to a naive datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def to_naive_shanghai(dt: datetime) -> datetime:
    """Convert any datetime to naive Asia/Shanghai wall-clock time."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(TZ).replace(tzinfo=None)


def shanghai_timestamp(dt: datetime) -> float:
    """Convert aware or naive (Shanghai) datetime to Unix epoch seconds."""
    return to_shanghai(dt).timestamp()


def from_timestamp_shanghai(ts: float | int) -> datetime:
    """Convert Unix epoch seconds to timezone-aware Asia/Shanghai datetime."""
    return datetime.fromtimestamp(float(ts), TZ)


def parse_shanghai_iso(text: str) -> datetime:
    """Parse an ISO-8601 datetime string into timezone-aware Asia/Shanghai datetime."""
    return to_shanghai(datetime.fromisoformat(str(text).strip()))


def parse_naive_shanghai_iso(text: str) -> datetime:
    """Parse an ISO-8601 datetime string into naive Asia/Shanghai datetime."""
    return to_naive_shanghai(datetime.fromisoformat(str(text).strip()))
