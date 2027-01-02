"""多设备网页控制：官方 scrcpy 负责采集/输入，支持本地云手机与 ExitGate 远端设备节点。"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import struct
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import WSMsgType, web

ROOT = Path(__file__).parent
STATIC_DIR = ROOT / 'static'
SCRCPY_JAR = ROOT / 'scrcpy-server.jar'
REMOTE_SCRCPY_JAR = '/data/local/tmp/desk-scrcpy.jar'

ORIGIN = os.environ.get('PUBLIC_ORIGIN', 'http://localhost:8080').rstrip('/')
EXTRA_ORIGINS = {o.strip().rstrip('/') for o in os.environ.get('EXTRA_ALLOWED_ORIGINS', '').split(',') if o.strip()}
OPS_HOSTS = {o.split('://', 1)[-1].lower() for o in EXTRA_ORIGINS}
ALLOWED_ORIGINS = EXTRA_ORIGINS | {ORIGIN}
BASE = os.environ.get('CONTROL_BASE_PATH', '/android/')
if not BASE.startswith('/'):
    BASE = '/' + BASE
if not BASE.endswith('/'):
    BASE += '/'
SERIAL = os.environ.get('ANDROID_SERIAL', 'android:5555')
SECURE_COOKIE = ORIGIN.startswith('https://')
COOKIE = 'android_control_session'

def _parse_bounded_int_env(name: str, default: int, *, low: int, high: int) -> int:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


SESSION_SECONDS = _parse_bounded_int_env('SESSION_TTL_SECONDS', 24 * 3600, low=3600, high=7 * 86400)
REMEMBER_SESSION_SECONDS = _parse_bounded_int_env('REMEMBER_SESSION_TTL_SECONDS', 30 * 86400, low=86400, high=90 * 86400)
LISTEN_HOST = os.environ.get('LISTEN_HOST', '0.0.0.0').strip() or '0.0.0.0'
LISTEN_PORT = _parse_bounded_int_env('LISTEN_PORT', 8080, low=1, high=65535)
EXITGATE_HUB_URL = os.environ.get('EXITGATE_HUB_URL', '').strip().rstrip('/')
LOCAL_DEVICE_NAME = os.environ.get('LOCAL_DEVICE_NAME', '云端云手机').strip() or '云端云手机'


def parse_device_aliases(raw: str | None = None) -> dict[str, str]:
    """Parse DEVICE_ALIASES env var ('id1=别名1,id2=别名2') into a sanitized mapping."""
    source = os.environ.get('DEVICE_ALIASES', '') if raw is None else raw
    aliases: dict[str, str] = {}
    for entry in str(source or '').split(','):
        token = entry.strip()
        if not token or '=' not in token:
            continue
        dev_id, label = token.split('=', 1)
        dev_id = dev_id.strip()
        label = label.strip()
        if dev_id and label and len(label) <= 32:
            aliases[dev_id] = label
    return aliases


DEVICE_ALIASES = parse_device_aliases()
DEVICES_CACHE_TTL = 3.0
MAX_ACTIVE_SESSIONS = 64
MAX_TRACKED_IPS = 2048
RATE_WINDOW_SECONDS = 300.0
RATE_MAX_ATTEMPTS = 5
SCRYPT_CONCURRENCY = 2
SCRCPY_STARTUP_DEADLINE = 20.0
SESSION_CACHE_TTL = 8.0
STREAM_CLEANUP_STEP_TIMEOUT = 2.5
STREAM_PREEMPT_WAIT_TIMEOUT = 12.0
STATUS_CACHE_TTL = 2.0
LAUNCH_COOLDOWN_SECONDS = 3.0
STOP_COOLDOWN_SECONDS = 2.0
WAKE_COOLDOWN_SECONDS = 2.0
ONMYOJI_PACKAGE = 'com.netease.onmyoji'
MAX_INPUT_TEXT_BYTES = 4096

DEFAULT_TRUSTED_PROXIES = '127.0.0.1/32,::1/128,172.16.0.0/12,10.0.0.0/8,192.168.0.0/16'

log = logging.getLogger('android-control')


def parse_trusted_networks(raw: str | None = None) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    source = DEFAULT_TRUSTED_PROXIES if raw is None else raw
    nets = []
    for item in source.split(','):
        token = item.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            log.warning('security_invalid_trusted_proxy token=%s', token[:64])
    return tuple(nets)


TRUSTED_PROXY_NETWORKS = parse_trusted_networks(os.environ.get('TRUSTED_PROXY_IPS'))


def get_client_ip(request, trusted_networks=None) -> str:
    """Only trust X-Real-IP when request.remote is inside TRUSTED_PROXY_NETWORKS."""
    nets = TRUSTED_PROXY_NETWORKS if trusted_networks is None else trusted_networks
    remote_raw = (getattr(request, 'remote', None) or '').strip()
    if not remote_raw:
        return 'unknown'
    try:
        remote_ip = ipaddress.ip_address(remote_raw)
    except ValueError:
        return remote_raw
    if any(remote_ip in net for net in nets):
        forwarded = (request.headers.get('X-Real-IP') or '').strip()
        if forwarded:
            try:
                return str(ipaddress.ip_address(forwarded))
            except ValueError:
                pass
    return str(remote_ip)


def compute_scrypt_maxmem(n: int, r: int, p: int) -> int:
    # OpenSSL scrypt memory requirement is roughly 128 * r * n bytes (default maxmem is only 32 MiB).
    required = 128 * max(1, int(r)) * max(1, int(n)) + 16 * 1024 * 1024
    return min(max(32 * 1024 * 1024, required), 512 * 1024 * 1024)


def verify_password_scrypt(password: str, auth: dict[str, Any]) -> bool:
    n = int(auth.get('scrypt_n', 16384))
    r = int(auth.get('scrypt_r', 8))
    p = int(auth.get('scrypt_p', 1))
    maxmem = compute_scrypt_maxmem(n, r, p)
    digest = hashlib.scrypt(
        password.encode('utf-8'),
        salt=bytes.fromhex(auth['salt']),
        n=n,
        r=r,
        p=p,
        maxmem=maxmem,
        dklen=32,
    )
    return hmac.compare_digest(digest.hex(), str(auth['password_hash']))


class RateLimiter:
    """Bounded LRU per-IP sliding window rate limiter (immune to global lockout DoS)."""

    def __init__(
        self,
        *,
        max_tracked_ips: int = MAX_TRACKED_IPS,
        window_seconds: float = RATE_WINDOW_SECONDS,
        max_attempts: int = RATE_MAX_ATTEMPTS,
    ) -> None:
        self.max_tracked_ips = max(1, int(max_tracked_ips))
        self.window_seconds = float(window_seconds)
        self.max_attempts = max(1, int(max_attempts))
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune_ip(self, ip: str, cutoff: float) -> None:
        q = self._attempts.get(ip)
        if q is None:
            return
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            self._attempts.pop(ip, None)

    def _prune_oldest(self, cutoff: float, limit: int = 16) -> None:
        checked = 0
        while self._attempts and checked < limit:
            oldest_ip, q = next(iter(self._attempts.items()))
            while q and q[0] < cutoff:
                q.popleft()
            if not q:
                self._attempts.pop(oldest_ip, None)
                checked += 1
            else:
                break

    def check_and_record(self, ip: str, now: float | None = None) -> bool:
        """Record an attempt for ip. Returns True if allowed, False if rate-limited."""
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - self.window_seconds
        self._prune_ip(ip, cutoff)
        q = self._attempts.get(ip)
        if q is not None:
            self._attempts.move_to_end(ip)
            if len(q) >= self.max_attempts:
                return False
            q.append(ts)
            return True

        self._prune_oldest(cutoff)
        while len(self._attempts) >= self.max_tracked_ips:
            self._attempts.popitem(last=False)
        self._attempts[ip] = deque([ts])
        return True

    def clear(self, ip: str) -> None:
        self._attempts.pop(ip, None)

    def __len__(self) -> int:
        return len(self._attempts)


class SessionStore:
    """SQLite-backed server-side revocable session store with SHA-256 hashed opaque tokens."""

    def __init__(
        self,
        db_path: Path,
        *,
        max_sessions: int = MAX_ACTIVE_SESSIONS,
        cache_ttl: float = SESSION_CACHE_TTL,
    ) -> None:
        self.db_path = Path(db_path)
        self.max_sessions = max(1, int(max_sessions))
        self.cache_ttl = max(0.0, float(cache_ttl))
        self._lock = threading.Lock()
        self._last_cleanup = 0.0
        self._cache: dict[str, tuple[dict[str, Any], float]] = {}
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        with contextlib.suppress(OSError):
            os.chmod(self.db_path, 0o600)
        with self._lock:
            self._conn.execute('PRAGMA journal_mode=WAL')
            self._conn.execute('PRAGMA synchronous=NORMAL')
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_seen REAL NOT NULL
                )
                """
            )
            self._conn.execute('CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)')
            self._conn.commit()

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode('utf-8')).hexdigest()

    def _cleanup_locked(self, now: float) -> None:
        self._conn.execute('DELETE FROM sessions WHERE expires_at <= ?', (now,))
        self._last_cleanup = now
        if self._cache:
            expired = [k for k, (info, _) in self._cache.items() if info['expires_at'] <= now]
            for k in expired:
                self._cache.pop(k, None)

    def create(self, username: str, ttl: int = SESSION_SECONDS, *, now: float | None = None) -> str:
        ts = time.time() if now is None else float(now)
        mono = time.monotonic()
        token = secrets.token_urlsafe(32)
        token_hash = self._hash_token(token)
        expires_at = ts + max(1, int(ttl))
        with self._lock:
            self._cleanup_locked(ts)
            self._conn.execute(
                'INSERT INTO sessions(token_hash, username, created_at, expires_at, last_seen) VALUES(?, ?, ?, ?, ?)',
                (token_hash, str(username), ts, expires_at, ts),
            )
            # Evict oldest sessions if active session cap exceeded.
            evicted = self._conn.execute(
                """
                DELETE FROM sessions WHERE token_hash NOT IN (
                    SELECT token_hash FROM sessions ORDER BY last_seen DESC LIMIT ?
                )
                """,
                (self.max_sessions,),
            )
            self._conn.commit()
            if evicted.rowcount and evicted.rowcount > 0:
                self._cache.clear()
            if self.cache_ttl > 0.0:
                self._cache[token_hash] = (
                    {'username': str(username), 'expires_at': expires_at, 'last_seen': ts},
                    mono,
                )
        return token

    def validate_cached(self, token: str | None, *, now: float | None = None) -> bool | None:
        """Fast lock-protected in-memory lookup. Returns True on fresh cache hit, False on invalid syntax, None on miss."""
        if not token or not isinstance(token, str) or len(token) > 256:
            return False
        if self.cache_ttl <= 0.0:
            return None
        ts = time.time() if now is None else float(now)
        mono = time.monotonic()
        token_hash = self._hash_token(token)
        with self._lock:
            cached = self._cache.get(token_hash)
            if cached is None:
                return None
            info, cached_mono = cached
            if info['expires_at'] <= ts:
                self._cache.pop(token_hash, None)
                return None
            if (mono - cached_mono) < self.cache_ttl:
                return True
            self._cache.pop(token_hash, None)
            return None

    def validate(self, token: str | None, *, now: float | None = None) -> bool:
        if not token or not isinstance(token, str) or len(token) > 256:
            return False
        ts = time.time() if now is None else float(now)
        mono = time.monotonic()
        token_hash = self._hash_token(token)
        with self._lock:
            if self.cache_ttl > 0.0:
                cached = self._cache.get(token_hash)
                if cached is not None:
                    info, cached_mono = cached
                    if info['expires_at'] <= ts:
                        self._cache.pop(token_hash, None)
                    elif (mono - cached_mono) < self.cache_ttl:
                        return True
                    else:
                        self._cache.pop(token_hash, None)
            if ts - self._last_cleanup >= 300.0:
                self._cleanup_locked(ts)
                self._conn.commit()
            row = self._conn.execute(
                'SELECT username, expires_at, last_seen FROM sessions WHERE token_hash = ?',
                (token_hash,),
            ).fetchone()
            if row is None:
                self._cache.pop(token_hash, None)
                return False
            username, expires_at, last_seen = str(row[0]), float(row[1]), float(row[2])
            if expires_at <= ts:
                self._conn.execute('DELETE FROM sessions WHERE token_hash = ?', (token_hash,))
                self._conn.commit()
                self._cache.pop(token_hash, None)
                return False
            if ts - last_seen >= 60.0:
                self._conn.execute('UPDATE sessions SET last_seen = ? WHERE token_hash = ?', (ts, token_hash))
                self._conn.commit()
                last_seen = ts
            if self.cache_ttl > 0.0:
                self._cache[token_hash] = (
                    {'username': username, 'expires_at': expires_at, 'last_seen': last_seen},
                    mono,
                )
            return True

    def revoke(self, token: str | None) -> bool:
        if not token or not isinstance(token, str):
            return False
        token_hash = self._hash_token(token)
        with self._lock:
            self._cache.pop(token_hash, None)
            cur = self._conn.execute('DELETE FROM sessions WHERE token_hash = ?', (token_hash,))
            self._conn.commit()
            return cur.rowcount > 0

    def revoke_all(self, username: str | None = None) -> int:
        with self._lock:
            if username is None:
                self._cache.clear()
                cur = self._conn.execute('DELETE FROM sessions')
            else:
                stale = [k for k, (info, _) in self._cache.items() if info.get('username') == username]
                for k in stale:
                    self._cache.pop(k, None)
                cur = self._conn.execute('DELETE FROM sessions WHERE username = ?', (username,))
            self._conn.commit()
            return int(cur.rowcount)

    def cleanup(self, now: float | None = None) -> int:
        ts = time.time() if now is None else float(now)
        with self._lock:
            cur = self._conn.execute('DELETE FROM sessions WHERE expires_at <= ?', (ts,))
            self._last_cleanup = ts
            if self._cache:
                expired = [k for k, (info, _) in self._cache.items() if info['expires_at'] <= ts]
                for k in expired:
                    self._cache.pop(k, None)
            self._conn.commit()
            return int(cur.rowcount)

    def close(self) -> None:
        with self._lock:
            self._cache.clear()
            with contextlib.suppress(Exception):
                self._conn.close()


