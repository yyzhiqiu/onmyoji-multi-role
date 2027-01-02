"""账号授权过期状态持久化与网页端扫码重新授权工作进程。"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import uuid

from module.role_store import D, Issue, database

REAUTH_DIR = D / 'reauth'
ACTIVE_STATUSES = {'starting', 'navigating', 'waiting_qr', 'qr_ready', 'verifying'}
TERMINAL_STATUSES = {'success', 'failed', 'cancelled', 'expired'}
REAUTH_TIMEOUT = 300
QR_WAIT_TIMEOUT = 180
ENTRY_PAGES = {'title', 'yard', 'login', 'center', 'list', 'role_confirm', 'profile'}
SUCCESS_PAGES = {'title', 'roles', 'role_confirm', 'yard'}

_AUTH_INIT_LOCK = threading.RLock()
_INITIALIZED_AUTH_DBS: dict[str, tuple[int, int]] = {}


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


def _reset_auth_cache(resolved_path: str | None) -> None:
    with _AUTH_INIT_LOCK:
        if resolved_path is None:
            _INITIALIZED_AUTH_DBS.clear()
        else:
            _INITIALIZED_AUTH_DBS.pop(resolved_path, None)


try:
    from module.role_store import register_schema_reset_hook as _reg_reset
    _reg_reset(_reset_auth_cache)
except Exception:
    pass


def _state_dir() -> Path:
    REAUTH_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    return REAUTH_DIR


def _state_path() -> Path:
    return REAUTH_DIR / 'state.json'


def _qr_path(full: bool = False) -> Path:
    return REAUTH_DIR / ('screen.png' if full else 'qr.png')


def _flag_path(name: str) -> Path:
    return REAUTH_DIR / name


@contextmanager
def _state_lock():
    folder = _state_dir()
    lock_file = open(folder / 'state.lock', 'a')
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
        finally:
            lock_file.close()


def _cleanup_qr_files() -> None:
    for full in (False, True):
        p = _qr_path(full=full)
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def ensure_auth_table(db):
    """确保 account_auth 表存在。"""
    ident = _conn_file_identity(db)
    if ident is not None and _INITIALIZED_AUTH_DBS.get(ident[0]) == ident[1]:
        return
    with _AUTH_INIT_LOCK:
        ident = _conn_file_identity(db)
        if ident is not None and _INITIALIZED_AUTH_DBS.get(ident[0]) == ident[1]:
            return
        db.execute("""CREATE TABLE IF NOT EXISTS account_auth (
            account TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'ok',
            provider TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            at INTEGER NOT NULL DEFAULT 0
        )""")
        if not getattr(db, 'in_transaction', False):
            new_ident = _conn_file_identity(db)
            if new_ident is not None:
                _INITIALIZED_AUTH_DBS[new_ident[0]] = new_ident[1]


def expired_accounts(db=None) -> dict:
    """返回所有当前标记为授权过期的账号：{account: {'provider', 'reason', 'at'}}。"""
    def _read(conn):
        ensure_auth_table(conn)
        rows = conn.execute(
            "SELECT account, provider, reason, at FROM account_auth WHERE status='expired'"
        ).fetchall()
        return {
            r['account']: {
                'provider': r['provider'] or '',
                'reason': r['reason'] or '授权已过期，请重新扫码授权',
                'at': int(r['at'] or 0),
            }
            for r in rows
        }

    if db is not None:
        return _read(db)
    with database() as conn:
        return _read(conn)


def mark_account_auth_expired(account: str, provider: str = '', reason: str = '', db=None):
    """记录账号授权已过期；调度器将暂停同账号下所有角色，直至重新授权。"""
    if not account:
        return
    now = int(time.time())
    text = str(reason or '账号登录授权已过期，请重新扫码授权')[:240]
    prov = str(provider or '')[:32]

    def _write(conn):
        ensure_auth_table(conn)
        conn.execute(
            """INSERT INTO account_auth(account, status, provider, reason, at)
               VALUES(?, 'expired', ?, ?, ?)
               ON CONFLICT(account) DO UPDATE SET
                 status='expired',
                 provider=CASE WHEN excluded.provider<>'' THEN excluded.provider ELSE account_auth.provider END,
                 reason=excluded.reason,
                 at=excluded.at""",
            (account, prov, text, now),
        )

    if db is not None:
        _write(db)
    else:
        with database() as conn:
            _write(conn)


def clear_account_auth_expired(account: str, pid: str = None, detail: str = '', db=None):
    """清除账号授权过期状态，自动确认该账号下未读的授权过期提醒并清理切号重试计数。"""
    if not account:
        return

    def _write(conn):
        ensure_auth_table(conn)
        conn.execute(
            "UPDATE account_auth SET status='ok', reason='', at=? WHERE account=?",
            (int(time.time()), account),
        )
        pids = [
            r['id']
            for r in conn.execute("SELECT id FROM workspace WHERE account=?", (account,)).fetchall()
        ]
        if pids:
            marks = ','.join('?' for _ in pids)
            try:
                conn.execute(
                    f"UPDATE role_notices SET acked=1 WHERE pid IN ({marks}) AND kind='auth_expired' AND acked=0",
                    pids,
                )
            except Exception:
                pass
            for role_pid in pids:
                conn.execute("DELETE FROM meta WHERE k=?", (f'rotation_retry:{role_pid}',))
        if pid and detail:
            try:
                from module import role_board as board
                board.add(conn, pid, '账号授权', '重新授权', '信息', detail)
            except Exception:
                pass

    if db is not None:
        _write(db)
    else:
        with database() as conn:
            _write(conn)


def _proc_stat_path(wpid: int) -> Path:
    return Path(f'/proc/{wpid}/stat')


def _pid_alive(worker_pid) -> bool:
    try:
        wpid = int(worker_pid)
    except (TypeError, ValueError):
        return False
    if wpid <= 0:
        return False
    stat_path = _proc_stat_path(wpid)
    try:
        if stat_path.is_file():
            stat_text = stat_path.read_text(encoding='utf-8', errors='replace')
            rparen = stat_text.rfind(')')
            if rparen != -1:
                rest = stat_text[rparen + 1:].lstrip()
                if rest and rest[0] in ('Z', 'X', 'x'):
                    return False
    except FileNotFoundError:
        return False
    except OSError:
        pass
    try:
        os.kill(wpid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _write_state_unlocked(data: dict) -> None:
    folder = _state_dir()
    tmp = folder / f'state.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp'
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(payload)
        os.replace(tmp, _state_path())
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _read_state_unlocked() -> dict | None:
    path = _state_path()
    if not path.is_file():
        return None
    try:
        st = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) else None


def write_state(data: dict):
    """加锁原子写入 reauth/state.json（0600 权限）。"""
    with _state_lock():
        _write_state_unlocked(data)


def read_state() -> dict | None:
    """加锁读取当前 reauth 会话状态，若工作进程已退出或超时则自动收敛终态。"""
    with _state_lock():
        st = _read_state_unlocked()
        if st is None:
            return None
        status = st.get('status')
        if status in ACTIVE_STATUSES:
            now = time.time()
            expires_at = float(st.get('expires_at') or 0)
            worker_pid = st.get('worker_pid')
            if expires_at and now > expires_at + 15:
                st['status'] = 'expired'
                st['error'] = st.get('error') or '等待扫码超时，请重新发起授权'
                st['stage_text'] = st['error']
                _write_state_unlocked(st)
                _cleanup_qr_files()
            elif worker_pid and not _pid_alive(worker_pid):
                st['status'] = 'failed'
                st['error'] = st.get('error') or '授权进程已意外退出，请重试'
                st['stage_text'] = st['error']
                _write_state_unlocked(st)
                _cleanup_qr_files()
        return st


def active_reauth() -> dict | None:
    """若当前有进行中的重新授权流程则返回其状态字典，否则返回 None。"""
    st = read_state()
    if st and st.get('status') in ACTIVE_STATUSES:
        return st
    return None


def _public_state(st: dict, expired_map: dict) -> dict:
    keys = (
        'session_id', 'pid', 'account', 'label', 'role_name', 'zone',
        'status', 'stage_text', 'provider', 'qr_seq', 'qr_updated_at',
        'started_at', 'expires_at', 'error', 'scanned', 'qr_expired',
    )
    out = {k: st.get(k) for k in keys if k in st}
    out['auth_expired'] = st.get('account') in expired_map
    out['now'] = int(time.time())
    return out


def get_status(pid: str) -> dict:
    """供 API 查询指定角色的重新授权状态（绝不泄露原始 login 账号）。"""
    from module import role_profiles as profiles
    row = profiles.get(pid)
    exp = expired_accounts()
    st = read_state()
    if not st:
        return {'status': 'idle', 'auth_expired': row['account'] in exp, 'now': int(time.time())}
    if st.get('account') != row['account']:
        if st.get('status') in ACTIVE_STATUSES:
            return {
                'status': 'busy',
                'busy_label': st.get('label', ''),
                'busy_role': st.get('role_name', ''),
                'stage_text': f"正在为 {st.get('label', '其他账号')} 重新授权，请稍候",
                'auth_expired': row['account'] in exp,
                'now': int(time.time()),
            }
        return {'status': 'idle', 'auth_expired': row['account'] in exp, 'now': int(time.time())}
    return _public_state(st, exp)


def _reap_reauth_worker(proc, session_id: str) -> None:
    try:
        code = proc.wait()
    except Exception:
        return
    try:
        with _state_lock():
            st = _read_state_unlocked()
            if st and st.get('session_id') == session_id and st.get('status') in ACTIVE_STATUSES:
                st['status'] = 'failed'
                st['error'] = st.get('error') or f'授权进程已意外退出（code={code}），请重试'
                st['stage_text'] = st['error']
                _write_state_unlocked(st)
                _cleanup_qr_files()
    except Exception:
        pass


def _sanitize_reauth_error(exc, fallback: str = '重新授权过程中发生异常，请重试') -> str:
    try:
        from module import role_board as board
        text = board.reason(exc)
        if text and text != '步骤未完成，详见角色日志':
            return text
    except Exception:
        pass
    raw = ' '.join(str(exc or '').split())
    if any('\u4e00' <= ch <= '\u9fff' for ch in raw):
        return raw[:200]
    return fallback


def start_reauth(pid: str) -> dict:
    """先抢占 device.lock 再校验状态并启动独立子进程引导登录到授权二维码页面。"""
    from module import role_profiles as profiles
    row = profiles.get(pid)

    Path(D).mkdir(mode=0o700, parents=True, exist_ok=True)
    f = open(D / 'device.lock', 'a')
    try:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            active = active_reauth()
            if active:
                if active.get('account') == row['account']:
                    return get_status(pid)
                raise Issue(f"正在为 {active.get('label', '其他账号')} 重新授权，请稍候")
            raise Issue('模拟器正忙（识别账号或执行任务中），请稍后再试')

        active = active_reauth()
        if active:
            if active.get('account') == row['account']:
                return get_status(pid)
            raise Issue(f"正在为 {active.get('label', '其他账号')} 重新授权，请稍候")

        with database() as db:
            busy_row = db.execute("SELECT running FROM workspace WHERE running<>'' LIMIT 1").fetchone()
            if busy_row:
                raise Issue('模拟器当前正在执行调度任务，请等本轮结束后再重新授权')

        folder = _state_dir()
        for name in ('cancel.flag', 'refresh.flag', 'qr.png', 'screen.png'):
            p = folder / name
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass

        session_id = uuid.uuid4().hex[:16]
        now = int(time.time())
        initial = {
            'session_id': session_id,
            'worker_pid': 0,
            'pid': pid,
            'account': row['account'],
            'label': row.get('label', ''),
            'role_name': row.get('name', ''),
            'zone': row.get('zone', ''),
            'status': 'starting',
            'stage_text': '正在准备模拟器与游戏登录页…',
            'provider': '',
            'qr_seq': 0,
            'qr_updated_at': 0,
            'started_at': now,
            'expires_at': now + REAUTH_TIMEOUT,
            'error': '',
            'scanned': False,
            'qr_expired': False,
        }
        # 先落盘初始状态再启动子进程，避免父子进程并发写 state.json 相互覆盖。
        write_state(initial)
        try:
            proc = subprocess.Popen(
                [sys.executable, '-m', 'module.role_reauth', session_id, pid, str(f.fileno())],
                pass_fds=(f.fileno(),),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as exc:
            with _state_lock():
                cur = _read_state_unlocked()
                if cur and cur.get('session_id') == session_id:
                    cur['status'] = 'failed'
                    cur['error'] = f'启动授权进程失败：{_sanitize_reauth_error(exc, "无法拉起授权子进程")}'
                    cur['stage_text'] = cur['error']
                    _write_state_unlocked(cur)
            raise

        with _state_lock():
            cur = _read_state_unlocked()
            if cur and cur.get('session_id') == session_id:
                cur['worker_pid'] = proc.pid
                _write_state_unlocked(cur)
                initial = cur
            else:
                initial['worker_pid'] = proc.pid

        threading.Thread(
            target=_reap_reauth_worker,
            args=(proc, session_id),
            name=f'reap-reauth-{proc.pid}',
            daemon=True,
        ).start()
        return _public_state(initial, expired_accounts())
    finally:
        f.close()


def request_cancel(pid: str) -> bool:
    """取消当前账号的重新授权会话。"""
    from module import role_profiles as profiles
    row = profiles.get(pid)
    st = read_state()
    if not st or st.get('account') != row['account'] or st.get('status') not in ACTIVE_STATUSES:
        return True
    _state_dir()
    _flag_path('cancel.flag').write_text('1', encoding='utf-8')
    wpid = st.get('worker_pid')
    if _pid_alive(wpid):
        try:
            os.kill(int(wpid), signal.SIGTERM)
        except OSError:
            pass
    return True


def request_refresh(pid: str) -> bool:
    """触发二维码刷新。"""
    from module import role_profiles as profiles
    row = profiles.get(pid)
    st = read_state()
    if not st or st.get('account') != row['account'] or st.get('status') != 'qr_ready':
        raise Issue('当前没有等待扫码的授权会话')
    _state_dir()
    _flag_path('refresh.flag').write_text(str(time.time()), encoding='utf-8')
    return True


def qr_image_path(pid: str, full: bool = False) -> Path | None:
    """校验归属并返回当前二维码（或完整页面）截图路径。"""
    from module import role_profiles as profiles
    row = profiles.get(pid)
    st = read_state()
    if not st or st.get('account') != row['account']:
        return None
    p = _qr_path(full=full)
    return p if p.is_file() else None


def clear_manual(pid: str) -> dict:
    """用户手动在其他地方完成登录后，清理过期标记并恢复该账号调度。"""
    from module import role_profiles as profiles
    row = profiles.get(pid)
    clear_account_auth_expired(row['account'], pid=pid, detail='已手动确认恢复该账号调度')
    return {'ok': True}


def _atomic_write_png(path: Path, image_bgr) -> bool:
    import cv2
    ok, data = cv2.imencode('.png', image_bgr)
    if not ok:
        return False
    tmp = path.parent / f'{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp'
    try:
        with open(tmp, 'wb') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data.tobytes())
        os.replace(tmp, path)
        return True
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _has_qr_code(im_bgr) -> bool:
    import cv2
    try:
        ok, _ = cv2.QRCodeDetector().detect(im_bgr)
        return bool(ok)
    except Exception:
        return False


def _is_mpay_activity(dev) -> bool:
    try:
        out = dev.adb_shell(['sh', '-c', 'dumpsys activity activities | grep -E "ResumedActivity|mCurrentFocus" | head -n 6'])
        return 'MpayLoginActivity' in str(out)
    except Exception:
        return False


def _update_emulator_owner(account: str | None) -> None:
    try:
        with database() as db:
            if account:
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('emulator_login_account',?)", (account,))
            else:
                db.execute("DELETE FROM meta WHERE k='emulator_login_account'")
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
    except Exception:
        pass


def run_worker(session_id: str, pid: str, lock_fd: int):
    """持有 device.lock 执行切号->展示二维码->轮询扫码成功->恢复调度。"""
    lock_file = os.fdopen(int(lock_fd), 'a')
    cancelled = False

    def _on_sigterm(*_):
        nonlocal cancelled
        cancelled = True

    signal.signal(signal.SIGTERM, _on_sigterm)

    def is_cancelled() -> bool:
        return cancelled or _flag_path('cancel.flag').exists()

    import cv2
    from module import role_displacement as disp
    from module import role_profiles as profiles
    from module import role_vision as rv
    from module import sdk_accounts
    from module.logger import logger, set_file_logger
    from module.login_notices import LoginNotices
    from script import Script

    set_file_logger(pid)
    row = profiles.get(pid)
    with _state_lock():
        st = _read_state_unlocked() or {}
        if st.get('session_id') != session_id:
            now = int(time.time())
            st = {
                'session_id': session_id,
                'worker_pid': os.getpid(),
                'pid': pid,
                'account': row['account'],
                'label': row.get('label', ''),
                'role_name': row.get('name', ''),
                'zone': row.get('zone', ''),
                'status': 'starting',
                'stage_text': '正在准备模拟器与游戏登录页…',
                'provider': '',
                'qr_seq': 0,
                'qr_updated_at': 0,
                'started_at': now,
                'expires_at': now + REAUTH_TIMEOUT,
                'error': '',
                'scanned': False,
                'qr_expired': False,
            }
            _write_state_unlocked(st)
        elif not st.get('worker_pid'):
            st['worker_pid'] = os.getpid()
            _write_state_unlocked(st)

    last_thumb = None
    auth_was_seen = False

    def update(**kw):
        with _state_lock():
            st.update(kw)
            st['worker_pid'] = os.getpid()
            _write_state_unlocked(st)

    def save_qr(im_bgr, auth_info=None, *, force_bump=False):
        nonlocal last_thumb
        cropped = rv.crop_auth_qr(im_bgr, auth_info)
        _atomic_write_png(_qr_path(full=True), im_bgr)
        _atomic_write_png(_qr_path(full=False), cropped)
        gray = cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY)
        thumb = cv2.resize(gray, (64, 36), interpolation=cv2.INTER_AREA)
        changed = force_bump or last_thumb is None or float(cv2.absdiff(thumb, last_thumb).mean()) >= 1.5
        if changed:
            last_thumb = thumb
            st['qr_seq'] = int(st.get('qr_seq') or 0) + 1
            st['qr_updated_at'] = int(time.time())
        return changed

    dev = None
    try:
        if row['account'] in (disp.cooling() or {}):
            raise RuntimeError('该网易账号正处于异地登录冷却期，请待冷却结束后再重新授权')

        owner = Script(config_name=pid)
        dev = owner.device

        # 1. 确保游戏处于可操作的入口页；若停在未知/残留授权页则重启回入口。
        need_relaunch = not dev.app_is_running()
        if not need_relaunch:
            try:
                cur_page = rv.kind(rv.frame())
                need_relaunch = cur_page not in ENTRY_PAGES
            except Exception:
                need_relaunch = True
        if need_relaunch:
            update(status='starting', stage_text='正在启动游戏并等待登录入口…')
            dev.app_stop()
            _update_emulator_owner(None)
            time.sleep(2)
            dev.app_start()
            boot_deadline = time.monotonic() + 210
            while time.monotonic() < boot_deadline:
                if is_cancelled():
                    update(status='cancelled', stage_text='已取消重新授权')
                    return
                try:
                    rv.wait(ENTRY_PAGES, 15)
                    break
                except rv.RotationError:
                    continue
            else:
                raise RuntimeError('启动游戏超时，未到达登录入口')

        if is_cancelled():
            update(status='cancelled', stage_text='已取消重新授权')
            return

        # 2. 切到目标网易账号并点击登录。
        update(status='navigating', stage_text=f"正在切换到账号「{row.get('label', '')}」…")
        _update_emulator_owner(None)
        im_list = rv.enter_list()
        if is_cancelled():
            update(status='cancelled', stage_text='已取消重新授权')
            return
        pt = sdk_accounts.walk_accounts(im_list, target=row['login'])
        if not pt:
            raise RuntimeError('在已保存账号列表中未找到目标账号')
        rv.tap(*pt)
        rv.wait({'login'}, 45)
        im_login = rv.frame()
        acct = sdk_accounts.read_account_name(im_login, 333)
        if acct is None or sdk_accounts.normalize_login(row['login']) != acct[0]:
            raise RuntimeError('登录确认页显示的账号与目标账号不一致')

        if row['account'] in (disp.cooling() or {}):
            raise RuntimeError('该网易账号正处于异地登录冷却期，未点击登录')

        def trigger_login(im_cur=None):
            frame_cur = im_cur if im_cur is not None else rv.frame()
            btn = rv.find(frame_cur, 'sdk-collapsed', (583, 419, 690, 449), (510, 342, 760, 590), .012) or (640, 432)
            logger.info(f"重新授权 | 点击登录按钮 {btn}")
            rv.tap(*btn)

        time.sleep(0.8)
        trigger_login(im_login)
        update(status='waiting_qr', stage_text='已点击登录，等待授权二维码加载…')

        # 3. 等待进入标题页（已有效）或出现授权二维码。
        def wait_for_qr_or_title(timeout_sec: float):
            nonlocal auth_was_seen
            start_t = time.monotonic()
            deadline_t = start_t + timeout_sec
            last_page = None
            last_im = None
            last_tap_at = start_t
            tap_retries = 0
            while time.monotonic() < deadline_t:
                if is_cancelled():
                    return 'cancelled', None
                im = rv.frame()
                last_im = im
                page = rv.kind(im)
                if page != last_page:
                    logger.info(f"重新授权 | 等待二维码 | 当前页面={page}")
                    last_page = page
                if page in SUCCESS_PAGES:
                    time.sleep(2.0)
                    if rv.kind(rv.frame()) in SUCCESS_PAGES:
                        return 'title', None
                if page == 'login' and tap_retries < 2 and time.monotonic() - last_tap_at >= 6.0:
                    tap_retries += 1
                    last_tap_at = time.monotonic()
                    logger.info(f"重新授权 | 仍在登录确认页，第 {tap_retries} 次重试点击登录")
                    trigger_login(im)
                    time.sleep(2.0)
                    continue
                auth = rv.detect_auth_prompt(im)
                if auth:
                    auth_was_seen = True
                    return 'qr', (im, auth)
                if time.monotonic() - start_t >= 25 and _is_mpay_activity(dev) and _has_qr_code(im):
                    auth_was_seen = True
                    return 'qr', (im, {'kind': 'qr', 'provider': '扫码', 'scanned': False, 'qr_expired': False, 'crop': (0, 0, 1280, 648)})
                time.sleep(1.5)
            if last_im is not None:
                try:
                    _atomic_write_png(_qr_path(full=True), last_im)
                    from module.ocr.models import get_ocr_model
                    ocr_items = [
                        (getattr(v, 'ocr_text', ''), round(float(getattr(v, 'score', 0)), 2))
                        for v in get_ocr_model().detect_and_ocr(last_im)
                    ][:12]
                    logger.warning(f"重新授权 | 等待二维码超时，最后页面={last_page}，mpay={_is_mpay_activity(dev)}，ocr={ocr_items}")
                except Exception as diag_exc:
                    logger.warning(f"重新授权 | 等待二维码超时，最后页面={last_page}（记录诊断信息失败：{diag_exc}）")
            return 'timeout', None

        outcome, payload = wait_for_qr_or_title(75)
        if outcome == 'cancelled':
            update(status='cancelled', stage_text='已取消重新授权')
            return
        if outcome == 'title':
            _update_emulator_owner(row['account'])
            clear_account_auth_expired(row['account'], pid=pid, detail='账号授权校验通过，已自动恢复调度')
            update(status='success', stage_text='账号授权当前有效，已登录并恢复调度')
            logger.info(f"重新授权 | {row['label']} | 授权校验通过，已恢复调度")
            return
        if outcome != 'qr':
            raise RuntimeError('未检测到授权二维码页面，请打开实时画面检查模拟器当前界面')

        im_qr, auth_info = payload
        provider = auth_info.get('provider') or 'QQ'
        save_qr(im_qr, auth_info, force_bump=True)
        max_deadline = float(st['started_at'] + REAUTH_TIMEOUT + QR_WAIT_TIMEOUT)
        qr_deadline = min(float(st['started_at'] + REAUTH_TIMEOUT), time.time() + QR_WAIT_TIMEOUT)
        update(
            status='qr_ready',
            provider=provider,
            expires_at=int(qr_deadline),
            scanned=bool(auth_info.get('scanned')),
            qr_expired=bool(auth_info.get('qr_expired')),
            stage_text=f'请使用手机 {provider} 扫描下方二维码确认授权',
        )
        logger.info(f"重新授权 | {row['label']} | 已捕获 {provider} 授权二维码，等待扫码")

        # 4. 轮询等待用户扫码确认、刷新或取消。
        notices = LoginNotices()
        while time.time() < qr_deadline:
            if is_cancelled():
                update(status='cancelled', stage_text='已取消重新授权')
                return

            rflag = _flag_path('refresh.flag')
            if rflag.exists():
                try:
                    rflag.unlink()
                except OSError:
                    pass
                update(stage_text='正在刷新二维码…')
                old_seq = int(st.get('qr_seq') or 0)
                rv.tap(640, 265)
                time.sleep(3.0)
                im_after = rv.frame()
                auth_after = rv.detect_auth_prompt(im_after)
                if auth_after and not auth_after.get('qr_expired'):
                    save_qr(im_after, auth_after, force_bump=True)
                if int(st.get('qr_seq') or 0) == old_seq or (auth_after and auth_after.get('qr_expired')):
                    rv.tap(41, 47)
                    try:
                        rv.wait({'login'}, 15)
                        acct2 = sdk_accounts.read_account_name(rv.frame(), 333)
                        if acct2 and sdk_accounts.normalize_login(row['login']) == acct2[0]:
                            trigger_login()
                            o2, p2 = wait_for_qr_or_title(25)
                            if o2 == 'title':
                                _update_emulator_owner(row['account'])
                                clear_account_auth_expired(row['account'], pid=pid, detail='重新授权成功，已自动恢复该账号调度')
                                update(status='success', stage_text='重新授权成功，该账号调度已自动恢复')
                                return
                            if o2 == 'qr':
                                im_qr2, auth2 = p2
                                provider = auth2.get('provider') or provider
                                save_qr(im_qr2, auth2, force_bump=True)
                    except rv.RotationError:
                        pass
                # 刷新二维码后延长本轮扫码截止时间（受会话总上限约束）
                qr_deadline = min(max_deadline, time.time() + QR_WAIT_TIMEOUT)
                update(
                    expires_at=int(qr_deadline),
                    scanned=False,
                    qr_expired=False,
                    stage_text=f'二维码已刷新，请使用手机 {provider} 扫码确认',
                )
                continue

            im = rv.frame()
            k = rv.kind(im)
            if k in SUCCESS_PAGES:
                update(status='verifying', stage_text='扫码授权成功，正在确认登录状态…')
                time.sleep(2.5)
                im_chk = rv.frame()
                k_chk = rv.kind(im_chk)
                if k_chk not in SUCCESS_PAGES:
                    notices.handle(im_chk, rv.tap, allow_login_close=False)
                    time.sleep(1.0)
                    k_chk = rv.kind(rv.frame())
                if k_chk in SUCCESS_PAGES:
                    _update_emulator_owner(row['account'])
                    clear_account_auth_expired(row['account'], pid=pid, detail='扫码重新授权成功，已自动恢复该账号调度')
                    update(status='success', stage_text='重新授权成功，该账号调度已自动恢复')
                    logger.info(f"重新授权 | {row['label']} | 扫码授权成功，已恢复调度")
                    return
                update(status='qr_ready', stage_text=f'请使用手机 {provider} 扫描下方二维码确认授权')
                continue

            if k == 'login':
                time.sleep(4.0)
                if rv.kind(rv.frame()) == 'login':
                    raise RuntimeError('授权已取消或返回登录页，请重新发起授权')

            auth = rv.detect_auth_prompt(im)
            if auth:
                auth_was_seen = True
                save_qr(im, auth)
                provider = auth.get('provider') or provider
                scanned_now = bool(auth.get('scanned'))
                qr_exp_now = bool(auth.get('qr_expired'))
                if scanned_now:
                    msg = '已扫码，请在手机端点击确认授权…'
                elif qr_exp_now:
                    msg = '二维码已失效，请点击「刷新二维码」'
                else:
                    msg = f'请使用手机 {provider} 扫描下方二维码确认授权'
                update(provider=provider, scanned=scanned_now, qr_expired=qr_exp_now, stage_text=msg)

            time.sleep(2.0)

        update(status='expired', error='等待扫码超时（3 分钟），请重新发起授权', stage_text='等待扫码超时，请重新发起授权')
    except Exception as exc:
        logger.warning(f"重新授权 | {row.get('label', pid)} | {exc}")
        clean_err = _sanitize_reauth_error(exc)
        update(status='failed', error=clean_err, stage_text=clean_err)
    finally:
        try:
            if st.get('status') == 'success':
                time.sleep(2.0)
            else:
                if auth_was_seen:
                    prov = st.get('provider') or 'QQ'
                    mark_account_auth_expired(
                        row['account'],
                        provider=prov,
                        reason=f'{prov} 授权已过期，需要重新扫码授权登录',
                    )
                if dev is not None:
                    dev.app_stop()
                _update_emulator_owner(None)
            if st.get('status') in TERMINAL_STATUSES:
                _cleanup_qr_files()
        except Exception:
            pass
        try:
            lock_file.close()
        except Exception:
            pass


if __name__ == '__main__':
    if len(sys.argv) != 4:
        raise SystemExit('usage: python -m module.role_reauth <session_id> <pid> <lock_fd>')
    run_worker(sys.argv[1], sys.argv[2], int(sys.argv[3]))
