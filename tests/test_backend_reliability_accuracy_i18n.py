"""Pure-Python unit tests for backend reliability, data accuracy, live step, and i18n fixes."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path

PID_1 = "r000000000000000000000011"
PID_2 = "r000000000000000000000012"
PID_ARCHIVED = "r000000000000000000000019"


def _stub_mod(name: str, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _logger_stub():
    return types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        exception=lambda *a, **k: None,
    )


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _HTTPException(Exception):
    def __init__(self, status_code: int, detail: object = ""):
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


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
        await send({
            "type": "http.response.body",
            "body": json.dumps(self.content, ensure_ascii=False).encode("utf-8"),
        })


def _db_ctx_factory(db_path: Path):
    @contextmanager
    def _db():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    return _db


def _init_board_schema(db_path: Path) -> None:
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


class TestDeliverable1RecentLogAndTranslations(unittest.TestCase):
    def test_recent_log_keeps_raw_ascii_task_codes_in_header_and_translates_body_only(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)
            with db_ctx() as db:
                db.execute(
                    "INSERT INTO history(task, due, a, zone, status, stamp) VALUES(?,?,?,?,?,?)",
                    ("KekkaiUtilize", "d1", "acct_1", "一区", "已核实新寄养位被占用", "2026-12-28 02:00:00"),
                )
                db.execute(
                    "INSERT INTO history(task, due, a, zone, status, stamp) VALUES(?,?,?,?,?,?)",
                    ("KekkaiActivation", "d2", "acct_1", "一区", "上卡成功，游戏已确认激活", "2026-12-28 03:00:00"),
                )
                db.execute(
                    "INSERT INTO history(task, due, a, zone, status, stamp) VALUES(?,?,?,?,?,?)",
                    ("Delegation", "d3", "acct_1", "一区", "式神委派检查结束", "2026-12-28 04:00:00"),
                )

            role_logs_mod = load_module_from_path(
                "module.server.role_logs", REPO_ROOT / "module" / "server" / "role_logs.py"
            )

            async def fake_native_recent(pid):
                body = (
                    "2026-12-28 12:00:00  INFO  Start battle\n"
                    "2026-12-28 12:00:05  WARNING  False battle\n"
                    "2026-12-28 12:00:08  INFO  KekkaiUtilize done\n"
                ).encode("utf-8")
                return types.SimpleNamespace(body=body)

            stubs = {
                "fastapi": _stub_mod(
                    "fastapi",
                    APIRouter=_DummyRouter,
                    Body=lambda **k: None,
                    Depends=lambda fn: fn,
                    HTTPException=_HTTPException,
                    WebSocket=object,
                    WebSocketDisconnect=Exception,
                ),
                "fastapi.responses": _stub_mod(
                    "fastapi.responses",
                    FileResponse=object,
                    PlainTextResponse=lambda text, **kw: types.SimpleNamespace(body=text, headers=kw.get("headers", {})),
                ),
                "pydantic": _stub_mod("pydantic", BaseModel=object, StrictStr=str),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    PATTERN=re.compile(r"^r[0-9a-f]{24}$"),
                    get=lambda pid: {"id": pid, "account": "acct_1", "zone": "一区", "name": "角色甲"},
                ),
                "module.role_store": _stub_mod("module.role_store", database=db_ctx),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=object),
                "module.config.utils": _stub_mod("module.config.utils", convert_to_underscore=lambda s: s.lower()),
                "module.server": _stub_mod("module.server", __path__=[]),
                "module.server.script_router": _stub_mod(
                    "module.server.script_router",
                    script_test=lambda: None,
                    script_menu=lambda: None,
                    recent_log=fake_native_recent,
                ),
                "module.server.role_logs": role_logs_mod,
                "module.server.home_router": _stub_mod(
                    "module.server.home_router",
                    home_menu=lambda: None,
                    home_test=lambda: None,
                    additional_translate=lambda: {},
                ),
            }
            with isolated_modules(stubs):
                rr = load_module_from_path("module.server.role_routes", REPO_ROOT / "module" / "server" / "role_routes.py")
                resp = asyncio.run(rr.recent(PID_1))

            header_part, body_part = resp.body.split("\n\n", 1)
            # Header MUST retain raw ASCII task codes for Workbench HISTORY_LINE_RE
            self.assertIn("  KekkaiUtilize  ", header_part)
            self.assertIn("  KekkaiActivation  ", header_part)
            self.assertIn("  Delegation  ", header_part)
            # Body MUST be translated to Chinese
            self.assertIn("开始战斗", body_part)
            self.assertIn("战斗失败", body_part)
            self.assertIn("蹭卡", body_part)

    def test_role_logs_expanded_task_translations(self):
        with isolated_modules():
            rl = load_module_from_path("module.server.role_logs", REPO_ROOT / "module" / "server" / "role_logs.py")
            cases = [
                ("False battle", "战斗失败"),
                ("Start battle", "开始战斗"),
                ("Try click fire, remain times[3]", "尝试点击进攻，剩余次数：3"),
                ("Battle success reward dismiss timeout", "战斗胜利奖励关闭超时"),
                ("Start attach area [4]", "开始进攻第 4 号结界"),
                ("Current count: 12", "当前第 12 场战斗"),
                ("RyouToppa is 100%", "今日寮突破已 100% 攻破"),
                ("We have no chance to attack", "当前无进攻机会"),
                ("All areas are not available", "当前屏结界均不可进攻"),
                ("There is no boss could be challenged", "当前没有可挑战的地域鬼王"),
                ("Today is the Kirin day", "今日狩猎为麒麟"),
                ("Today is the Netherworld day", "今日狩猎为阴界之门"),
                ("Touch fish save all success", "摸鱼奖励已全部领取"),
                ("Broken amulet:Count[50], Remain[120]", "破碎符咒召唤：已抽 50 次，剩余 120 张"),
                ("Lantern 2 is box", "第 2 盏灯笼为宝箱"),
                ("Boss not found, re-enter demon encounter map (round 2/3)", "未找到首领，重新进入逢魔地图（第 2/3 轮）"),
                ("Buy a mystery amulet for 50 jade", "花费 50 勾玉购买神秘的符咒"),
            ]
            for raw, expected in cases:
                self.assertEqual(rl.readable(raw), expected, f"Failed translating: {raw!r}")

    def test_http_errors_localized_in_script_router_and_app(self):
        with isolated_modules({
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.server": _stub_mod("module.server", __path__=[]),
        }):
            cm_mod = load_module_from_path(
                "module.server.config_manager", REPO_ROOT / "module" / "server" / "config_manager.py"
            )
            sys.modules["fastapi"] = _stub_mod(
                "fastapi",
                APIRouter=_DummyRouter,
                HTTPException=_HTTPException,
                WebSocket=object,
                WebSocketDisconnect=Exception,
            )
            sys.modules["fastapi.responses"] = _stub_mod("fastapi.responses", PlainTextResponse=lambda t, **k: (t, k))
            sys.modules["pydantic"] = _stub_mod("pydantic", BaseModel=object, StrictBool=bool)
            sys.modules["module.role_store"] = _stub_mod("module.role_store", Issue=RuntimeError)
            sys.modules["module.config"] = _stub_mod("module.config", __path__=[])
            sys.modules["module.config.utils"] = _stub_mod("module.config.utils", convert_to_underscore=lambda s: s.lower())
            sys.modules["module.server.config_manager"] = cm_mod
            sys.modules["module.server.script_process"] = _stub_mod(
                "module.server.script_process",
                ScriptProcess=object,
                ScriptState=types.SimpleNamespace(INACTIVE=0, RUNNING=1, WARNING=2),
            )
            sys.modules["module.server.main_manager"] = _stub_mod(
                "module.server.main_manager",
                mm=types.SimpleNamespace(script_process={}, all_script_files=lambda: ["oas1"]),
            )
            sys.modules["tasks"] = _stub_mod("tasks", __path__=[])
            sys.modules["tasks.Component"] = _stub_mod("tasks.Component", __path__=[])
            sys.modules["tasks.Component.config_base"] = _stub_mod("tasks.Component.config_base", TimeDelta=object)

            sr = load_module_from_path("module.server.script_router", REPO_ROOT / "module" / "server" / "script_router.py")
            with self.assertRaises(_HTTPException) as ctx:
                asyncio.run(sr.set_script_task_value("oas1", "Dokan", "dokan_config", "min_bounty", "integer", "abc"))
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn("参数格式错误", str(ctx.exception.detail))
            self.assertNotIn("Argument type error", str(ctx.exception.detail))

            with self.assertRaises(_HTTPException) as ctx_s:
                asyncio.run(sr.set_script_task_value("oas1", "Dokan", "notify_config", "api_token", "boolean", "bad"))
            self.assertEqual(ctx_s.exception.status_code, 400)
            self.assertIn("敏感参数", str(ctx_s.exception.detail))

        # Test app.py localized responses (413 & 500)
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
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.server": _stub_mod("module.server", __path__=[]),
            "module.server.main_manager": _stub_mod("module.server.main_manager", mm=object()),
            "module.server.role_routes": _stub_mod("module.server.role_routes", router=object()),
            "module.server.script_router": _stub_mod("module.server.script_router", script_app=object()),
            "module.server.setting": _stub_mod("module.server.setting", State=types.SimpleNamespace()),
        }
        with isolated_modules(stubs):
            app_mod = load_module_from_path("module.server.app", REPO_ROOT / "module" / "server" / "app.py")
            fake_req = types.SimpleNamespace(method="GET", url=types.SimpleNamespace(path="/boom"))
            resp500 = asyncio.run(app_mod.global_exception_handler(fake_req, RuntimeError("secret")))
            self.assertEqual(resp500.status_code, 500)
            self.assertEqual(resp500.content["message"], "服务内部异常，请稍后重试")

            sent = []

            async def inner(scope, receive, send):
                pass

            async def recv():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send_cap(msg):
                sent.append(msg)

            mw = app_mod.MaxBodySizeMiddleware(inner, max_bytes=10)
            asyncio.run(mw({"type": "http", "path": "/x", "headers": [(b"content-length", b"99")]}, recv, send_cap))
            self.assertEqual(sent[0]["status"], 413)
            self.assertIn("请求内容过大", sent[1]["body"].decode("utf-8"))


class TestDeliverable2AccuracyDedupAndReasons(unittest.TestCase):
    def _load_board(self, rot_dir: Path, cfg_dir: Path, db_ctx):
        stubs = {
            "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
            "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx, Issue=RuntimeError),
            "module.config": _stub_mod("module.config", __path__=[]),
            "module.config.utils": _stub_mod(
                "module.config.utils",
                read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                write_file=lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8"),
            ),
            "module.server": _stub_mod("module.server", __path__=[str(REPO_ROOT / "module" / "server")]),
            "module.server.i18n": _stub_mod("module.server.i18n", I18n=types.SimpleNamespace(load_zh_cn=lambda: {
                "AreaBoss": "地域鬼王",
                "RyouToppa": "寮突破",
                "Dokan": "道馆",
            })),
            "module.role_displacement": _stub_mod("module.role_displacement", cooling=lambda db=None: {}),
            "module.role_reauth": _stub_mod("module.role_reauth", expired_accounts=lambda db=None: {}),
            "module.role_quiet": _stub_mod(
                "module.role_quiet",
                load_windows_map=lambda db=None: {},
                effective_windows_by_role=lambda rows, m: {},
                active_quiet_until=lambda *a, **k: (None, ""),
                project_task_due=lambda due, *a, **k: (due, False, ""),
            ),
        }
        return stubs

    def test_dedup_schedule_events_and_activity_query(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            db_path = rot_dir / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            with db_ctx() as db:
                db.execute("INSERT INTO acct VALUES('a1','l1','A1',1)")
                db.execute("INSERT INTO role VALUES('a1','一区','甲','1001',1)")
                db.execute("INSERT INTO workspace VALUES(?,'a1','一区',1,'','','')", (PID_1,))

            stubs = self._load_board(rot_dir, cfg_dir, db_ctx)
            with isolated_modules(stubs):
                rp = load_module_from_path("module.role_profiles", REPO_ROOT / "module" / "role_profiles.py")
                rp.CONFIG = cfg_dir
                sys.modules["module.role_profiles"] = rp
                rb = load_module_from_path("module.role_board", REPO_ROOT / "module" / "role_board.py")

                with db_ctx() as db:
                    rb.add(db, PID_1, "AreaBoss", "准备", "信息", "已领取任务", at=1000)
                    rb.add(db, PID_1, "AreaBoss", "收尾", "提醒", "地域鬼王挑战未胜利", at=1020)
                    rb.add(db, PID_1, "AreaBoss", "结束", "提醒", "地域鬼王挑战未胜利", at=1022)
                    rows = db.execute(
                        "SELECT phase, detail FROM schedule_events WHERE pid=? ORDER BY id ASC",
                        (PID_1,),
                    ).fetchall()
                # Consecutive 收尾 -> 结束 with identical detail upgrades in place to a single 结束 row!
                self.assertEqual([(r[0], r[1]) for r in rows], [
                    ("准备", "已领取任务"),
                    ("结束", "地域鬼王挑战未胜利"),
                ])

                # Legacy DB with pre-existing duplicate adjacent alerts -> overview(errors=True) deduplicates!
                with db_ctx() as db:
                    db.execute(
                        "INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                        (2000, PID_1, "Hunt", "收尾", "提醒", "未到狩猎时段"),
                    )
                    db.execute(
                        "INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                        (2001, PID_1, "Hunt", "结束", "提醒", "未到狩猎时段"),
                    )
                ov_err = rb.overview(errors=True)
                hunt_logs = [x for x in ov_err["logs"] if x["task"] == "Hunt"]
                self.assertEqual(len(hunt_logs), 1)
                self.assertEqual(hunt_logs[0]["phase"], "结束")

    def test_classify_digest_status_honest_warn_and_health_7d_filters_archived_roles(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            db_path = rot_dir / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            stubs = self._load_board(rot_dir, cfg_dir, db_ctx)
            with isolated_modules(stubs):
                rp = load_module_from_path("module.role_profiles", REPO_ROOT / "module" / "role_profiles.py")
                rp.CONFIG = cfg_dir
                sys.modules["module.role_profiles"] = rp
                rb = load_module_from_path("module.role_board", REPO_ROOT / "module" / "role_board.py")

                for msg in (
                    "未到狩猎战开放时间，已安排当日定时运行",
                    "已过今日狩猎战开放时间，已安排次日运行",
                    "麒麟挑战未胜利",
                    "逢魔探索暂缓：未找到首领",
                    "寄养位未核实",
                    "未能核实挑战结果",
                    "今日寮突破尚未开启，稍后复查",
                    "寮突破尚未开启（自动开寮未确认）",
                    "收尾未完成：超时",
                ):
                    self.assertEqual(rb._classify_digest_status("Hunt", msg), "warn", f"Expected warn for: {msg}")
                self.assertEqual(rb._classify_digest_status("Hunt", "麒麟挑战已完成"), "done")
                self.assertEqual(rb._classify_digest_status("DemonEncounter", "现世探索 0/4，未开始首领"), "pending")

                # health_7d excludes archived roles from history and schedule_events
                now_ts = int(datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
                with db_ctx() as db:
                    db.execute("INSERT INTO acct VALUES('a1','l1','A1',1),('a9','l9','A9',1)")
                    db.execute("INSERT INTO role VALUES('a1','一区','甲','1',1),('a9','九区','旧号','9',1)")
                    db.execute("INSERT INTO role_preferences(a,zone,archived_at) VALUES('a9','九区',1700000000)")
                    db.execute(
                        "INSERT INTO workspace VALUES(?,'a1','一区',1,'','',''),(?,'a9','九区',0,'','','')",
                        (PID_1, PID_ARCHIVED),
                    )
                    db.execute("INSERT INTO history VALUES('AreaBoss','d1','a1','一区','地域鬼王 胜利 3/3','2026-12-28 02:00:00')")
                    db.execute("INSERT INTO history VALUES('Hunt','d2','a9','九区','麒麟挑战未胜利','2026-12-28 03:00:00')")
                    active_rows = list(db.execute(rp.LOOKUP + " ORDER BY w.rowid"))
                    h = rb.compute_health_7d(db, active_rows, now_ts=now_ts)

                self.assertEqual(h["total_runs"], 1)
                self.assertEqual(h["ok_runs"], 1)
                self.assertEqual(h["warn_runs"], 0)
                self.assertEqual(h["success_rate"], 100.0)

    def test_board_reason_pages_and_error_templates_and_reauth_sanitization(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            db_path = rot_dir / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            stubs = self._load_board(rot_dir, cfg_dir, db_ctx)
            with isolated_modules(stubs):
                rp = load_module_from_path("module.role_profiles", REPO_ROOT / "module" / "role_profiles.py")
                sys.modules["module.role_profiles"] = rp
                rb = load_module_from_path("module.role_board", REPO_ROOT / "module" / "role_board.py")
                sys.modules["module.role_board"] = rb

                expected_pages = {
                    "page_kekkai_toppa": "寮突破",
                    "page_dokan": "道馆",
                    "page_area_boss": "地域鬼王",
                    "page_hunt": "狩猎战",
                    "page_demon_encounter": "逢魔之时",
                    "page_realm_raid": "结界突破",
                    "page_secret": "秘闻副本",
                    "page_kekkai": "结界",
                    "page_mall": "商店",
                    "page_shikigami_records": "式神录",
                    "page_exploration": "探索",
                }
                for slug, label in expected_pages.items():
                    got = rb.reason(f"GamePageUnknownError: Cannot goto page[{slug}]")
                    self.assertIn(label, got, f"{slug} -> {got}")

                self.assertIn("无响应", rb.reason("GameStuckError: Wait too long"))
                self.assertIn("未知页面", rb.reason("GamePageUnknownError: Unknown ui page"))
                self.assertIn("ADB", rb.reason("AdbError: connection refused on emulator"))
                self.assertIn("超时", rb.reason("TimeoutError: operation timed out"))

                ra = load_module_from_path("module.role_reauth", REPO_ROOT / "module" / "role_reauth.py")
                self.assertIn("ADB", ra._sanitize_reauth_error(RuntimeError("adb device offline")))
                self.assertEqual(ra._sanitize_reauth_error(RuntimeError("已取消授权")), "已取消授权")

    def test_dokan_handoff_excluded_from_hit_rate_and_utilize_is_today_and_summary_metrics(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            db_path = rot_dir / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            (rec_dir / "records.jsonl").write_text(
                "\n".join([
                    json.dumps({
                        "date": "2026-12-28",
                        "at": "2026-12-28 20:35:00",
                        "pid": PID_1,
                        "round": 1,
                        "guild_name": "测试一寮",
                        "bounty_wan": 400,
                        "defense_people": 120,
                        "outcome": "returned_map",
                        "force_close": {"round": 1, "wait_minutes": 10, "finished_on_return": False, "extra_finish_seconds": 15},
                    }, ensure_ascii=False),
                    json.dumps({
                        "date": "2026-12-28",
                        "at": "2026-12-28 20:52:00",
                        "pid": PID_1,
                        "round": 2,
                        "guild_name": "测试二寮",
                        "bounty_wan": 500,
                        "defense_people": 160,
                        "outcome": "force_closed_final",
                        "force_close": {"round": 2, "mode": "final_round_no_wait"},
                    }, ensure_ascii=False),
                ]) + "\n",
                encoding="utf-8",
            )

            with db_ctx() as db:
                # PID_1 utilized today; PID_2 utilized 3 days ago (stale!)
                db.execute(
                    "INSERT INTO meta VALUES(?, ?)",
                    (
                        f"kekkai_yield:{PID_1}",
                        json.dumps({"date": "2026-12-28", "at": "2026-12-28 09:00:00", "card_type": "taiko", "star": 6, "hourly_rate": 84}),
                    ),
                )
                db.execute(
                    "INSERT INTO meta VALUES(?, ?)",
                    (
                        f"kekkai_yield:{PID_2}",
                        json.dumps({"date": "2026-12-25", "at": "2026-12-25 09:00:00", "card_type": "fish", "star": 6, "hourly_rate": 140}),
                    ),
                )

            roles = [
                {"id": PID_1, "name": "角色甲", "zone": "一区", "account": "a1", "enabled": True},
                {"id": PID_2, "name": "角色乙", "zone": "二区", "account": "a2", "enabled": True},
            ]
            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx, Issue=RuntimeError),
                "module.role_profiles": _stub_mod("module.role_profiles", available=lambda: roles),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                rep = rd.build_dokan_report(days=0, rotation_dir=rot_dir, roles=roles)
                dig = rd.build_daily_yield_digest(date="2026-12-28", rotation_dir=rot_dir, roles=roles)

            # Dokan report: handoff excluded from hit rate! 0 hit / 1 missed -> 0.0%, handoff=1
            r2 = rep["by_day"][0]["roles"][0]["rounds"][1]
            self.assertEqual(r2["force_close_status"], "handoff")
            sm = rep["summary"]
            self.assertEqual(sm["hit_count"], 0)
            self.assertEqual(sm["miss_count"], 1)
            self.assertEqual(sm["handoff_count"], 1)
            self.assertEqual(sm["force_close_samples"], 1)
            self.assertEqual(sm["force_close_hit_rate"], 0.0)
            self.assertEqual(sm["total_bounty_wan"], 900)
            self.assertEqual(sm["avg_defense_people"], 140.0)

            # Daily digest: stale multi-day utilize has is_today=False and does NOT inflate fish_roles
            by_pid = {r["pid"]: r for r in dig["roles"]}
            self.assertTrue(by_pid[PID_1]["utilize"]["is_today"])
            self.assertFalse(by_pid[PID_2]["utilize"]["is_today"])
            self.assertEqual(dig["totals"]["taiko_roles"], 1)
            self.assertEqual(dig["totals"]["fish_roles"], 0)
            self.assertEqual(dig["totals"]["dokan_handoff_count_today"], 1)
            self.assertEqual(dig["totals"]["force_close_hit_rate_today"], 0.0)


class TestDeliverable3LiveStepLiteBoardCacheAndSummaries(unittest.TestCase):
    def test_live_step_tail_reader_lite_board_and_diag_cache(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            diag_dir = rot_dir / "diagnostics"
            log_dir = cfg_dir / "logs"
            diag_dir.mkdir(parents=True)
            log_dir.mkdir(parents=True)
            db_path = rot_dir / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            (diag_dir / f"{PID_1}-Dokan.jpg").write_bytes(b"JPG1")
            (cfg_dir / f"{PID_1}.json").write_text(json.dumps({}), encoding="utf-8")

            now_dt = datetime(2026, 12, 28, 21, 10, 0, tzinfo=timezone(timedelta(hours=8)))
            start_ts = int((now_dt - timedelta(minutes=2)).timestamp())
            log_file = log_dir / f"2026-12-28_{PID_1}.txt"
            log_file.write_text(
                "\n".join([
                    "2026-12-28 20:00:00.000 | script_task.py:0010 |     INFO | Current count: 1",
                    "2026-12-28 21:08:30.100 | script_task.py:0100 |     INFO | Start attach area [3]",
                    "2026-12-28 21:08:35.200 | general_battle.py:0038 |     INFO | Current count: 18",
                    "2026-12-28 21:09:10.300 | battle_wait.py:0200 |     INFO | Win battle",
                ]) + "\n",
                encoding="utf-8",
            )

            with db_ctx() as db:
                db.execute("INSERT INTO acct VALUES('a1','l1','A1',1)")
                db.execute("INSERT INTO role VALUES('a1','一区','甲','1001',1)")
                db.execute("INSERT INTO workspace VALUES(?,'a1','一区',1,'RyouToppa','2026-12-28 21:05:00','')", (PID_1,))
                db.execute(
                    "INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                    (start_ts, PID_1, "RyouToppa", "准备", "信息", "已领取任务"),
                )
                db.execute(
                    "INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                    (start_ts + 10, PID_1, "RyouToppa", "执行任务", "信息", "开始执行"),
                )

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx, Issue=RuntimeError),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.utils": _stub_mod(
                    "module.config.utils",
                    read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                    write_file=lambda p, d: None,
                ),
                "module.server": _stub_mod("module.server", __path__=[str(REPO_ROOT / "module" / "server")]),
                "module.server.role_logs": load_module_from_path("module.server.role_logs", REPO_ROOT / "module" / "server" / "role_logs.py"),
                "module.server.i18n": _stub_mod("module.server.i18n", I18n=types.SimpleNamespace(load_zh_cn=lambda: {"RyouToppa": "寮突破"})),
                "module.role_displacement": _stub_mod("module.role_displacement", cooling=lambda db=None: {}),
                "module.role_reauth": _stub_mod("module.role_reauth", expired_accounts=lambda db=None: {}),
                "module.role_quiet": _stub_mod(
                    "module.role_quiet",
                    load_windows_map=lambda db=None: {},
                    effective_windows_by_role=lambda rows, m: {},
                    active_quiet_until=lambda *a, **k: (None, ""),
                    project_task_due=lambda due, *a, **k: (due, False, ""),
                ),
            }
            with isolated_modules(stubs):
                rp = load_module_from_path("module.role_profiles", REPO_ROOT / "module" / "role_profiles.py")
                rp.CONFIG = cfg_dir
                sys.modules["module.role_profiles"] = rp
                rb = load_module_from_path("module.role_board", REPO_ROOT / "module" / "role_board.py")
                rb._LOG_DIR = log_dir

                # Test diagnostics cache hits on repeated calls without dir mtime change
                d1 = rp.list_role_diagnostics([PID_1])
                self.assertEqual([x["task"] for x in d1[PID_1]], ["Dokan"])
                with patch.object(Path, "iterdir", side_effect=AssertionError("Should hit mtime_ns cache")):
                    d2 = rp.list_role_diagnostics([PID_1])
                self.assertEqual(d2, d1)

                # Test live.step attached on board overview AND lite=True returns exact 9 keys
                class _FixedDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return now_dt if tz else now_dt.replace(tzinfo=None)

                with patch.object(rb, "datetime", _FixedDT):
                    ov_lite = rb.overview(lite=True)
                    ov_full = rb.overview(lite=False)

                expected_lite_keys = {"roles", "live", "service", "ready", "next", "blocked", "quiet", "digest", "at", "now"}
                self.assertEqual(set(ov_lite.keys()), expected_lite_keys)
                self.assertIsNotNone(ov_lite["live"])
                step = ov_lite["live"]["step"]
                self.assertEqual(step["time"], "21:09:10")
                self.assertEqual(step["battle_round"], 18)
                self.assertEqual(step["tone"], "ok")
                self.assertEqual(step["text"], "第 18 场 · 战斗胜利")

                # Full overview contains heavy fields too
                self.assertIn("health_7d", ov_full)
                self.assertIn("matrix", ov_full)
                self.assertIn("diagnostics", ov_full)
                self.assertIn("logs", ov_full)

                # Live step cache hits when file mtime_ns + size unchanged
                with patch.object(Path, "open", side_effect=AssertionError("Should hit live step mtime/size cache")):
                    step_cached = rb.read_live_step(PID_1, since_ts=start_ts, now_dt=now_dt, log_dir=log_dir)
                self.assertEqual(step_cached, step)

                # Verify role_routes.global_board forwards lite=True
                route_stubs = {
                    "fastapi": _stub_mod(
                        "fastapi",
                        APIRouter=_DummyRouter,
                        Body=lambda **k: None,
                        Depends=lambda fn: fn,
                        HTTPException=_HTTPException,
                        WebSocket=object,
                        WebSocketDisconnect=Exception,
                    ),
                    "fastapi.responses": _stub_mod("fastapi.responses", FileResponse=object, PlainTextResponse=object),
                    "pydantic": _stub_mod("pydantic", BaseModel=object, StrictStr=str),
                    "module.config.config": _stub_mod("module.config.config", Config=object),
                    "module.config.utils": _stub_mod("module.config.utils", convert_to_underscore=lambda s: s.lower()),
                    "module.server.script_router": _stub_mod("module.server.script_router", script_test=lambda: None, script_menu=lambda: None),
                    "module.server.home_router": _stub_mod("module.server.home_router", home_menu=lambda: None, home_test=lambda: None, additional_translate=lambda: {}),
                    "module.role_board": rb,
                }
                with patch.dict(sys.modules, route_stubs):
                    rr = load_module_from_path("module.server.role_routes", REPO_ROOT / "module" / "server" / "role_routes.py")
                    with patch.object(rb, "datetime", _FixedDT):
                        route_lite = rr.global_board(lite=True)
                    self.assertEqual(set(route_lite.keys()), expected_lite_keys)

    def test_task_rule_summaries_for_dokan_ryoutoppa_richman_weeklytrifles(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.utils": _stub_mod("module.config.utils", read_file=lambda p: {}, write_file=lambda p, d: None),
                "module.role_store": _stub_mod("module.role_store", D=cfg_dir, database=lambda: None),
            }
            with isolated_modules(stubs):
                rp = load_module_from_path("module.role_profiles", REPO_ROOT / "module" / "role_profiles.py")
                sums = rp.task_rule_summaries({
                    "dokan": {
                        "scheduler": {"enable": True},
                        "welfare_dokan_config": {
                            "enable": True,
                            "patrol_weekdays": "1,3,5",
                            "patrol_start_time": "20:25:00",
                            "patrol_end_time": "21:20:00",
                            "daily_max_rounds": 2,
                            "force_close_battle_enable": True,
                            "force_close_wait_minutes": 10,
                        },
                    },
                    "ryou_toppa": {
                        "scheduler": {"enable": True},
                        "raid_config": {
                            "next_ryoutoppa_time": "21:05:00",
                            "limit_count": 50,
                            "limit_time": "00:30:00",
                            "ryou_access": True,
                        },
                    },
                    "rich_man": {
                        "scheduler": {"enable": True},
                        "guild_store": {"enable": True},
                        "medal_room": {"enable": True},
                        "honor_room": {"enable": False},
                    },
                    "weekly_trifles": {
                        "scheduler": {"enable": False},
                        "trifles": {"share_collect": True, "save_touch_fish": True, "broken_amulet": 100},
                    },
                })
            self.assertEqual(sums["Dokan"], (True, "福利寮 · 周一/三/五 · 20:25-21:20 · 2场 · 大退10分"))
            self.assertEqual(sums["RyouToppa"], (True, "晚间 21:05 · 上限50次 · 限时30分 · 可开寮"))
            self.assertEqual(sums["RichMan"], (True, "寮商店 / 勋章"))
            self.assertEqual(sums["WeeklyTrifles"], (False, "图鉴分享 · 每周摸鱼 · 厕纸100张"))


class TestDeliverable4EmailLocalizationAndUnifiedDigestToggle(unittest.TestCase):
    def test_alert_and_daily_digest_emails_fully_localized_and_unified_toggle(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            db_path = rot_dir / "accounts.sqlite"
            _init_board_schema(db_path)
            db_ctx = _db_ctx_factory(db_path)

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx, Issue=RuntimeError),
                "module.role_board": _stub_mod(
                    "module.role_board",
                    translations=lambda: {
                        "KekkaiUtilize": "结界蹭卡",
                        "Dokan": "道馆",
                        "RyouToppa": "寮突破",
                    },
                ),
            }
            with isolated_modules(stubs):
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")

                # 1. Alert email translates task codes in BOTH Subject and Body, uses 北京时间
                for raw_task, cn_task in (
                    ("KekkaiUtilize", "结界蹭卡"),
                    ("Dokan", "道馆"),
                    ("RyouToppa", "寮突破"),
                    ("NotifyCheck", "测试通知"),
                ):
                    msg = rn.build_alert_message(
                        {"username": "sender@example.test", "recipients": ["ops@example.test"]},
                        event_kind="task_skipped",
                        role_label="测试区 · 角色甲",
                        task=raw_task,
                        detail="测试异常描述",
                    )
                    body = msg.get_body(preferencelist=("plain",)).get_content()
                    self.assertIn(cn_task, msg["Subject"])
                    self.assertNotIn(raw_task, msg["Subject"])
                    self.assertIn(f"涉及任务：{cn_task}", body)
                    self.assertNotIn(raw_task, body)
                    self.assertIn("北京时间", body)
                    self.assertNotIn("Asia/Shanghai", body)

                # 2. Daily digest email: Chinese outcome_label, 第1场/第2场, 北京时间, 待盘点, 高星库存+剩余小时, 任务汇总
                digest_payload = {
                    "date": "2026-12-28",
                    "alerts": [],
                    "task_summary": {
                        "total_runs": 5,
                        "done_runs": 4,
                        "warn_runs": 1,
                        "anomalies": [
                            {"pid": PID_1, "role_name": "角色甲", "task": "RyouToppa", "status": "今日寮突破尚未开启"}
                        ],
                    },
                    "totals": {
                        "role_count": 2,
                        "taiko_roles": 1,
                        "fish_roles": 0,
                        "card_alert_count": 0,
                        "dokan_rounds_today": 2,
                        "dokan_hit_count_today": 1,
                        "dokan_miss_count_today": 0,
                        "dokan_handoff_count_today": 1,
                        "force_close_hit_rate_today": 100.0,
                        "total_bounty_wan_today": 750,
                        "total_medals_today": 0,
                        "total_gold_today": 0,
                    },
                    "roles": [
                        {
                            "pid": PID_1,
                            "role_name": "角色甲",
                            "zone": "一区",
                            "utilize": {"card_type": "taiko", "card_type_cn": "太鼓", "star": 6, "hourly_rate": 84, "is_today": True},
                            "activation": {
                                "enabled": True,
                                "card_type_cn": "太鼓",
                                "star": 6,
                                "hourly_rate": 84,
                                "remaining_seconds": 7200,
                                "inventory_scanned": True,
                                "high_star_taiko": 3,
                                "high_star_fish": 2,
                                "high_star_total": 5,
                            },
                            "dokan_today": {
                                "rounds": [
                                    {
                                        "round": 1,
                                        "guild_name": "星火寮",
                                        "bounty_wan": 350,
                                        "outcome": "returned_map",
                                        "outcome_label": "已放弃并投再战",
                                        "force_close_status": "none",
                                    },
                                    {
                                        "round": 2,
                                        "guild_name": "月影寮",
                                        "bounty_wan": 400,
                                        "outcome": "force_closed_final",
                                        "outcome_label": "末场大退交后台",
                                        "force_close_status": "handoff",
                                    },
                                ],
                            },
                        },
                        {
                            "pid": PID_2,
                            "role_name": "角色乙",
                            "zone": "二区",
                            "utilize": {"card_type": "", "card_type_cn": "", "is_today": False},
                            "activation": {
                                "enabled": True,
                                "inventory_scanned": False,
                                "high_star_taiko": None,
                                "high_star_fish": None,
                                "high_star_total": None,
                            },
                            "dokan_today": {"rounds": []},
                        },
                    ],
                }
                dmsg = rn.build_daily_digest_message(
                    {"username": "sender@example.test", "recipients": ["ops@example.test"]},
                    digest_payload,
                )
                dbody = dmsg.get_body(preferencelist=("plain",)).get_content()
                self.assertIn("北京时间", dbody)
                self.assertNotIn("Asia/Shanghai", dbody)
                self.assertIn("第1场 星火寮", dbody)
                self.assertIn("已放弃并投再战", dbody)
                self.assertIn("第2场 月影寮", dbody)
                self.assertIn("大退托管", dbody)
                self.assertNotIn("R1 ", dbody)
                self.assertNotIn("R2 ", dbody)
                self.assertNotIn("returned_map", dbody)
                self.assertIn("高星库存 太鼓3张/斗鱼2张", dbody)
                self.assertIn("剩余 2.0 小时", dbody)
                self.assertIn("待盘点", dbody)
                self.assertNotIn("结界卡库存：正常", dbody)
                self.assertIn("【今日任务完成与异常汇总】", dbody)
                self.assertIn("角色甲 · 寮突破：今日寮突破尚未开启", dbody)

                # 3. Unified daily_digest_enabled check: enabling daily_digest_enabled=True works
                # even when events['daily_digest'] was explicitly False in payload or disk JSON!
                saved = rn.save_notify_settings({
                    "enabled": False,
                    "smtp_host": "smtp.example.test",
                    "smtp_port": 465,
                    "use_ssl": True,
                    "username": "sender@example.test",
                    "password": "dummy-password",
                    "recipients": ["ops@example.test"],
                    "daily_digest_enabled": True,
                    "daily_digest_time": "21:30",
                    "events": {"daily_digest": False},
                })
                self.assertTrue(saved["daily_digest_enabled"])
                self.assertTrue(saved["events"]["daily_digest"])

                # Even if a legacy disk JSON manually has daily_digest_enabled=True and events.daily_digest=False
                raw_disk = json.loads((rot_dir / "notify.json").read_text(encoding="utf-8"))
                raw_disk["events"]["daily_digest"] = False
                (rot_dir / "notify.json").write_text(json.dumps(raw_disk), encoding="utf-8")

                due_dt = datetime(2026, 12, 28, 21, 35, 0, tzinfo=timezone(timedelta(hours=8)))
                sched_state = rn.get_daily_digest_schedule_state(now_dt=due_dt, now_ts=1000.0)
                self.assertTrue(sched_state["due"])


if __name__ == "__main__":
    unittest.main()
