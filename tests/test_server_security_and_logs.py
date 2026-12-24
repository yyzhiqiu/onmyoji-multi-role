"""Pure-Python security, reliability, and log tests for module/server/* and module/logger.py."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, time
from pathlib import Path

from tests._helpers import isolated_modules, load_module_from_path, repo_path


class _HTTPException(Exception):
    def __init__(self, status_code: int, detail: object = ""):
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class _DummyRouter:
    def __init__(self, *args, **kwargs):
        self.routes: list[tuple[str, str, object]] = []
        self.prefix = kwargs.get("prefix", "")

    def _reg(self, method: str, path: str):
        def deco(fn):
            self.routes.append((method, self.prefix + path, fn))
            return fn
        return deco

    def get(self, path: str, **kw):
        return self._reg("GET", path)

    def post(self, path: str, **kw):
        return self._reg("POST", path)

    def put(self, path: str, **kw):
        return self._reg("PUT", path)

    def delete(self, path: str, **kw):
        return self._reg("DELETE", path)

    def websocket(self, path: str, **kw):
        return self._reg("WS", path)

    def add_api_route(self, path: str, endpoint, *, methods=None, **kw):
        for m in (methods or ["GET"]):
            self.routes.append((m, self.prefix + path, endpoint))

    def include_router(self, other):
        self.routes.extend(other.routes)


class _DummyJSONResponse:
    def __init__(self, content=None, status_code: int = 200, headers=None):
        self.content = content
        self.status_code = status_code
        self.headers = dict(headers or {})

    async def __call__(self, scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": self.status_code,
            "headers": [(k.lower().encode(), v.encode()) for k, v in self.headers.items()],
        })
        import json
        await send({
            "type": "http.response.body",
            "body": json.dumps(self.content).encode("utf-8"),
        })


class _FakeTimeDelta:
    def __init__(self, days=0, hours=0, minutes=0, seconds=0):
        self.days = days
        self.hours = hours
        self.minutes = minutes
        self.seconds = seconds


def _base_logger_stub():
    return types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        exception=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )


class TestRoleLogs(unittest.TestCase):
    def setUp(self):
        self._ctx = isolated_modules()
        self._ctx.__enter__()
        self.role_logs = load_module_from_path(
            "module.server.role_logs", repo_path("module", "server", "role_logs.py")
        )

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_fixed_phrases_and_regex_patterns(self):
        self.assertEqual(
            self.role_logs.readable("Click too fast to enter the friend's realm pool"),
            "好友结界尚未就绪，稍后重试",
        )
        self.assertEqual(
            self.role_logs.readable("Switch friend list to same_server"),
            "切换好友列表：同区好友",
        )
        self.assertEqual(
            self.role_logs.readable("Swipe (100, 200) -> (300, 400), 0.35S "),
            "滑动 (100, 200) → (300, 400)，耗时 0.35 秒 ",
        )
        self.assertEqual(
            self.role_logs.readable("Appear card class: taiko"),
            "出现卡片类型：taiko",
        )
        self.assertEqual(
            self.role_logs.readable("Selected card class: fish"),
            "已选卡片类型：fish",
        )

    def test_log_levels_respect_word_and_identifier_boundaries(self):
        # Standalone levels in log lines are translated
        line = "2026-01-01 12:00:00 | a.py:0001 |    ERROR | something failed"
        self.assertIn("|    错误 |", self.role_logs.readable(line))
        self.assertIn(" 提醒 ", self.role_logs.readable("2026-01-01  WARNING  check"))
        self.assertIn(" 调试 ", self.role_logs.readable("2026-01-01  DEBUG  trace"))
        self.assertIn(" 严重错误 ", self.role_logs.readable("2026-01-01  CRITICAL  boom"))
        self.assertIn(" 信息 ", self.role_logs.readable("2026-01-01  INFO  ok"))

        # Identifiers, URLs, and filenames must NOT be corrupted
        protected = "DEBUG_MODE=1 url=https://host/ERROR/path MY_CRITICAL_FLAG WARNING_COUNT=3 info_tag"
        self.assertEqual(self.role_logs.readable(protected), protected)

    def test_local_stamp_handles_none_malformed_and_z_suffix(self):
        self.assertEqual(self.role_logs.local_stamp(None), "")
        self.assertEqual(self.role_logs.local_stamp(""), "")
        self.assertEqual(self.role_logs.local_stamp("not-a-timestamp"), "not-a-timestamp")
        self.assertEqual(
            self.role_logs.local_stamp("2026-05-01 00:30:00"),
            "2026-05-01 08:30:00",
        )
        self.assertEqual(
            self.role_logs.local_stamp("2026-05-01T00:30:00Z"),
            "2026-05-01 08:30:00",
        )

    def test_readable_caps_input_length(self):
        self.assertEqual(self.role_logs.readable(None), "")
        big = ("A" * 100000) + "TaskEnd"
        out = self.role_logs.readable(big)
        self.assertLessEqual(len(out), self.role_logs.MAX_READABLE_LEN + 10)
        self.assertTrue(out.endswith("任务结束"))


class TestConfigManagerSecurity(unittest.TestCase):
    def test_path_traversal_and_invalid_names_rejected(self):
        stubs = {
            "module": types.ModuleType("module"),
            "module.logger": types.SimpleNamespace(logger=_base_logger_stub()),
            "module.server": types.ModuleType("module.server"),
        }
        with isolated_modules(stubs):
            cm_mod = load_module_from_path(
                "module.server.config_manager",
                repo_path("module", "server", "config_manager.py"),
            )
            CM = cm_mod.ConfigManager

            with tempfile.TemporaryDirectory() as td:
                cfg_dir = Path(td) / "config"
                cfg_dir.mkdir()
                (cfg_dir / "template.json").write_text('{"ok": true}', encoding="utf-8")
                outside = Path(td) / "secret.json"
                outside.write_text('{"secret": 1}', encoding="utf-8")

                # Symlink escaping config directory
                escape_link = cfg_dir / "escaped.json"
                escape_link.symlink_to(outside)

                bad_names = [
                    "",
                    "../secret",
                    "../../etc/passwd",
                    "/etc/passwd",
                    "a/b",
                    "a\\b",
                    "foo.json",
                    "foo bar",
                    "a" * 65,
                    "bad\x00name",
                ]
                for bad in bad_names:
                    with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                        CM.resolve_config_path(bad, config_dir=cfg_dir)
                    with self.assertRaises(ValueError):
                        CM.copy(bad, "template", config_dir=cfg_dir)
                    with self.assertRaises(ValueError):
                        CM.rename(bad, "oas2", config_dir=cfg_dir)
                    with self.assertRaises(ValueError):
                        CM.delete(bad, config_dir=cfg_dir)

                # Escaping symlink rejected by resolve().is_relative_to(base)
                with self.assertRaises(ValueError):
                    CM.resolve_config_path("escaped", config_dir=cfg_dir)
                with self.assertRaises(ValueError):
                    CM.read_config_text("escaped", config_dir=cfg_dir)

                # Template cannot be overwritten, renamed, or deleted
                with self.assertRaises(ValueError):
                    CM.copy("template", "template", config_dir=cfg_dir)
                with self.assertRaises(ValueError):
                    CM.rename("template", "oas9", config_dir=cfg_dir)
                with self.assertRaises(ValueError):
                    CM.delete("template", config_dir=cfg_dir)

                # Valid operations succeed cleanly
                CM.copy("oas1", "template", config_dir=cfg_dir)
                self.assertEqual(CM.read_config_text("oas1", config_dir=cfg_dir), '{"ok": true}')
                self.assertTrue(CM.rename("oas1", "oas2", config_dir=cfg_dir))
                self.assertTrue(CM.delete("oas2", config_dir=cfg_dir))


class TestScriptRouterAndProcessHardening(unittest.TestCase):
    def _load_script_router(self, fake_mm=None):
        stubs = {
            "fastapi": types.SimpleNamespace(
                APIRouter=_DummyRouter,
                HTTPException=_HTTPException,
                WebSocket=object,
                WebSocketDisconnect=Exception,
            ),
            "fastapi.responses": types.SimpleNamespace(PlainTextResponse=lambda text, **k: (text, k)),
            "pydantic": types.SimpleNamespace(BaseModel=object, StrictBool=bool),
            "module": types.ModuleType("module"),
            "module.role_store": types.SimpleNamespace(Issue=RuntimeError),
            "module.config": types.ModuleType("module.config"),
            "module.config.utils": types.SimpleNamespace(convert_to_underscore=lambda s: s.lower()),
            "module.logger": types.SimpleNamespace(logger=_base_logger_stub()),
            "module.server": types.ModuleType("module.server"),
            "module.server.config_manager": load_module_from_path(
                "module.server.config_manager", repo_path("module", "server", "config_manager.py")
            ),
            "module.server.script_process": types.SimpleNamespace(
                ScriptProcess=object,
                ScriptState=types.SimpleNamespace(INACTIVE=0, RUNNING=1, WARNING=2),
            ),
            "module.server.main_manager": types.SimpleNamespace(mm=fake_mm or types.SimpleNamespace(script_process={})),
            "tasks": types.ModuleType("tasks"),
            "tasks.Component": types.ModuleType("tasks.Component"),
            "tasks.Component.config_base": types.SimpleNamespace(TimeDelta=_FakeTimeDelta),
        }
        return stubs

    def test_parse_typed_value_time_delta_and_boolean_and_routes(self):
        with isolated_modules():
            stubs = {
                "module": types.ModuleType("module"),
                "module.logger": types.SimpleNamespace(logger=_base_logger_stub()),
                "module.server": types.ModuleType("module.server"),
            }
        # Run fully inside one isolated context
        with isolated_modules({
            "module": types.ModuleType("module"),
            "module.logger": types.SimpleNamespace(logger=_base_logger_stub()),
            "module.server": types.ModuleType("module.server"),
        }):
            cm_mod = load_module_from_path(
                "module.server.config_manager", repo_path("module", "server", "config_manager.py")
            )
            calls = []

            class _FakeMM:
                script_process = {}

                def __init__(self):
                    self.delay_calls = []

                def all_script_files(self):
                    return ["oas1"]

                def config_cache(self, name):
                    return types.SimpleNamespace(
                        task_delay=lambda **kw: self.delay_calls.append(kw),
                    )

                async def start_process(self, name):
                    calls.append(("start", name))

                async def stop_process(self, name):
                    calls.append(("stop", name))

            fake_mm = _FakeMM()
            fake_mm.script_process["oas1"] = types.SimpleNamespace(
                state=1,
                broadcast_state=lambda payload: asyncio.sleep(0),
            )
            sys.modules["fastapi"] = types.SimpleNamespace(
                APIRouter=_DummyRouter,
                HTTPException=_HTTPException,
                WebSocket=object,
                WebSocketDisconnect=Exception,
            )
            sys.modules["fastapi.responses"] = types.SimpleNamespace(PlainTextResponse=lambda t, **k: (t, k))
            sys.modules["pydantic"] = types.SimpleNamespace(BaseModel=object, StrictBool=bool)
            sys.modules["module.role_store"] = types.SimpleNamespace(Issue=RuntimeError)
            sys.modules["module.config"] = types.ModuleType("module.config")
            sys.modules["module.config.utils"] = types.SimpleNamespace(convert_to_underscore=lambda s: s.lower())
            sys.modules["module.server.config_manager"] = cm_mod
            sys.modules["module.server.script_process"] = types.SimpleNamespace(
                ScriptProcess=object,
                ScriptState=types.SimpleNamespace(INACTIVE=0, RUNNING=1, WARNING=2),
            )
            sys.modules["module.server.main_manager"] = types.SimpleNamespace(mm=fake_mm)
            sys.modules["tasks"] = types.ModuleType("tasks")
            sys.modules["tasks.Component"] = types.ModuleType("tasks.Component")
            sys.modules["tasks.Component.config_base"] = types.SimpleNamespace(TimeDelta=_FakeTimeDelta)

            sr = load_module_from_path(
                "module.server.script_router", repo_path("module", "server", "script_router.py")
            )

            # Verify time_delta parses multi-digit days and validates clock bounds
            td1 = sr.parse_typed_value("time_delta", "00 01:02:03")
            self.assertEqual((td1.days, td1.hours, td1.minutes, td1.seconds), (0, 1, 2, 3))
            td2 = sr.parse_typed_value("time_delta", "12 23:59:59")
            self.assertEqual((td2.days, td2.hours, td2.minutes, td2.seconds), (12, 23, 59, 59))
            td3 = sr.parse_typed_value("time_delta", "105 00:30:00")
            self.assertEqual((td3.days, td3.hours, td3.minutes, td3.seconds), (105, 0, 30, 0))
            for bad_td in ("12 24:00:00", "00 00:60:00", "1000 00:00:00", "bad", "01 1:02:03"):
                with self.assertRaises(ValueError, msg=bad_td):
                    sr.parse_typed_value("time_delta", bad_td)

            # Strict boolean parsing
            self.assertIs(sr.parse_typed_value("boolean", "true"), True)
            self.assertIs(sr.parse_typed_value("boolean", "FALSE"), False)
            self.assertIs(sr.parse_typed_value("boolean", "1"), True)
            self.assertIs(sr.parse_typed_value("boolean", "0"), False)
            self.assertIs(sr.parse_typed_value("boolean", True), True)
            for bad_bool in ("yes", "no", "maybe", "2", ""):
                with self.assertRaises(ValueError, msg=bad_bool):
                    sr.parse_typed_value("boolean", bad_bool)

            # Reject bool for integer/number and NaN/inf for number
            with self.assertRaises(ValueError):
                sr.parse_typed_value("integer", True)
            with self.assertRaises(ValueError):
                sr.parse_typed_value("number", "nan")
            with self.assertRaises(ValueError):
                sr.parse_typed_value("number", "inf")
            with self.assertRaises(ValueError):
                sr.parse_typed_value("unknown_type", "1")

            # Sensitive arg detection
            self.assertTrue(sr.is_sensitive_arg("notify_config", "config"))
            self.assertTrue(sr.is_sensitive_arg("general", "api_token"))
            self.assertFalse(sr.is_sensitive_arg("activation_config", "card_type"))

            # Unique handler names & dead SSE routes removed
            self.assertTrue(hasattr(sr, "get_script_task_args"))
            self.assertTrue(hasattr(sr, "set_script_task_value"))
            self.assertFalse(hasattr(sr, "script_task_state"))
            self.assertFalse(hasattr(sr, "script_task_log"))
            route_paths = {p for _, p, _ in sr.script_app.routes}
            self.assertNotIn("/{script_name}/state", route_paths)
            self.assertNotIn("/{script_name}/log", route_paths)

            # start/stop await coroutines properly
            asyncio.run(sr.script_start("oas1"))
            asyncio.run(sr.script_stop("oas1"))
            self.assertEqual(calls, [("start", "oas1"), ("stop", "oas1")])

            # sync_next_run validates date format -> 400
            with self.assertRaises(_HTTPException) as ctx:
                asyncio.run(sr.sync_next_run("oas1", "Delegation", "not-a-date"))
            self.assertEqual(ctx.exception.status_code, 400)

    def test_ws_manager_parallel_timeout_and_lazy_main_manager(self):
        stubs = {
            "fastapi": types.SimpleNamespace(WebSocket=object, WebSocketDisconnect=Exception),
            "starlette": types.ModuleType("starlette"),
            "starlette.websockets": types.SimpleNamespace(
                WebSocketState=types.SimpleNamespace(CONNECTED=1, DISCONNECTED=2)
            ),
            "module": types.ModuleType("module"),
            "module.logger": types.SimpleNamespace(logger=_base_logger_stub()),
            "module.config": types.ModuleType("module.config"),
            "module.config.config": types.SimpleNamespace(Config=object),
            "module.server": types.ModuleType("module.server"),
        }
        with isolated_modules(stubs):
            ws_mod = load_module_from_path(
                "module.server.script_websocket", repo_path("module", "server", "script_websocket.py")
            )
            ws_mod.SEND_TIMEOUT_SECONDS = 0.05

            class _SlowWS:
                client_state = 1
                closed = False

                async def send_text(self, msg):
                    await asyncio.sleep(5)

                async def close(self):
                    self.closed = True

            class _FastWS:
                client_state = 1
                received = []

                async def send_text(self, msg):
                    self.received.append(msg)

                async def close(self):
                    pass

            mgr = ws_mod.ScriptWSManager()
            slow = _SlowWS()
            fast = _FastWS()
            mgr.active_connections = [slow, fast]
            asyncio.run(mgr.broadcast("hello"))
            self.assertEqual(fast.received, ["hello"])
            self.assertTrue(slow.closed)
            self.assertEqual(mgr.active_connections, [fast])

            # MainManager must NOT spawn push_data_thread or eagerly allocate ScriptProcess
            cm_mod = load_module_from_path(
                "module.server.config_manager", repo_path("module", "server", "config_manager.py")
            )
            sys.modules["module.server.config_manager"] = cm_mod
            sp_mod = load_module_from_path(
                "module.server.script_process", repo_path("module", "server", "script_process.py")
            )
            sys.modules["module.server.script_process"] = sp_mod
            mm_mod = load_module_from_path(
                "module.server.main_manager", repo_path("module", "server", "main_manager.py")
            )
            self.assertEqual(mm_mod.mm.script_process, {})
            self.assertFalse(hasattr(mm_mod.mm, "push_data_thread"))


class TestRoleRoutesHardeningAndTailer(unittest.TestCase):
    def _load_routes(self, *, has_catalog_public=True):
        refresh_calls = []
        delay_calls = []
        set_calls = []

        class _FakeConfig:
            def __init__(self, pid):
                self.pid = pid
                self.gui_menu_list = {"Guild": ["KekkaiUtilize"]}
                self.model = types.SimpleNamespace(
                    script_task=lambda task: {
                        "scheduler": [{"name": "enable", "value": True}],
                        "utilize_config": [{"name": "notify_config_token", "value": "x"}],
                    }
                )

            def task_delay(self, **kw):
                delay_calls.append(kw)

        class _DbCtx:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, *a):
                return types.SimpleNamespace(fetchone=lambda: [""])

        profiles_ns = types.SimpleNamespace(
            PATTERN=re.compile(r"^r[0-9a-f]{24}$"),
            CONFIG=Path("/tmp"),
            refresh=lambda: refresh_calls.append(True),
            available=lambda: [{"id": "r" + "a" * 24}],
            public=lambda r, effective_quiet=None: {"id": r["id"], "fallback": True},
            get=lambda pid: (_ for _ in ()).throw(KeyError("missing")) if pid.endswith("0") else {"id": pid},
            copy_task_groups=lambda tpid, task_key, patch: (_ for _ in ()).throw(RuntimeError("internal secret path /etc/foo")),
        )
        if has_catalog_public:
            profiles_ns.catalog_public = lambda: [{"id": "r" + "a" * 24, "batched": True}]

        async def _fake_set_val(*a):
            set_calls.append(a)
            return True

        stubs = {
            "fastapi": types.SimpleNamespace(
                APIRouter=_DummyRouter,
                Body=lambda **k: None,
                Depends=lambda fn: fn,
                HTTPException=_HTTPException,
                WebSocket=object,
                WebSocketDisconnect=Exception,
            ),
            "fastapi.responses": types.SimpleNamespace(FileResponse=object, PlainTextResponse=object),
            "pydantic": types.SimpleNamespace(BaseModel=object, StrictStr=str),
            "module": types.ModuleType("module"),
            "module.role_profiles": profiles_ns,
            "module.role_quiet": types.SimpleNamespace(
                load_windows_map=lambda: {},
                effective_windows_by_role=lambda rows, wmap: {},
            ),
            "module.role_store": types.SimpleNamespace(
                database=lambda: _DbCtx(),
                active_scan_msg=lambda db: "ok",
            ),
            "module.config": types.ModuleType("module.config"),
            "module.config.config": types.SimpleNamespace(Config=_FakeConfig),
            "module.config.utils": types.SimpleNamespace(convert_to_underscore=lambda s: s.lower()),
            "module.server": types.ModuleType("module.server"),
            "module.server.script_router": types.SimpleNamespace(
                script_test=lambda: None,
                script_menu=lambda: None,
                set_script_task_value=_fake_set_val,
            ),
            "module.server.role_logs": types.SimpleNamespace(readable=lambda s: s, local_stamp=lambda s: s),
            "module.server.home_router": types.SimpleNamespace(
                home_menu=lambda: None,
                home_test=lambda: None,
                additional_translate=lambda: {},
            ),
        }
        return stubs, refresh_calls, delay_calls, set_calls

    def test_catalog_no_refresh_chinese_translate_removed_and_sync_next(self):
        stubs, refresh_calls, delay_calls, set_calls = self._load_routes(has_catalog_public=True)
        with isolated_modules(stubs):
            rr = load_module_from_path(
                "module.server.role_routes", repo_path("module", "server", "role_routes.py")
            )
            res = rr.catalog()
            self.assertEqual(refresh_calls, [])
            self.assertEqual(res["roles"], [{"id": "r" + "a" * 24, "batched": True}])

            # chinese_translate route is completely gone
            all_paths = [p for _, p, _ in rr.router.routes]
            self.assertFalse(any("chinese_translate" in p for p in all_paths))

            # set_value accepts BOTH JSON body and legacy query params, and redacts sensitive args in logs
            pid = "r" + "a" * 24
            with self.assertLogs("oas.role_routes", level="INFO") as log_cap:
                body_obj = types.SimpleNamespace(types="string", value="super-secret-tok-123")
                ok1 = asyncio.run(
                    rr.set_value(pid, "KekkaiUtilize", "utilize_config", "notify_config_token", body=body_obj)
                )
                self.assertTrue(ok1)
            self.assertTrue(any("<redacted>" in line for line in log_cap.output))
            self.assertFalse(any("super-secret-tok-123" in line for line in log_cap.output))

            ok2 = asyncio.run(
                rr.set_value(pid, "KekkaiUtilize", "scheduler", "enable", types="boolean", value="true", body=None)
            )
            self.assertTrue(ok2)
            self.assertEqual(len(set_calls), 2)

            # sync_next catches ValueError -> 400 and passes server=False when explicit target_dt is given
            with self.assertRaises(_HTTPException) as ctx400:
                rr.sync_next(pid, "KekkaiUtilize", "2026-99-99 00:00:00")
            self.assertEqual(ctx400.exception.status_code, 400)

            self.assertTrue(rr.sync_next(pid, "KekkaiUtilize", "2026-12-25 08:00:00"))
            self.assertEqual(delay_calls[-1]["server"], False)
            self.assertEqual(delay_calls[-1]["target"], datetime(2026, 12, 25, 8, 0, 0))

            # copy_task_to never leaks internal exception text in skipped
            copy_req = types.SimpleNamespace(targets=["r" + "b" * 24, "bad-pid"])
            with self.assertLogs("oas.role_routes", level="ERROR"):
                out = rr.copy_task_to(pid, "KekkaiUtilize", copy_req)
            self.assertEqual(out["copied"], [])
            self.assertEqual(len(out["skipped"]), 2)
            for item in out["skipped"]:
                self.assertNotIn("/etc/foo", item["reason"])
                self.assertNotIn("internal secret", item["reason"])

    def test_log_tailer_utf8_alignment_and_truncation(self):
        stubs, _, _, _ = self._load_routes(has_catalog_public=False)
        with isolated_modules(stubs):
            rr = load_module_from_path(
                "module.server.role_routes", repo_path("module", "server", "role_routes.py")
            )
            # Also verify fallback catalog path works when catalog_public is absent
            res = rr.catalog()
            self.assertEqual(res["roles"], [{"id": "r" + "a" * 24, "fallback": True}])

            tailer = rr._LogTailer(initial_bytes=20, read_chunk=64)
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "log.txt"
                # Write multi-byte UTF-8 Chinese lines larger than initial_bytes
                p.write_text("第一行很长的日志内容\n第二行测试\n第三行完成\n", encoding="utf-8")
                first = tailer.read_next(p)
                # Must NOT contain replacement character U+FFFD from split UTF-8 byte
                self.assertNotIn("\ufffd", first)
                self.assertIn("第三行完成", first)

                # Write partial multi-byte UTF-8 line (no newline yet) then complete it
                raw_line = "第四行中文校验\n".encode("utf-8")
                with p.open("ab") as fh:
                    fh.write(raw_line[:5])  # splits mid-character!
                mid = tailer.read_next(p)
                self.assertEqual(mid, "")
                with p.open("ab") as fh:
                    fh.write(raw_line[5:])
                completed = tailer.read_next(p)
                self.assertEqual(completed, "第四行中文校验")

                # Truncate file in place -> tailer resets offset to 0 cleanly
                p.write_text("截断后的新日志\n", encoding="utf-8")
                after_trunc = tailer.read_next(p)
                self.assertEqual(after_trunc, "截断后的新日志")


class TestAppMiddlewaresAndLogger(unittest.TestCase):
    def _load_app_module(self, *, dev_tools="0"):
        class _DummyFastAPI:
            def __init__(self, **kw):
                self.state = types.SimpleNamespace()
                self.middlewares = []
                self.routers = []
                self.mounts = []
                self.routes = []
                self.exception_handlers = {}

            def add_middleware(self, cls, **kw):
                self.middlewares.append((cls, kw))

            def include_router(self, r):
                self.routers.append(r)

            def mount(self, path, app, name=None):
                self.mounts.append((path, app, name))

            def get(self, path, **kw):
                def deco(fn):
                    self.routes.append(("GET", path, fn))
                    return fn
                return deco

            def exception_handler(self, exc_cls):
                def deco(fn):
                    self.exception_handlers[exc_cls] = fn
                    return fn
                return deco

        class _DummyStatic:
            def __init__(self, directory, html=False):
                self.directory = directory
                self.html = html

            def file_response(self, *a, **kw):
                return types.SimpleNamespace(headers={})

        home_router_obj = object()
        tool_router_obj = object()
        role_router_obj = object()
        script_router_obj = object()

        class _FakeMM:
            shutdown_called = False

            async def shutdown(self):
                self.shutdown_called = True

        fake_mm = _FakeMM()
        stubs = {
            "fastapi": types.SimpleNamespace(FastAPI=_DummyFastAPI, Request=object),
            "fastapi.middleware": types.ModuleType("fastapi.middleware"),
            "fastapi.middleware.cors": types.SimpleNamespace(CORSMiddleware=type("CORSMiddleware", (), {})),
            "starlette": types.ModuleType("starlette"),
            "starlette.status": types.SimpleNamespace(
                HTTP_200_OK=200,
                HTTP_308_PERMANENT_REDIRECT=308,
                HTTP_400_BAD_REQUEST=400,
                HTTP_401_UNAUTHORIZED=401,
                HTTP_413_REQUEST_ENTITY_TOO_LARGE=413,
                HTTP_500_INTERNAL_SERVER_ERROR=500,
                HTTP_503_SERVICE_UNAVAILABLE=503,
            ),
            "starlette.responses": types.SimpleNamespace(
                JSONResponse=_DummyJSONResponse,
                RedirectResponse=lambda url, status_code=307: types.SimpleNamespace(url=url, status_code=status_code),
            ),
            "starlette.staticfiles": types.SimpleNamespace(StaticFiles=_DummyStatic),
            "module": types.ModuleType("module"),
            "module.logger": types.SimpleNamespace(logger=_base_logger_stub()),
            "module.server": types.ModuleType("module.server"),
            "module.server.main_manager": types.SimpleNamespace(mm=fake_mm),
            "module.server.role_routes": types.SimpleNamespace(router=role_router_obj),
            "module.server.script_router": types.SimpleNamespace(script_app=script_router_obj),
            "module.server.home_router": types.SimpleNamespace(home_app=home_router_obj),
            "module.server.tool_router": types.SimpleNamespace(tool_app=tool_router_obj),
            "module.server.setting": types.SimpleNamespace(State=types.SimpleNamespace()),
        }
        return stubs, fake_mm, home_router_obj, tool_router_obj

    def test_internal_token_max_body_cors_dev_tools_and_shutdown(self):
        stubs, fake_mm, home_obj, tool_obj = self._load_app_module()
        old_env = {k: os.environ.get(k) for k in ("OAS_ENABLE_DEV_TOOLS", "OAS_CORS_ORIGINS", "ENGINE_INTERNAL_TOKEN")}
        os.environ["OAS_ENABLE_DEV_TOOLS"] = "0"
        os.environ["OAS_CORS_ORIGINS"] = ""
        os.environ["ENGINE_INTERNAL_TOKEN"] = ""
        try:
            with isolated_modules(stubs):
                app_mod = load_module_from_path(
                    "module.server.app", repo_path("module", "server", "app.py")
                )
                # Default: NO CORS middleware, NO home_app, NO tool_app; /workbench IS mounted
                mw_classes = [cls.__name__ for cls, _ in app_mod.app.middlewares]
                self.assertNotIn("CORSMiddleware", mw_classes)
                self.assertIn("InternalTokenMiddleware", mw_classes)
                self.assertIn("MaxBodySizeMiddleware", mw_classes)
                self.assertNotIn(home_obj, app_mod.app.routers)
                self.assertNotIn(tool_obj, app_mod.app.routers)
                self.assertTrue(any(p == "/workbench" for p, _, _ in app_mod.app.mounts))

                # Test InternalTokenMiddleware on HTTP + WS
                reached = []

                async def inner(scope, receive, send):
                    reached.append(scope["path"])
                    await send({"type": "http.response.start", "status": 200, "headers": []})

                tok_mw = app_mod.InternalTokenMiddleware(inner, token_getter=lambda: "secret-xyz")
                sent = []

                async def send_cap(msg):
                    sent.append(msg)

                async def dummy_recv():
                    return {"type": "http.request", "body": b"", "more_body": False}

                # Exempt /healthz passes without token
                asyncio.run(tok_mw({"type": "http", "path": "/healthz", "headers": []}, dummy_recv, send_cap))
                self.assertEqual(reached[-1], "/healthz")

                # Non-exempt HTTP without token -> 401
                sent.clear()
                asyncio.run(tok_mw({"type": "http", "path": "/role-catalog", "headers": []}, dummy_recv, send_cap))
                self.assertEqual(sent[0]["status"], 401)

                # Non-exempt HTTP with right token -> 200
                sent.clear()
                asyncio.run(
                    tok_mw(
                        {"type": "http", "path": "/role-catalog", "headers": [(b"x-engine-token", b"secret-xyz")]},
                        dummy_recv,
                        send_cap,
                    )
                )
                self.assertEqual(sent[0]["status"], 200)

                # WebSocket without token -> close 4401
                sent.clear()
                asyncio.run(tok_mw({"type": "websocket", "path": "/rp/r1/ws/oas1", "headers": []}, dummy_recv, send_cap))
                self.assertEqual(sent[0], {"type": "websocket.close", "code": 4401})

                # MaxBodySizeMiddleware rejects both Content-Length and streamed chunks > limit
                body_mw = app_mod.MaxBodySizeMiddleware(inner, max_bytes=16)
                sent.clear()
                asyncio.run(
                    body_mw(
                        {"type": "http", "path": "/x", "headers": [(b"content-length", b"999")]},
                        dummy_recv,
                        send_cap,
                    )
                )
                self.assertEqual(sent[0]["status"], 413)

                chunks = iter([
                    {"type": "http.request", "body": b"0123456789", "more_body": True},
                    {"type": "http.request", "body": b"0123456789", "more_body": False},
                ])

                async def drain_inner(scope, receive, send):
                    while True:
                        msg = await receive()
                        if not msg.get("more_body"):
                            break
                    await send({"type": "http.response.start", "status": 200, "headers": []})

                body_mw2 = app_mod.MaxBodySizeMiddleware(drain_inner, max_bytes=16)
                sent.clear()
                asyncio.run(
                    body_mw2(
                        {"type": "http", "path": "/x", "headers": []},
                        lambda: asyncio.sleep(0, result=next(chunks)),
                        send_cap,
                    )
                )
                self.assertEqual(sent[0]["status"], 413)

                # global_exception_handler returns opaque error_id, never leaks exc.args
                fake_req = types.SimpleNamespace(method="GET", url=types.SimpleNamespace(path="/boom"))
                resp = asyncio.run(app_mod.global_exception_handler(fake_req, RuntimeError("db password=leaked")))
                self.assertEqual(resp.status_code, 500)
                self.assertIn("error_id", resp.content)
                self.assertNotIn("leaked", str(resp.content))

                # on_shutdown catches TimeoutExpired and calls kill() + wait()
                kill_events = []

                class _StuckProc:
                    def poll(self):
                        return None

                    def terminate(self):
                        kill_events.append("terminate")

                    def wait(self, timeout=None):
                        kill_events.append(("wait", timeout))
                        if timeout == 15:
                            raise subprocess.TimeoutExpired("cmd", 15)
                        return -9

                    def kill(self):
                        kill_events.append("kill")

                app_mod.app.state.role_dispatcher = _StuckProc()
                asyncio.run(app_mod.on_shutdown())
                self.assertEqual(kill_events, ["terminate", ("wait", 15), "kill", ("wait", 5)])
                self.assertTrue(fake_mm.shutdown_called)
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_logger_tracebacks_show_locals_defaults_false(self):
        src = repo_path("module", "logger.py").read_text(encoding="utf-8")
        self.assertIn("OAS_DEBUG_LOCALS", src)
        self.assertNotIn("tracebacks_show_locals=True", src)
        self.assertGreaterEqual(src.count("tracebacks_show_locals=_SHOW_TRACEBACK_LOCALS"), 3)


if __name__ == "__main__":
    unittest.main()
