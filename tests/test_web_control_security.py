"""Pure-Python security tests for web-control (SessionStore, RateLimiter, Proxy IP, CSP, scrcpy lifecycle)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path

from tests._helpers import isolated_modules, load_module_from_path, repo_path


class _MultiHeaders:
    def __init__(self, initial=None):
        self._items: list[tuple[str, str]] = []
        if initial:
            for k, v in initial.items():
                self._items.append((k, v))

    def add(self, key: str, value: str) -> None:
        self._items.append((key, value))

    def get(self, key: str, default=None):
        low = key.lower()
        for k, v in reversed(self._items):
            if k.lower() == low:
                return v
        return default

    def getall(self, key: str) -> list[str]:
        low = key.lower()
        return [v for k, v in self._items if k.lower() == low]

    def update(self, mapping: dict[str, str]) -> None:
        for k, v in mapping.items():
            self._items = [(ek, ev) for ek, ev in self._items if ek.lower() != k.lower()]
            self._items.append((k, v))


class _FakeResponse:
    def __init__(self, *, text="", body=b"", status=200, content_type="text/plain", charset=None, headers=None):
        self.text = text
        self.body = body
        self.status = status
        self.content_type = content_type
        self.headers = _MultiHeaders(headers)
        self.cookies_set = []

    def set_cookie(self, name, value, **kw):
        self.cookies_set.append((name, value, kw))


class _FakeHTTPException(Exception):
    def __init__(self, location=None, text=""):
        super().__init__(text or location or "")
        self.location = location
        self.text = text


class _FakeHTTPFound(_FakeHTTPException):
    status = 302


class _FakeHTTPForbidden(_FakeHTTPException):
    status = 403


class _FakeHTTPUnauthorized(_FakeHTTPException):
    status = 401


class _FakeHTTPNotFound(_FakeHTTPException):
    status = 404


class _FakeRouter:
    def __init__(self):
        self.routes: list[tuple[str, str, object]] = []

    def add_get(self, path, handler):
        self.routes.append(("GET", path, handler))

    def add_post(self, path, handler):
        self.routes.append(("POST", path, handler))

    def add_route(self, method, path, handler):
        self.routes.append((method, path, handler))


class _FakeApp:
    def __init__(self, middlewares=(), client_max_size=None):
        self.middlewares = list(middlewares)
        self.client_max_size = client_max_size
        self.router = _FakeRouter()
        self.on_cleanup = []


def _make_aiohttp_stub():
    def _json_response(data, status=200, headers=None):
        return _FakeResponse(
            text=json.dumps(data, ensure_ascii=False),
            status=status,
            content_type="application/json",
            headers=headers,
        )

    web_ns = types.SimpleNamespace(
        middleware=lambda fn: fn,
        Application=_FakeApp,
        Response=_FakeResponse,
        json_response=_json_response,
        HTTPFound=_FakeHTTPFound,
        HTTPForbidden=_FakeHTTPForbidden,
        HTTPUnauthorized=_FakeHTTPUnauthorized,
        HTTPNotFound=_FakeHTTPNotFound,
        WebSocketResponse=object,
        run_app=lambda *a, **k: None,
    )
    ws_type = types.SimpleNamespace(TEXT=1, BINARY=2)
    return types.SimpleNamespace(web=web_ns, WSMsgType=ws_type)


def _make_request(
    *,
    method="GET",
    path="/",
    remote="127.0.0.1",
    headers=None,
    cookies=None,
    json_body=None,
    match_info=None,
):
    hdrs = _MultiHeaders(headers or {})

    async def _json():
        if isinstance(json_body, Exception):
            raise json_body
        return json_body

    return types.SimpleNamespace(
        method=method,
        path=path,
        remote=remote,
        headers=hdrs,
        cookies=dict(cookies or {}),
        json=_json,
        match_info=dict(match_info or {}),
    )


class TestWebControlSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.auth_file = Path(self.tmp.name) / "web-auth.json"
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(b"CorrectHorse99!", salt=salt, n=16384, r=8, p=1, dklen=32)
        self.auth_file.write_text(
            json.dumps(
                {
                    "username": "admin",
                    "salt": salt.hex(),
                    "password_hash": digest.hex(),
                    "session_key": secrets.token_hex(32),
                }
            ),
            encoding="utf-8",
        )
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("WEB_AUTH_FILE", "STATE_DIR", "PUBLIC_ORIGIN", "WEB_CONTROL_SKIP_INIT")
        }
        os.environ["WEB_AUTH_FILE"] = str(self.auth_file)
        os.environ["STATE_DIR"] = str(self.state_dir)
        os.environ["PUBLIC_ORIGIN"] = "https://panel.example.com"
        os.environ["WEB_CONTROL_SKIP_INIT"] = "0"

        self._ctx = isolated_modules({"aiohttp": _make_aiohttp_stub()}, clear_prefixes=("web_control_mod",))
        self._ctx.__enter__()
        self.wc = load_module_from_path("web_control_mod", repo_path("web-control", "app.py"))

    def tearDown(self):
        if getattr(self, "wc", None) and self.wc.SESSIONS is not None:
            self.wc.SESSIONS.close()
        self._ctx.__exit__(None, None, None)
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_session_store_hashes_tokens_and_revokes_instantly(self):
        store = self.wc.SESSIONS
        tok = store.create("admin", ttl=3600, now=1000.0)
        self.assertTrue(store.validate(tok, now=1010.0))

        # Raw token must NEVER be stored in SQLite; only SHA-256 hash
        con = sqlite3.connect(self.state_dir / "sessions.sqlite")
        try:
            rows = con.execute("SELECT token_hash FROM sessions").fetchall()
        finally:
            con.close()
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0][0], tok)
        self.assertEqual(rows[0][0], hashlib.sha256(tok.encode()).hexdigest())

        # Expired session rejected
        self.assertFalse(store.validate(tok, now=5000.0))

        # Instant revocation on logout & logout-all
        t1 = store.create("admin", ttl=3600, now=6000.0)
        t2 = store.create("admin", ttl=3600, now=6000.0)
        req_logout = _make_request(
            method="POST",
            path="/logout",
            headers={"Origin": "https://panel.example.com"},
            cookies={self.wc.COOKIE: t1},
        )
        resp = asyncio.run(self.wc.logout(req_logout))
        self.assertEqual(resp.status, 200)
        self.assertFalse(store.validate(t1, now=6001.0))
        self.assertTrue(store.validate(t2, now=6001.0))

        # Multi-path Set-Cookie deletion MUST include BOTH Path=/ AND Path=/android/
        set_cookies = resp.headers.getall("Set-Cookie")
        self.assertGreaterEqual(len(set_cookies), 2)
        self.assertTrue(any("Path=/;" in c and "Max-Age=0" in c for c in set_cookies))
        self.assertTrue(any("Path=/android/;" in c and "Max-Age=0" in c for c in set_cookies))

        # POST /logout-all revokes all remaining sessions
        req_all = _make_request(
            method="POST",
            path="/logout-all",
            headers={"Origin": "https://panel.example.com"},
            cookies={self.wc.COOKIE: t2},
        )
        resp_all = asyncio.run(self.wc.logout_all(req_all))
        self.assertEqual(json.loads(resp_all.text)["revoked"], 1)
        self.assertFalse(store.validate(t2, now=6002.0))

    def test_explicit_login_routes_and_remember_default_false(self):
        # Must NOT register wildcard '*' on /login (fixes HEAD /login lockout bug)
        login_routes = [(m, p) for m, p, _ in self.wc.app.router.routes if p == "/login"]
        self.assertEqual(sorted(login_routes), [("GET", "/login"), ("POST", "/login")])

        # Login without remember defaults to 24h (SESSION_SECONDS), not 90d
        req = _make_request(
            method="POST",
            path="/login",
            remote="127.0.0.1",
            headers={"Origin": "https://panel.example.com", "X-Real-IP": "198.51.100.10"},
            json_body={"username": "admin", "password": "CorrectHorse99!"},
        )
        resp = asyncio.run(self.wc.login_submit(req))
        self.assertEqual(resp.status, 200)
        _, _, cookie_kw = resp.cookies_set[0]
        self.assertEqual(cookie_kw["max_age"], 24 * 3600)

        # Login with remember=True sets 30d (REMEMBER_SESSION_SECONDS)
        req2 = _make_request(
            method="POST",
            path="/login",
            remote="127.0.0.1",
            headers={"Origin": "https://panel.example.com", "X-Real-IP": "198.51.100.11"},
            json_body={"username": "admin", "password": "CorrectHorse99!", "remember": True},
        )
        resp2 = asyncio.run(self.wc.login_submit(req2))
        self.assertEqual(resp2.status, 200)
        self.assertEqual(resp2.cookies_set[0][2]["max_age"], 30 * 86400)

    def test_trusted_proxy_ip_and_lru_rate_limiter_no_global_dos(self):
        # Untrusted remote cannot spoof X-Real-IP
        untrusted = _make_request(remote="203.0.113.9", headers={"X-Real-IP": "1.2.3.4"})
        self.assertEqual(self.wc.get_client_ip(untrusted), "203.0.113.9")

        # Trusted Docker bridge proxy honors valid X-Real-IP
        trusted = _make_request(remote="172.18.0.5", headers={"X-Real-IP": "198.51.100.7"})
        self.assertEqual(self.wc.get_client_ip(trusted), "198.51.100.7")

        # Garbage X-Real-IP from trusted proxy safely falls back to remote
        garbage = _make_request(remote="127.0.0.1", headers={"X-Real-IP": "evil\r\ninjection"})
        self.assertEqual(self.wc.get_client_ip(garbage), "127.0.0.1")

        # Bounded LRU rate limiter: saturating max_tracked_ips evicts oldest and NEVER locks out fresh user
        rl = self.wc.RateLimiter(max_tracked_ips=10, window_seconds=300.0, max_attempts=5)
        for i in range(25):
            self.assertTrue(rl.check_and_record(f"198.51.100.{i}", now=100.0 + i * 0.1))
        self.assertLessEqual(len(rl), 10)
        # Fresh legitimate IP is allowed!
        self.assertTrue(rl.check_and_record("203.0.113.55", now=105.0))
        # Single abusive IP is blocked after 5 attempts
        for _ in range(4):
            self.assertTrue(rl.check_and_record("203.0.113.55", now=106.0))
        self.assertFalse(rl.check_and_record("203.0.113.55", now=107.0))

    def test_panel_session_returns_401_json_for_api_and_302_for_html(self):
        async def ok_handler(_req):
            return _FakeResponse(status=204)

        api_req = _make_request(
            path="/panel-session",
            headers={"X-Forwarded-Uri": "/android/task-api/role-catalog"},
        )
        api_resp = asyncio.run(self.wc.security(api_req, ok_handler))
        self.assertEqual(api_resp.status, 401)
        payload = json.loads(api_resp.text)
        self.assertEqual(payload["code"], "unauthorized")
        self.assertIn("重新登录", payload["detail"])

        html_req = _make_request(
            path="/panel-session",
            headers={"X-Forwarded-Uri": "/android/tasks/", "Accept": "text/html"},
        )
        with self.assertRaises(_FakeHTTPFound) as ctx:
            asyncio.run(self.wc.security(html_req, ok_handler))
        self.assertEqual(ctx.exception.location, "/android/login?next=tasks")

    def test_ops_portal_hosts_redirect_and_configurable_ttl_bounds(self):
        async def ok_handler(_req):
            return _FakeResponse(status=204)

        orig_ops = set(self.wc.OPS_HOSTS)
        try:
            self.wc.OPS_HOSTS.add("ops.example.com")

            # Root portal access on ops host -> /login
            req_root = _make_request(
                path="/panel-session",
                headers={"X-Forwarded-Host": "OPS.EXAMPLE.COM:443", "X-Forwarded-Uri": "/", "Accept": "text/html"},
            )
            with self.assertRaises(_FakeHTTPFound) as ctx_root:
                asyncio.run(self.wc.security(req_root, ok_handler))
            self.assertEqual(ctx_root.exception.location, "/login")

            # Gateway access on ops host -> /login?next=gateway
            req_gw = _make_request(
                path="/panel-session",
                headers={"X-Forwarded-Host": "ops.example.com", "X-Forwarded-Uri": "/gateway/", "Accept": "text/html"},
            )
            with self.assertRaises(_FakeHTTPFound) as ctx_gw:
                asyncio.run(self.wc.security(req_gw, ok_handler))
            self.assertEqual(ctx_gw.exception.location, "/login?next=gateway")

            # Tasks access on ops host -> /login?next=tasks
            req_tasks = _make_request(
                path="/panel-session",
                headers={"X-Forwarded-Host": "ops.example.com", "X-Forwarded-Uri": "/android/tasks/", "Accept": "text/html"},
            )
            with self.assertRaises(_FakeHTTPFound) as ctx_tasks:
                asyncio.run(self.wc.security(req_tasks, ok_handler))
            self.assertEqual(ctx_tasks.exception.location, "/login?next=tasks")

            # API access on ops host STILL returns 401 JSON (never HTML 302!)
            req_api = _make_request(
                path="/panel-session",
                headers={"X-Forwarded-Host": "ops.example.com", "X-Forwarded-Uri": "/android/task-api/role-catalog"},
            )
            resp_api = asyncio.run(self.wc.security(req_api, ok_handler))
            self.assertEqual(resp_api.status, 401)
            self.assertEqual(json.loads(resp_api.text)["code"], "unauthorized")
        finally:
            self.wc.OPS_HOSTS.clear()
            self.wc.OPS_HOSTS.update(orig_ops)

        # Bounded TTL env parsing clamps safely
        saved = os.environ.get("REMEMBER_SESSION_TTL_SECONDS")
        try:
            os.environ["REMEMBER_SESSION_TTL_SECONDS"] = "7776000"
            self.assertEqual(
                self.wc._parse_bounded_int_env("REMEMBER_SESSION_TTL_SECONDS", 30 * 86400, low=86400, high=90 * 86400),
                90 * 86400,
            )
            os.environ["REMEMBER_SESSION_TTL_SECONDS"] = "999999999"
            self.assertEqual(
                self.wc._parse_bounded_int_env("REMEMBER_SESSION_TTL_SECONDS", 30 * 86400, low=86400, high=90 * 86400),
                90 * 86400,
            )
            os.environ["REMEMBER_SESSION_TTL_SECONDS"] = "not-a-number"
            self.assertEqual(
                self.wc._parse_bounded_int_env("REMEMBER_SESSION_TTL_SECONDS", 30 * 86400, low=86400, high=90 * 86400),
                30 * 86400,
            )
        finally:
            if saved is None:
                os.environ.pop("REMEMBER_SESSION_TTL_SECONDS", None)
            else:
                os.environ["REMEMBER_SESSION_TTL_SECONDS"] = saved

    def test_scrypt_supports_upgraded_n65536_and_legacy_n16384(self):
        salt = secrets.token_bytes(16)
        maxmem = self.wc.compute_scrypt_maxmem(65536, 8, 1)
        digest = hashlib.scrypt(b"StrongPass#2026", salt=salt, n=65536, r=8, p=1, maxmem=maxmem, dklen=32)
        auth64k = {
            "username": "admin",
            "salt": salt.hex(),
            "password_hash": digest.hex(),
            "scrypt_n": 65536,
            "scrypt_r": 8,
            "scrypt_p": 1,
        }
        self.assertTrue(self.wc.verify_password_scrypt("StrongPass#2026", auth64k))
        self.assertFalse(self.wc.verify_password_scrypt("WrongPass#2026", auth64k))
        # Legacy default (no scrypt_n field -> 16384)
        self.assertTrue(self.wc.verify_password_scrypt("CorrectHorse99!", self.wc.AUTH))

    def test_handle_input_strict_validation_and_bounded_stdout_reader(self):
        class _BufWriter:
            def __init__(self):
                self.buf = bytearray()

            def write(self, data: bytes):
                self.buf.extend(data)

            async def drain(self):
                pass

        w = _BufWriter()
        asyncio.run(self.wc.handle_input({"type": "text", "text": "abc"}, w))
        self.assertTrue(w.buf.endswith(b"abc"))

        # Reject non-string text/paste (prevents coercing list/dict/int/None)
        for bad in (None, 12345, ["a"], {"a": 1}, True):
            with self.assertRaises(ValueError):
                asyncio.run(self.wc.handle_input({"type": "text", "text": bad}, w))
            with self.assertRaises(ValueError):
                asyncio.run(self.wc.handle_input({"type": "paste", "text": bad}, w))

        # Reject >4096 UTF-8 bytes
        with self.assertRaises(ValueError):
            asyncio.run(self.wc.handle_input({"type": "paste", "text": "中" * 2000}, w))

        # Reject bool for key/touch ints
        with self.assertRaises(ValueError):
            asyncio.run(self.wc.handle_input({"type": "key", "code": True}, w))

        # Bounded line reader never buffers unbounded non-newline lines
        class _FakeStream:
            def __init__(self, chunks):
                self._it = iter(chunks)

            async def read(self, n):
                try:
                    return next(self._it)
                except StopIteration:
                    return b""

        async def _collect():
            out = []
            async for ln in self.wc.read_bounded_lines(
                _FakeStream([b"x" * 5000, b"y" * 5000 + b"\nshort\n"]), max_line_bytes=64
            ):
                out.append(ln)
            return out

        lines = asyncio.run(_collect())
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(lines[0]), 64)
        self.assertEqual(lines[1], b"short")

    def test_stream_session_manager_preemption(self):
        async def _run():
            mgr = self.wc.StreamSessionManager()
            events = []

            class _WS:
                closed = False

                async def send_json(self, msg):
                    events.append(("send", msg["type"]))

                async def close(self):
                    self.closed = True
                    events.append(("close",))

            ws1 = _WS()
            g1, cancel1, done1 = await mgr.acquire(ws1)
            self.assertTrue(mgr.is_streaming)

            async def old_worker():
                await cancel1.wait()
                events.append(("teardown_start", g1))
                await asyncio.sleep(0.02)
                mgr.release(g1, done1)
                events.append(("teardown_done", g1))

            t = asyncio.create_task(old_worker())
            ws2 = _WS()
            g2, cancel2, done2 = await mgr.acquire(ws2)
            await t
            self.assertGreater(g2, g1)
            self.assertIn(("teardown_done", g1), events)
            mgr.release(g2, done2)
            self.assertFalse(mgr.is_streaming)

        asyncio.run(_run())

    def test_html_has_strict_csp_zero_inline_and_remember_unchecked(self):
        for name in ("index.html", "login.html"):
            html = repo_path("web-control", name).read_text(encoding="utf-8")
            self.assertNotIn("<style", html, f"{name} must not contain inline <style>")
            self.assertNotIn(" style=", html, f"{name} must not contain inline style=")
            self.assertIsNone(
                re.search(r"<script(?![^>]*\bsrc=)", html, re.IGNORECASE),
                f"{name} must not contain inline <script>",
            )
        login_html = repo_path("web-control", "login.html").read_text(encoding="utf-8")
        self.assertIn("30 天", login_html)
        self.assertNotIn('id="f-remember" name="remember" type="checkbox" checked', login_html)
        self.assertNotIn("unsafe-inline", self.wc._csp_header(False))
        self.assertNotIn("unsafe-inline", self.wc._csp_header(True))


if __name__ == "__main__":
    unittest.main()