def append_clear_session_cookies(response, *, base_path: str = BASE, secure: bool = SECURE_COOKIE) -> None:
    """Emit explicit Set-Cookie headers for BOTH Path=/ and Path=/android/ (bypassing SimpleCookie overwrite)."""
    secure_part = '; Secure' if secure else ''
    cookie_paths = [('/', 'Lax')]
    norm_base = base_path if base_path.startswith('/') else '/' + base_path
    if not norm_base.endswith('/'):
        norm_base += '/'
    if norm_base != '/':
        cookie_paths.append((norm_base, 'Strict'))
    if norm_base != '/android/':
        cookie_paths.append(('/android/', 'Strict'))

    for path_val, same_site in cookie_paths:
        header_val = (
            f'{COOKIE}=; Path={path_val}; Max-Age=0; '
            f'Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; SameSite={same_site}{secure_part}'
        )
        response.headers.add('Set-Cookie', header_val)


def load_auth(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get('WEB_AUTH_FILE', '/run/secrets/web-auth.json'))
    data = json.loads(target.read_text(encoding='utf-8'))
    for required in ('username', 'salt', 'password_hash'):
        if required not in data or not isinstance(data[required], str) or not data[required]:
            raise ValueError(f'Missing or invalid auth field: {required}')
    return data


def load_static_assets(static_dir: Path = STATIC_DIR) -> dict[str, tuple[bytes, str]]:
    mime_map = {
        '.js': 'text/javascript; charset=utf-8',
        '.css': 'text/css; charset=utf-8',
    }
    assets: dict[str, tuple[bytes, str]] = {}
    if static_dir.is_dir():
        for name in ('control.js', 'control.css', 'login.js', 'login.css'):
            p = static_dir / name
            if p.is_file():
                assets[name] = (p.read_bytes(), mime_map[p.suffix])
    return assets


