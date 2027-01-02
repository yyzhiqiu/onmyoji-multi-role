"""账号/区服、设备互斥和轮次进度；不持有网易登录凭据。"""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

try:
    from module.exception import IdentityMismatchError as _IdentityMismatchError
except ImportError:
    class _IdentityMismatchError(RuntimeError):
        pass

_DEFAULT_ROTATION_DIR = Path(__file__).resolve().parents[1] / 'config/rotation'
_ENV_ROTATION_DIR = os.environ.get('OAS_ROTATION_DIR', '').strip()
D = Path(_ENV_ROTATION_DIR) if _ENV_ROTATION_DIR else _DEFAULT_ROTATION_DIR


class Issue(RuntimeError):
    pass


class RoleIdentityMismatch(_IdentityMismatchError, Issue):
    """Observed in-game role UID conflicts with persisted role identity."""


_DB_INIT_LOCK = threading.RLock()
_INITIALIZED_DBS: dict[str, tuple[int, int]] = {}
_SCHEMA_RESET_HOOKS: list = []

_CORE_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS acct(
    id TEXT PRIMARY KEY,
    login TEXT NOT NULL,
    label TEXT NOT NULL,
    selected TEXT,
    active INTEGER DEFAULT 0,
    present INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS role(
    a TEXT NOT NULL,
    zone TEXT NOT NULL,
    name TEXT NOT NULL,
    uid TEXT,
    present INTEGER DEFAULT 1,
    PRIMARY KEY(a,zone)
);
CREATE TABLE IF NOT EXISTS role_preferences(
    a TEXT NOT NULL,
    zone TEXT NOT NULL,
    manual_name TEXT,
    ocr_at_edit TEXT,
    archived_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(a,zone)
);
CREATE TABLE IF NOT EXISTS history(
    task TEXT,
    due TEXT,
    a TEXT,
    zone TEXT,
    status TEXT,
    stamp TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(task,due,a,zone)
);
CREATE INDEX IF NOT EXISTS history_role_task ON history(a,zone,task);
CREATE TABLE IF NOT EXISTS resource_snapshots(
    date TEXT NOT NULL,
    pid TEXT NOT NULL,
    jade INTEGER,
    ap INTEGER,
    blue_tickets INTEGER,
    gold INTEGER,
    captured_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'bag',
    PRIMARY KEY(date, pid)
);
CREATE INDEX IF NOT EXISTS resource_snapshots_pid_date ON resource_snapshots(pid, date DESC);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def register_schema_reset_hook(fn) -> None:
    """Register a callback invoked when a SQLite DB path is freshly initialized."""
    if fn not in _SCHEMA_RESET_HOOKS:
        _SCHEMA_RESET_HOOKS.append(fn)


def reset_db_init_cache() -> None:
    """Clear tracked initialized DB paths (mainly for tests)."""
    with _DB_INIT_LOCK:
        _INITIALIZED_DBS.clear()
    for hook in list(_SCHEMA_RESET_HOOKS):
        try:
            hook(None)
        except Exception:
            pass


def _ensure_dir() -> Path:
    path = Path(D)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _db_file_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    return (st.st_dev, st.st_ino)


def _needs_schema_init(resolved: str, identity: tuple[int, int] | None) -> bool:
    if identity is None:
        return True
    return _INITIALIZED_DBS.get(resolved) != identity


def _init_database_schema(db: sqlite3.Connection, db_path: Path, resolved: str) -> None:
    with _DB_INIT_LOCK:
        identity = _db_file_identity(db_path)
        if not _needs_schema_init(resolved, identity):
            return
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.execute('PRAGMA busy_timeout=8000')
        db.executescript(_CORE_SCHEMA_DDL)
        db.commit()
        new_identity = _db_file_identity(db_path)
        if new_identity is not None:
            _INITIALIZED_DBS[resolved] = new_identity
        else:
            _INITIALIZED_DBS.pop(resolved, None)
    for hook in list(_SCHEMA_RESET_HOOKS):
        try:
            hook(resolved)
        except Exception:
            pass


@contextmanager
def database():
    base = _ensure_dir()
    db_path = base / 'accounts.sqlite'
    resolved = str(db_path.resolve())
    identity = _db_file_identity(db_path)
    needs_init = _needs_schema_init(resolved, identity)
    with closing(sqlite3.connect(db_path, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=8000')
        db.execute('PRAGMA synchronous=NORMAL')
        if needs_init:
            _init_database_schema(db, db_path, resolved)
        with db:
            yield db


@contextmanager
def device_lock(wait=False):
    lock_path = _ensure_dir() / 'device.lock'
    with open(lock_path, 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Issue('模拟器正在识别账号或执行日常，请稍后再试')
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _reap_child(proc) -> None:
    try:
        proc.wait()
    except Exception:
        pass


SCAN_DONE_TTL = 600
SCAN_ACTIVE_TTL = 900


def status_msg(s):
    now_str = str(int(time.time()))
    with database() as db:
        db.execute("REPLACE INTO meta VALUES('scan',?)", (s,))
        db.execute("REPLACE INTO meta VALUES('scan_at',?)", (now_str,))


def active_scan_msg(db=None, now=None):
    def _read(conn):
        msg_row = conn.execute("SELECT v FROM meta WHERE k='scan'").fetchone()
        text = (msg_row[0] if msg_row and msg_row[0] else '')
        if not text:
            return ''
        at_row = conn.execute("SELECT v FROM meta WHERE k='scan_at'").fetchone()
        if not at_row or not str(at_row[0] or '').isdigit():
            return ''
        ts = int(at_row[0])
        cur = int(time.time() if now is None else now)
        ttl = SCAN_ACTIVE_TTL if text.startswith('正在') else SCAN_DONE_TTL
        if cur - ts > ttl:
            return ''
        return text

    if db is not None:
        return _read(db)
    with database() as conn:
        return _read(conn)


def state():
    with database() as db:
        result = []
        for a in db.execute('SELECT * FROM acct WHERE present ORDER BY rowid'):
            rs = [dict(x) for x in db.execute("""SELECT r.zone,COALESCE(p.manual_name,r.name) AS name,r.uid FROM role r
                LEFT JOIN role_preferences p ON p.a=r.a AND p.zone=r.zone
                WHERE r.a=? AND r.present AND COALESCE(p.archived_at,0)=0 ORDER BY r.rowid""", (a['id'],))]
            result.append(dict(id=a['id'], label=a['label'], zone=a['selected'], active=bool(a['active']), roles=rs))
        scan_text = active_scan_msg(db)
        hist = [dict(h) for h in db.execute("""SELECT h.rowid AS id,t.label,h.zone,h.task,h.status,h.stamp FROM history h
            JOIN acct t ON t.id=h.a LEFT JOIN role_preferences p ON p.a=h.a AND p.zone=h.zone
            WHERE COALESCE(p.archived_at,0)=0 ORDER BY h.rowid DESC LIMIT 12""")]
        return dict(accounts=result, message=scan_text, history=hist)


def save(a, zone, active):
    with device_lock(), database() as db:
        if type(active) != bool or not db.execute("""SELECT 1 FROM acct JOIN role r ON r.a=id LEFT JOIN role_preferences p ON p.a=r.a AND p.zone=r.zone
            WHERE id=? AND r.zone=? AND acct.present AND r.present AND COALESCE(p.archived_at,0)=0""", (a, zone)).fetchone():
            raise Issue('区服不属于这个账号的已有角色')
        db.execute('UPDATE acct SET selected=?,active=? WHERE id=?', (zone, int(active), a))


def edit_history(i):
    with device_lock(), database() as db:
        if not db.execute("DELETE FROM history WHERE rowid=? AND status='待核对'", (i,)).rowcount:
            raise Issue('没有需要重新执行的记录')


def save_scanned_roles(login, rows):
    from module.role_vision import key, masked
    account = key(login)
    with database() as db:
        db.execute(
            'INSERT INTO acct(id,login,label,present) VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET present=1',
            (account, login, masked(login)),
        )
        db.execute('UPDATE role SET present=0 WHERE a=?', (account,))
        for zone, role in rows.items():
            db.execute(
                "INSERT INTO role(a,zone,name,present) VALUES(?,?,?,1) "
                "ON CONFLICT(a,zone) DO UPDATE SET "
                "name=CASE WHEN role.uid IS NOT NULL AND COALESCE(role.name,'')<>'' THEN role.name ELSE excluded.name END, "
                "present=1",
                (account, zone, role['name']),
            )
        db.execute(
            'UPDATE acct SET active=0,selected=NULL WHERE id=? AND selected NOT IN (SELECT zone FROM role WHERE a=? AND present)',
            (account, account),
        )


def scan_locked():
    from module.role_vision import enter_list, select_account, all_roles, masked, wait, tap, kind, frame, key, RotationError
    from module.sdk_accounts import walk_accounts
    logins = walk_accounts(enter_list())
    complete = 0
    role_count = 0
    issues = []
    for index, login in enumerate(logins, 1):
        label = masked(login)
        status_msg(f'正在读取 {label} 的已有角色（{index}/{len(logins)}）')
        try:
            select_account(login)
            known_by_zone = {}
            with database() as db:
                for kr in db.execute(
                    "SELECT r.zone, r.name, p.manual_name, p.ocr_at_edit FROM role r "
                    "LEFT JOIN role_preferences p ON p.a=r.a AND p.zone=r.zone WHERE r.a=?",
                    (key(login),),
                ).fetchall():
                    names = tuple(n for n in (kr['name'], kr['manual_name'], kr['ocr_at_edit']) if n)
                    if names:
                        known_by_zone[kr['zone']] = names
            rows = all_roles(known_names_by_zone=known_by_zone)
        except RotationError as exc:
            import module.role_vision as _rv
            auth_err_cls = getattr(_rv, 'AuthExpiredError', None)
            if auth_err_cls and isinstance(exc, auth_err_cls):
                try:
                    from module import role_reauth
                    role_reauth.mark_account_auth_expired(
                        key(login),
                        provider=getattr(exc, 'provider', ''),
                        reason=str(exc),
                    )
                except Exception:
                    pass
            issues.append(f'{label}：{exc}')
            if kind(frame()) == 'other':
                break
            continue
        save_scanned_roles(login, rows)
        complete += 1
        role_count += len(rows)
    if complete == len(logins):
        # 只在完整滚动且每个账号都核验成功后标记已移除的账号。
        ids = [key(login) for login in logins]
        with database() as db:
            marks = ','.join('?' for _ in ids)
            db.execute(f'UPDATE acct SET present=0 WHERE id NOT IN ({marks})', ids)
    if kind(frame()) == 'roles':
        tap(1100, 109)
        wait({'title'})
    if issues:
        status_msg(f'识别未全部完成，已更新 {complete}/{len(logins)} 个账号的 {role_count} 个角色。其他保留上次结果。' + '；'.join(issues))
    else:
        status_msg(f'已从游戏读取 {complete} 个账号、{role_count} 个已有角色')


def start_scan():
    # 父进程先抢锁并检查是否有已领取的运行中任务，再传给子进程，避免重复点击或抢占运行中任务。
    lock_path = _ensure_dir() / 'device.lock'
    f = open(lock_path, 'a')
    try:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Issue('模拟器正在执行任务，请稍后再试')
        with database() as db:
            has_workspace = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace'"
            ).fetchone()
            if has_workspace:
                running_row = db.execute("SELECT running FROM workspace WHERE running<>'' LIMIT 1").fetchone()
                if running_row:
                    raise Issue('模拟器正在执行日常任务，请等本轮结束后再识别账号')
        status_msg('正在读取游戏的已保存账号')
        proc = subprocess.Popen(
            [sys.executable, '-m', 'module.role_store', 'scan', str(f.fileno())],
            pass_fds=(f.fileno(),),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        threading.Thread(
            target=_reap_child,
            args=(proc,),
            name=f'reap-scan-{proc.pid}',
            daemon=True,
        ).start()
        return proc
    finally:
        f.close()


def verified(a, z, name, uid):
    with database() as db:
        # 首次绑定 uid 或原名为空时写入角色名；已绑定 uid 的角色不再用设置页 OCR 覆盖原名，
        # 避免单次 OCR 错字（如“角色丙”误读为“角色内”）破坏后续二次选角匹配。
        if not db.execute(
            "UPDATE role SET uid=?, name=CASE WHEN uid IS NULL OR COALESCE(name,'')='' THEN ? ELSE name END "
            "WHERE a=? AND zone=? AND (uid IS NULL OR uid=?)",
            (uid, name, a, z, uid),
        ).rowcount:
            raise RoleIdentityMismatch('角色编号改变，已停止')


if __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == 'scan':
    try:
        scan_locked()
    except Exception as e:
        status_msg('识别未完成，已核实的角色已保留：' + str(e)[:165])
