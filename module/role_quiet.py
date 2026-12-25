"""角色级免打扰时段与任务级禁跑时段（防顶号、后半夜不寄养等）。

所有时间均按本地时区（Asia/Shanghai）解析，原生支持跨午夜区间（例如 23:30-07:00）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, time as dtime, timedelta
from typing import Iterable

from module.role_clock import TZ, to_shanghai

MAX_WINDOWS_PER_ROLE = 20
MAX_LABEL_LEN = 24
_HHMM_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)\Z')
_TASK_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}\Z')

_QUIET_INIT_LOCK = threading.RLock()
_INITIALIZED_QUIET_DBS: dict[str, tuple[int, int]] = {}


def parse_hhmm(value: str) -> dtime:
    if not isinstance(value, str):
        raise ValueError('时间格式应为 HH:MM')
    m = _HHMM_RE.fullmatch(value.strip())
    if not m:
        raise ValueError(f'无效时间「{value}」，请使用 24 小时制 HH:MM')
    return dtime(hour=int(m.group(1)), minute=int(m.group(2)))


def normalize_window(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('免打扰时段配置格式无效')
    scope = str(raw.get('scope') or 'role').strip()
    if scope not in {'role', 'task'}:
        raise ValueError('免打扰范围仅支持 role 或 task')
    task = str(raw.get('task') or '').strip()
    if scope == 'task':
        if not _TASK_RE.fullmatch(task):
            raise ValueError('请选择要限制的任务')
    else:
        task = ''
    start_str = str(raw.get('start') or '').strip()
    end_str = str(raw.get('end') or '').strip()
    start_t = parse_hhmm(start_str)
    end_t = parse_hhmm(end_str)
    if start_t == end_t:
        raise ValueError('开始时间与结束时间不能相同')
    enabled = bool(raw.get('enabled', True))
    same_account = bool(raw.get('same_account', True)) if scope == 'role' else False
    label = ' '.join(str(raw.get('label') or '').split())[:MAX_LABEL_LEN]
    wid = str(raw.get('id') or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{4,32}', wid):
        wid = 'qw_' + uuid.uuid4().hex[:8]
    return {
        'id': wid,
        'enabled': enabled,
        'scope': scope,
        'task': task,
        'start': f'{start_t.hour:02d}:{start_t.minute:02d}',
        'end': f'{end_t.hour:02d}:{end_t.minute:02d}',
        'same_account': same_account,
        'label': label,
    }


def normalize_windows(raw) -> list[dict]:
    if raw is None or raw == '':
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception as exc:
            raise ValueError('免打扰配置 JSON 解析失败') from exc
    if not isinstance(raw, list):
        raise ValueError('免打扰配置必须是列表')
    if len(raw) > MAX_WINDOWS_PER_ROLE:
        raise ValueError(f'单个角色最多配置 {MAX_WINDOWS_PER_ROLE} 条免打扰时段')
    seen_ids: set[str] = set()
    out: list[dict] = []
    for item in raw:
        norm = normalize_window(item)
        while norm['id'] in seen_ids:
            norm['id'] = 'qw_' + uuid.uuid4().hex[:8]
        seen_ids.add(norm['id'])
        out.append(norm)
    return out


def parse_stored_windows(raw) -> list[dict]:
    """容错读取数据库中的 quiet_windows，损坏记录安全降级为空列表。"""
    if not raw:
        return []
    try:
        return normalize_windows(raw)
    except Exception:
        return []


def window_end_if_active(dt: datetime, win: dict) -> datetime | None:
    """若 dt 落入该启用窗口内，返回本轮窗口结束的 datetime，否则返回 None。"""
    if not win or not win.get('enabled', True):
        return None
    try:
        start = parse_hhmm(win['start'])
        end = parse_hhmm(win['end'])
    except ValueError:
        return None
    if start == end:
        return None
    local_dt = to_shanghai(dt) if dt.tzinfo is not None else dt
    cur = local_dt.time()
    if start < end:
        if start <= cur < end:
            return local_dt.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
        return None
    # 跨午夜区间，例如 23:00 - 07:00
    if cur >= start:
        nxt = local_dt + timedelta(days=1)
        return nxt.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if cur < end:
        return local_dt.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    return None


def _matches_scope(win: dict, task: str | None) -> bool:
    scope = win.get('scope') or 'role'
    if task is None:
        return scope == 'role'
    if scope == 'role':
        return True
    return scope == 'task' and win.get('task') == task


def _format_window_label(win: dict) -> str:
    label = (win.get('label') or '').strip()
    if label:
        return label
    return f"{win.get('start', '')}-{win.get('end', '')}"


def active_quiet_until(
    dt: datetime,
    windows: Iterable[dict],
    task: str | None = None,
) -> tuple[datetime | None, str]:
    """若 dt 命中任意启用免打扰窗口，沿重叠/衔接窗口推进至最早可执行时刻。

    task=None 时仅检查角色级（scope='role'）窗口；
    给出 task 时同时检查角色级与该任务级窗口。
    返回 (wake_dt, label) 或 (None, '')。
    """
    matched = [w for w in (windows or []) if w.get('enabled', True) and _matches_scope(w, task)]
    if not matched:
        return None, ''
    base_dt = to_shanghai(dt) if dt.tzinfo is not None else dt
    cursor = base_dt
    first_label = ''
    limit = base_dt + timedelta(hours=24)
    for _ in range(len(matched) + 2):
        best_end = None
        best_win = None
        for win in matched:
            end_dt = window_end_if_active(cursor, win)
            if end_dt is not None and (best_end is None or end_dt > best_end):
                best_end = end_dt
                best_win = win
        if best_end is None or best_end <= cursor:
            break
        if not first_label and best_win is not None:
            first_label = _format_window_label(best_win)
        cursor = best_end
        if cursor >= limit:
            cursor = limit
            break
    if cursor > base_dt:
        return cursor, first_label
    return None, ''


def project_task_due(
    due: datetime,
    now: datetime,
    windows: Iterable[dict],
    task: str,
) -> tuple[datetime, bool, str]:
    """计算某任务在考虑免打扰窗口后的最早可执行时间。

    返回 (effective_due, deferred_by_quiet, label)：
    - 若任务已到点（due <= now）且当前处于禁跑窗口，则顺延至窗口结束时刻，deferred_by_quiet=True；
    - 若任务未到点（due > now）且计划时刻落入即将到来的禁跑窗口，则预先投影到窗口结束时刻，
      deferred_by_quiet=True，便于看板提前展示真实执行时间；
    - 否则保持原 due，deferred_by_quiet=False。
    """
    if isinstance(due, str):
        due = datetime.fromisoformat(due)
    if isinstance(now, str):
        now = datetime.fromisoformat(now)
    if due.tzinfo is not None or now.tzinfo is not None:
        due = to_shanghai(due)
        now = to_shanghai(now)
    probe = now if due <= now else due
    until, label = active_quiet_until(probe, windows, task=task)
    if until is not None and until > probe:
        return until, True, label
    return due, False, ''


def _conn_file_identity(db) -> tuple[str, tuple[int, int]] | None:
    try:
        rows = db.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row[1] == 'main' and row[2]:
                path = os.path.realpath(row[2])
                st = os.stat(path)
                if st.st_size > 0:
                    return path, (st.st_dev, st.st_ino)
    except Exception:
        pass
    return None


def _reset_quiet_cache(resolved_path: str | None) -> None:
    with _QUIET_INIT_LOCK:
        if resolved_path is None:
            _INITIALIZED_QUIET_DBS.clear()
        else:
            _INITIALIZED_QUIET_DBS.pop(resolved_path, None)


try:
    from module.role_store import register_schema_reset_hook as _reg_reset
    _reg_reset(_reset_quiet_cache)
except Exception:
    pass


def ensure_quiet_table(db) -> None:
    ident = _conn_file_identity(db)
    if ident is not None and _INITIALIZED_QUIET_DBS.get(ident[0]) == ident[1]:
        return
    with _QUIET_INIT_LOCK:
        ident = _conn_file_identity(db)
        if ident is not None and _INITIALIZED_QUIET_DBS.get(ident[0]) == ident[1]:
            return
        db.execute("""CREATE TABLE IF NOT EXISTS role_quiet_windows (
            pid TEXT PRIMARY KEY,
            windows TEXT NOT NULL DEFAULT '[]'
        )""")
        new_ident = _conn_file_identity(db)
        if new_ident is not None:
            _INITIALIZED_QUIET_DBS[new_ident[0]] = new_ident[1]


def load_windows_map(db=None) -> dict[str, list[dict]]:
    from module.role_store import database

    def _read(conn):
        ensure_quiet_table(conn)
        out: dict[str, list[dict]] = {}
        for row in conn.execute("SELECT pid, windows FROM role_quiet_windows").fetchall():
            out[row[0]] = parse_stored_windows(row[1])
        return out

    if db is not None:
        return _read(db)
    with database() as conn:
        return _read(conn)


def save_windows(pid: str, windows, db=None) -> list[dict]:
    from module.role_store import database

    normalized = normalize_windows(windows)
    payload = json.dumps(normalized, ensure_ascii=False, separators=(',', ':'))

    def _write(conn):
        ensure_quiet_table(conn)
        conn.execute(
            "INSERT INTO role_quiet_windows(pid, windows) VALUES(?, ?) "
            "ON CONFLICT(pid) DO UPDATE SET windows=excluded.windows",
            (pid, payload),
        )

    if db is not None:
        _write(db)
    else:
        with database() as conn:
            _write(conn)
    return normalized


def merge_windows(existing, incoming) -> list[dict]:
    """保留目标角色已有规则，仅追加 (scope, task, start, end) 不重复的新规则。"""
    base = parse_stored_windows(existing)
    additions = normalize_windows(incoming)
    seen = {
        (w.get('scope') or 'role', w.get('task') or '', w.get('start') or '', w.get('end') or '')
        for w in base
    }
    merged = [dict(w) for w in base]
    for w in additions:
        key = (w.get('scope') or 'role', w.get('task') or '', w.get('start') or '', w.get('end') or '')
        if key in seen:
            continue
        if len(merged) >= MAX_WINDOWS_PER_ROLE:
            break
        copied = dict(w)
        copied['id'] = 'qw_' + uuid.uuid4().hex[:8]
        seen.add(key)
        merged.append(copied)
    return merged


def effective_windows_by_role(rows: Iterable[dict], stored_map: dict[str, list[dict]] | None = None) -> dict[str, list[dict]]:
    """为每个角色展开生效窗口：包含自身规则 + 同账号其他角色勾选了 same_account 的角色级规则。"""
    row_list = list(rows)
    own_by_pid: dict[str, list[dict]] = {}
    shared_by_account: dict[str, list[tuple[str, str, dict]]] = {}
    for row in row_list:
        pid = row['id']
        if stored_map is not None and pid in stored_map:
            wins = list(stored_map[pid])
        elif row.get('quiet_windows') is not None:
            wins = parse_stored_windows(row.get('quiet_windows'))
        else:
            wins = []
        own_by_pid[pid] = wins
        acct = row.get('account') or ''
        rname = row.get('name') or row.get('zone') or ''
        if acct:
            for w in wins:
                if w.get('enabled', True) and w.get('scope') == 'role' and w.get('same_account', True):
                    shared_by_account.setdefault(acct, []).append((pid, rname, w))

    result: dict[str, list[dict]] = {}
    for row in row_list:
        pid = row['id']
        acct = row.get('account') or ''
        combined = list(own_by_pid.get(pid, []))
        for src_pid, src_name, w in shared_by_account.get(acct, []):
            if src_pid == pid:
                continue
            inherited = dict(w)
            inherited['inherited_from'] = src_name
            combined.append(inherited)
        result[pid] = combined
    return result