def load_html_templates(root_dir: Path = ROOT) -> dict[str, str]:
    templates: dict[str, str] = {}
    for name in ('index.html', 'login.html'):
        p = root_dir / name
        if p.is_file():
            templates[name] = p.read_text(encoding='utf-8')
    return templates


class StreamSessionManager:
    """Generation-based preemptible scrcpy stream lifecycle manager."""

    def __init__(self, *, preempt_wait_timeout: float = STREAM_PREEMPT_WAIT_TIMEOUT) -> None:
        self._switch_lock = asyncio.Lock()
        self._preempt_wait_timeout = max(1.0, float(preempt_wait_timeout))
        self._gen = 0
        self._active_ws: Any = None
        self._active_cancel: asyncio.Event | None = None
        self._active_done: asyncio.Event | None = None
        self._active_token_hash: str | None = None

    @property
    def is_streaming(self) -> bool:
        return self._active_done is not None and not self._active_done.is_set()

    async def _disconnect_active_locked(self, message: str, *, log_tag: str = 'stream_preempt') -> None:
        old_ws = self._active_ws
        old_cancel = self._active_cancel
        old_done = self._active_done
        if old_done is None or old_done.is_set():
            return
        log.info('%s gen=%d', log_tag, self._gen)
        if old_cancel is not None:
            old_cancel.set()
        if old_ws is not None and not getattr(old_ws, 'closed', True):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    old_ws.send_json({'type': 'error', 'message': message}),
                    timeout=1.5,
                )
            with contextlib.suppress(Exception):
                await asyncio.wait_for(old_ws.close(), timeout=1.5)
        try:
            await asyncio.wait_for(old_done.wait(), timeout=self._preempt_wait_timeout)
        except asyncio.TimeoutError:
            log.warning('%s_timeout gen=%d timeout=%.1fs', log_tag, self._gen, self._preempt_wait_timeout)

    async def acquire(self, ws, *, token_hash: str | None = None) -> tuple[int, asyncio.Event, asyncio.Event]:
        async with self._switch_lock:
            self._gen += 1
            gen = self._gen
            await self._disconnect_active_locked('已在其他页面重新连接，本页面已断开', log_tag='stream_preempt')

            cancel_ev = asyncio.Event()
            done_ev = asyncio.Event()
            self._active_ws = ws
            self._active_cancel = cancel_ev
            self._active_done = done_ev
            self._active_token_hash = token_hash
            return gen, cancel_ev, done_ev

    async def preempt_all(self, message: str = '登录状态已退出，投屏连接已断开') -> None:
        async with self._switch_lock:
            await self._disconnect_active_locked(message, log_tag='stream_revoke_all')

    async def preempt_token(self, token_hash: str | None, message: str = '登录状态已退出，投屏连接已断开') -> None:
        if not token_hash:
            return
        async with self._switch_lock:
            if self._active_token_hash == token_hash:
                await self._disconnect_active_locked(message, log_tag='stream_revoke_token')

    def release(self, gen: int, done_ev: asyncio.Event) -> None:
        done_ev.set()
        if self._gen == gen:
            self._active_ws = None
            self._active_cancel = None
            self._active_done = None
            self._active_token_hash = None


# Runtime state (initialized cleanly via init_runtime() or at module import unless skipped for tests).
AUTH: dict[str, Any] = {}
SESSIONS: SessionStore | None = None
RATE_LIMITER = RateLimiter()
SCRYPT_SEM = asyncio.Semaphore(SCRYPT_CONCURRENCY)
STREAM_MANAGER = StreamSessionManager()
STREAM_MANAGERS: dict[str, StreamSessionManager] = {'local': STREAM_MANAGER}
stream_managers = STREAM_MANAGERS
STATIC_ASSETS = load_static_assets()
HTML_TEMPLATES = load_html_templates()

_DEVICE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
_LOOPBACK_ADDR_RE = re.compile(r'^127\.0\.0\.1:(\d{1,5})$')
_VIRTUAL_GAME_DISPLAY_RE = re.compile(r'DisplayInfo\{"cloudphone-game"[^}]*?\bdisplayId\s+(\d+)')
_VIRTUAL_GAME_VIEWPORT_RE = re.compile(r'displayId=(\d+)[^}]*cloudphone-game|cloudphone-game[^}]*displayId=(\d+)')

_devices_lock = asyncio.Lock()
_devices_cache: tuple[float, tuple[str, str, str], list[dict[str, Any]]] | None = None
_status_locks: dict[str, asyncio.Lock] = {}
_status_caches: dict[str, tuple[float, dict[str, Any]]] = {}
_launch_locks: dict[str, asyncio.Lock] = {}
_last_launch_by_device: dict[str, float] = {}
_stop_locks: dict[str, asyncio.Lock] = {}
_last_stop_by_device: dict[str, float] = {}
_wake_locks: dict[str, asyncio.Lock] = {}
_last_wake_by_device: dict[str, float] = {}


def get_stream_manager(device_id: str = 'local') -> StreamSessionManager:
    key = (device_id or 'local').strip() or 'local'
    if key == 'local':
        STREAM_MANAGERS['local'] = STREAM_MANAGER
        return STREAM_MANAGER
    mgr = STREAM_MANAGERS.get(key)
    if mgr is None:
        mgr = StreamSessionManager()
        STREAM_MANAGERS[key] = mgr
    return mgr


def is_valid_loopback_listen_addr(addr: Any) -> bool:
    if not isinstance(addr, str) or addr != addr.strip():
        return False
    m = _LOOPBACK_ADDR_RE.fullmatch(addr)
    if not m:
        return False
    port = int(m.group(1))
    return 1 <= port <= 65535


def _local_device_descriptor() -> dict[str, Any]:
    return {
        'id': 'local',
        'name': LOCAL_DEVICE_NAME,
        'serial': SERIAL,
        'kind': 'local',
        'online': True,
        'adb_ready': True,
    }


def _bad_request_exc(text: str):
    exc_cls = getattr(web, 'HTTPBadRequest', web.HTTPNotFound)
    return exc_cls(text=text)


