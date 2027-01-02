"""Pure-Python unit tests for Track 1 P0 backend reliability, OCR supervision, security & maintenance.

Zero external dependencies (no numpy, cv2, zerorpc, loguru, or network required).
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import smtplib
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path

PID_A = "r0000000000000000000000a1"
PID_B = "r0000000000000000000000b2"
PID_C = "r0000000000000000000000c3"


def _stub_mod(name: str, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _logger_stub(sink: list | None = None):
    def _rec(level):
        def _fn(*args, **kwargs):
            if sink is not None:
                sink.append((level, " ".join(str(a) for a in args)))
        return _fn

    return types.SimpleNamespace(
        info=_rec("INFO"),
        warning=_rec("WARNING"),
        warn=_rec("WARNING"),
        error=_rec("ERROR"),
        critical=_rec("CRITICAL"),
        exception=_rec("EXCEPTION"),
        debug=_rec("DEBUG"),
    )


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _db_ctx_factory(db_path: Path, *, timeout: float = 5.0):
    @contextmanager
    def _db():
        conn = sqlite3.connect(db_path, timeout=timeout)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    return _db


def _init_full_schema(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS acct(id TEXT PRIMARY KEY, login TEXT, label TEXT, present INTEGER);
        CREATE TABLE IF NOT EXISTS role(a TEXT, zone TEXT, name TEXT, uid TEXT, present INTEGER);
        CREATE TABLE IF NOT EXISTS role_preferences(
            a TEXT, zone TEXT, manual_name TEXT, ocr_at_edit TEXT, archived_at INTEGER DEFAULT 0,
            PRIMARY KEY(a, zone)
        );
        CREATE TABLE IF NOT EXISTS workspace(
            id TEXT PRIMARY KEY, account TEXT, zone TEXT,
            enabled INTEGER, running TEXT, due TEXT, problem TEXT
        );
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS history(
            task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS schedule_events(
            id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL,
            task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS role_notices(
            id INTEGER PRIMARY KEY, pid TEXT NOT NULL, task TEXT NOT NULL, at INTEGER NOT NULL,
            kind TEXT NOT NULL DEFAULT 'skipped', reason TEXT NOT NULL,
            next_run TEXT NOT NULL DEFAULT '', has_screenshot INTEGER NOT NULL DEFAULT 0,
            acked INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    conn.commit()
    conn.close()


class TestFix1SqliteSelfDeadlock(unittest.TestCase):
    def test_safe_notify_alert_never_called_inside_database_with_block(self):
        src = (REPO_ROOT / "module" / "role_dispatcher.py").read_text(encoding="utf-8")
        tree = ast.parse(src, filename="module/role_dispatcher.py")

        def _is_database_with(node: ast.With) -> bool:
            for item in node.items:
                expr = item.context_expr
                if isinstance(expr, ast.Call):
                    if isinstance(expr.func, ast.Name) and expr.func.id == "database":
                        return True
                    if isinstance(expr.func, ast.Attribute) and expr.func.attr == "database":
                        return True
            return False

        violations = []

        def _walk(node, in_db_with: bool = False):
            if isinstance(node, ast.With):
                nested = in_db_with or _is_database_with(node)
                for child in ast.iter_child_nodes(node):
                    _walk(child, nested)
                return
            if in_db_with and isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id == "_safe_notify_alert":
                    violations.append(node.lineno)
            for child in ast.iter_child_nodes(node):
                _walk(child, in_db_with)

        _walk(tree, False)
        self.assertEqual(
            violations,
            [],
            f"_safe_notify_alert must never run inside `with database() as db:` (lines {violations})",
        )

    def test_serve_crash_notify_can_write_sqlite_without_deadlock(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "accounts.sqlite"
            _init_full_schema(db_path)
            with closing(sqlite3.connect(db_path)) as c:
                c.execute("INSERT INTO acct VALUES('acct_a','login_a','AccA',1)")
                c.execute("INSERT INTO role VALUES('acct_a','ZoneA','RoleAlpha','1001',1)")
                c.execute("INSERT INTO workspace VALUES(?,'acct_a','ZoneA',1,'','','')", (PID_A,))
                c.execute(
                    "INSERT INTO history(task, due, a, zone, status) VALUES('AreaBoss','2027-01-02 10:00:00','acct_a','ZoneA','待核对')"
                )
                c.commit()

            # Simulate the exact sequence in serve()'s crash handler:
            # write transaction closes BEFORE _safe_notify_alert opens a second connection with 50ms timeout.
            db_ctx = _db_ctx_factory(db_path, timeout=0.05)
            notify_calls = []

            def fake_notify(event_kind, **kwargs):
                # Attempt immediate write on a second SQLite connection -> raises OperationalError if deadlocked!
                with db_ctx() as db2:
                    db2.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('notify_sent:probe','1')")
                notify_calls.append((event_kind, kwargs))

            src = (REPO_ROOT / "module" / "role_dispatcher.py").read_text(encoding="utf-8")
            self.assertIn("crash_notify_args = None", src)
            self.assertIn("if crash_notify_args is not None:", src)

            with db_ctx() as db:
                db.execute(
                    "UPDATE history SET status=? WHERE task=? AND due=? AND a=? AND zone=? AND status='待核对'",
                    ("已跳过：boom", "AreaBoss", "2027-01-02 10:00:00", "acct_a", "ZoneA"),
                )
            fake_notify("task_skipped", pid=PID_A, task="AreaBoss")
            self.assertEqual(len(notify_calls), 1)
            with db_ctx() as db:
                self.assertEqual(
                    db.execute("SELECT v FROM meta WHERE k='notify_sent:probe'").fetchone()[0],
                    "1",
                )


class TestFix2OcrSupervisionHeartbeatAndThreadSafety(unittest.TestCase):
    def test_rpc_heartbeat_disabled_and_status_helper(self):
        captured_server = {}
        captured_client = {}

        class _FakeServer:
            def __init__(self, obj, **kw):
                captured_server["obj"] = obj
                captured_server["kw"] = kw

            def bind(self, addr):
                captured_server["addr"] = addr

            def run(self):
                captured_server["ran"] = True

        class _FakeClient:
            def __init__(self, **kw):
                captured_client["kw"] = kw

            def connect(self, addr):
                captured_client["addr"] = addr

            def ping(self):
                return True

            def close(self):
                pass

        deploy_cfg = types.SimpleNamespace(
            UseOcrServer=True,
            StartOcrServer=True,
            OcrServerPort=22269,
            OcrClientAddress="127.0.0.1:22269",
        )
        stubs = {
            "zerorpc": _stub_mod("zerorpc", Server=_FakeServer, Client=_FakeClient),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod("module.exception", ScriptError=RuntimeError),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.ppocr": _stub_mod("module.ocr.ppocr", TextSystem=lambda: types.SimpleNamespace()),
            "module.ocr.cloud_ocr": _stub_mod("module.ocr.cloud_ocr", BaiduCloudOcrClient=lambda: types.SimpleNamespace()),
            "module.server": _stub_mod("module.server", __path__=[]),
            "module.server.setting": _stub_mod("module.server.setting", State=types.SimpleNamespace(deploy_config=deploy_cfg)),
        }
        with isolated_modules(stubs):
            rpc = load_module_from_path("module.ocr.rpc", REPO_ROOT / "module" / "ocr" / "rpc.py")
            rpc.run_ocr_server("0.0.0.0", 22269)
            self.assertEqual(captured_server["kw"].get("heartbeat"), None)
            self.assertIn("heartbeat", captured_server["kw"])
            self.assertEqual(captured_server["addr"], "tcp://127.0.0.1:22269")

            proxy = rpc.ModelProxy("127.0.0.1:22269")
            self.assertEqual(captured_client["kw"].get("timeout"), 20)
            self.assertIn("heartbeat", captured_client["kw"])
            self.assertIsNone(captured_client["kw"]["heartbeat"])
            proxy.close()

            # Status when dead and port closed
            with patch.object(rpc, "_is_port_in_use", return_value=False):
                st = rpc.ocr_server_status()
            self.assertEqual(
                st,
                {
                    "enabled": True,
                    "start_enabled": True,
                    "address": "127.0.0.1:22269",
                    "alive": False,
                    "pid": None,
                },
            )

            # Status when managed process is alive
            rpc._OCR_SERVER_PROCESS = types.SimpleNamespace(is_alive=lambda: True, pid=43210)
            try:
                st_live = rpc.ocr_server_status()
            finally:
                rpc._OCR_SERVER_PROCESS = None
            self.assertTrue(st_live["alive"])
            self.assertEqual(st_live["pid"], 43210)

    def test_ocr_server_lock_serializes_concurrent_vertical_and_horizontal_calls(self):
        class _FakeBox:
            def tolist(self):
                return [[0, 0], [10, 0], [10, 10], [0, 10]]

        class _FakeTextSystem:
            def __init__(self):
                self._active = 0
                self.max_concurrent = 0
                self.leaked_vertical_on_horizontal = False
                self.orig_recognizer = lambda crops: crops
                self.text_recognizer = self.orig_recognizer

            def detect_and_ocr(self, image, drop_score=0.5, unclip_ratio=None, box_thresh=None):
                self._active += 1
                self.max_concurrent = max(self.max_concurrent, self._active)
                try:
                    if image == "horizontal" and self.text_recognizer is not self.orig_recognizer:
                        self.leaked_vertical_on_horizontal = True
                    time.sleep(0.02)
                    if image == "vertical_boom":
                        raise RuntimeError("synthetic vertical error")
                    return [types.SimpleNamespace(box=_FakeBox(), ocr_text=str(image), score=0.95)]
                finally:
                    self._active -= 1

            def ocr_single_line(self, image):
                self._active += 1
                self.max_concurrent = max(self.max_concurrent, self._active)
                try:
                    time.sleep(0.01)
                    return str(image), 0.99
                finally:
                    self._active -= 1

        fake_ts = _FakeTextSystem()
        fake_cloud = types.SimpleNamespace(try_detect_and_ocr=lambda *a, **k: None)
        stubs = {
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod("module.exception", ScriptError=RuntimeError),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.ppocr": _stub_mod("module.ocr.ppocr", TextSystem=lambda: fake_ts),
            "module.ocr.cloud_ocr": _stub_mod("module.ocr.cloud_ocr", BaiduCloudOcrClient=lambda: fake_cloud),
        }
        with isolated_modules(stubs):
            rpc = load_module_from_path("module.ocr.rpc", REPO_ROOT / "module" / "ocr" / "rpc.py")
            rpc.unpack_image_payload = lambda p: p["tag"]
            srv = rpc.OcrServer()

            errors = []

            def worker(tag, vertical):
                try:
                    if tag == "single":
                        srv.ocr_single_line({"tag": tag})
                    else:
                        srv.detect_and_ocr({"tag": tag}, vertical=vertical)
                except Exception as exc:
                    if tag != "vertical_boom":
                        errors.append(exc)

            threads = [
                threading.Thread(target=worker, args=("vertical", True)),
                threading.Thread(target=worker, args=("horizontal", False)),
                threading.Thread(target=worker, args=("vertical_boom", True)),
                threading.Thread(target=worker, args=("horizontal", False)),
                threading.Thread(target=worker, args=("single", False)),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertEqual(fake_ts.max_concurrent, 1)
            self.assertFalse(fake_ts.leaked_vertical_on_horizontal)
            self.assertIs(fake_ts.text_recognizer, fake_ts.orig_recognizer)

    def test_fallback_ocr_model_local_vertical_lock_serializes_concurrent_calls(self):
        class _FakeLocalTextSystem:
            def __init__(self):
                self._active = 0
                self.max_concurrent = 0
                self.leaked_vertical = False
                self.orig_recognizer = lambda crops: crops
                self.text_recognizer = self.orig_recognizer

            def detect_and_ocr(self, image, drop_score=0.5, unclip_ratio=None, box_thresh=None):
                self._active += 1
                self.max_concurrent = max(self.max_concurrent, self._active)
                try:
                    if image == "horiz" and self.text_recognizer is not self.orig_recognizer:
                        self.leaked_vertical = True
                    time.sleep(0.015)
                    return [image]
                finally:
                    self._active -= 1

            def ocr_single_line(self, image):
                return ("ok", 0.99)

        fake_ts = _FakeLocalTextSystem()

        class _AlwaysFailProxy:
            def __init__(self, address, timeout=20):
                raise RuntimeError("offline")

        stubs = {
            "numpy": _stub_mod("numpy", rot90=lambda x: x),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.ppocr": _stub_mod("module.ocr.ppocr", TextSystem=lambda: fake_ts),
            "module.ocr.rpc": _stub_mod("module.ocr.rpc", ModelProxy=_AlwaysFailProxy),
            "module.server": _stub_mod("module.server", __path__=[]),
            "module.server.setting": _stub_mod(
                "module.server.setting",
                State=types.SimpleNamespace(
                    deploy_config=types.SimpleNamespace(UseOcrServer=True, OcrClientAddress="127.0.0.1:22268")
                ),
            ),
        }
        with isolated_modules(stubs):
            models = load_module_from_path("module.ocr.models", REPO_ROOT / "module" / "ocr" / "models.py")
            m = models.get_ocr_model("ch")
            errs = []

            def run(tag, vert):
                try:
                    m.detect_and_ocr(tag, vertical=vert)
                except Exception as exc:
                    errs.append(exc)

            threads = [
                threading.Thread(target=run, args=("vert", True)),
                threading.Thread(target=run, args=("horiz", False)),
                threading.Thread(target=run, args=("vert", True)),
                threading.Thread(target=run, args=("horiz", False)),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            self.assertEqual(errs, [])
            self.assertEqual(fake_ts.max_concurrent, 1)
            self.assertFalse(fake_ts.leaked_vertical)
            self.assertIs(fake_ts.text_recognizer, fake_ts.orig_recognizer)

    def test_app_ocr_supervisor_startup_critical_warning_and_healthz(self):
        logs: list[tuple[str, str]] = []

        class _DummyFastAPI:
            def __init__(self, **kw):
                self.state = types.SimpleNamespace()

            def add_middleware(self, *a, **k):
                pass

            def include_router(self, *a, **k):
                pass

            def mount(self, *a, **k):
                pass

            def get(self, *a, **k):
                return lambda fn: fn

            def exception_handler(self, *a, **k):
                return lambda fn: fn

        class _DummyJSONResponse:
            def __init__(self, content=None, status_code: int = 200, headers=None):
                self.content = content
                self.status_code = status_code
                self.headers = dict(headers or {})

        deploy_cfg = types.SimpleNamespace(StartOcrServer=True, UseOcrServer=True)
        restart_calls = []
        ocr_alive = [False]

        def fake_status():
            return {
                "enabled": True,
                "start_enabled": True,
                "address": "127.0.0.1:22268",
                "alive": ocr_alive[0],
                "pid": 1234 if ocr_alive[0] else None,
            }

        def fake_ensure():
            restart_calls.append(True)
            ocr_alive[0] = True
            return True

        class _FakeMM:
            async def shutdown(self):
                pass

        stubs = {
            "fastapi": _stub_mod("fastapi", FastAPI=_DummyFastAPI, Request=object),
            "fastapi.middleware": _stub_mod("fastapi.middleware", __path__=[]),
            "fastapi.middleware.cors": _stub_mod("fastapi.middleware.cors", CORSMiddleware=object),
            "starlette": _stub_mod("starlette", __path__=[]),
            "starlette.status": _stub_mod(
                "starlette.status",
                HTTP_200_OK=200,
                HTTP_308_PERMANENT_REDIRECT=308,
                HTTP_400_BAD_REQUEST=400,
                HTTP_401_UNAUTHORIZED=401,
                HTTP_413_REQUEST_ENTITY_TOO_LARGE=413,
                HTTP_500_INTERNAL_SERVER_ERROR=500,
                HTTP_503_SERVICE_UNAVAILABLE=503,
            ),
            "starlette.responses": _stub_mod(
                "starlette.responses", JSONResponse=_DummyJSONResponse, RedirectResponse=object
            ),
            "starlette.staticfiles": _stub_mod(
                "starlette.staticfiles",
                StaticFiles=type("StaticFiles", (), {"__init__": lambda self, *a, **kw: None}),
            ),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub(logs)),
            "module.role_profiles": _stub_mod("module.role_profiles", initialize=lambda: None),
            "module.ocr": _stub_mod("module.ocr", __path__=[]),
            "module.ocr.rpc": _stub_mod(
                "module.ocr.rpc",
                ocr_server_status=fake_status,
                ensure_ocr_server_started=fake_ensure,
            ),
            "module.server": _stub_mod("module.server", __path__=[]),
            "module.server.main_manager": _stub_mod("module.server.main_manager", mm=_FakeMM()),
            "module.server.role_routes": _stub_mod("module.server.role_routes", router=object()),
            "module.server.script_router": _stub_mod("module.server.script_router", script_app=object()),
            "module.server.setting": _stub_mod("module.server.setting", State=types.SimpleNamespace(deploy_config=deploy_cfg)),
        }
        with patch.dict(os.environ, {"ENGINE_INTERNAL_TOKEN": ""}), isolated_modules(stubs):
            app_mod = load_module_from_path("module.server.app", REPO_ROOT / "module" / "server" / "app.py")

            # 1. _supervise_ocr_server restarts dead OCR server and stops cleanly on stop_event
            stop_ev = threading.Event()
            app_mod.app.state.shutting_down = False
            # Patch wait delay to tiny interval via fake stop_ev wrapper? Use real Event + fast interval
            orig_wait = stop_ev.wait
            waits = []

            def fast_wait(timeout=None):
                waits.append(timeout)
                if len(restart_calls) >= 1 and len(waits) >= 3:
                    stop_ev.set()
                    return True
                return orig_wait(timeout=0.005)

            stop_ev.wait = fast_wait  # type: ignore[method-assign]
            app_mod._supervise_ocr_server(app_mod.app, stop_event=stop_ev, interval=0.005)
            self.assertEqual(len(restart_calls), 1)
            self.assertTrue(ocr_alive[0])

            # 2. /healthz exposes ocr_server_enabled & ocr_server_alive
            app_mod.app.state.role_dispatcher = types.SimpleNamespace(poll=lambda: None)
            with patch.object(app_mod, "_check_db_ok", return_value=True):
                resp = asyncio.run(app_mod.healthz())
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.content["ok"])
            self.assertTrue(resp.content["ocr_server_enabled"])
            self.assertTrue(resp.content["ocr_server_alive"])

            # 3. on_startup logs CRITICAL when ENGINE_INTERNAL_TOKEN unset and spawns daemon thread
            fake_proc = types.SimpleNamespace(
                poll=lambda: None,
                terminate=lambda: None,
                wait=lambda timeout=None: 0,
                kill=lambda: None,
            )
            logs.clear()
            with patch.object(app_mod.subprocess, "Popen", return_value=fake_proc):
                async def _lifecycle():
                    await app_mod.on_startup()
                    self.assertTrue(app_mod.app.state.ocr_server_supervisor.daemon)
                    self.assertTrue(app_mod.app.state.ocr_server_supervisor.is_alive())
                    await app_mod.on_shutdown()

                asyncio.run(_lifecycle())
            self.assertTrue(
                any(lvl == "CRITICAL" and "ENGINE_INTERNAL_TOKEN" in msg for lvl, msg in logs),
                f"Expected CRITICAL token warning, got {logs}",
            )


class TestFix3SystemHealthEndpoint(unittest.TestCase):
    def test_system_health_schema_cgroups_cloud_usage_and_zero_subprocesses(self):
        class _DummyRouter:
            def __init__(self, *a, **kw):
                self.routes = []

            def _dec(self, *a, **kw):
                return lambda fn: fn

            get = post = put = delete = websocket = _dec

            def add_api_route(self, *a, **kw):
                pass

            def include_router(self, *a, **kw):
                pass

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rot_dir = root / "rotation"
            rot_dir.mkdir()
            db_path = rot_dir / "accounts.sqlite"
            _init_full_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)
            with db_ctx() as db:
                db.execute("INSERT INTO meta VALUES('last_maintenance_day', '2027-01-02')")
                db.execute(
                    "INSERT INTO meta VALUES('last_maintenance_summary', ?)",
                    (json.dumps({"day": "2027-01-02", "logs_pruned": 3, "jsonl_pruned": 12}),),
                )
            (rot_dir / "ocr_cloud.json").write_text(
                json.dumps({"enabled": True, "api_key": "dummy_ak", "secret_key": "dummy_sk", "monthly_limit": 850}),
                encoding="utf-8",
            )
            (rot_dir / "ocr_cloud_usage.json").write_text(
                json.dumps({"month": "2027-01", "count": 42}),
                encoding="utf-8",
            )

            proc_status = root / "status"
            proc_status.write_text("Name:\tpython3\nVmRSS:\t  131072 kB\n", encoding="utf-8")

            cg_v2 = root / "cgroup_v2"
            cg_v2.mkdir()
            (cg_v2 / "memory.current").write_text(str(512 * 1024 * 1024), encoding="utf-8")
            (cg_v2 / "memory.max").write_text(str(2048 * 1024 * 1024), encoding="utf-8")

            cg_v1 = root / "cgroup_v1"
            (cg_v1 / "memory").mkdir(parents=True)
            (cg_v1 / "memory" / "memory.usage_in_bytes").write_text(str(256 * 1024 * 1024), encoding="utf-8")
            (cg_v1 / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712", encoding="utf-8")

            stubs = {
                "fastapi": _stub_mod(
                    "fastapi",
                    APIRouter=_DummyRouter,
                    Body=lambda **k: None,
                    Depends=lambda fn: fn,
                    HTTPException=Exception,
                    WebSocket=object,
                    WebSocketDisconnect=Exception,
                ),
                "fastapi.responses": _stub_mod("fastapi.responses", FileResponse=object, PlainTextResponse=object),
                "pydantic": _stub_mod("pydantic", BaseModel=object, StrictStr=str),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_profiles": _stub_mod("module.role_profiles", PATTERN=re.compile(r"^r[0-9a-f]{24}$")),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx),
                "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
                "module.ocr.cloud_ocr": load_module_from_path("module.ocr.cloud_ocr", REPO_ROOT / "module" / "ocr" / "cloud_ocr.py"),
                "module.ocr.rpc": _stub_mod(
                    "module.ocr.rpc",
                    ocr_server_status=lambda: {
                        "enabled": True,
                        "start_enabled": True,
                        "address": "127.0.0.1:22268",
                        "alive": True,
                        "pid": 999,
                    },
                ),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=object),
                "module.config.utils": _stub_mod("module.config.utils", convert_to_underscore=lambda s: s.lower()),
                "module.server": _stub_mod("module.server", __path__=[]),
                "module.server.script_router": _stub_mod("module.server.script_router", script_test=lambda: None, script_menu=lambda: None),
                "module.server.role_logs": _stub_mod("module.server.role_logs", readable=lambda s: s, local_stamp=lambda s: s),
                "module.server.home_router": _stub_mod("module.server.home_router", home_menu=lambda: None, home_test=lambda: None, additional_translate=lambda: {}),
            }
            with isolated_modules(stubs):
                rr = load_module_from_path("module.server.role_routes", REPO_ROOT / "module" / "server" / "role_routes.py")
                with patch.object(subprocess, "Popen", side_effect=AssertionError("zero subprocesses allowed")), patch.object(
                    subprocess, "run", side_effect=AssertionError("zero subprocesses allowed")
                ):
                    t0 = time.perf_counter()
                    res = rr._collect_system_health(
                        rotation_dir=rot_dir,
                        proc_status_path=proc_status,
                        cgroup_root=cg_v2,
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0

                self.assertTrue(res["ok"])
                self.assertLess(elapsed_ms, 100.0)
                self.assertEqual(
                    res["ocr"],
                    {
                        "enabled": True,
                        "alive": True,
                        "mode": "rpc",
                        "cloud_enabled": True,
                        "cloud_month": "2027-01",
                        "cloud_count": 42,
                        "cloud_limit": 850,
                    },
                )
                self.assertEqual(res["memory"], {"rss_mb": 128.0, "container_mb": 512.0, "limit_mb": 2048.0})
                self.assertGreater(res["disk"]["total_gb"], 0)
                self.assertGreaterEqual(res["disk"]["used_pct"], 0)
                self.assertGreater(res["db"]["size_mb"], 0)
                self.assertEqual(res["maintenance"]["last_day"], "2027-01-02")
                self.assertEqual(res["maintenance"]["summary"]["jsonl_pruned"], 12)

                # cgroup v1 fallback + unlimited sentinel -> limit_mb is None
                mem_v1 = rr._read_memory_metrics(proc_status_path=proc_status, cgroup_root=cg_v1)
                self.assertEqual(mem_v1, {"rss_mb": 128.0, "container_mb": 256.0, "limit_mb": None})


class TestFix4LiteBoardCompleteness(unittest.TestCase):
    def test_overview_lite_includes_quiet_and_enriched_role_fields(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            db_path = rot_dir / "accounts.sqlite"
            _init_full_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)
            (cfg_dir / f"{PID_A}.json").write_text("{}", encoding="utf-8")
            (cfg_dir / f"{PID_B}.json").write_text("{}", encoding="utf-8")

            with db_ctx() as db:
                db.execute("INSERT INTO acct VALUES('acct_a','la','A',1),('acct_b','lb','B',1)")
                db.execute("INSERT INTO role VALUES('acct_a','ZoneA','RoleAlpha','101',1),('acct_b','ZoneB','RoleBeta','102',1)")
                db.execute(
                    "INSERT INTO workspace VALUES(?,'acct_a','ZoneA',1,'','',''),(?,'acct_b','ZoneB',1,'','','待人工核验')",
                    (PID_A, PID_B),
                )
                db.execute(
                    "INSERT INTO role_notices(pid,task,at,kind,reason,acked) VALUES(?, 'AreaBoss', 100, 'skipped', 'err1', 0)",
                    (PID_B,),
                )
                db.execute(
                    "INSERT INTO role_notices(pid,task,at,kind,reason,acked) VALUES(?, 'Hunt', 101, 'skipped', 'err2', 0)",
                    (PID_B,),
                )
                db.execute(
                    "INSERT INTO role_notices(pid,task,at,kind,reason,acked) VALUES(?, 'Dokan', 102, 'skipped', 'old', 1)",
                    (PID_B,),
                )

            now_sh = datetime(2027, 1, 2, 23, 30, 0, tzinfo=timezone(timedelta(hours=8)))
            quiet_until = datetime(2027, 1, 3, 7, 0, 0, tzinfo=timezone(timedelta(hours=8)))

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx, Issue=RuntimeError),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.utils": _stub_mod("module.config.utils", read_file=lambda p: {}, write_file=lambda p, d: None),
                "module.server": _stub_mod("module.server", __path__=[]),
                "module.server.i18n": _stub_mod("module.server.i18n", I18n=types.SimpleNamespace(load_zh_cn=lambda: {})),
                "module.role_displacement": _stub_mod("module.role_displacement", cooling=lambda db=None: {}),
                "module.role_reauth": _stub_mod(
                    "module.role_reauth",
                    expired_accounts=lambda db=None: {"acct_b": {"reason": "expired", "provider": "sdk", "at": 100}},
                ),
                "module.role_quiet": _stub_mod(
                    "module.role_quiet",
                    load_windows_map=lambda db=None: {},
                    effective_windows_by_role=lambda rows, m: {PID_A: [{"scope": "role"}]},
                    active_quiet_until=lambda dt, wins, task=None: (quiet_until, "夜间免打扰") if wins else (None, ""),
                    project_task_due=lambda due, *a, **k: (due, False, ""),
                ),
            }
            with isolated_modules(stubs):
                rp = load_module_from_path("module.role_profiles", REPO_ROOT / "module" / "role_profiles.py")
                rp.CONFIG = cfg_dir
                sys.modules["module.role_profiles"] = rp
                rb = load_module_from_path("module.role_board", REPO_ROOT / "module" / "role_board.py")

                class _FixedDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return now_sh if tz else now_sh.replace(tzinfo=None)

                with patch.object(rb, "datetime", _FixedDT):
                    ov_lite = rb.overview(lite=True)

                self.assertIn("quiet", ov_lite)
                self.assertEqual(len(ov_lite["quiet"]), 1)
                self.assertEqual(ov_lite["quiet"][0]["pid"], PID_A)
                self.assertEqual(ov_lite["quiet"][0]["reason"], "夜间免打扰")

                role_a = ov_lite["roles"][PID_A]
                self.assertEqual(role_a["name"], "RoleAlpha")
                self.assertEqual(role_a["zone"], "ZoneA")
                self.assertFalse(role_a["auth_expired"])
                self.assertEqual(role_a["problem"], "")
                self.assertEqual(role_a["notice_count"], 0)

                role_b = ov_lite["roles"][PID_B]
                self.assertEqual(role_b["name"], "RoleBeta")
                self.assertEqual(role_b["zone"], "ZoneB")
                self.assertTrue(role_b["auth_expired"])
                self.assertEqual(role_b["problem"], "待人工核验")
                self.assertEqual(role_b["notice_count"], 2)  # excludes acked=1


class TestFix5ResourceCollectorYardExitSafety(unittest.TestCase):
    def test_exit_bag_never_returns_true_on_exception_and_reuses_single_frame(self):
        screenshot_calls = []
        vision_frame_calls = []

        class _FakeGameUi:
            should_fail = True

            def __init__(self, config, device):
                pass

            def goto_page(self, page):
                if _FakeGameUi.should_fail:
                    raise RuntimeError("goto_page failed")

        stubs = {
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.vision_ocr": load_module_from_path("module.ocr.vision_ocr", REPO_ROOT / "module" / "ocr" / "vision_ocr.py"),
            "module.role_resources": _stub_mod(
                "module.role_resources",
                can_attempt_capture_today=lambda pid: True,
                find_bag_entry_point=lambda *a, **k: None,
                is_bag_page=lambda *a, **k: False,
                parse_amulet_panel=lambda *a, **k: None,
                parse_owned_popup=lambda *a, **k: None,
                parse_top_bar_currencies=lambda *a, **k: {},
                record_capture_attempt=lambda pid: 1,
                save_resource_snapshot=lambda pid, **kw: {"pid": pid, **kw},
            ),
            "module.role_vision": _stub_mod(
                "module.role_vision",
                frame=lambda: (vision_frame_calls.append(True), None)[1],
                kind=lambda im: (_ for _ in ()).throw(RuntimeError("vision error")),
            ),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=_FakeGameUi),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object()),
        }
        with isolated_modules(stubs):
            rc = load_module_from_path(
                "module.role_resource_collector", REPO_ROOT / "module" / "role_resource_collector.py"
            )
            device = types.SimpleNamespace(
                click=lambda **kw: None,
                screenshot=lambda: (screenshot_calls.append(True), types.SimpleNamespace(shape=(720, 1280, 3)))[1],
                stuck_record_clear=lambda: None,
                click_record_clear=lambda: None,
            )

            with patch.object(rc.time, "sleep", lambda *_: None):
                # Exception inside vision_kind + failed GameUi fallback -> MUST return False (never True!)
                exited = rc._exit_bag_to_yard(object(), device)
                self.assertFalse(exited)
                self.assertEqual(len(screenshot_calls), 3)  # exactly 1 per retry iteration
                self.assertEqual(vision_frame_calls, [])  # zero vision_frame calls!

                # When vision_kind returns 'yard', returns True on first screenshot
                screenshot_calls.clear()
                sys.modules["module.role_vision"].kind = lambda im: "yard"
                self.assertTrue(rc._exit_bag_to_yard(object(), device))
                self.assertEqual(len(screenshot_calls), 1)
                self.assertEqual(vision_frame_calls, [])

                # maybe_capture_daily_resources propagates exited_to_yard=False even when no currencies read
                with patch.object(rc, "_open_bag_from_yard", return_value=True), patch.object(
                    rc, "_ocr_frame_tokens", return_value=[]
                ), patch.object(rc, "_exit_bag_to_yard", return_value=False):
                    res_fail = rc.maybe_capture_daily_resources(PID_A, object(), device)
                self.assertIsInstance(res_fail, dict)
                self.assertIs(res_fail["exited_to_yard"], False)

    def test_dispatcher_marks_emulator_dirty_when_bag_exit_fails(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            db_path = rot_dir / "accounts.sqlite"
            _init_full_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)
            with db_ctx() as db:
                db.execute("INSERT INTO acct VALUES('acct_a','la','A',1)")
                db.execute("INSERT INTO role VALUES('acct_a','ZoneA','RoleAlpha','101',1)")
                db.execute("INSERT INTO workspace VALUES(?,'acct_a','ZoneA',1,'','','')", (PID_A,))

            dirty_reasons = []

            class _FakeTask:
                result_message = "任务完成"

                def __init__(self, config, device):
                    self.config = config

                def run(self):
                    self.config.task_delay(task="AreaBoss", success=True)

            class _FakeDev:
                image = None

                def app_is_running(self):
                    return True

                def app_start(self):
                    pass

                def app_stop(self):
                    pass

                def stuck_record_clear(self):
                    pass

                def click_record_clear(self):
                    pass

            class _PostCfg:
                def __init__(self, _pid):
                    self.pending_task = []
                    self.waiting_task = []

                def update_scheduler(self):
                    pass

            class _RunCfg:
                def __init__(self):
                    self.task = None

                def task_delay(self, *a, **kw):
                    pass

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a, **k: None),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod(
                    "module.role_store",
                    D=rot_dir,
                    database=db_ctx,
                    device_lock=lambda **k: _DummyLock(),
                    verified=lambda *a, **k: None,
                ),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    D=rot_dir,
                    CONFIG=cfg_dir,
                    get=lambda p: {
                        "id": p,
                        "enabled": 1,
                        "account": "acct_a",
                        "login": "login_a",
                        "zone": "ZoneA",
                        "name": "RoleAlpha",
                        "recognized_name": "RoleAlpha",
                        "manual_name": None,
                        "ocr_at_edit": None,
                        "uid": "101",
                    },
                    available=lambda: [],
                ),
                "module.role_board": _stub_mod("module.role_board", add=lambda *a, **k: None, record=lambda *a, **k: None, reason=str),
                "module.role_displacement": _stub_mod(
                    "module.role_displacement",
                    EntryUnavailable=type("EntryUnavailable", (RuntimeError,), {}),
                    INTERRUPTED="INT",
                    OFFLINE_INTERRUPTED="OFF",
                    prepare=lambda *a, **k: None,
                    arm=lambda *a, **k: None,
                    set_owner=lambda *a, **k: None,
                    cooling=lambda *a, **k: {},
                ),
                "module.role_quiet": _stub_mod(
                    "module.role_quiet",
                    load_windows_map=lambda *a, **k: {},
                    effective_windows_by_role=lambda *a, **k: {},
                    active_quiet_until=lambda *a, **k: (None, ""),
                    project_task_due=lambda due, *a, **k: (due, False, ""),
                ),
                "module.role_handoff": _stub_mod(
                    "module.role_handoff",
                    HandoffUnavailable=RuntimeError,
                    prepare_switch_surface=lambda *a, **k: "title",
                    return_from_known_page=lambda *a, **k: True,
                    mark_emulator_dirty=lambda reason, db=None: dirty_reasons.append(reason),
                    clear_emulator_dirty=lambda db=None: None,
                ),
                "module.role_vision": _stub_mod(
                    "module.role_vision",
                    RotationError=RuntimeError,
                    FrameUnavailable=RuntimeError,
                    activate=lambda *a, **k: ("RoleAlpha", "101"),
                    frame=lambda: "yard",
                    kind=lambda im: "yard",
                    initial_page=lambda: "title",
                    wait=lambda *a, **k: ("title", "title"),
                ),
                "module.role_resource_collector": _stub_mod(
                    "module.role_resource_collector",
                    maybe_capture_daily_resources=lambda *a, **k: {"saved": True, "exited_to_yard": False},
                ),
                "module.exception": _stub_mod(
                    "module.exception",
                    FosterPreflightUnclear=type("FosterPreflightUnclear", (Exception,), {}),
                    GamePageUnknownError=type("GamePageUnknownError", (Exception,), {}),
                    GameStuckError=type("GameStuckError", (Exception,), {}),
                    GameTooManyClickError=type("GameTooManyClickError", (Exception,), {}),
                    TaskEnd=type("TaskEnd", (Exception,), {}),
                    HardStopError=type("HardStopError", (Exception,), {}),
                ),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=_PostCfg),
                "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
                "script": _stub_mod(
                    "script",
                    Script=lambda **k: types.SimpleNamespace(device=_FakeDev()),
                    load_module=lambda *a: types.SimpleNamespace(ScriptTask=_FakeTask),
                ),
                "tasks": _stub_mod("tasks", __path__=[]),
                "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
                "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=object),
                "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main="page_main"),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")
                pending = [types.SimpleNamespace(command="AreaBoss", next_run="2027-01-02 10:00:00")]
                with patch.object(rd, "due_tasks", return_value=(_RunCfg(), pending, [])):
                    level, msg = rd.run_job(PID_A, "AreaBoss", "2027-01-02 10:00:00")

                self.assertEqual(level, "提醒")
                self.assertIn("退出纳物库回庭院未完成", msg)
                self.assertTrue(len(dirty_reasons) >= 1)
                with db_ctx() as db:
                    v = db.execute("SELECT v FROM meta WHERE k='verified_yard_role'").fetchone()[0]
                    self.assertEqual(v, "")


class TestFix6SameRoleFastRelayDoubleOcrElimination(unittest.TestCase):
    def test_fast_relay_does_not_call_initial_page_twice_after_prepare_switch_surface(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "accounts.sqlite"
            _init_full_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)
            now_ts = int(time.time())
            with db_ctx() as db:
                db.execute("INSERT INTO meta VALUES('emulator_login_account', 'acct_a')")
                db.execute(
                    "INSERT INTO meta VALUES('verified_yard_role', ?)",
                    (json.dumps({"pid": PID_A, "account": "acct_a", "uid": "101", "at": now_ts}),),
                )
                db.execute(
                    "INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?, ?, 'Hunt', '结束', '信息', '完成')",
                    (now_ts - 5, PID_A),
                )

            init_page_calls = []

            class _FakeTask:
                result_message = "ok"

                def __init__(self, config, device):
                    self.config = config

                def run(self):
                    self.config.task_delay(task="AreaBoss", success=True)

            class _FakeDev:
                image = None
                app_is_running = lambda self: True
                app_start = lambda self: None
                app_stop = lambda self: None
                stuck_record_clear = lambda self: None
                click_record_clear = lambda self: None

            class _PostCfg:
                def __init__(self, _pid):
                    self.pending_task = []
                    self.waiting_task = []

                def update_scheduler(self):
                    pass

            class _RunCfg:
                def __init__(self):
                    self.task = None

                def task_delay(self, *a, **kw):
                    pass

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a, **k: None),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod(
                    "module.role_store",
                    D=Path(td),
                    database=db_ctx,
                    device_lock=lambda **k: _DummyLock(),
                    verified=lambda *a, **k: None,
                ),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    D=Path(td),
                    CONFIG=Path(td),
                    get=lambda p: {
                        "id": p,
                        "enabled": 1,
                        "account": "acct_a",
                        "login": "login_a",
                        "zone": "ZoneA",
                        "name": "RoleAlpha",
                        "recognized_name": "RoleAlpha",
                        "manual_name": None,
                        "ocr_at_edit": None,
                        "uid": "101",
                    },
                    available=lambda: [],
                ),
                "module.role_board": _stub_mod("module.role_board", add=lambda *a, **k: None, record=lambda *a, **k: None, reason=str),
                "module.role_displacement": _stub_mod(
                    "module.role_displacement",
                    EntryUnavailable=type("EntryUnavailable", (RuntimeError,), {}),
                    INTERRUPTED="INT",
                    OFFLINE_INTERRUPTED="OFF",
                    prepare=lambda *a, **k: None,
                    arm=lambda *a, **k: None,
                    set_owner=lambda *a, **k: None,
                    cooling=lambda *a, **k: {},
                ),
                "module.role_quiet": _stub_mod(
                    "module.role_quiet",
                    load_windows_map=lambda *a, **k: {},
                    effective_windows_by_role=lambda *a, **k: {},
                    active_quiet_until=lambda *a, **k: (None, ""),
                    project_task_due=lambda due, *a, **k: (due, False, ""),
                ),
                "module.role_vision": _stub_mod(
                    "module.role_vision",
                    RotationError=RuntimeError,
                    FrameUnavailable=RuntimeError,
                    activate=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must fast-relay without activate")),
                    frame=lambda: "yard",
                    kind=lambda im: "yard",
                    initial_page=lambda: (init_page_calls.append("initial_page"), "yard")[1],
                    initial_page_with_frame=lambda: (init_page_calls.append("initial_page_with_frame"), ("yard", "im"))[1],
                    wait=lambda *a, **k: ("yard", "im"),
                    adb=lambda *a, **k: b"",
                ),
                "module.role_resource_collector": _stub_mod(
                    "module.role_resource_collector",
                    maybe_capture_daily_resources=lambda *a, **k: None,
                ),
                "module.exception": _stub_mod(
                    "module.exception",
                    FosterPreflightUnclear=type("FosterPreflightUnclear", (Exception,), {}),
                    GamePageUnknownError=type("GamePageUnknownError", (Exception,), {}),
                    GameStuckError=type("GameStuckError", (Exception,), {}),
                    GameTooManyClickError=type("GameTooManyClickError", (Exception,), {}),
                    TaskEnd=type("TaskEnd", (Exception,), {}),
                    HardStopError=type("HardStopError", (Exception,), {}),
                ),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=_PostCfg),
                "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
                "script": _stub_mod(
                    "script",
                    Script=lambda **k: types.SimpleNamespace(device=_FakeDev()),
                    load_module=lambda *a: types.SimpleNamespace(ScriptTask=_FakeTask),
                ),
                "tasks": _stub_mod("tasks", __path__=[]),
                "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
                "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=object),
                "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main="page_main"),
            }
            with isolated_modules(stubs):
                rh = load_module_from_path("module.role_handoff", REPO_ROOT / "module" / "role_handoff.py")
                sys.modules["module.role_handoff"] = rh
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")

                pending = [types.SimpleNamespace(command="AreaBoss", next_run="2027-01-02 10:00:00")]
                with patch.object(rd, "due_tasks", return_value=(_RunCfg(), pending, [])):
                    level, _ = rd.run_job(PID_A, "AreaBoss", "2027-01-02 10:00:00")

                self.assertEqual(level, "信息")
                # Only initial_page_with_frame inside prepare_switch_surface ran; ZERO second initial_page() call!
                self.assertEqual(init_page_calls, ["initial_page_with_frame"])

    def test_handoff_other_page_reuses_single_ocr_pass(self):
        ocr_calls = []

        class _FakeBox:
            def __init__(self, x, y):
                self._xy = (x, y)

            def mean(self, axis=0):
                return self._xy

        class _FakeImg:
            shape = (720, 1280, 3)

            def __getitem__(self, key):
                return self

        fake_words = [
            types.SimpleNamespace(ocr_text="普通界面文字", score=0.95, box=_FakeBox(640, 300)),
        ]
        init_seq = iter([("other", _FakeImg()), ("yard", _FakeImg())])

        stubs = {
            "cv2": _stub_mod("cv2", matchTemplate=lambda *a, **k: None),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod(
                "module.exception",
                GamePageUnknownError=RuntimeError,
                GameStuckError=RuntimeError,
                GameTooManyClickError=RuntimeError,
            ),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.vision_ocr": load_module_from_path("module.ocr.vision_ocr", REPO_ROOT / "module" / "ocr" / "vision_ocr.py"),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(
                    detect_and_ocr=lambda im: (ocr_calls.append(im), fake_words)[1]
                ),
            ),
            "module.role_board": _stub_mod("module.role_board", record=lambda *a, **k: None, reason=str),
            "module.role_displacement": _stub_mod(
                "module.role_displacement",
                EntryUnavailable=type("EntryUnavailable", (RuntimeError,), {}),
                cooling=lambda: {},
            ),
            "module.role_store": _stub_mod("module.role_store", database=lambda: None),
            "module.role_vision": _stub_mod(
                "module.role_vision",
                RotationError=RuntimeError,
                adb=lambda *a, **k: b"",
                initial_page=lambda: "other",
                initial_page_with_frame=lambda: next(init_seq),
                wait=lambda *a, **k: ("title", _FakeImg()),
                frame=lambda: _FakeImg(),
                tap=lambda *a, **k: None,
            ),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object()),
        }
        with isolated_modules(stubs):
            ln = load_module_from_path("module.login_notices", REPO_ROOT / "module" / "login_notices.py")
            sys.modules["module.login_notices"] = ln
            rh = load_module_from_path("module.role_handoff", REPO_ROOT / "module" / "role_handoff.py")

            with patch.object(rh, "return_from_known_page", return_value=False):
                arrived = rh.prepare_switch_surface(PID_A, "Hunt", object(), object())

            self.assertEqual(arrived, "yard")
            # Previously ran 2 OCR passes on im (is_resource_updating + client_restart_update_prompt); now exactly 1!
            self.assertEqual(len(ocr_calls), 1)

            # Updating banner in bottom third (y >= 480) detected on single pass -> raises HandoffUnavailable
            ocr_calls.clear()
            updating_words = [
                types.SimpleNamespace(ocr_text="正在下载资源 42%", score=0.96, box=_FakeBox(640, 610)),
            ]
            sys.modules["module.ocr.models"].get_ocr_model = lambda: types.SimpleNamespace(
                detect_and_ocr=lambda im: (ocr_calls.append(im), updating_words)[1]
            )
            sys.modules["module.role_vision"].initial_page_with_frame = lambda: ("other", _FakeImg())
            with self.assertRaises(rh.HandoffUnavailable):
                rh.prepare_switch_surface(PID_A, "Hunt", object(), object())
            self.assertEqual(len(ocr_calls), 1)


class TestFix7NotifyRollbackTlsAndDisplacementAttribution(unittest.TestCase):
    def test_send_daily_digest_rolls_back_slot_on_build_error_and_passes_tls_context(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            db_path = rot_dir / "accounts.sqlite"
            _init_full_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            ssl_contexts_seen = []
            starttls_contexts_seen = []

            class _FakeSMTPSSL:
                def __init__(self, host, port, timeout=None, context=None):
                    ssl_contexts_seen.append(context)

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def login(self, u, p):
                    pass

                def send_message(self, msg, from_addr=None, to_addrs=None):
                    pass

            class _FakeSMTPPlain:
                def __init__(self, host, port, timeout=None):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def ehlo(self):
                    pass

                def starttls(self, context=None):
                    starttls_contexts_seen.append(context)

                def login(self, u, p):
                    pass

                def send_message(self, msg, from_addr=None, to_addrs=None):
                    pass

            should_fail_build = [True]

            def fake_build_digest(**kw):
                if should_fail_build[0]:
                    raise RuntimeError("corrupt digest source")
                return {
                    "date": kw.get("date", "2027-01-02"),
                    "roles": [],
                    "alerts": [],
                    "totals": {"role_count": 0},
                }

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx),
                "module.role_digest": _stub_mod("module.role_digest", build_daily_yield_digest=fake_build_digest),
            }
            with isolated_modules(stubs):
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")
                rn.save_notify_settings({
                    "enabled": True,
                    "smtp_host": "smtp.example.invalid",
                    "smtp_port": 465,
                    "use_ssl": True,
                    "username": "bot@example.invalid",
                    "password": "dummy-password",
                    "recipients": ["ops@example.invalid"],
                    "daily_digest_enabled": True,
                    "daily_digest_time": "21:30",
                })

                # 1. Exception during build_daily_yield_digest MUST roll back daily_digest_sent:<day>
                res_err = rn.send_daily_digest(date="2027-01-02", now_ts=1000.0)
                self.assertFalse(res_err["sent"])
                self.assertEqual(res_err["reason"], "build_error")
                with db_ctx() as db:
                    self.assertIsNone(db.execute("SELECT v FROM meta WHERE k='daily_digest_sent:2027-01-02'").fetchone())
                    self.assertIsNotNone(db.execute("SELECT v FROM meta WHERE k='daily_digest_retry_after'").fetchone())

                # 2. Retry after cooldown succeeds and passes ssl.SSLContext to SMTP_SSL
                should_fail_build[0] = False
                with patch.object(rn.smtplib, "SMTP_SSL", _FakeSMTPSSL):
                    res_ok = rn.send_daily_digest(date="2027-01-02", now_ts=2500.0)
                self.assertTrue(res_ok["sent"])
                self.assertEqual(len(ssl_contexts_seen), 1)
                self.assertIsInstance(ssl_contexts_seen[0], ssl.SSLContext)

                # 3. Non-SSL STARTTLS mode passes ssl.SSLContext to server.starttls(context=...)
                rn.save_notify_settings({
                    "enabled": True,
                    "smtp_host": "smtp.example.invalid",
                    "smtp_port": 587,
                    "use_ssl": False,
                    "username": "bot@example.invalid",
                    "password": "dummy-password",
                    "recipients": ["ops@example.invalid"],
                    "daily_digest_enabled": True,
                })
                with patch.object(rn.smtplib, "SMTP", _FakeSMTPPlain):
                    res_tls = rn.send_daily_digest(date="2027-01-02", force=True, now_ts=2600.0)
                self.assertTrue(res_tls["sent"])
                self.assertEqual(len(starttls_contexts_seen), 1)
                self.assertIsInstance(starttls_contexts_seen[0], ssl.SSLContext)

    def test_displacement_attributes_alert_to_displaced_owner_account_not_incoming_target(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "accounts.sqlite"
            _init_full_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)
            with db_ctx() as db:
                db.execute("INSERT INTO acct VALUES('acct_a','la','AccA',1),('acct_b','lb','AccB',1)")
                db.execute("INSERT INTO role VALUES('acct_a','ZoneA','RoleAlpha','101',1),('acct_a','ZoneA2','RoleAlphaAlt','102',1),('acct_b','ZoneB','RoleBeta','201',1)")
                db.execute("INSERT INTO role_preferences(a,zone,manual_name,archived_at) VALUES('acct_a','ZoneA2','AliasAlpha2',0)")
                db.execute(
                    "INSERT INTO workspace VALUES(?,'acct_a','ZoneA',1,'','',''),(?,'acct_a','ZoneA2',1,'','',''),(?,'acct_b','ZoneB',1,'','','')",
                    (PID_A, PID_C, PID_B),
                )
                db.execute("INSERT INTO meta VALUES('emulator_login_account', 'acct_a')")
                db.execute(
                    "INSERT INTO meta VALUES('verified_yard_role', ?)",
                    (json.dumps({"pid": PID_C, "account": "acct_a", "uid": "102", "at": 1000}),),
                )

            alerts = []
            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", database=db_ctx),
                "module.role_notify": _stub_mod(
                    "module.role_notify",
                    send_alert=lambda kind, **kw: alerts.append((kind, kw)) or True,
                ),
            }
            with isolated_modules(stubs):
                disp = load_module_from_path("module.role_displacement", REPO_ROOT / "module" / "role_displacement.py")
                # Incoming target is RoleBeta (acct_b), while logged-in owner on emulator is acct_a!
                disp.arm({"id": PID_B, "account": "acct_b", "zone": "ZoneB", "name": "RoleBeta"})
                with patch.object(disp, "offline_notice", return_value=False), patch.object(
                    disp, "popup", return_value=("您的账号已在其他设备登录", {"确定": (640, 420)})
                ):
                    with self.assertRaises(disp.SessionDisplaced):
                        disp.observe(object())

            self.assertEqual(len(alerts), 1)
            ev_kind, kw = alerts[0]
            self.assertEqual(ev_kind, "displaced")
            # Must blame the displaced role on acct_a (preferring verified_yard_role PID_C), NOT incoming PID_B!
            self.assertEqual(kw["pid"], PID_C)
            self.assertEqual(kw["role_label"], "ZoneA2 · AliasAlpha2")
            self.assertNotIn("RoleBeta", kw["role_label"])


class TestFix8JsonlRetentionAndDigestCaching(unittest.TestCase):
    def test_dokan_prefilter_skips_enrich_on_out_of_window_and_wrong_pid(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            (rec_dir / "records.jsonl").write_text(
                "\n".join([
                    json.dumps({
                        "date": "2026-01-01",
                        "at": "2026-01-01 20:30:00",
                        "pid": PID_A,
                        "round": 1,
                        "shots": [{"stage": "Rank", "archive_file": "2026-01-01_203000_old.jpg"}],
                    }),
                    json.dumps({
                        "date": "2027-01-02",
                        "at": "2027-01-02 20:30:00",
                        "pid": PID_B,
                        "round": 1,
                        "shots": [{"stage": "Rank", "archive_file": "2027-01-02_203000_other.jpg"}],
                    }),
                    json.dumps({
                        "date": "2027-01-02",
                        "at": "2027-01-02 20:40:00",
                        "pid": PID_A,
                        "round": 1,
                        "guild_name": "TargetGuild",
                        "bounty_wan": 400,
                        "shots": [{"stage": "Rank", "archive_file": "2027-01-02_204000_match.jpg"}],
                    }),
                ]) + "\n",
                encoding="utf-8",
            )

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=lambda: None),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                enriched_pids = []
                orig_enrich = rd._enrich_dokan_record

                def spy_enrich(raw, **kw):
                    enriched_pids.append((raw.get("date"), raw.get("pid")))
                    return orig_enrich(raw, **kw)

                with patch.object(rd, "_enrich_dokan_record", side_effect=spy_enrich):
                    recs = rd.load_dokan_records(days=0, date="2027-01-02", pid=PID_A, rotation_dir=rot_dir)

                self.assertEqual(len(recs), 1)
                self.assertEqual(recs[0]["guild_name"], "TargetGuild")
                # Only the 1 matching record was enriched; out-of-window and wrong-pid rows were skipped before enrich!
                self.assertEqual(enriched_pids, [("2027-01-02", PID_A)])

    def test_kekkai_jsonl_and_activation_caches_hit_and_invalidate_on_size_change(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            kekkai_path = rot_dir / "kekkai_records.jsonl"
            kekkai_path.write_text(
                json.dumps({"kind": "utilize", "pid": PID_A, "date": "2027-01-02", "card_type": "taiko"}) + "\n",
                encoding="utf-8",
            )
            cfg_file = cfg_dir / f"{PID_A}.json"
            cfg_file.write_text(json.dumps({"kekkai_activation": {"scheduler": {"enable": True}}}), encoding="utf-8")

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=lambda: None),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                rd.reset_digest_caches()

                inv1, util1 = rd._read_kekkai_jsonl(rotation_dir=rot_dir, target_date="2027-01-02")
                self.assertEqual(util1[PID_A]["card_type"], "taiko")
                en1 = rd._read_kekkai_activation_enabled([PID_A], rotation_dir=rot_dir)
                self.assertTrue(en1[PID_A])

                # Repeat calls hit cache with zero file reads
                with patch.object(Path, "open", side_effect=AssertionError("kekkai jsonl cache should hit")), patch.object(
                    Path, "read_text", side_effect=AssertionError("activation config cache should hit")
                ):
                    inv2, util2 = rd._read_kekkai_jsonl(rotation_dir=rot_dir, target_date="2027-01-02")
                    en2 = rd._read_kekkai_activation_enabled([PID_A], rotation_dir=rot_dir)
                self.assertEqual(util2[PID_A]["card_type"], "taiko")
                self.assertTrue(en2[PID_A])

                # Same mtime_ns but different file size MUST invalidate both caches!
                st_k = kekkai_path.stat()
                kekkai_path.write_text(
                    json.dumps({"kind": "utilize", "pid": PID_A, "date": "2027-01-02", "card_type": "fish", "star": 6}) + "\n",
                    encoding="utf-8",
                )
                os.utime(kekkai_path, ns=(st_k.st_atime_ns, st_k.st_mtime_ns))

                st_c = cfg_file.stat()
                cfg_file.write_text(
                    json.dumps({"kekkai_activation": {"scheduler": {"enable": False}}, "extra": 123}),
                    encoding="utf-8",
                )
                os.utime(cfg_file, ns=(st_c.st_atime_ns, st_c.st_mtime_ns))

                _, util3 = rd._read_kekkai_jsonl(rotation_dir=rot_dir, target_date="2027-01-02")
                en3 = rd._read_kekkai_activation_enabled([PID_A], rotation_dir=rot_dir)
                self.assertEqual(util3[PID_A]["card_type"], "fish")
                self.assertFalse(en3[PID_A])

    def test_prune_jsonl_by_date_atomic_noop_when_clean_and_hooked_in_maintenance(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rot_dir = root / "rotation"
            log_dir = root / "log"
            diag_dir = rot_dir / "diagnostics"
            backup_dir = rot_dir / "backups"
            dokan_dir = rot_dir / "dokan_records"
            for d in (log_dir, diag_dir, backup_dir, dokan_dir):
                d.mkdir(parents=True, exist_ok=True)
            db_path = rot_dir / "accounts.sqlite"
            _init_full_schema(db_path)

            now_dt = datetime(2027, 4, 15, 4, 0, 0, tzinfo=timezone(timedelta(hours=8)))
            dokan_jsonl = dokan_dir / "records.jsonl"
            kekkai_jsonl = rot_dir / "kekkai_records.jsonl"

            # 1. Clean file (no stale rows) -> returns 0 and DOES NOT rewrite file (inode & mtime preserved)
            kekkai_jsonl.write_text(
                json.dumps({"kind": "utilize", "pid": PID_A, "date": "2027-04-01"}) + "\n",
                encoding="utf-8",
            )
            st_before = kekkai_jsonl.stat()

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=_db_ctx_factory(db_path)),
            }
            with isolated_modules(stubs):
                rm = load_module_from_path("module.role_maintenance", REPO_ROOT / "module" / "role_maintenance.py")
                pruned_clean = rm.prune_jsonl_by_date(kekkai_jsonl, keep_days=90, now_dt=now_dt)
                self.assertEqual(pruned_clean, 0)
                st_after = kekkai_jsonl.stat()
                self.assertEqual((st_before.st_ino, st_before.st_mtime_ns), (st_after.st_ino, st_after.st_mtime_ns))

                # 2. Mixed stale (>90d) + fresh rows + malformed line -> prunes ONLY stale rows atomically
                dokan_jsonl.write_text(
                    "\n".join([
                        json.dumps({"date": "2026-10-01", "pid": PID_A, "round": 1}),
                        json.dumps({"at": "2027-01-14 20:30:00", "pid": PID_A, "round": 2}),  # 91 days old -> prune
                        json.dumps({"date": "2027-01-15", "pid": PID_A, "round": 1}),         # exactly 90d -> keep
                        json.dumps({"date": "2027-04-14", "pid": PID_B, "round": 1}),         # fresh -> keep
                        "{unparseable_line_kept_safely",
                    ]) + "\n",
                    encoding="utf-8",
                )
                kekkai_jsonl.write_text(
                    "\n".join([
                        json.dumps({"kind": "utilize", "pid": PID_A, "date": "2026-11-01"}),
                        json.dumps({"kind": "utilize", "pid": PID_A, "date": "2027-04-10"}),
                    ]) + "\n",
                    encoding="utf-8",
                )

                summary = rm.run_daily_maintenance(
                    db_path=db_path,
                    log_dir=log_dir,
                    diag_dir=diag_dir,
                    backup_dir=backup_dir,
                    now_dt=now_dt,
                )
                self.assertEqual(summary["dokan_records_pruned"], 2)
                self.assertEqual(summary["kekkai_records_pruned"], 1)
                self.assertEqual(summary["jsonl_pruned"], 3)

                rem_dokan = [line for line in dokan_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertEqual(len(rem_dokan), 3)
                self.assertIn("2027-01-15", rem_dokan[0])
                self.assertIn("2027-04-14", rem_dokan[1])
                self.assertEqual(rem_dokan[2], "{unparseable_line_kept_safely")

                rem_kekkai = [json.loads(line) for line in kekkai_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertEqual(len(rem_kekkai), 1)
                self.assertEqual(rem_kekkai[0]["date"], "2027-04-10")


if __name__ == "__main__":
    unittest.main()
