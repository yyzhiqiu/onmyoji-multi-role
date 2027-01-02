"""Daily automatic operational maintenance: SQLite hot backups and log/diagnostic retention.

Runs at most once per Asia/Shanghai calendar day when the dispatcher is idle.
Pure stdlib so it works identically in both production and pure-Python CI tests.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, Optional, Sequence

from module.role_clock import TZ, now_naive_shanghai
from module import role_store

DEFAULT_BACKUP_KEEP_COUNT = 7
DEFAULT_LOG_KEEP_DAYS = 14
DEFAULT_DIAG_KEEP_DAYS = 21
DEFAULT_JSONL_KEEP_DAYS = 90
MIN_PRUNE_AGE_SECONDS = 48 * 3600
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_LAST_COMPLETED_KEYS: set[tuple[str, str]] = set()


def reset_maintenance_cache() -> None:
    """Clear in-memory maintenance cache (mainly for tests)."""
    _LAST_COMPLETED_KEYS.clear()


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _default_paths() -> tuple[Path, Path, Path, Path]:
    rot_dir = Path(role_store.D)
    db_path = rot_dir / "accounts.sqlite"
    backup_dir = rot_dir / "backups"
    diag_dir = rot_dir / "diagnostics"
    log_dir = _project_root() / "log"
    return db_path, log_dir, diag_dir, backup_dir


def backup_sqlite_database(
    db_path: Path,
    backup_dir: Path,
    *,
    day_str: str,
    keep_count: int = DEFAULT_BACKUP_KEEP_COUNT,
) -> tuple[Optional[Path], int]:
    """Create a WAL-safe hot SQLite backup and retain the latest ``keep_count`` snapshots."""
    db_path = Path(db_path)
    backup_dir = Path(backup_dir)
    if not db_path.is_file():
        return None, 0

    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = backup_dir / f"accounts-{day_str}.sqlite"
    tmp = backup_dir / f".accounts-{day_str}.sqlite.tmp"
    if tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass

    try:
        with closing(sqlite3.connect(str(db_path), timeout=8)) as src:
            src.execute("PRAGMA busy_timeout=8000")
            with closing(sqlite3.connect(str(tmp), timeout=8)) as dst:
                src.backup(dst, pages=64, sleep=0.02)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, target)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise

    keep = max(1, int(keep_count))
    snapshots = sorted(
        (p for p in backup_dir.glob("accounts-*.sqlite") if p.is_file() and not p.is_symlink()),
        key=lambda p: p.name,
        reverse=True,
    )
    pruned = 0
    for stale in snapshots[keep:]:
        try:
            stale.unlink()
            pruned += 1
        except OSError:
            pass
    return target, pruned


def prune_old_files(
    root: Path,
    *,
    keep_days: int,
    now_ts: float,
    suffixes: Optional[Sequence[str]] = None,
    min_age_seconds: float = MIN_PRUNE_AGE_SECONDS,
) -> int:
    """Delete regular files strictly older than ``max(keep_days, min_age_seconds)`` under ``root``."""
    root = Path(root)
    if not root.is_dir():
        return 0

    age_limit = max(float(max(1, int(keep_days))) * 86400.0, float(min_age_seconds))
    cutoff = float(now_ts) - age_limit
    allowed_suffixes = tuple(s.lower() for s in suffixes) if suffixes else None

    deleted = 0
    dirs: list[Path] = []
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        if path.is_dir():
            dirs.append(path)
            continue
        if not path.is_file():
            continue
        if allowed_suffixes is not None and path.suffix.lower() not in allowed_suffixes:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            try:
                path.unlink()
                deleted += 1
            except OSError:
                pass

    # Clean up empty child subdirectories deepest-first (never deleting root itself).
    for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass
    return deleted


def prune_jsonl_by_date(
    path: Path,
    *,
    keep_days: int = DEFAULT_JSONL_KEEP_DAYS,
    now_dt: Optional[datetime] = None,
) -> int:
    """Atomically prune JSONL rows whose ``date``/``at`` is strictly older than ``keep_days``.

    Rewrites the file only when stale rows actually exist so mtime/caches are untouched otherwise.
    """
    target = Path(path)
    if not target.is_file() or target.is_symlink():
        return 0

    if now_dt is None:
        ref_dt = now_naive_shanghai().replace(tzinfo=TZ)
    elif now_dt.tzinfo is None:
        ref_dt = now_dt.replace(tzinfo=TZ)
    else:
        ref_dt = now_dt.astimezone(TZ)

    cutoff_date = (ref_dt.date() - timedelta(days=max(1, int(keep_days)))).strftime("%Y-%m-%d")

    kept_lines: list[str] = []
    pruned = 0
    try:
        orig_mode = target.stat().st_mode & 0o777
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                s = raw_line.strip()
                if not s:
                    continue
                rec_date = ""
                try:
                    rec = json.loads(s)
                    if isinstance(rec, dict):
                        cand = str(rec.get("date") or "").strip()[:10]
                        if _DATE_RE.fullmatch(cand):
                            rec_date = cand
                        else:
                            at_cand = str(rec.get("at") or "").strip()[:10]
                            if _DATE_RE.fullmatch(at_cand):
                                rec_date = at_cand
                except Exception:
                    rec_date = ""
                if rec_date and rec_date < cutoff_date:
                    pruned += 1
                    continue
                kept_lines.append(s)
    except OSError:
        return 0

    if pruned == 0:
        return 0

    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        payload = ("\n".join(kept_lines) + "\n") if kept_lines else ""
        with tmp.open("w", encoding="utf-8") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.chmod(tmp, orig_mode or 0o600)
        except OSError:
            pass
        os.replace(tmp, target)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    return pruned


def run_daily_maintenance(
    *,
    db_path: Path,
    log_dir: Path,
    diag_dir: Path,
    backup_dir: Path,
    now_dt: Optional[datetime] = None,
    log_keep_days: int = DEFAULT_LOG_KEEP_DAYS,
    diag_keep_days: int = DEFAULT_DIAG_KEEP_DAYS,
    backup_keep_count: int = DEFAULT_BACKUP_KEEP_COUNT,
    jsonl_keep_days: int = DEFAULT_JSONL_KEEP_DAYS,
) -> Dict[str, Any]:
    """Execute one maintenance cycle (hot DB backup + log/diagnostic/JSONL retention)."""
    if now_dt is None:
        now_dt = now_naive_shanghai().replace(tzinfo=TZ)
    elif now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=TZ)

    day_str = now_dt.strftime("%Y-%m-%d")
    now_ts = now_dt.timestamp()

    backup_path, backups_pruned = backup_sqlite_database(
        db_path,
        backup_dir,
        day_str=day_str,
        keep_count=backup_keep_count,
    )
    logs_pruned = prune_old_files(
        log_dir,
        keep_days=log_keep_days,
        now_ts=now_ts,
        suffixes=(".txt", ".log"),
    )
    diags_pruned = prune_old_files(
        diag_dir,
        keep_days=diag_keep_days,
        now_ts=now_ts,
        suffixes=None,
    )
    rot_dir = Path(db_path).parent
    dokan_pruned = prune_jsonl_by_date(
        rot_dir / "dokan_records" / "records.jsonl",
        keep_days=jsonl_keep_days,
        now_dt=now_dt,
    )
    kekkai_pruned = prune_jsonl_by_date(
        rot_dir / "kekkai_records.jsonl",
        keep_days=jsonl_keep_days,
        now_dt=now_dt,
    )
    return {
        "day": day_str,
        "backup_path": str(backup_path) if backup_path else "",
        "backups_pruned": backups_pruned,
        "logs_pruned": logs_pruned,
        "diags_pruned": diags_pruned,
        "jsonl_pruned": dokan_pruned + kekkai_pruned,
        "dokan_records_pruned": dokan_pruned,
        "kekkai_records_pruned": kekkai_pruned,
    }


def maybe_run_daily_maintenance(
    *,
    now_dt: Optional[datetime] = None,
    force: bool = False,
    log_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Run daily maintenance at most once per Asia/Shanghai day per rotation DB."""
    if now_dt is None:
        now_dt = now_naive_shanghai().replace(tzinfo=TZ)
    elif now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=TZ)
    day_str = now_dt.strftime("%Y-%m-%d")

    db_path, default_log_dir, diag_dir, backup_dir = _default_paths()
    resolved_db = str(db_path.resolve())
    cache_key = (resolved_db, day_str)
    if not force and cache_key in _LAST_COMPLETED_KEYS:
        return None

    with role_store.database() as db:
        row = db.execute("SELECT v FROM meta WHERE k='last_maintenance_day'").fetchone()
        if not force and row and str(row[0] or "") == day_str:
            _LAST_COMPLETED_KEYS.add(cache_key)
            return None

    summary = run_daily_maintenance(
        db_path=db_path,
        log_dir=Path(log_dir) if log_dir is not None else default_log_dir,
        diag_dir=diag_dir,
        backup_dir=backup_dir,
        now_dt=now_dt,
    )
    with role_store.database() as db:
        db.execute("REPLACE INTO meta VALUES('last_maintenance_day', ?)", (day_str,))
        db.execute(
            "REPLACE INTO meta VALUES('last_maintenance_summary', ?)",
            (json.dumps(summary, ensure_ascii=False),),
        )
    _LAST_COMPLETED_KEYS.add(cache_key)
    return summary