async def _fetch_exitgate_overview(hub_url: str) -> dict[str, Any] | None:
    url = f'{hub_url}/api/overview?lite=1'
    client_session_cls = getattr(aiohttp, 'ClientSession', None)
    if client_session_cls is None:
        return None
    timeout_cls = getattr(aiohttp, 'ClientTimeout', None)
    session_kwargs: dict[str, Any] = {}
    if timeout_cls is not None:
        session_kwargs['timeout'] = timeout_cls(total=2.0)

    async def _do_get() -> dict[str, Any] | None:
        async with client_session_cls(**session_kwargs) as session:
            async with session.get(url) as resp:
                if getattr(resp, 'status', 0) != 200:
                    return None
                data = await resp.json()
                return data if isinstance(data, dict) else None

    try:
        return await asyncio.wait_for(_do_get(), timeout=2.5)
    except Exception as exc:
        log.warning('exitgate_overview_failed url=%s err=%s: %s', url, type(exc).__name__, str(exc)[:200])
        return None


async def list_available_devices(*, force_refresh: bool = False) -> list[dict[str, Any]]:
    global _devices_cache
    async with _devices_lock:
        now = time.monotonic()
        cache_key = (EXITGATE_HUB_URL, LOCAL_DEVICE_NAME, SERIAL, tuple(sorted(DEVICE_ALIASES.items())))
        if (
            not force_refresh
            and _devices_cache is not None
            and _devices_cache[1] == cache_key
            and (now - _devices_cache[0]) < DEVICES_CACHE_TTL
        ):
            return [dict(item) for item in _devices_cache[2]]

        result: list[dict[str, Any]] = [_local_device_descriptor()]
        seen_ids = {'local'}

        if EXITGATE_HUB_URL:
            payload = await _fetch_exitgate_overview(EXITGATE_HUB_URL)
            raw_devices = payload.get('devices') if isinstance(payload, dict) else None
            if isinstance(raw_devices, list):
                for item in raw_devices:
                    if not isinstance(item, dict):
                        continue
                    node_name = str(item.get('node_name') or '').strip()
                    if not node_name or node_name in seen_ids or not _DEVICE_ID_RE.fullmatch(node_name):
                        continue
                    listen_addr = item.get('listen_addr')
                    if not is_valid_loopback_listen_addr(listen_addr):
                        log.warning(
                            'exitgate_device_rejected_non_loopback node=%s listen_addr=%s',
                            node_name,
                            str(listen_addr)[:64],
                        )
                        continue
                    model = str(item.get('model') or '').strip()
                    display_name = DEVICE_ALIASES.get(node_name) or model or node_name
                    raw_batt = item.get('battery_pct')
                    battery_pct = (
                        int(raw_batt)
                        if isinstance(raw_batt, (int, float)) and not isinstance(raw_batt, bool)
                        else None
                    )
                    raw_rtt = item.get('rtt_ms')
                    rtt_ms = (
                        int(raw_rtt)
                        if isinstance(raw_rtt, (int, float)) and not isinstance(raw_rtt, bool)
                        else None
                    )
                    screen_size = str(item.get('screen_size') or '').strip()
                    seen_ids.add(node_name)
                    result.append({
                        'id': node_name,
                        'name': display_name,
                        'serial': listen_addr,
                        'kind': 'remote',
                        'online': bool(item.get('online', False)),
                        'adb_ready': bool(item.get('adb_ready', False)),
                        'battery_pct': battery_pct,
                        'battery_charging': bool(item.get('battery_charging', False)),
                        'screen_size': screen_size,
                        'rtt_ms': rtt_ms,
                    })

        _devices_cache = (time.monotonic(), cache_key, [dict(item) for item in result])
        return result


async def resolve_device_serial(request, *, body: dict[str, Any] | None = None) -> dict[str, Any]:
    raw_device: Any = ''
    query = getattr(request, 'query', None)
    if query is not None:
        raw_device = query.get('device', '')
        if isinstance(raw_device, str):
            raw_device = raw_device.strip()
    if (raw_device is None or raw_device == '') and body is not None:
        if isinstance(body, dict) and 'device' in body:
            raw_device = body.get('device')
    elif (raw_device is None or raw_device == '') and getattr(request, 'method', 'GET') not in ('GET', 'HEAD'):
        json_fn = getattr(request, 'json', None)
        if callable(json_fn) and getattr(request, 'can_read_body', True):
            try:
                parsed = await json_fn()
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and 'device' in parsed:
                raw_device = parsed.get('device')

    if raw_device is None:
        device_id = ''
    elif isinstance(raw_device, str):
        device_id = raw_device.strip()
    else:
        raise _bad_request_exc('无效的设备标识')

    if not device_id or device_id == 'local':
        return _local_device_descriptor()

    if not _DEVICE_ID_RE.fullmatch(device_id):
        raise _bad_request_exc('无效的设备标识')

    available = await list_available_devices()
    for dev in available:
        if dev.get('id') == device_id:
            if not dev.get('online', False):
                raise _bad_request_exc('目标设备当前离线')
            if dev.get('kind') == 'remote' and not is_valid_loopback_listen_addr(dev.get('serial')):
                raise _bad_request_exc('目标设备地址无效')
            return dict(dev)

    raise web.HTTPNotFound(text='未找到指定设备')


def _parse_screen_size(raw: Any) -> tuple[int, int]:
    if isinstance(raw, str):
        m = re.fullmatch(r'\s*(\d{2,5})\s*[xX×]\s*(\d{2,5})\s*', raw)
        if m:
            return int(m.group(1)), int(m.group(2))
    return 1280, 720


def _parse_display_mode(request) -> str:
    query = getattr(request, 'query', None)
    raw = query.get('display', '') if query is not None else ''
    mode = str(raw or '').strip().lower()
    if mode in ('main', '0', 'physical'):
        return 'main'
    return 'game'


def parse_virtual_game_display_id(dumpsys_text: str) -> int | None:
    if not dumpsys_text:
        return None
    m = _VIRTUAL_GAME_DISPLAY_RE.search(dumpsys_text)
    if m:
        val = int(m.group(1))
        return val if val > 0 else None
    m2 = _VIRTUAL_GAME_VIEWPORT_RE.search(dumpsys_text)
    if m2:
        raw = m2.group(1) or m2.group(2)
        if raw:
            val = int(raw)
            return val if val > 0 else None
    return None


async def detect_virtual_game_display_id(serial: str) -> int | None:
    try:
        out = await adb(
            '-s', serial, 'shell',
            'dumpsys display | grep -F cloudphone-game || true',
            timeout=8,
        )
        return parse_virtual_game_display_id(out)
    except Exception as exc:
        log.debug('virtual_display_probe_failed serial=%s err=%s', serial, exc)
        return None


def build_scrcpy_command(
    serial: str,
    scid_hex: str,
    *,
    kind: str = 'local',
    include_codec_options: bool = True,
    display_id: int = 0,
) -> list[str]:
    is_remote = kind == 'remote'
    args = [
        'adb', '-s', serial, 'shell', f'CLASSPATH={REMOTE_SCRCPY_JAR}',
        'app_process', '/', 'com.genymobile.scrcpy.Server', '3.3.4',
        f'scid={scid_hex}', 'tunnel_forward=true', 'audio=false', 'control=true',
        'cleanup=true',
        'send_device_meta=false', 'send_codec_meta=true', 'send_frame_meta=true',
        'video_codec=h264',
    ]
    if include_codec_options:
        # Android MediaFormat requires KEY_LEVEL alongside KEY_PROFILE; omitting level fails
        # on Qualcomm/vendor OMX encoders (MediaCodec$CodecException 0x80001001).
        args.append('video_codec_options=profile=1,level=4096')
    if display_id and int(display_id) > 0:
        args.append(f'display_id={int(display_id)}')
    args.extend([
        'max_size=1280',
        f'video_bit_rate={"800000" if is_remote else "1500000"}',
        f'max_fps={"12" if is_remote else "15"}',
        'stay_awake=true',
        'clipboard_autosync=false', 'log_level=warn',
    ])
    if is_remote:
        args.append('power_off_on_close=false')
    return args


