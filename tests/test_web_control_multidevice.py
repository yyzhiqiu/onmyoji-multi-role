"""Pure-Python (+ Node harness) unit tests for web-control multi-device discovery, routing, isolation & UI."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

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
    status = 500

    def __init__(self, location=None, text=""):
        super().__init__(text or location or "")
        self.location = location
        self.text = text


class _FakeHTTPFound(_FakeHTTPException):
    status = 302


class _FakeHTTPBadRequest(_FakeHTTPException):
    status = 400


class _FakeHTTPUnauthorized(_FakeHTTPException):
    status = 401


class _FakeHTTPForbidden(_FakeHTTPException):
    status = 403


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


class _FakeClientTimeout:
    def __init__(self, total=None):
        self.total = total


def _make_aiohttp_stub(client_session_cls=None):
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
        HTTPBadRequest=_FakeHTTPBadRequest,
        HTTPForbidden=_FakeHTTPForbidden,
        HTTPUnauthorized=_FakeHTTPUnauthorized,
        HTTPNotFound=_FakeHTTPNotFound,
        WebSocketResponse=object,
        run_app=lambda *a, **k: None,
    )
    ws_type = types.SimpleNamespace(TEXT=1, BINARY=2)
    ns = types.SimpleNamespace(
        web=web_ns,
        WSMsgType=ws_type,
        ClientTimeout=_FakeClientTimeout,
    )
    if client_session_cls is not None:
        ns.ClientSession = client_session_cls
    return ns


def _make_request(
    *,
    method="GET",
    path="/",
    remote="127.0.0.1",
    headers=None,
    cookies=None,
    query=None,
    json_body=None,
    can_read_body=True,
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
        query=dict(query or {}),
        json=_json,
        can_read_body=can_read_body,
        match_info=dict(match_info or {}),
    )


class TestWebControlMultiDevice(unittest.TestCase):
    _ENV_KEYS = (
        "WEB_AUTH_FILE",
        "STATE_DIR",
        "PUBLIC_ORIGIN",
        "WEB_CONTROL_SKIP_INIT",
        "LISTEN_HOST",
        "LISTEN_PORT",
        "EXITGATE_HUB_URL",
        "LOCAL_DEVICE_NAME",
        "DEVICE_ALIASES",
        "ANDROID_SERIAL",
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.auth_file = Path(self.tmp.name) / "web-auth.json"
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(b"MultiDevice#2027", salt=salt, n=16384, r=8, p=1, dklen=32)
        self.auth_file.write_text(
            json.dumps(
                {
                    "username": "admin",
                    "salt": salt.hex(),
                    "password_hash": digest.hex(),
                }
            ),
            encoding="utf-8",
        )
        self._saved_env = {k: os.environ.get(k) for k in self._ENV_KEYS}
        for k in ("LISTEN_HOST", "LISTEN_PORT", "EXITGATE_HUB_URL", "LOCAL_DEVICE_NAME", "DEVICE_ALIASES", "ANDROID_SERIAL"):
            os.environ.pop(k, None)
        os.environ["WEB_AUTH_FILE"] = str(self.auth_file)
        os.environ["STATE_DIR"] = str(self.state_dir)
        os.environ["PUBLIC_ORIGIN"] = "https://panel.example.com"
        os.environ["WEB_CONTROL_SKIP_INIT"] = "0"

        self.stub = _make_aiohttp_stub()
        self._ctx = isolated_modules({"aiohttp": self.stub}, clear_prefixes=("web_control_md",))
        self._ctx.__enter__()
        self.wc = load_module_from_path("web_control_md", repo_path("web-control", "app.py"))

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

    def _install_fake_hub(self, handler):
        calls = []

        class _FakeClientResp:
            def __init__(self, status: int, payload):
                self.status = status
                self._payload = payload

            async def json(self):
                if isinstance(self._payload, Exception):
                    raise self._payload
                return self._payload

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class _FakeClientSession:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def get(self, url):
                calls.append({"url": url, "timeout": getattr(self.kwargs.get("timeout"), "total", None)})
                res = handler(url)
                if isinstance(res, Exception):
                    raise res
                status, payload = res
                return _FakeClientResp(status, payload)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        self.stub.ClientSession = _FakeClientSession
        return calls

    def test_listen_host_port_and_env_defaults(self):
        self.assertEqual(self.wc.LISTEN_HOST, "0.0.0.0")
        self.assertEqual(self.wc.LISTEN_PORT, 8080)
        self.assertEqual(self.wc.EXITGATE_HUB_URL, "")
        self.assertEqual(self.wc.LOCAL_DEVICE_NAME, "云端云手机")

        # Custom env parsing & clamping
        os.environ["LISTEN_HOST"] = "127.0.0.1"
        os.environ["LISTEN_PORT"] = "18080"
        os.environ["LOCAL_DEVICE_NAME"] = "主控云机"
        os.environ["DEVICE_ALIASES"] = "android-xiaomi-m2007j17c=小米手机,badentry,foo=bar"
        os.environ["EXITGATE_HUB_URL"] = "http://127.0.0.1:18200/"
        with isolated_modules({"aiohttp": _make_aiohttp_stub()}, clear_prefixes=("web_control_md_cfg",)):
            mod = load_module_from_path("web_control_md_cfg", repo_path("web-control", "app.py"))
            try:
                self.assertEqual(mod.LISTEN_HOST, "127.0.0.1")
                self.assertEqual(mod.LISTEN_PORT, 18080)
                self.assertEqual(mod.LOCAL_DEVICE_NAME, "主控云机")
                self.assertEqual(mod.DEVICE_ALIASES, {"android-xiaomi-m2007j17c": "小米手机", "foo": "bar"})
                self.assertEqual(mod.EXITGATE_HUB_URL, "http://127.0.0.1:18200")
            finally:
                if mod.SESSIONS is not None:
                    mod.SESSIONS.close()

        # Out-of-bounds port clamps cleanly
        os.environ["LISTEN_PORT"] = "99999"
        self.assertEqual(self.wc._parse_bounded_int_env("LISTEN_PORT", 8080, low=1, high=65535), 65535)
        os.environ["LISTEN_PORT"] = "0"
        self.assertEqual(self.wc._parse_bounded_int_env("LISTEN_PORT", 8080, low=1, high=65535), 1)

        src = repo_path("web-control", "app.py").read_text(encoding="utf-8")
        self.assertIn("web.run_app(app, host=LISTEN_HOST, port=LISTEN_PORT", src)

    def test_list_available_devices_default_local_only_without_network(self):
        calls = self._install_fake_hub(lambda url: (_ for _ in ()).throw(AssertionError("Must not call hub")))
        devs = asyncio.run(self.wc.list_available_devices())
        self.assertEqual(calls, [])
        self.assertEqual(
            devs,
            [
                {
                    "id": "local",
                    "name": "云端云手机",
                    "serial": "android:5555",
                    "kind": "local",
                    "online": True,
                    "adb_ready": True,
                }
            ],
        )

    def test_list_available_devices_exitgate_discovery_loopback_filter_and_cache(self):
        hub_payload = {
            "devices": [
                {
                    "node_name": "phone-mi10",
                    "model": "Xiaomi M2007J17C",
                    "listen_addr": "127.0.0.1:15556",
                    "online": True,
                    "adb_ready": True,
                    "battery_pct": 100,
                    "battery_charging": False,
                    "screen_size": "1080x2400",
                    "rtt_ms": 171,
                },
                {
                    "node_name": "phone-fallback",
                    "model": "",
                    "listen_addr": "127.0.0.1:15557",
                    "online": False,
                    "adb_ready": False,
                    "battery_pct": 42,
                    "battery_charging": True,
                    "screen_size": "720x1600",
                    "rtt_ms": 0,
                },
                # Rejected non-loopback / invalid addresses / shadowing / injection
                {"node_name": "bad-any", "model": "Bad", "listen_addr": "0.0.0.0:15558", "online": True},
                {"node_name": "bad-lan", "model": "Bad", "listen_addr": "192.168.1.20:5555", "online": True},
                {"node_name": "bad-127-2", "model": "Bad", "listen_addr": "127.0.0.2:15558", "online": True},
                {"node_name": "bad-host", "model": "Bad", "listen_addr": "evil.example:5555", "online": True},
                {"node_name": "bad-port0", "model": "Bad", "listen_addr": "127.0.0.1:0", "online": True},
                {"node_name": "bad-port-hi", "model": "Bad", "listen_addr": "127.0.0.1:70000", "online": True},
                {"node_name": "bad-cmd", "model": "Bad", "listen_addr": "127.0.0.1:15559;id", "online": True},
                {"node_name": "local", "model": "Shadow", "listen_addr": "127.0.0.1:15560", "online": True},
                {"node_name": "../escape", "model": "BadId", "listen_addr": "127.0.0.1:15561", "online": True},
            ]
        }
        calls = self._install_fake_hub(lambda url: (200, hub_payload))
        self.wc.EXITGATE_HUB_URL = "http://127.0.0.1:18200"

        mono = {"t": 100.0}
        with patch.object(self.wc.time, "monotonic", side_effect=lambda: mono["t"]):
            devs = asyncio.run(self.wc.list_available_devices())
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["url"], "http://127.0.0.1:18200/api/overview?lite=1")
            self.assertEqual(calls[0]["timeout"], 2.0)

            self.assertEqual([d["id"] for d in devs], ["local", "phone-mi10", "phone-fallback"])
            self.assertEqual(
                devs[1],
                {
                    "id": "phone-mi10",
                    "name": "Xiaomi M2007J17C",
                    "serial": "127.0.0.1:15556",
                    "kind": "remote",
                    "online": True,
                    "adb_ready": True,
                    "battery_pct": 100,
                    "battery_charging": False,
                    "screen_size": "1080x2400",
                    "rtt_ms": 171,
                },
            )
            self.assertEqual(devs[2]["name"], "phone-fallback")
            self.assertFalse(devs[2]["online"])

            # Cached within 3s TTL
            mono["t"] = 102.5
            devs_cached = asyncio.run(self.wc.list_available_devices())
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(devs_cached), 3)

            # Refreshes after 3s TTL
            mono["t"] = 103.5
            asyncio.run(self.wc.list_available_devices())
            self.assertEqual(len(calls), 2)

            # Hub network failure is swallowed gracefully and still returns local device
            self._install_fake_hub(lambda url: OSError("connection refused"))
            mono["t"] = 108.0
            devs_err = asyncio.run(self.wc.list_available_devices())
            self.assertEqual([d["id"] for d in devs_err], ["local"])

    def test_resolve_device_serial_rejects_unknown_offline_and_injection(self):
        hub_payload = {
            "devices": [
                {
                    "node_name": "phone-1",
                    "model": "Pixel Test",
                    "listen_addr": "127.0.0.1:15556",
                    "online": True,
                    "adb_ready": True,
                    "battery_pct": 88,
                    "battery_charging": False,
                    "screen_size": "1080x2400",
                    "rtt_ms": 65,
                },
                {
                    "node_name": "phone-off",
                    "model": "Offline Phone",
                    "listen_addr": "127.0.0.1:15557",
                    "online": False,
                    "adb_ready": False,
                    "battery_pct": 12,
                    "battery_charging": False,
                    "screen_size": "1080x2400",
                    "rtt_ms": 0,
                },
            ]
        }
        self._install_fake_hub(lambda url: (200, hub_payload))
        self.wc.EXITGATE_HUB_URL = "http://127.0.0.1:18200"

        # Empty or "local" returns local descriptor
        d_empty = asyncio.run(self.wc.resolve_device_serial(_make_request(path="/api/status")))
        self.assertEqual(d_empty["id"], "local")
        self.assertEqual(d_empty["serial"], self.wc.SERIAL)
        self.assertEqual(d_empty["kind"], "local")

        d_local = asyncio.run(self.wc.resolve_device_serial(_make_request(path="/ws", query={"device": "local"})))
        self.assertEqual(d_local["id"], "local")

        # Valid online remote device from query or POST JSON body
        d_remote = asyncio.run(self.wc.resolve_device_serial(_make_request(path="/ws", query={"device": "phone-1"})))
        self.assertEqual(d_remote["id"], "phone-1")
        self.assertEqual(d_remote["serial"], "127.0.0.1:15556")
        self.assertEqual(d_remote["kind"], "remote")

        d_body = asyncio.run(
            self.wc.resolve_device_serial(
                _make_request(method="POST", path="/api/launch", json_body={"device": "phone-1"})
            )
        )
        self.assertEqual(d_body["serial"], "127.0.0.1:15556")

        # Reject arbitrary raw serials & shell/path injections -> HTTP 400
        for bad_id in (
            "127.0.0.1:15556",
            "10.0.0.1:5555",
            "phone-1;id",
            "phone-1 && whoami",
            "../etc/passwd",
            "phone-1\nnewline",
            "-s evil",
        ):
            with self.assertRaises(_FakeHTTPBadRequest):
                asyncio.run(self.wc.resolve_device_serial(_make_request(path="/ws", query={"device": bad_id})))

        # Reject non-string JSON body device field -> HTTP 400
        with self.assertRaises(_FakeHTTPBadRequest):
            asyncio.run(
                self.wc.resolve_device_serial(
                    _make_request(method="POST", path="/api/launch", json_body={"device": ["phone-1"]})
                )
            )

        # Reject unknown device ID -> HTTP 404
        with self.assertRaises(_FakeHTTPNotFound):
            asyncio.run(self.wc.resolve_device_serial(_make_request(path="/ws", query={"device": "unknown-node"})))

        # Reject offline remote device -> HTTP 400
        with self.assertRaises(_FakeHTTPBadRequest):
            asyncio.run(self.wc.resolve_device_serial(_make_request(path="/ws", query={"device": "phone-off"})))

    def test_get_devices_route_authentication_and_payload(self):
        routes = {(m, p) for m, p, _ in self.wc.app.router.routes}
        self.assertIn(("GET", "/devices"), routes)
        self.assertIn(("GET", "/api/devices"), routes)
        self.assertIn(("GET", "/android/devices"), routes)

        # Unauthenticated GET /devices returns 401 JSON
        unauth_req = _make_request(method="GET", path="/devices")
        unauth_resp = asyncio.run(self.wc.security(unauth_req, self.wc.devices))
        self.assertEqual(unauth_resp.status, 401)
        self.assertEqual(json.loads(unauth_resp.text)["code"], "unauthorized")

        # Authenticated GET /devices returns local + ExitGate devices
        self._install_fake_hub(
            lambda url: (
                200,
                {
                    "devices": [
                        {
                            "node_name": "phone-1",
                            "model": "Xiaomi M2007J17C",
                            "listen_addr": "127.0.0.1:15556",
                            "online": True,
                            "adb_ready": True,
                            "battery_pct": 95,
                            "battery_charging": False,
                            "screen_size": "1080x2400",
                            "rtt_ms": 120,
                        }
                    ]
                },
            )
        )
        self.wc.EXITGATE_HUB_URL = "http://127.0.0.1:18200"
        tok = self.wc.SESSIONS.create("admin", ttl=3600)
        auth_req = _make_request(method="GET", path="/devices", cookies={self.wc.COOKIE: tok})
        resp = asyncio.run(self.wc.security(auth_req, self.wc.devices))
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        body = json.loads(resp.text)
        self.assertEqual(body["default"], "local")
        self.assertEqual([d["id"] for d in body["devices"]], ["local", "phone-1"])

    def test_per_device_stream_manager_isolation_and_logout_revocation(self):
        async def _run():
            events = []

            class _WS:
                def __init__(self, label):
                    self.label = label
                    self.closed = False

                async def send_json(self, msg):
                    events.append((self.label, "send", msg["type"]))

                async def close(self):
                    self.closed = True
                    events.append((self.label, "close"))

            local_mgr = self.wc.get_stream_manager("local")
            phone_mgr = self.wc.get_stream_manager("phone-1")
            self.assertIs(local_mgr, self.wc.STREAM_MANAGER)
            self.assertIsNot(local_mgr, phone_mgr)
            self.assertIs(self.wc.stream_managers["phone-1"], phone_mgr)

            tok = self.wc.SESSIONS.create("admin", ttl=3600)
            tok_hash = self.wc.SessionStore._hash_token(tok)

            ws_local = _WS("local")
            g_l, cancel_l, done_l = await local_mgr.acquire(ws_local, token_hash=tok_hash)

            ws_p1 = _WS("phone-1-a")
            g_p1, cancel_p1, done_p1 = await phone_mgr.acquire(ws_p1, token_hash=tok_hash)

            # Streaming phone-1 MUST NOT preempt local!
            self.assertTrue(local_mgr.is_streaming)
            self.assertTrue(phone_mgr.is_streaming)
            self.assertFalse(cancel_l.is_set())
            self.assertFalse(ws_local.closed)

            # Preempting phone-1 with a second viewer MUST NOT affect local!
            async def teardown_p1():
                await cancel_p1.wait()
                phone_mgr.release(g_p1, done_p1)

            t_p1 = asyncio.create_task(teardown_p1())
            ws_p2 = _WS("phone-1-b")
            g_p2, cancel_p2, done_p2 = await phone_mgr.acquire(ws_p2, token_hash=tok_hash)
            await t_p1
            self.assertTrue(ws_p1.closed)
            self.assertFalse(ws_local.closed)
            self.assertFalse(cancel_l.is_set())

            # Logout revokes active streams on BOTH local AND phone-1!
            async def teardown_both():
                await asyncio.gather(cancel_l.wait(), cancel_p2.wait())
                local_mgr.release(g_l, done_l)
                phone_mgr.release(g_p2, done_p2)

            t_both = asyncio.create_task(teardown_both())
            req_logout = _make_request(
                method="POST",
                path="/logout",
                headers={"Origin": "https://panel.example.com"},
                cookies={self.wc.COOKIE: tok},
            )
            resp = await self.wc.logout(req_logout)
            await t_both
            self.assertEqual(resp.status, 200)
            self.assertTrue(ws_local.closed)
            self.assertTrue(ws_p2.closed)
            self.assertFalse(local_mgr.is_streaming)
            self.assertFalse(phone_mgr.is_streaming)

        asyncio.run(_run())

    def test_per_device_status_launch_adb_defaults_and_scrcpy_profiles(self):
        self._install_fake_hub(
            lambda url: (
                200,
                {
                    "devices": [
                        {
                            "node_name": "phone-1",
                            "model": "Xiaomi M2007J17C",
                            "listen_addr": "127.0.0.1:15556",
                            "online": True,
                            "adb_ready": True,
                            "battery_pct": 100,
                            "battery_charging": False,
                            "screen_size": "1080x2400",
                            "rtt_ms": 171,
                        }
                    ]
                },
            )
        )
        self.wc.EXITGATE_HUB_URL = "http://127.0.0.1:18200"

        adb_calls = []

        async def fake_adb(*args, timeout=20):
            adb_calls.append(args)
            if "get-state" in args:
                return "device"
            if "sys.boot_completed" in args:
                return "1"
            if "stat" in args:
                return str(self.wc.SCRCPY_JAR.stat().st_size)
            return ""

        with patch.object(self.wc, "adb", side_effect=fake_adb):
            # Default no-arg connect_device() & ensure_scrcpy_jar() still target SERIAL
            asyncio.run(self.wc.connect_device())
            asyncio.run(self.wc.ensure_scrcpy_jar())
            self.assertIn(("connect", self.wc.SERIAL), adb_calls)
            self.assertTrue(any(a[:2] == ("-s", self.wc.SERIAL) and "stat" in a for a in adb_calls))

            # Explicit serial connect_device & ensure_scrcpy_jar target remote serial
            adb_calls.clear()
            asyncio.run(self.wc.connect_device("127.0.0.1:15556"))
            asyncio.run(self.wc.ensure_scrcpy_jar("127.0.0.1:15556"))
            self.assertIn(("connect", "127.0.0.1:15556"), adb_calls)
            self.assertTrue(any(a[:2] == ("-s", "127.0.0.1:15556") and "stat" in a for a in adb_calls))

            # Per-device status isolation
            adb_calls.clear()
            r_local = asyncio.run(self.wc.status(_make_request(path="/api/status")))
            r_remote = asyncio.run(self.wc.status(_make_request(path="/api/status", query={"device": "phone-1"})))
            self.assertEqual(r_local.status, 200)
            self.assertEqual(r_remote.status, 200)
            j_local = json.loads(r_local.text)
            j_remote = json.loads(r_remote.text)
            self.assertEqual((j_local["device"], j_local["width"], j_local["height"]), ("local", 1280, 720))
            self.assertEqual((j_remote["device"], j_remote["width"], j_remote["height"]), ("phone-1", 1080, 2400))

            # Unknown device on /status, /launch, /ws returns 404 JSON cleanly
            r_bad_status = asyncio.run(self.wc.status(_make_request(path="/api/status", query={"device": "ghost"})))
            r_bad_launch = asyncio.run(
                self.wc.launch(_make_request(method="POST", path="/api/launch", query={"device": "ghost"}))
            )
            r_bad_ws = asyncio.run(self.wc.stream(_make_request(path="/ws", query={"device": "ghost"})))
            self.assertEqual(r_bad_status.status, 404)
            self.assertEqual(r_bad_launch.status, 404)
            self.assertEqual(r_bad_ws.status, 404)

            # Per-device launch uses target serial & independent cooldowns
            adb_calls.clear()
            l_local = asyncio.run(self.wc.launch(_make_request(method="POST", path="/api/launch")))
            l_remote = asyncio.run(
                self.wc.launch(_make_request(method="POST", path="/api/launch", query={"device": "phone-1"}))
            )
            self.assertEqual(l_local.status, 200)
            self.assertEqual(l_remote.status, 200)
            self.assertTrue(any(a[:2] == ("-s", self.wc.SERIAL) and "am" in a for a in adb_calls))
            self.assertTrue(any(a[:2] == ("-s", "127.0.0.1:15556") and "am" in a for a in adb_calls))
            # Immediate second launch on phone-1 hits cooldown (429)
            l_remote_again = asyncio.run(
                self.wc.launch(_make_request(method="POST", path="/api/launch", query={"device": "phone-1"}))
            )
            self.assertEqual(l_remote_again.status, 429)

            # Per-device stop_game uses am force-stop com.netease.onmyoji & independent cooldowns
            r_bad_stop = asyncio.run(
                self.wc.stop_game(_make_request(method="POST", path="/api/stop", query={"device": "ghost"}))
            )
            self.assertEqual(r_bad_stop.status, 404)

            adb_calls.clear()
            st_local = asyncio.run(self.wc.stop_game(_make_request(method="POST", path="/api/stop")))
            st_remote = asyncio.run(
                self.wc.stop_game(_make_request(method="POST", path="/api/stop", query={"device": "phone-1"}))
            )
            self.assertEqual(st_local.status, 200)
            self.assertEqual(st_remote.status, 200)
            self.assertEqual(json.loads(st_remote.text)["package"], "com.netease.onmyoji")
            self.assertTrue(
                any(a[:2] == ("-s", self.wc.SERIAL) and a[2:6] == ("shell", "am", "force-stop", "com.netease.onmyoji") for a in adb_calls)
            )
            self.assertTrue(
                any(a[:2] == ("-s", "127.0.0.1:15556") and a[2:6] == ("shell", "am", "force-stop", "com.netease.onmyoji") for a in adb_calls)
            )
            st_remote_again = asyncio.run(
                self.wc.stop_game(_make_request(method="POST", path="/api/stop", query={"device": "phone-1"}))
            )
            self.assertEqual(st_remote_again.status, 429)

            # Routes /stop, /api/stop, /wake, /api/wake are registered and unauthenticated POST returns 401 JSON
            app_obj = self.wc.create_app()
            post_paths = {p for m, p, _ in app_obj.router.routes if m == "POST"}
            self.assertIn("/stop", post_paths)
            self.assertIn("/api/stop", post_paths)
            self.assertIn("/wake", post_paths)
            self.assertIn("/api/wake", post_paths)
            unauth_stop = asyncio.run(
                self.wc.security(
                    _make_request(
                        method="POST",
                        path="/stop",
                        headers={"Origin": "https://panel.example.com"},
                    ),
                    self.wc.stop_game,
                )
            )
            self.assertEqual(unauth_stop.status, 401)
            unauth_wake = asyncio.run(
                self.wc.security(
                    _make_request(
                        method="POST",
                        path="/wake",
                        headers={"Origin": "https://panel.example.com"},
                    ),
                    self.wc.wake_device,
                )
            )
            self.assertEqual(unauth_wake.status, 401)

            adb_calls.clear()
            wk_remote = asyncio.run(
                self.wc.wake_device(_make_request(method="POST", path="/api/wake", query={"device": "phone-1"}))
            )
            self.assertEqual(wk_remote.status, 200)
            self.assertTrue(any(a[:2] == ("-s", "127.0.0.1:15556") and "dismiss-keyguard" in " ".join(a) for a in adb_calls))
            wk_again = asyncio.run(
                self.wc.wake_device(_make_request(method="POST", path="/api/wake", query={"device": "phone-1"}))
            )
            self.assertEqual(wk_again.status, 429)

        # scrcpy-server.jar command profiles for local vs remote (+ fallback without codec_options)
        local_cmd = self.wc.build_scrcpy_command("android:5555", "01020304", kind="local")
        remote_cmd = self.wc.build_scrcpy_command("127.0.0.1:15556", "05060708", kind="remote")
        fallback_cmd = self.wc.build_scrcpy_command(
            "127.0.0.1:15556", "090a0b0c", kind="remote", include_codec_options=False
        )
        self.assertIn("video_codec_options=profile=1,level=4096", local_cmd)
        self.assertNotIn("video_codec_options=profile=1", local_cmd)
        self.assertIn("video_bit_rate=1500000", local_cmd)
        self.assertIn("max_fps=15", local_cmd)
        self.assertIn("stay_awake=true", local_cmd)
        self.assertNotIn("power_off_on_close=false", local_cmd)

        self.assertEqual(remote_cmd[:3], ["adb", "-s", "127.0.0.1:15556"])
        self.assertIn("video_codec_options=profile=1,level=4096", remote_cmd)
        self.assertIn("video_bit_rate=800000", remote_cmd)
        self.assertIn("max_fps=12", remote_cmd)
        self.assertIn("power_off_on_close=false", remote_cmd)
        self.assertIn("stay_awake=true", remote_cmd)

        self.assertFalse(any(a.startswith("video_codec_options=") for a in fallback_cmd))
        self.assertIn("video_codec=h264", fallback_cmd)

        # Virtual game display targeting via display_id & dumpsys parser
        vd_cmd = self.wc.build_scrcpy_command("127.0.0.1:15556", "090a0b0c", kind="remote", display_id=5)
        self.assertIn("display_id=5", vd_cmd)
        self.assertNotIn("display_id=", " ".join(local_cmd))

        sample_dumpsys = (
            '    mBaseDisplayInfo=DisplayInfo{"cloudphone-game", displayId 7, FLAG_PRESENTATION, real 1280 x 720}\n'
        )
        self.assertEqual(self.wc.parse_virtual_game_display_id(sample_dumpsys), 7)
        self.assertIsNone(self.wc.parse_virtual_game_display_id('DisplayInfo{"内置屏幕", displayId 0}'))

    def test_index_html_strict_csp_unique_ids_and_device_select(self):
        html = repo_path("web-control", "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<style", html.lower())
        self.assertNotIn(" style=", html.lower())
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html, re.IGNORECASE))
        self.assertIsNone(re.search(r"\bon[a-z]+\s*=", html, re.IGNORECASE))

        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)), f"Duplicate DOM IDs found: {ids}")
        self.assertIn('id="deviceSelect"', html)
        self.assertIn('class="device-select"', html)
        self.assertIn('aria-label="切换设备"', html)
        self.assertIn('id="deviceTabs"', html)
        self.assertIn('id="displaySwitch"', html)
        self.assertIn('id="stopGame"', html)
        self.assertIn('id="confirmStopWrap"', html)
        self.assertIn("hidden", html)

    def test_control_js_syntax_and_multidevice_frontend_behavior(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required for JS syntax and multi-device harness checks")
        control_js = repo_path("web-control", "static", "control.js")

        # 1) node --check
        chk = subprocess.run([node_bin, "--check", str(control_js)], text=True, capture_output=True, check=False)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

        # 2) Behavioral VM harness for multi-device UI, query param, switcher, launch/status routing & postMessage
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');

async function runScenario({ initialHref, deviceResponses }) {
  let nowMs = 0;
  let nextTimerId = 1;
  const timers = new Map();
  function setTimeoutFake(fn, delay) {
    const id = nextTimerId++;
    timers.set(id, { fn, at: nowMs + (Number(delay) || 0) });
    return id;
  }
  function clearTimeoutFake(id) {
    timers.delete(id);
  }
  async function flushMicrotasks() {
    for (let i = 0; i < 8; i++) {
      await Promise.resolve();
    }
  }
  async function advanceTimers(ms) {
    const target = nowMs + ms;
    while (true) {
      let earliest = null;
      for (const [id, entry] of timers.entries()) {
        if (entry.at <= target && (!earliest || entry.at < earliest.at)) {
          earliest = { id, ...entry };
        }
      }
      if (!earliest) break;
      timers.delete(earliest.id);
      nowMs = earliest.at;
      earliest.fn();
      await flushMicrotasks();
    }
    nowMs = target;
  }

  function makeEl(id, extra = {}) {
    const listeners = {};
    const classes = new Set();
    return Object.assign({
      id,
      value: '',
      type: 'password',
      checked: false,
      disabled: false,
      hidden: false,
      textContent: '',
      className: '',
      style: {},
      width: 1280,
      height: 720,
      children: [],
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
      },
      replaceChildren(...nodes) {
        const flat = [];
        for (const n of nodes) {
          if (n && n._isFragment) flat.push(...n.children);
          else flat.push(n);
        }
        this.children = flat;
      },
      addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
      dispatch: (ev, obj = {}) => {
        const e = Object.assign({ preventDefault() {}, target: null }, obj);
        if (!e.target) e.target = elements['#' + id] || null;
        for (const fn of (listeners[ev] || [])) fn(e);
        return e;
      },
      click() { this.dispatch('click'); },
      focus() {},
      setPointerCapture() {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 1280, height: 720 }),
      getContext: () => ({ drawImage() {} }),
    }, extra);
  }

  const elements = {
    '#screen': makeEl('screen'),
    '#status': makeEl('status'),
    '#status .txt': makeEl('status_txt'),
    '#deviceSelect': makeEl('deviceSelect', { hidden: true }),
    '#deviceTabs': makeEl('deviceTabs', { hidden: true }),
    '#deviceMeta': makeEl('deviceMeta'),
    '#displaySwitch': makeEl('displaySwitch', { hidden: true }),
    '#displayModeGame': makeEl('displayModeGame'),
    '#displayModeMain': makeEl('displayModeMain'),
    '#toast': makeEl('toast'),
    '#connBtn': makeEl('connBtn'),
    '#placeholder': makeEl('placeholder'),
    '#placeholderText': makeEl('placeholderText'),
    '#stage': makeEl('stage'),
    '#back': makeEl('back'),
    '#home': makeEl('home'),
    '#wakeBtn': makeEl('wakeBtn', { hidden: true }),
    '#full': makeEl('full'),
    '#launch': makeEl('launch'),
    '#stopGame': makeEl('stopGame'),
    '#confirmStopWrap': makeEl('confirmStopWrap'),
    '#confirmStopBackdrop': makeEl('confirmStopBackdrop'),
    '#confirmStopDesc': makeEl('confirmStopDesc'),
    '#cancelStop': makeEl('cancelStop'),
    '#confirmStop': makeEl('confirmStop'),
    '#text': makeEl('text'),
    '#inputText': makeEl('inputText'),
    '#textWrap': makeEl('textWrap'),
    '#cancelText': makeEl('cancelText'),
    '#textBackdrop': makeEl('textBackdrop'),
    '#showText': makeEl('showText'),
    '#sendText': makeEl('sendText'),
    '#pasteText': makeEl('pasteText'),
    'main': makeEl('main'),
  };

  const winListeners = {};
  const docListeners = {};
  const sockets = [];
  const fetchCalls = [];
  let deviceCallIdx = 0;

  class FakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    constructor(url) {
      this.url = url;
      this.readyState = FakeWebSocket.OPEN;
      this.sent = [];
      this.closedCount = 0;
      sockets.push(this);
    }
    send(data) { this.sent.push(data); }
    close() {
      this.readyState = FakeWebSocket.CLOSED;
      this.closedCount += 1;
    }
  }

  class FakeVideoDecoder {
    constructor(opts) { this.opts = opts; this.state = 'unconfigured'; this.decodeQueueSize = 0; }
    configure() { this.state = 'configured'; }
    close() { this.state = 'closed'; }
    reset() { this.state = 'unconfigured'; }
    decode() {}
  }

  const parsedUrl = new URL(initialHref);
  const locationObj = {
    pathname: parsedUrl.pathname,
    href: parsedUrl.href,
    origin: parsedUrl.origin,
    search: parsedUrl.search,
  };

  const docClasses = new Set();
  const documentObj = {
    hidden: false,
    fullscreenElement: null,
    documentElement: {
      classList: {
        add: (c) => docClasses.add(c),
        contains: (c) => docClasses.has(c),
      },
    },
    createDocumentFragment: () => ({
      _isFragment: true,
      children: [],
      appendChild(node) { this.children.push(node); },
    }),
    createElement: (tag) => ({ tag, value: '', textContent: '', disabled: false }),
    querySelector: (sel) => elements[sel] || null,
    addEventListener: (ev, fn) => { (docListeners[ev] ||= []).push(fn); },
    dispatch: (ev) => { for (const fn of (docListeners[ev] || [])) fn({}); },
  };

  const windowObj = {
    location: locationObj,
    VideoDecoder: FakeVideoDecoder,
    addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); },
    dispatch: (ev, payload = {}) => { for (const fn of (winListeners[ev] || [])) fn(payload); },
  };
  windowObj.top = windowObj;

  const sandbox = {
    window: windowObj,
    parent: windowObj,
    document: documentObj,
    location: locationObj,
    URL,
    TextEncoder,
    Uint8Array,
    DataView,
    WebSocket: FakeWebSocket,
    VideoDecoder: FakeVideoDecoder,
    EncodedVideoChunk: class {},
    ResizeObserver: class { observe() {} },
    fetch: async (url, opts) => {
      fetchCalls.push({ url, method: (opts && opts.method) || 'GET' });
      if (url === 'devices') {
        const idx = Math.min(deviceCallIdx++, deviceResponses.length - 1);
        return { status: 200, ok: true, json: async () => deviceResponses[idx] };
      }
      return { status: 200, ok: true, json: async () => ({ ok: true }) };
    },
    setTimeout: setTimeoutFake,
    clearTimeout: clearTimeoutFake,
    console,
  };

  vm.runInNewContext(code, sandbox);
  await flushMicrotasks();
  return { elements, sockets, fetchCalls, windowObj, documentObj, advanceTimers, flushMicrotasks };
}

(async () => {
  // Scenario A: Multi-device discovery, selector labels, switching, launch/status query params, postMessage & 20s poll
  const multiPayload = {
    default: 'local',
    devices: [
      { id: 'local', name: '云端云手机', kind: 'local', online: true, adb_ready: true },
      {
        id: 'phone-mi10',
        name: 'Xiaomi M2007J17C',
        kind: 'remote',
        online: true,
        adb_ready: true,
        battery_pct: 100,
        battery_charging: false,
        rtt_ms: 171,
      },
    ],
  };

  const s1 = await runScenario({
    initialHref: 'https://panel.example.com/android/?device=phone-mi10',
    deviceResponses: [multiPayload],
  });

  // Initial ?device=phone-mi10 connects directly to ws?device=phone-mi10
  assert.strictEqual(s1.sockets.length, 1);
  assert.strictEqual(s1.sockets[0].url, 'wss://panel.example.com/android/ws?device=phone-mi10');

  // #deviceSelect is unhidden with crisp Chinese labels
  const sel = s1.elements['#deviceSelect'];
  assert.strictEqual(sel.hidden, false, 'Selector must unhide when devices.length > 1');
  assert.strictEqual(sel.value, 'phone-mi10');
  assert.strictEqual(sel.children.length, 2);
  assert.strictEqual(sel.children[0].textContent, '云端云手机');
  assert.strictEqual(sel.children[1].textContent, 'Xiaomi M2007J17C · 100% · 171ms');

  // Clicking #launch while on remote appends ?device=phone-mi10
  s1.elements['#launch'].click();
  await s1.flushMicrotasks();
  assert.ok(
    s1.fetchCalls.some((c) => c.url === 'api/launch?device=phone-mi10' && c.method === 'POST'),
    'Expected POST api/launch?device=phone-mi10'
  );

  // Clicking #stopGame opens confirmation sheet WITHOUT firing api/stop yet; confirming fires POST api/stop?device=phone-mi10
  assert.strictEqual(s1.elements['#confirmStopWrap'].classList.contains('open'), false);
  s1.elements['#stopGame'].click();
  assert.strictEqual(s1.elements['#confirmStopWrap'].classList.contains('open'), true);
  assert.ok(!s1.fetchCalls.some((c) => c.url.startsWith('api/stop')), 'Stop must wait for confirmation');
  s1.elements['#cancelStop'].click();
  assert.strictEqual(s1.elements['#confirmStopWrap'].classList.contains('open'), false);
  s1.elements['#stopGame'].click();
  s1.elements['#confirmStop'].click();
  await s1.flushMicrotasks();
  assert.strictEqual(s1.elements['#confirmStopWrap'].classList.contains('open'), false);
  assert.ok(
    s1.fetchCalls.some((c) => c.url === 'api/stop?device=phone-mi10' && c.method === 'POST'),
    'Expected POST api/stop?device=phone-mi10 after confirm'
  );

  // Segmented display switcher & wake button on remote
  assert.strictEqual(s1.elements['#displaySwitch'].hidden, false);
  assert.strictEqual(s1.elements['#wakeBtn'].hidden, false);
  s1.elements['#wakeBtn'].click();
  await s1.flushMicrotasks();
  assert.ok(
    s1.fetchCalls.some((c) => c.url === 'api/wake?device=phone-mi10' && c.method === 'POST'),
    'Expected POST api/wake?device=phone-mi10'
  );
  s1.elements['#displayModeMain'].click();
  assert.strictEqual(s1.sockets[s1.sockets.length - 1].url, 'wss://panel.example.com/android/ws?device=phone-mi10&display=main');
  s1.elements['#displayModeGame'].click();
  assert.strictEqual(s1.sockets[s1.sockets.length - 1].url, 'wss://panel.example.com/android/ws?device=phone-mi10');

  // Changing #deviceSelect to 'local' closes old WS and reconnects to /ws (no ?device) and hides #displaySwitch + #wakeBtn
  const prevSocketCount = s1.sockets.length;
  sel.value = 'local';
  sel.dispatch('change', { target: sel });
  assert.strictEqual(s1.sockets[prevSocketCount - 1].closedCount, 1);
  assert.strictEqual(s1.sockets.length, prevSocketCount + 1);
  assert.strictEqual(s1.sockets[s1.sockets.length - 1].url, 'wss://panel.example.com/android/ws');
  assert.strictEqual(s1.elements['#displaySwitch'].hidden, true);
  assert.strictEqual(s1.elements['#wakeBtn'].hidden, true);

  // Launch on local uses plain api/launch
  s1.elements['#launch'].click();
  await s1.flushMicrotasks();
  assert.ok(
    s1.fetchCalls.some((c) => c.url === 'api/launch' && c.method === 'POST'),
    'Expected plain POST api/launch for local'
  );

  // Foreign-origin ops-select-device MUST be ignored
  const beforeForeign = s1.sockets.length;
  s1.windowObj.dispatch('message', {
    origin: 'https://evil.example',
    data: { type: 'ops-select-device', deviceId: 'phone-mi10' },
  });
  assert.strictEqual(s1.sockets.length, beforeForeign, 'Foreign-origin ops-select-device must be ignored');

  // Same-origin ops-select-device switches device and reconnects immediately
  s1.windowObj.dispatch('message', {
    origin: 'https://panel.example.com',
    data: { type: 'ops-select-device', deviceId: 'phone-mi10' },
  });
  await s1.flushMicrotasks();
  assert.strictEqual(s1.sockets[beforeForeign - 1].closedCount, 1);
  assert.strictEqual(s1.sockets.length, beforeForeign + 1);
  const lastSock = s1.sockets[s1.sockets.length - 1];
  assert.strictEqual(lastSock.url, 'wss://panel.example.com/android/ws?device=phone-mi10');

  // Disconnect on remote checks api/status?device=phone-mi10
  lastSock.readyState = 3;
  if (lastSock.onclose) lastSock.onclose();
  await s1.flushMicrotasks();
  assert.ok(
    s1.fetchCalls.some((c) => c.url === 'api/status?device=phone-mi10'),
    'Expected checkAuthAfterDisconnect to pass ?device=phone-mi10'
  );

  // 20s periodic poll fetches 'devices' while visible, and pauses while hidden
  const countBeforePoll = s1.fetchCalls.filter((c) => c.url === 'devices').length;
  await s1.advanceTimers(20000);
  const countAfterPoll = s1.fetchCalls.filter((c) => c.url === 'devices').length;
  assert.strictEqual(countAfterPoll, countBeforePoll + 1, 'Expected 20s devices poll when visible');

  s1.documentObj.hidden = true;
  s1.documentObj.dispatch('visibilitychange');
  await s1.advanceTimers(45000);
  assert.strictEqual(
    s1.fetchCalls.filter((c) => c.url === 'devices').length,
    countAfterPoll,
    'Devices poll must stop when page is hidden'
  );

  // Scenario B: Single local device keeps #deviceSelect hidden
  const s2 = await runScenario({
    initialHref: 'https://panel.example.com/android/',
    deviceResponses: [
      { default: 'local', devices: [{ id: 'local', name: '云端云手机', kind: 'local', online: true }] },
    ],
  });
  assert.strictEqual(s2.elements['#deviceSelect'].hidden, true, 'Selector must stay hidden with only 1 device');
  assert.strictEqual(s2.sockets[0].url, 'wss://panel.example.com/android/ws');

  console.log('MULTIDEVICE_JS_HARNESS_OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", harness, str(control_js)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"control.js multi-device harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("MULTIDEVICE_JS_HARNESS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
