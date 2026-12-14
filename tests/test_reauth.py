"""Unit tests for AuthExpiredError detection, role_reauth state/worker, dispatcher blocking, and routes."""

import datetime
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT


class _FakeImg:
    """Minimal 3D array supporting .shape, 2D/3D slicing, .copy(), and [:, :, ::-1]."""

    def __init__(self, h=720, w=1280, c=3, tag="bgr"):
        self.h = h
        self.w = w
        self.c = c
        self.tag = tag
        self.shape = (h, w, c)

    def _slice_len(self, sl, total):
        if isinstance(sl, slice):
            start, stop, step = sl.indices(total)
            return max(0, (stop - start + (abs(step) - 1)) // abs(step))
        return 1

    def __getitem__(self, key):
        if not isinstance(key, tuple):
            key = (key,)
        h = self._slice_len(key[0], self.h) if len(key) >= 1 else self.h
        w = self._slice_len(key[1], self.w) if len(key) >= 2 else self.w
        tag = self.tag
        if len(key) >= 3 and isinstance(key[2], slice) and key[2].step == -1:
            tag = "rgb" if self.tag == "bgr" else "bgr"
        return _FakeImg(h, w, self.c, tag=tag)

    def copy(self):
        return _FakeImg(self.h, self.w, self.c, tag=self.tag)


def _snapshot_modules():
    return sys.modules.copy()


def _restore_modules(saved):
    for k in list(sys.modules):
        if k not in saved:
            sys.modules.pop(k, None)
    sys.modules.update(saved)


def _load_file_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestAuthDetectionAndVision(unittest.TestCase):
    def setUp(self):
        self._saved_modules = _snapshot_modules()
        for mod in list(sys.modules):
            if mod.startswith(("module", "tasks", "script", "filelock", "cv2", "fastapi", "pydantic")):
                sys.modules.pop(mod, None)
        self._ocr_words = []

        fake_cv2 = types.SimpleNamespace(
            imread=lambda *a, **k: None,
            imencode=lambda *a, **k: (True, b"png"),
            cvtColor=lambda im, *a: im,
            matchTemplate=lambda *a, **k: None,
            TM_SQDIFF_NORMED=0,
            TM_CCOEFF_NORMED=1,
            COLOR_BGR2RGB=2,
        )
        fake_np = types.SimpleNamespace(
            ascontiguousarray=lambda x: x,
            ndarray=object,
            uint8=int,
        )
        sys.modules["cv2"] = fake_cv2
        if "numpy" not in sys.modules:
            sys.modules["numpy"] = fake_np

        pkg_module = types.ModuleType("module")
        pkg_module.__path__ = [os.path.join(SRC, "module")]
        sys.modules["module"] = pkg_module

        ocr_pkg = types.ModuleType("module.ocr")
        sys.modules["module.ocr"] = ocr_pkg
        ocr_models = types.ModuleType("module.ocr.models")
        test_case = self

        class _FakeOCR:
            def detect_and_ocr(self, img):
                return list(test_case._ocr_words)

        ocr_models.get_ocr_model = lambda: _FakeOCR()
        sys.modules["module.ocr.models"] = ocr_models

        class _FakeNotices:
            def handle(self, *a, **k):
                return False

        sys.modules["module.login_notices"] = types.SimpleNamespace(LoginNotices=_FakeNotices)

        self.rv = _load_file_module("module.role_vision", os.path.join(SRC, "module", "role_vision.py"))

    def tearDown(self):
        _restore_modules(self._saved_modules)

    def _word(self, text, score=0.95):
        return types.SimpleNamespace(ocr_text=text, score=score)

    def test_detect_auth_prompt_ignores_logging_in_spinner(self):
        self._ocr_words = [self._word("Logging in..", 0.956)]
        self.assertIsNone(self.rv.detect_auth_prompt(_FakeImg()))

    def test_detect_auth_prompt_matches_qq_qr_and_crops(self):
        self._ocr_words = [
            self._word("QQ授权登录", 0.924),
            self._word("使用QQ手机版扫码授权登录", 0.998),
            self._word("下载新版客户端", 0.992),
            self._word("Copyright 2010-2026 Tencent.All Rights Reserved", 0.969),
        ]
        im = _FakeImg(720, 1280, 3)
        info = self.rv.detect_auth_prompt(im)
        self.assertIsNotNone(info)
        self.assertEqual(info["kind"], "qr")
        self.assertEqual(info["provider"], "QQ")
        self.assertFalse(info["scanned"])
        self.assertFalse(info["qr_expired"])
        self.assertEqual(info["crop"], (340, 0, 940, 480))

        cropped = self.rv.crop_auth_qr(im, info)
        self.assertEqual(cropped.shape, (480, 600, 3))

    def test_detect_auth_prompt_scanned_and_expired_and_wechat_and_ignores_maintenance(self):
        self._ocr_words = [
            self._word("QQ授权登录", 0.95),
            self._word("已扫码，请在手机上确认登录", 0.96),
        ]
        info = self.rv.detect_auth_prompt(_FakeImg())
        self.assertTrue(info["scanned"])

        self._ocr_words = [
            self._word("使用QQ手机版扫码授权登录", 0.96),
            self._word("二维码已失效，点击刷新", 0.94),
        ]
        info2 = self.rv.detect_auth_prompt(_FakeImg())
        self.assertTrue(info2["qr_expired"])

        self._ocr_words = [self._word("微信扫码登录", 0.94)]
        info3 = self.rv.detect_auth_prompt(_FakeImg())
        self.assertEqual(info3["provider"], "微信")

        self._ocr_words = [self._word("服务器维护更新中，请稍后再试", 0.98)]
        self.assertIsNone(self.rv.detect_auth_prompt(_FakeImg()))

    def test_wait_detect_auth_requires_two_consecutive_hits(self):
        self._ocr_words = [self._word("使用QQ手机版扫码授权登录", 0.99)]
        frames = [
            ("other", _FakeImg()),
            ("title", _FakeImg()),
        ]
        self.rv.read_login_page = lambda *a, **k: frames.pop(0)
        page, _ = self.rv.wait({"title"}, limit=10, detect_auth=True)
        self.assertEqual(page, "title")

        # Two consecutive auth frames spaced >2s apart should raise AuthExpiredError
        ticks = iter([0.0, 0.1, 2.5, 2.6, 5.0, 5.1, 7.5])
        orig_mono = self.rv.time.monotonic
        orig_sleep = self.rv.time.sleep
        self.rv.time.monotonic = lambda: next(ticks)
        self.rv.time.sleep = lambda *_: None
        self.rv.read_login_page = lambda *a, **k: ("other", _FakeImg())
        try:
            with self.assertRaises(self.rv.AuthExpiredError) as ctx:
                self.rv.wait({"title"}, limit=30, detect_auth=True)
            self.assertEqual(ctx.exception.provider, "QQ")
            self.assertIsNotNone(ctx.exception.screenshot)
        finally:
            self.rv.time.monotonic = orig_mono
            self.rv.time.sleep = orig_sleep


class TestReauthDispatcherAndRoutes(unittest.TestCase):
    def setUp(self):
        self._saved_modules = _snapshot_modules()
        for mod in list(sys.modules):
            if mod.startswith(("module", "tasks", "script", "filelock", "cv2", "fastapi", "pydantic")):
                sys.modules.pop(mod, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.rot_dir = Path(self.tmp.name) / "rotation"
        self.rot_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.rot_dir / "accounts.sqlite"
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(
            """
            CREATE TABLE acct(id TEXT PRIMARY KEY, login TEXT NOT NULL, label TEXT NOT NULL, selected TEXT, active INTEGER DEFAULT 0, present INTEGER DEFAULT 1);
            CREATE TABLE role(a TEXT NOT NULL, zone TEXT NOT NULL, name TEXT NOT NULL, uid TEXT, present INTEGER DEFAULT 1, PRIMARY KEY(a,zone));
            CREATE TABLE role_preferences(a TEXT NOT NULL, zone TEXT NOT NULL, manual_name TEXT, ocr_at_edit TEXT, archived_at INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(a,zone));
            CREATE TABLE history(task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(task,due,a,zone));
            CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE workspace(id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL, enabled INTEGER NOT NULL, problem TEXT NOT NULL DEFAULT '', running TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '', UNIQUE(account,zone));
            CREATE TABLE schedule_events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL, task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL);
            """
        )
        self.con.execute("INSERT INTO acct(id, login, label) VALUES('acct_demo', 'DemoUser', 'DemoUser')")
        self.con.execute("INSERT INTO acct(id, login, label) VALUES('acct_other', 'Other', 'Other')")
        self.con.execute("INSERT INTO role(a, zone, name, uid) VALUES('acct_demo', '渡世之风', '角色甲', '1001')")
        self.con.execute("INSERT INTO role(a, zone, name, uid) VALUES('acct_demo', '雀之羽', '小号', '1002')")
        self.con.execute("INSERT INTO role(a, zone, name, uid) VALUES('acct_other', '春之樱', '其他角色', '2001')")
        self.con.execute("INSERT INTO workspace(id, account, zone, enabled) VALUES('r111111111111111111111111', 'acct_demo', '渡世之风', 1)")
        self.con.execute("INSERT INTO workspace(id, account, zone, enabled) VALUES('r222222222222222222222222', 'acct_demo', '雀之羽', 1)")
        self.con.execute("INSERT INTO workspace(id, account, zone, enabled) VALUES('r333333333333333333333333', 'acct_other', '春之樱', 1)")
        self.con.execute("INSERT INTO meta(k, v) VALUES('emulator_login_account', 'acct_demo')")
        self.con.commit()

        self.cfg_dir = Path(self.tmp.name)
        for pid in ("r111111111111111111111111", "r222222222222222222222222", "r333333333333333333333333"):
            (self.cfg_dir / f"{pid}.json").write_text("{}", encoding="utf-8")

        con = self.con

        class _DbCtx:
            def __enter__(self):
                return con

            def __exit__(self, exc_type, exc, tb):
                if exc_type:
                    con.rollback()
                else:
                    con.commit()

        class _FakeLock:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Issue(RuntimeError):
            pass

        sys.modules["filelock"] = types.SimpleNamespace(FileLock=_FakeLock, Timeout=TimeoutError)
        pkg_mod = types.ModuleType("module")
        pkg_mod.__path__ = [os.path.join(SRC, "module")]
        sys.modules["module"] = pkg_mod
        sys.modules["module.role_store"] = types.SimpleNamespace(
            D=self.rot_dir,
            Issue=_Issue,
            database=lambda: _DbCtx(),
            device_lock=lambda **k: _FakeLock(),
            verified=lambda *a, **k: None,
        )
        cfg_pkg = types.ModuleType("module.config")
        sys.modules["module.config"] = cfg_pkg
        sys.modules["module.config.utils"] = types.SimpleNamespace(
            read_file=lambda *a: {},
            write_file=lambda *a: None,
            convert_to_underscore=lambda s: s.lower(),
        )

        class _FakeConfig:
            def __init__(self, pid):
                self.pid = pid
                self.pending_task = [
                    types.SimpleNamespace(
                        command="KekkaiUtilize",
                        next_run=datetime.datetime(2026, 12, 3, 23, 2, 0),
                        priority=5,
                    )
                ]
                self.waiting_task = []
                self.model = types.SimpleNamespace()
                self.script = types.SimpleNamespace(anti_ban=None)

            def update_scheduler(self):
                pass

            def task_delay(self, **kw):
                raise AssertionError("task_delay must NOT advance next_run on AuthExpiredError")

        sys.modules["module.config.config"] = types.SimpleNamespace(Config=_FakeConfig)
        sys.modules["module.config.anti_ban"] = types.SimpleNamespace(
            AntiBanGuard=lambda: types.SimpleNamespace(wake_time=lambda *a: None)
        )
        sys.modules["module.server"] = types.ModuleType("module.server")
        sys.modules["module.server.i18n"] = types.SimpleNamespace(
            I18n=types.SimpleNamespace(load_zh_cn=lambda: {"KekkaiUtilize": "结界寄养"})
        )
        sys.modules["module.logger"] = types.SimpleNamespace(
            logger=types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None, exception=lambda *a: None),
            set_file_logger=lambda *a: None,
        )
        sys.modules["module.exception"] = types.SimpleNamespace(
            FosterPreflightUnclear=Exception,
            GamePageUnknownError=Exception,
            GameStuckError=Exception,
            GameTooManyClickError=Exception,
            TaskEnd=Exception,
        )

        class _FakeRotationError(RuntimeError):
            pass

        class _FakeFrameUnavailable(RuntimeError):
            pass

        class _FakeAuthExpiredError(_FakeRotationError):
            def __init__(self, message, *, provider="", screenshot=None):
                super().__init__(message)
                self.provider = provider
                self.screenshot = screenshot

        sys.modules["module.role_vision"] = types.SimpleNamespace(
            RotationError=_FakeRotationError,
            AuthExpiredError=_FakeAuthExpiredError,
            FrameUnavailable=_FakeFrameUnavailable,
            activate=lambda *a, **k: (_ for _ in ()).throw(
                _FakeAuthExpiredError("QQ 授权已过期，需要重新扫码授权登录", provider="QQ", screenshot=_FakeImg())
            ),
            frame=lambda: _FakeImg(),
            kind=lambda im: "other",
            initial_page=lambda: "other",
            wait=lambda *a, **k: ("title", _FakeImg()),
        )
        sys.modules["module.role_handoff"] = types.SimpleNamespace(
            HandoffUnavailable=RuntimeError,
            prepare_switch_surface=lambda *a, **k: None,
            return_from_known_page=lambda *a, **k: False,
        )
        sys.modules["module.role_displacement"] = types.SimpleNamespace(
            cooling=lambda: {},
            service_pause=lambda: None,
            prepare=lambda *a: None,
            arm=lambda *a: None,
            set_owner=lambda *a: None,
            INTERRUPTED="中断",
            OFFLINE_INTERRUPTED="掉线",
        )
        self.app_stopped = []

        class _FakeDevice:
            image = None

            def app_is_running(self):
                return True

            def app_start(self):
                pass

            def app_stop(self):
                test_case.app_stopped.append(True)

            def stuck_record_clear(self):
                pass

            def click_record_clear(self):
                pass

        test_case = self
        sys.modules["script"] = types.SimpleNamespace(
            Script=lambda **k: types.SimpleNamespace(device=_FakeDevice()),
            load_module=lambda *a: None,
        )
        sys.modules["tasks"] = types.ModuleType("tasks")
        sys.modules["tasks.GameUi"] = types.ModuleType("tasks.GameUi")
        sys.modules["tasks.GameUi.game_ui"] = types.SimpleNamespace(GameUi=object)
        sys.modules["tasks.GameUi.page"] = types.SimpleNamespace(page_main="page_main")

        self.reauth = _load_file_module("module.role_reauth", os.path.join(SRC, "module", "role_reauth.py"))
        self.profiles = _load_file_module("module.role_profiles", os.path.join(SRC, "module", "role_profiles.py"))
        self.profiles.CONFIG = self.cfg_dir
        self.board = _load_file_module("module.role_board", os.path.join(SRC, "module", "role_board.py"))
        self.board.initialize()
        self.dispatcher = _load_file_module("module.role_dispatcher", os.path.join(SRC, "module", "role_dispatcher.py"))

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()
        _restore_modules(self._saved_modules)

    def test_auth_expired_in_run_job_pauses_account_saves_shot_and_stops_game(self):
        saved_frames = []
        self.dispatcher.save_task_frame = lambda img, pid, cmd: saved_frames.append((getattr(img, "tag", None), pid, cmd))

        level, reason = self.dispatcher.run_job(
            "r111111111111111111111111", "KekkaiUtilize", "2026-12-03 23:02:00"
        )
        self.assertEqual(level, "提醒")
        self.assertIn("QQ 授权已过期", reason)
        self.assertEqual(saved_frames, [("rgb", "r111111111111111111111111", "KekkaiUtilize")])
        self.assertEqual(self.app_stopped, [True])

        # Did NOT consume rotation_retry or write blocking history row
        retry_row = self.con.execute("SELECT v FROM meta WHERE k='rotation_retry:r111111111111111111111111'").fetchone()
        self.assertIsNone(retry_row)
        hist_row = self.con.execute("SELECT 1 FROM history").fetchone()
        self.assertIsNone(hist_row)
        owner_row = self.con.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        self.assertIsNone(owner_row)

        # Notice recorded with kind='auth_expired' and public() reflects auth_expired=True
        pub = self.profiles.public(self.profiles.get("r111111111111111111111111"))
        self.assertTrue(pub["auth_expired"])
        self.assertEqual(pub["auth_provider"], "QQ")
        self.assertEqual(pub["notices"][0]["kind"], "auth_expired")

        # schedule_plan blocks BOTH roles under acct_demo while acct_other stays ready
        choice, plan = self.dispatcher.schedule_plan(datetime.datetime(2026, 12, 3, 23, 5, 0), {}, {})
        self.assertIsNotNone(choice)
        self.assertEqual(choice[4], "r333333333333333333333333")
        blocked_pids = {b["pid"] for b in plan["blocked"]}
        self.assertEqual(blocked_pids, {"r111111111111111111111111", "r222222222222222222222222"})

        # Clearing account auth expires removes notice + unblocks account roles
        self.reauth.clear_account_auth_expired("acct_demo", pid="r111111111111111111111111", detail="扫码重新授权成功")
        pub_after = self.profiles.public(self.profiles.get("r111111111111111111111111"))
        self.assertFalse(pub_after["auth_expired"])
        self.assertEqual(pub_after["notice_count"], 0)
        choice2, plan2 = self.dispatcher.schedule_plan(
            datetime.datetime(2026, 12, 3, 23, 10, 0), {}, {}, last_account="acct_demo"
        )
        self.assertEqual(choice2[4], "r111111111111111111111111")
        self.assertEqual(plan2["blocked"], [])

    def test_active_reauth_pauses_global_dispatch(self):
        self.reauth._pid_alive = lambda wpid: True
        self.reauth.write_state(
            {
                "session_id": "abc123",
                "worker_pid": 999999,
                "pid": "r111111111111111111111111",
                "account": "acct_demo",
                "label": "DemoUser",
                "status": "qr_ready",
                "started_at": 1700000000,
                "expires_at": int(datetime.datetime.now().timestamp()) + 180,
            }
        )
        choice, plan = self.dispatcher.schedule_plan(datetime.datetime(2026, 12, 3, 23, 5, 0), {}, {})
        self.assertIsNone(choice)
        self.assertIsNotNone(plan["service"])
        self.assertIn("重新授权", plan["service"]["reason"])

    def test_reauth_routes_dispatch(self):
        class _HTTPException(Exception):
            def __init__(self, status_code, detail=""):
                self.status_code = status_code
                self.detail = detail

        class _DummyRouter:
            def __init__(self, *a, **kw):
                pass

            def _dec(self, *a, **kw):
                return lambda fn: fn

            get = post = put = delete = websocket = _dec

            def add_api_route(self, *a, **kw):
                pass

            def include_router(self, *a, **kw):
                pass

        sys.modules["fastapi"] = types.SimpleNamespace(
            APIRouter=_DummyRouter,
            Body=lambda **k: None,
            Depends=lambda fn: fn,
            HTTPException=_HTTPException,
            WebSocket=object,
            WebSocketDisconnect=Exception,
        )
        sys.modules["fastapi.responses"] = types.SimpleNamespace(
            FileResponse=lambda path, **k: {"file": str(path), **k},
            PlainTextResponse=lambda *a, **k: None,
        )
        sys.modules["pydantic"] = types.SimpleNamespace(BaseModel=object, StrictStr=str)
        sys.modules["module.server.script_router"] = types.SimpleNamespace(
            script_test=lambda: None,
            script_menu=lambda: None,
            recent_log=lambda: None,
        )
        sys.modules["module.server.role_logs"] = types.SimpleNamespace(readable=lambda s: s, local_stamp=lambda s: s)
        sys.modules["module.server.home_router"] = types.SimpleNamespace(
            home_menu=lambda: None,
            home_test=lambda: None,
            chinese_translate=lambda: None,
            additional_translate=lambda: None,
        )
        routes = _load_file_module("module.server.role_routes", os.path.join(SRC, "module", "server", "role_routes.py"))

        pid = "r111111111111111111111111"
        self.assertEqual(routes.reauth_status(pid)["status"], "idle")
        with self.assertRaises(_HTTPException) as ctx404:
            routes.reauth_qr(pid)
        self.assertEqual(ctx404.exception.status_code, 404)

        self.reauth._pid_alive = lambda wpid: True
        self.reauth.write_state(
            {
                "session_id": "s1",
                "worker_pid": 88888,
                "pid": pid,
                "account": "acct_demo",
                "label": "DemoUser",
                "status": "qr_ready",
                "qr_seq": 1,
                "qr_updated_at": 1700000000,
                "started_at": 1700000000,
                "expires_at": int(datetime.datetime.now().timestamp()) + 120,
            }
        )
        qr_file = self.reauth.REAUTH_DIR / "qr.png"
        qr_file.write_bytes(b"\x89PNG\r\n\x1a\n")
        resp = routes.reauth_qr(pid)
        self.assertEqual(resp["file"], str(qr_file))

        self.assertEqual(routes.reauth_refresh(pid), {"ok": True})
        self.assertTrue((self.reauth.REAUTH_DIR / "refresh.flag").is_file())
        self.assertEqual(routes.reauth_cancel(pid), {"ok": True})
        self.assertTrue((self.reauth.REAUTH_DIR / "cancel.flag").is_file())

        # Start contention -> 409
        orig_start = self.reauth.start_reauth
        self.reauth.start_reauth = lambda *_: (_ for _ in ()).throw(sys.modules["module.role_store"].Issue("模拟器正忙"))
        try:
            with self.assertRaises(_HTTPException) as ctx409:
                routes.reauth_start(pid)
            self.assertEqual(ctx409.exception.status_code, 409)
        finally:
            self.reauth.start_reauth = orig_start

        self.reauth.mark_account_auth_expired("acct_demo", "QQ", "过期")
        self.assertEqual(routes.reauth_clear(pid), {"ok": True})
        self.assertEqual(self.reauth.expired_accounts(), {})


if __name__ == "__main__":
    unittest.main()