def _default_state_dir() -> Path:
    raw = os.environ.get('STATE_DIR') or os.environ.get('HOME') or '/state'
    return Path(raw)


def init_runtime(*, auth_file: str | Path | None = None, state_dir: str | Path | None = None) -> None:
    global AUTH, SESSIONS, STATIC_ASSETS, HTML_TEMPLATES, _devices_cache
    AUTH = load_auth(auth_file)
    sdir = Path(state_dir) if state_dir is not None else _default_state_dir()
    if SESSIONS is not None:
        SESSIONS.close()
    SESSIONS = SessionStore(sdir / 'sessions.sqlite')
    STATIC_ASSETS = load_static_assets()
    HTML_TEMPLATES = load_html_templates()
    _devices_cache = None
    _status_caches.clear()
    _last_launch_by_device.clear()


def valid_session(request) -> bool:
    if SESSIONS is None:
        return False
    token = request.cookies.get(COOKIE, '')
    return SESSIONS.validate(token)


async def valid_session_async(request) -> bool:
    if SESSIONS is None:
        return False
    token = request.cookies.get(COOKIE, '')
    peek = getattr(SESSIONS, 'validate_cached', None)
    if callable(peek):
        cached = peek(token)
        if cached is not None:
            return cached
    return await asyncio.to_thread(SESSIONS.validate, token)


def _normalize_forwarded_host(raw: str) -> str:
    host = (raw or '').split(',', 1)[0].strip().lower()
    if host.startswith('['):
        end = host.find(']')
        return host[:end + 1] if end != -1 else host
    if ':' in host:
        host = host.rsplit(':', 1)[0]
    return host


def _ops_portal_login_location(forwarded_uri: str) -> str:
    uri = (forwarded_uri or '').strip()
    if uri.startswith('/gateway'):
        return '/login?next=gateway'
    if uri.startswith('/android/tasks') or uri.startswith('/tasks'):
        return '/login?next=tasks'
    return '/login'


def is_api_panel_check(request) -> bool:
    forwarded_uri = (request.headers.get('X-Forwarded-Uri') or '').strip()
    if forwarded_uri.startswith('/android/task-api'):
        return True
    accept = (request.headers.get('Accept') or '').lower()
    if 'application/json' in accept and 'text/html' not in accept:
        return True
    return False


