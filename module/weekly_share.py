"""Pure-Python weekly share ledger (Asia/Shanghai ISO week) stored in SQLite ``meta``.

Shared by ``AreaBoss`` (inline weekly share right after beating a boss),
``Secret`` (inline weekly share ONLY after confirming full 10-floor clear),
and ``WeeklyTrifles`` (skips already-shared items without extra navigation).

Kept 100% free of ``cv2`` / ``numpy`` imports so pure-Python CI suites run directly.
"""
from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
import sys

try:
    from module.role_clock import now_shanghai, to_shanghai
except ImportError:
    _rc_spec = importlib.util.spec_from_file_location(
        "_weekly_share_role_clock",
        Path(__file__).resolve().parent / "role_clock.py",
    )
    _rc_mod = importlib.util.module_from_spec(_rc_spec)
    sys.modules[_rc_spec.name] = _rc_mod
    _rc_spec.loader.exec_module(_rc_mod)
    now_shanghai = _rc_mod.now_shanghai
    to_shanghai = _rc_mod.to_shanghai

try:
    from module.role_store import database
except ImportError:
    _rs_spec = importlib.util.spec_from_file_location(
        "_weekly_share_role_store",
        Path(__file__).resolve().parent / "role_store.py",
    )
    _rs_mod = importlib.util.module_from_spec(_rs_spec)
    sys.modules[_rs_spec.name] = _rs_mod
    _rs_spec.loader.exec_module(_rs_mod)
    database = _rs_mod.database

VALID_SHARE_KINDS = frozenset({"area_boss", "secret", "collect"})


def weekly_share_week_key(now_dt: datetime | None = None) -> str:
    """Return Asia/Shanghai ISO week key ``YYYY-Www`` (resets Monday 00:00 CST)."""
    sh = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    iso = sh.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def weekly_share_meta_key(pid: str, kind: str, *, now_dt: datetime | None = None) -> str:
    clean_pid = str(pid or "").strip()
    clean_kind = str(kind or "").strip().lower()
    if not clean_pid or clean_kind not in VALID_SHARE_KINDS:
        return ""
    return f"weekly_share:{weekly_share_week_key(now_dt)}:{clean_pid}:{clean_kind}"


def resolve_task_pid(task) -> str:
    """Extract role ``pid`` (``config.config_name``) from a task instance safely."""
    cfg = getattr(task, "config", None)
    return str(getattr(cfg, "config_name", "") or "").strip()


def has_shared_this_week(
    pid: str,
    kind: str,
    *,
    now_dt: datetime | None = None,
) -> bool:
    """Return True if ``pid`` already completed or confirmed weekly ``kind`` share this ISO week."""
    meta_key = weekly_share_meta_key(pid, kind, now_dt=now_dt)
    if not meta_key:
        return False
    try:
        with database() as db:
            row = db.execute("SELECT v FROM meta WHERE k=?", (meta_key,)).fetchone()
            return bool(row and row[0])
    except Exception:
        return False


def mark_shared_this_week(
    pid: str,
    kind: str,
    *,
    detail: str = "claimed",
    now_dt: datetime | None = None,
) -> bool:
    """Persist weekly ``kind`` share completion for ``pid`` in the current Asia/Shanghai ISO week."""
    meta_key = weekly_share_meta_key(pid, kind, now_dt=now_dt)
    if not meta_key:
        return False
    sh = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    stamp = sh.strftime("%Y-%m-%d %H:%M:%S")
    val = f"{stamp}|{str(detail or 'claimed').strip()}"
    try:
        with database() as db:
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (meta_key, val))
        return True
    except Exception:
        return False