def _csp_header(preview: bool) -> str:
    ancestors = "'self'" if preview else "'none'"
    return (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "connect-src 'self'; "
        "img-src 'self' data:; "
        f"frame-ancestors {ancestors}; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )


@web.middleware
async def security(request, handler):
    if request.method not in ('GET', 'HEAD') or request.path == '/ws':
        if request.headers.get('Origin') not in ALLOWED_ORIGINS:
            log.warning(
                'security_origin_rejected ip=%s method=%s path=%s',
                get_client_ip(request),
                request.method,
                request.path,
            )
            raise web.HTTPForbidden(text='不允许跨站操作')

    is_public = (
        request.path in ('/login', '/logout', '/healthz')
        or request.path.startswith('/static/')
    )
    if not is_public and not await valid_session_async(request):
        base_devices_path = (BASE.rstrip('/') + '/devices') if BASE.rstrip('/') else ''
        api_json_paths = {'/ws', '/devices', '/status', '/launch', '/stop', '/wake'}
        if base_devices_path:
            api_json_paths.add(base_devices_path)
        if request.path in api_json_paths or request.path.startswith('/api/'):
            return web.json_response(
                {'code': 'unauthorized', 'detail': '登录已过期，请重新登录'},
                status=401,
                headers={'Cache-Control': 'no-store'},
            )
        if request.path == '/preview':
            return web.Response(
                status=401,
                content_type='text/html',
                charset='utf-8',
                headers={
                    'Cache-Control': 'no-store',
                    'X-Frame-Options': 'SAMEORIGIN',
                    'Content-Security-Policy': "default-src 'none'; frame-ancestors 'self'",
                },
                text=(
                    '<html lang="zh-CN"><meta charset="utf-8">'
                    '<p>登录已过期，<a target="_top" href="login?next=tasks">重新登录</a>后即可查看画面。</p></html>'
                ),
            )
        if request.path == '/panel-session':
            if is_api_panel_check(request):
                return web.json_response(
                    {'code': 'unauthorized', 'detail': '登录已过期，请重新登录'},
                    status=401,
                    headers={'Cache-Control': 'no-store'},
                )
            forwarded_host = _normalize_forwarded_host(request.headers.get('X-Forwarded-Host', ''))
            if forwarded_host and forwarded_host in OPS_HOSTS:
                raise web.HTTPFound(_ops_portal_login_location(request.headers.get('X-Forwarded-Uri', '')))
            raise web.HTTPFound(BASE + 'login?next=tasks')
        raise web.HTTPFound(BASE + 'login')

    response = await handler(request)
    stream_resp_cls = getattr(web, 'StreamResponse', None)
    is_prepared_stream = (
        isinstance(response, stream_resp_cls) and bool(getattr(response, 'prepared', False))
        if stream_resp_cls is not None
        else bool(getattr(response, 'prepared', False))
    )
    if not is_prepared_stream:
        preview = request.path in ('/', '/preview')
        cache_ctrl = 'public, max-age=60, must-revalidate' if request.path.startswith('/static/') else 'no-store'
        response.headers.update({
            'Cache-Control': cache_ctrl,
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'X-Frame-Options': 'SAMEORIGIN' if preview else 'DENY',
            'Content-Security-Policy': _csp_header(preview),
        })
    return response


async def login_page(request):
    html = HTML_TEMPLATES.get('login.html') or (ROOT / 'login.html').read_text(encoding='utf-8')
    return web.Response(text=html, content_type='text/html', charset='utf-8')


async def login_submit(request):
    ip = get_client_ip(request)
    if not RATE_LIMITER.check_and_record(ip):
        log.warning('auth_rate_limited ip=%s', ip)
        return web.json_response({'error': '尝试过多，请五分钟后再试'}, status=429)

    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError('Invalid body')
        raw_user = data.get('username', '')
        raw_pass = data.get('password', '')
        if not isinstance(raw_user, str) or not isinstance(raw_pass, str):
            raise ValueError('Invalid credentials type')
        username = raw_user[:100]
        password = raw_pass
        if not username or not password or len(password) > 256:
            raise ValueError('Invalid credentials length')
    except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
        log.info('auth_login_fail ip=%s reason=malformed', ip)
        return web.json_response({'error': '请输入账号和密码'}, status=400)

    try:
        await asyncio.wait_for(SCRYPT_SEM.acquire(), timeout=10.0)
    except asyncio.TimeoutError:
        log.warning('auth_login_busy ip=%s', ip)
        return web.json_response({'error': '登录校验繁忙，请稍后再试'}, status=503)

    try:
        pass_ok = await asyncio.to_thread(verify_password_scrypt, password, AUTH)
    finally:
        SCRYPT_SEM.release()

    user_ok = hmac.compare_digest(username.encode('utf-8'), AUTH['username'].encode('utf-8'))
    if not (user_ok and pass_ok):
        log.warning('auth_login_fail ip=%s reason=bad_credentials', ip)
        return web.json_response({'error': '账号或密码不正确'}, status=401)

    RATE_LIMITER.clear(ip)
    raw_rem = data.get('remember', False)
    if isinstance(raw_rem, bool):
        remember = raw_rem
    else:
        remember = str(raw_rem).strip().lower() in ('1', 'true', 'yes')
    ttl = REMEMBER_SESSION_SECONDS if remember else SESSION_SECONDS
    assert SESSIONS is not None
    token = SESSIONS.create(AUTH['username'], ttl=ttl)
    log.info('auth_login_ok ip=%s user=%s remember=%s ttl=%d', ip, AUTH['username'], remember, ttl)

    response = web.json_response({'ok': True, 'remember': remember})
    response.set_cookie(
        COOKIE,
        token,
        max_age=ttl,
        path='/',
        secure=SECURE_COOKIE,
        httponly=True,
        samesite='Lax',
    )
    return response


async def logout(request):
    ip = get_client_ip(request)
    token = request.cookies.get(COOKIE, '')
    token_hash = SessionStore._hash_token(token) if token else None
    revoked = SESSIONS.revoke(token) if SESSIONS is not None else False
    STREAM_MANAGERS['local'] = STREAM_MANAGER
    await asyncio.gather(
        *(mgr.preempt_token(token_hash) for mgr in list(STREAM_MANAGERS.values())),
        return_exceptions=True,
    )
    log.info('auth_logout ip=%s revoked=%s', ip, revoked)
    response = web.json_response({'ok': True})
    append_clear_session_cookies(response)
    return response


async def logout_all(request):
    ip = get_client_ip(request)
    count = SESSIONS.revoke_all() if SESSIONS is not None else 0
    STREAM_MANAGERS['local'] = STREAM_MANAGER
    await asyncio.gather(
        *(mgr.preempt_all() for mgr in list(STREAM_MANAGERS.values())),
        return_exceptions=True,
    )
    log.info('auth_logout_all ip=%s count=%d', ip, count)
    response = web.json_response({'ok': True, 'revoked': count})
    append_clear_session_cookies(response)
    return response


async def static_asset(request):
    name = request.match_info.get('name', '')
    entry = STATIC_ASSETS.get(name)
    if entry is None:
        raise web.HTTPNotFound(text='Not found')
    body, ctype = entry
    return web.Response(body=body, headers={'Content-Type': ctype})


async def adb(*args, timeout=20):
    process = await asyncio.create_subprocess_exec(
        'adb',
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError('ADB 操作失败：' + stderr.decode(errors='replace')[:200])
    return stdout.decode(errors='replace').strip()


async def connect_device(serial: str | None = None):
    target = serial or SERIAL
    await adb('connect', target)
    if await adb('-s', target, 'get-state') != 'device':
        raise RuntimeError('安卓暂未就绪，请稍后重新连接')


async def ensure_scrcpy_jar(serial: str | None = None) -> None:
    """Push scrcpy-server.jar only if missing or size differs on Android."""
    target = serial or SERIAL
    local_size = SCRCPY_JAR.stat().st_size
    try:
        remote_raw = await adb('-s', target, 'shell', 'stat', '-c', '%s', REMOTE_SCRCPY_JAR, timeout=10)
        if remote_raw.strip().isdigit() and int(remote_raw.strip()) == local_size:
            return
    except Exception:
        pass
    await adb('-s', target, 'push', str(SCRCPY_JAR), REMOTE_SCRCPY_JAR, timeout=30)


async def devices(request):
    available = await list_available_devices()
    return web.json_response({'devices': available, 'default': 'local'})


async def status(request):
    try:
        device = await resolve_device_serial(request)
    except Exception as exc:
        status_code = getattr(exc, 'status', None)
        if status_code in (400, 404):
            return web.json_response({'error': getattr(exc, 'text', '') or '目标设备不可用'}, status=status_code)
        raise

    device_id = device['id']
    serial = device['serial']
    mgr = get_stream_manager(device_id)
    lock = _status_locks.setdefault(device_id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _status_caches.get(device_id)
        if cached is not None and (now - cached[0]) < STATUS_CACHE_TTL:
            payload = dict(cached[1])
            payload['streaming'] = mgr.is_streaming
            return web.json_response(payload)
        try:
            await connect_device(serial)
            boot = await adb('-s', serial, 'shell', 'getprop', 'sys.boot_completed', timeout=10)
            width, height = _parse_screen_size(device.get('screen_size'))
            payload = {
                'online': boot == '1',
                'streaming': mgr.is_streaming,
                'device': device_id,
                'kind': device['kind'],
                'width': width,
                'height': height,
            }
        except Exception as exc:
            log.warning('status_check_failed device=%s err=%s: %s', device_id, type(exc).__name__, str(exc)[:200])
            payload = {'online': False, 'streaming': mgr.is_streaming, 'device': device_id, 'kind': device['kind']}
        _status_caches[device_id] = (time.monotonic(), dict(payload))
        return web.json_response(payload)


async def launch(request):
    try:
        device = await resolve_device_serial(request)
    except Exception as exc:
        status_code = getattr(exc, 'status', None)
        if status_code in (400, 404):
            return web.json_response({'error': getattr(exc, 'text', '') or '目标设备不可用'}, status=status_code)
        raise

    device_id = device['id']
    serial = device['serial']
    lock = _launch_locks.setdefault(device_id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        last_ts = _last_launch_by_device.get(device_id, 0.0)
        if (now - last_ts) < LAUNCH_COOLDOWN_SECONDS:
            return web.json_response({'error': '正在启动游戏，请稍候'}, status=429)
        try:
            await connect_device(serial)
            if device['kind'] == 'remote':
                with contextlib.suppress(Exception):
                    await adb('-s', serial, 'shell', 'input keyevent 224; wm dismiss-keyguard', timeout=8)
            target_display_id = 0
            if device['kind'] == 'remote' and _parse_display_mode(request) != 'main':
                target_display_id = await detect_virtual_game_display_id(serial) or 0
            if target_display_id > 0:
                await adb(
                    '-s', serial, 'shell', 'am', 'start',
                    '--display', str(target_display_id),
                    '-n', 'com.netease.onmyoji/.tag0',
                    timeout=30,
                )
            else:
                await adb('-s', serial, 'shell', 'am', 'start', '-n', 'com.netease.onmyoji/.tag0', timeout=30)
            _last_launch_by_device[device_id] = time.monotonic()
            return web.json_response({'ok': True, 'device': device_id, 'display_id': target_display_id})
        except Exception as exc:
            log.warning('launch_failed device=%s err=%s: %s', device_id, type(exc).__name__, str(exc)[:200])
            return web.json_response({'error': '游戏启动失败，请稍后再试'}, status=503)


async def stop_game(request):
    try:
        device = await resolve_device_serial(request)
    except Exception as exc:
        status_code = getattr(exc, 'status', None)
        if status_code in (400, 404):
            return web.json_response({'error': getattr(exc, 'text', '') or '目标设备不可用'}, status=status_code)
        raise

    device_id = device['id']
    serial = device['serial']
    lock = _stop_locks.setdefault(device_id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        last_ts = _last_stop_by_device.get(device_id, 0.0)
        if (now - last_ts) < STOP_COOLDOWN_SECONDS:
            return web.json_response({'error': '正在关闭游戏，请稍候'}, status=429)
        try:
            await connect_device(serial)
            await adb('-s', serial, 'shell', 'am', 'force-stop', ONMYOJI_PACKAGE, timeout=15)
            _last_stop_by_device[device_id] = time.monotonic()
            return web.json_response({'ok': True, 'device': device_id, 'package': ONMYOJI_PACKAGE})
        except Exception as exc:
            log.warning('stop_game_failed device=%s err=%s: %s', device_id, type(exc).__name__, str(exc)[:200])
            return web.json_response({'error': '关闭游戏失败，请稍后再试'}, status=503)


async def wake_device(request):
    try:
        device = await resolve_device_serial(request)
    except Exception as exc:
        status_code = getattr(exc, 'status', None)
        if status_code in (400, 404):
            return web.json_response({'error': getattr(exc, 'text', '') or '目标设备不可用'}, status=status_code)
        raise

    device_id = device['id']
    serial = device['serial']
    lock = _wake_locks.setdefault(device_id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        last_ts = _last_wake_by_device.get(device_id, 0.0)
        if (now - last_ts) < WAKE_COOLDOWN_SECONDS:
            return web.json_response({'error': '正在唤醒解锁，请稍候'}, status=429)
        try:
            await connect_device(serial)
            await adb('-s', serial, 'shell', 'input keyevent 224; sleep 0.25; wm dismiss-keyguard', timeout=12)
            _last_wake_by_device[device_id] = time.monotonic()
            return web.json_response({'ok': True, 'device': device_id})
        except Exception as exc:
            log.warning('wake_device_failed device=%s err=%s: %s', device_id, type(exc).__name__, str(exc)[:200])
            return web.json_response({'error': '唤醒解锁失败，请稍后再试'}, status=503)


def key_packet(code: int, action: int) -> bytes:
    return struct.pack('>BBIII', 0, action, code, 0, 0)


def _strict_int(val: Any) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError('Expected numeric integer')
    return int(val)


async def handle_input(message: Any, writer) -> None:
    # 白名单消息转换；客户端无法传入 shell 命令或任意 ADB 目标。
    if not isinstance(message, dict):
        raise ValueError('Invalid input message')
    kind = message.get('type')
    if kind == 'touch':
        action = _strict_int(message['action'])
        x = _strict_int(message['x'])
        y = _strict_int(message['y'])
        width = _strict_int(message['width'])
        height = _strict_int(message['height'])
        if action not in (0, 1, 2) or not (1 <= width <= 4096 and 1 <= height <= 4096 and 0 <= x < width and 0 <= y < height):
            raise ValueError('Invalid touch')
        writer.write(
            struct.pack('>BBQiiHHHII', 2, action, 0xFFFFFFFFFFFFFFFE, x, y, width, height, 0 if action == 1 else 65535, 0, 0)
        )
    elif kind == 'key':
        code = _strict_int(message['code'])
        if code not in (3, 4, 19, 20, 21, 22, 24, 25, 61, 62, 66, 67, 111, 112, 122, 123, 124, 187):
            raise ValueError('Unsupported key')
        writer.write(key_packet(code, 0) + key_packet(code, 1))
    elif kind == 'text':
        raw_text = message.get('text')
        if not isinstance(raw_text, str):
            raise ValueError('Invalid text')
        value = raw_text.encode('utf-8')
        if len(value) > MAX_INPUT_TEXT_BYTES:
            raise ValueError('Text too long')
        if not value:
            return
        # scrcpy 原生 UTF-8 文本输入，适合账号和密码；绝不记录输入内容。
        writer.write(struct.pack('>BI', 1, len(value)) + value)
    elif kind == 'paste':
        raw_text = message.get('text')
        if not isinstance(raw_text, str):
            raise ValueError('Invalid paste text')
        value = raw_text.encode('utf-8')
        if len(value) > MAX_INPUT_TEXT_BYTES:
            raise ValueError('Text too long')
        if not value:
            return
        writer.write(struct.pack('>BQBI', 9, 0, 1, len(value)) + value)
    else:
        raise ValueError('Unsupported input')
    await writer.drain()


async def read_bounded_lines(stream, *, chunk_size: int = 4096, max_line_bytes: int = 1024):
    """Async generator reading lines from a subprocess stdout without unbounded readline() buffering."""
    buf = bytearray()
    discarding = False
    while True:
        chunk = await stream.read(chunk_size)
        if not chunk:
            if buf:
                yield bytes(buf)
            return
        start = 0
        while start < len(chunk):
            nl = chunk.find(b'\n', start)
            if nl == -1:
                segment = chunk[start:]
                if not discarding:
                    remaining = max_line_bytes - len(buf)
                    if remaining > 0:
                        buf.extend(segment[:remaining])
                    if len(segment) > remaining:
                        discarding = True
                break
            segment = chunk[start:nl]
            if not discarding:
                remaining = max_line_bytes - len(buf)
                if remaining > 0:
                    buf.extend(segment[:remaining])
            yield bytes(buf)
            buf.clear()
            discarding = False
            start = nl + 1


async def _close_writer(writer, *, timeout: float = 1.5) -> None:
    with contextlib.suppress(Exception):
        writer.close()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), timeout=timeout)


async def stream(request):
    try:
        device = await resolve_device_serial(request)
    except Exception as exc:
        status_code = getattr(exc, 'status', None)
        if status_code in (400, 404):
            return web.json_response({'error': getattr(exc, 'text', '') or '目标设备不可用'}, status=status_code)
        raise

    device_id = device['id']
    serial = device['serial']
    device_kind = device['kind']
    device_name = device.get('name') or device_id
    stream_mgr = get_stream_manager(device_id)

    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8192)
    await ws.prepare(request)
    raw_token = request.cookies.get(COOKIE, '')
    token_hash = SessionStore._hash_token(raw_token) if raw_token else None
    gen, cancel_ev, done_ev = await stream_mgr.acquire(ws, token_hash=token_hash)

    process = None
    writers: list[Any] = []
    tasks: list[asyncio.Task] = []
    port: int | None = None
    scid_hex: str | None = None
    abnormal_exit = False

    try:
        log.info('stream_start device=%s gen=%d ip=%s', device_id, gen, get_client_ip(request))
        connect_msg = '正在连接安卓…' if device_kind == 'local' else f'正在连接 {device_name}…'
        await ws.send_json({'type': 'status', 'message': connect_msg})
        await connect_device(serial)
        display_mode = _parse_display_mode(request)
        active_display_id = 0
        if device_kind == 'remote' and display_mode != 'main':
            active_display_id = await detect_virtual_game_display_id(serial) or 0

        for include_codec_options in (True, False):
            process = None
            writers = []
            tasks = []
            port = None
            scid_hex = None
            sent_video_frame = False
            should_retry = False
            try:
                await ensure_scrcpy_jar(serial)

                scid = secrets.randbelow(0x7FFFFFFF)
                scid_hex = f'{scid:08x}'
                socket_name = f'scrcpy_{scid_hex}'
                port = int(await adb('-s', serial, 'forward', 'tcp:0', 'localabstract:' + socket_name))
                scrcpy_cmd = build_scrcpy_command(
                    serial,
                    scid_hex,
                    kind=device_kind,
                    include_codec_options=include_codec_options,
                    display_id=active_display_id,
                )
                process = await asyncio.create_subprocess_exec(
                    *scrcpy_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )

                # ADB forward 可早于安卓端 socket 就绪；在 20 秒总截止时间内握手。
                deadline = time.monotonic() + SCRCPY_STARTUP_DEADLINE
                video = None
                while True:
                    if ws.closed or cancel_ev.is_set():
                        raise asyncio.CancelledError('Stream cancelled during startup')
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError('投屏连接超时')
                    vw = None
                    try:
                        video, vw = await asyncio.wait_for(
                            asyncio.open_connection('127.0.0.1', port),
                            timeout=min(2.0, remaining),
                        )
                        await asyncio.wait_for(
                            video.readexactly(1),
                            timeout=min(2.0, max(0.2, deadline - time.monotonic())),
                        )
                        writers.append(vw)
                        break
                    except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                        if vw is not None:
                            await _close_writer(vw)
                        if process.returncode is not None:
                            raise RuntimeError('投屏进程未能启动')
                        if ws.closed or cancel_ev.is_set():
                            raise asyncio.CancelledError('Stream cancelled during handshake')
                        await asyncio.sleep(min(0.25, max(0.05, deadline - time.monotonic())))

                control, cw = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', port), timeout=5.0)
                writers.append(cw)

                codec, width, height = struct.unpack('>III', await asyncio.wait_for(video.readexactly(12), 20.0))
                if codec != 0x68323634:
                    raise RuntimeError('不支持的视频编码')
                await ws.send_json({
                    'type': 'video',
                    'width': width,
                    'height': height,
                    'display_id': active_display_id,
                })

                async def forward_video():
                    nonlocal sent_video_frame
                    last_session_check = time.monotonic()
                    while not cancel_ev.is_set():
                        now_ts = time.monotonic()
                        if now_ts - last_session_check >= 15.0:
                            last_session_check = now_ts
                            if not await valid_session_async(request):
                                await ws.send_json({'type': 'error', 'message': '登录已过期，请刷新页面重新登录'})
                                return
                        header = await video.readexactly(12)
                        length = struct.unpack('>I', header[8:])[0]
                        if length > 8 * 1024 * 1024:
                            raise ValueError('Oversized video frame')
                        payload = await video.readexactly(length)
                        await asyncio.wait_for(ws.send_bytes(header + payload), 20.0)
                        sent_video_frame = True

                async def read_inputs():
                    async for message in ws:
                        if cancel_ev.is_set():
                            return
                        if not await valid_session_async(request):
                            await ws.send_json({'type': 'error', 'message': '登录已过期，请刷新页面重新登录'})
                            return
                        if message.type == WSMsgType.TEXT:
                            try:
                                await handle_input(json.loads(message.data), cw)
                            except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
                                await ws.send_json({'type': 'error', 'message': '操作参数不正确'})

                async def drain_control():
                    while not cancel_ev.is_set() and await control.read(65536):
                        pass

                async def process_output():
                    # 只保留服务错误；使用有界分块读取防止长行 OOM；绝不输出输入事件或认证信息。
                    assert process.stdout is not None
                    async for raw_line in read_bounded_lines(process.stdout):
                        text = raw_line.decode(errors='replace').strip()[:400]
                        if text:
                            log.warning('scrcpy: %s', text)

                async def watch_cancel():
                    await cancel_ev.wait()

                tasks = [
                    asyncio.create_task(coro())
                    for coro in (forward_video, read_inputs, drain_control, process_output, watch_cancel)
                ]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if include_codec_options and not sent_video_frame and not ws.closed and not cancel_ev.is_set():
                    should_retry = True
                    log.warning('stream_codec_fallback device=%s gen=%d err=early_exit_no_frames', device_id, gen)
                else:
                    break
            except (asyncio.IncompleteReadError, ConnectionResetError, RuntimeError) as exc:
                if include_codec_options and not sent_video_frame and not ws.closed and not cancel_ev.is_set():
                    should_retry = True
                    log.warning(
                        'stream_codec_fallback device=%s gen=%d err=%s: %s',
                        device_id,
                        gen,
                        type(exc).__name__,
                        str(exc)[:200],
                    )
                else:
                    raise
            finally:
                for task in tasks:
                    task.cancel()
                if tasks:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=2.0)
                if writers:
                    await asyncio.gather(
                        *(_close_writer(writer, timeout=1.5) for writer in writers),
                        return_exceptions=True,
                    )
                if process and process.returncode is None:
                    process.terminate()
                    try:
                        await asyncio.wait_for(process.wait(), timeout=STREAM_CLEANUP_STEP_TIMEOUT)
                    except asyncio.TimeoutError:
                        abnormal_exit = True
                        process.kill()
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(process.wait(), timeout=1.5)
                adb_cleanups = []
                if scid_hex:
                    adb_cleanups.append(
                        adb(
                            '-s', serial, 'shell',
                            'pkill', '-f', f'com.genymobile.scrcpy.Server.*scid={scid_hex}',
                            timeout=STREAM_CLEANUP_STEP_TIMEOUT,
                        )
                    )
                if port:
                    adb_cleanups.append(
                        adb('-s', serial, 'forward', '--remove', f'tcp:{port}', timeout=STREAM_CLEANUP_STEP_TIMEOUT)
                    )
                if adb_cleanups:
                    await asyncio.gather(*adb_cleanups, return_exceptions=True)
                process = None
                writers = []
                tasks = []
                port = None
                scid_hex = None
            if not should_retry:
                break
    except asyncio.CancelledError:
        pass
    except (asyncio.IncompleteReadError, ConnectionResetError) as exc:
        abnormal_exit = True
        log.warning('stream_disconnected gen=%d err=%s: %s', gen, type(exc).__name__, str(exc)[:200])
        if not ws.closed:
            with contextlib.suppress(Exception):
                await ws.send_json({'type': 'error', 'message': '投屏连接已断开，请重新连接'})
    except Exception as exc:
        abnormal_exit = True
        log.warning('stream_failed gen=%d err=%s: %s', gen, type(exc).__name__, str(exc)[:300])
        if not ws.closed:
            with contextlib.suppress(Exception):
                await ws.send_json({'type': 'error', 'message': '投屏暂不可用，请稍后重新连接'})
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(ws.close(), timeout=1.5)
        stream_mgr.release(gen, done_ev)
        log.info('stream_end device=%s gen=%d', device_id, gen)
    return ws


async def index(request):
    html = HTML_TEMPLATES.get('index.html') or (ROOT / 'index.html').read_text(encoding='utf-8')
    if request.path == '/preview':
        html = html.replace('<html lang="zh-CN">', '<html lang="zh-CN" class="embedded-preview">', 1)
    return web.Response(text=html, content_type='text/html', charset='utf-8')


async def panel_session(request):
    return web.Response(status=204)


async def healthz(request):
    return web.json_response({'ok': True})


async def _on_cleanup(_app):
    if SESSIONS is not None:
        SESSIONS.close()


def create_app() -> web.Application:
    application = web.Application(middlewares=[security], client_max_size=16384)
    application.router.add_get('/login', login_page)
    application.router.add_post('/login', login_submit)
    application.router.add_post('/logout', logout)
    application.router.add_post('/logout-all', logout_all)
    application.router.add_get('/static/{name}', static_asset)
    application.router.add_get('/', index)
    application.router.add_get('/preview', index)
    application.router.add_get('/panel-session', panel_session)
    application.router.add_get('/devices', devices)
    application.router.add_get('/api/devices', devices)
    base_prefix = BASE.rstrip('/')
    if base_prefix:
        application.router.add_get(base_prefix + '/devices', devices)
    application.router.add_get('/status', status)
    application.router.add_get('/api/status', status)
    application.router.add_post('/launch', launch)
    application.router.add_post('/api/launch', launch)
    application.router.add_post('/stop', stop_game)
    application.router.add_post('/api/stop', stop_game)
    application.router.add_post('/wake', wake_device)
    application.router.add_post('/api/wake', wake_device)
    application.router.add_get('/ws', stream)
    application.router.add_get('/healthz', healthz)
    application.on_cleanup.append(_on_cleanup)
    return application


if os.environ.get('WEB_CONTROL_SKIP_INIT') != '1':
    init_runtime()

app = create_app()

if __name__ == '__main__':
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s %(message)s',
    )
    web.run_app(app, host=LISTEN_HOST, port=LISTEN_PORT, access_log=None)
