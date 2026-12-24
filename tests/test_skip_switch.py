"""Unit tests for skipping account switch when the same role is already in yard."""
from contextlib import contextmanager
import importlib.util
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest.mock import patch

from tests._helpers import isolated_modules

SRC_ROOT = Path(__file__).resolve().parents[1]


def _load_role_dispatcher():
    stubs = {}
    for mod_name in (
        "filelock",
        "module.logger",
        "module.role_board",
        "module.role_profiles",
        "module.role_store",
        "module.role_displacement",
        "module.role_handoff",
        "module.role_vision",
        "module.config",
        "module.config.config",
        "module.config.anti_ban",
        "script",
        "tasks",
        "tasks.GameUi",
        "tasks.GameUi.game_ui",
        "tasks.GameUi.page",
    ):
        stubs[mod_name] = types.ModuleType(mod_name)

    mod_pkg = types.ModuleType("module")
    mod_pkg.__path__ = [str(SRC_ROOT / "module")]
    stubs["module"] = mod_pkg
    stubs["filelock"].FileLock = object
    stubs["filelock"].Timeout = Exception
    stubs["module.logger"].logger = types.SimpleNamespace(
        warning=lambda *a, **k: None,
        info=lambda *a, **k: None,
        error=lambda *a, **k: None,
    )
    stubs["module.logger"].set_file_logger = lambda *a, **k: None
    stubs["module.role_store"].database = None
    stubs["module.role_store"].device_lock = None
    stubs["module.config.config"].Config = object
    stubs["module.config.anti_ban"].AntiBanGuard = object

    with isolated_modules(stubs, clear_prefixes=("module", "tasks", "script", "filelock")):
        spec = importlib.util.spec_from_file_location(
            "module.role_dispatcher", str(SRC_ROOT / "module" / "role_dispatcher.py")
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


rd = _load_role_dispatcher()


class FakeTaskEnd(Exception):
    pass


class FakeRotationError(RuntimeError):
    pass


class FakeFrameUnavailable(RuntimeError):
    pass


class TestSkipSwitch(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        self.db.execute(
            "CREATE TABLE history (task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        self.db.execute(
            "CREATE TABLE schedule_events (id INTEGER PRIMARY KEY AUTOINCREMENT, pid TEXT, phase TEXT, level TEXT)"
        )
        self.events = []
        self.roles = {
            "pid_a": {
                "id": "pid_a",
                "enabled": 1,
                "account": "acc_1",
                "login": "user1@163.com",
                "zone": "渡世之风",
                "name": "角色甲",
                "recognized_name": "角色甲",
                "manual_name": None,
                "ocr_at_edit": None,
                "uid": "12345678",
            },
            "pid_b": {
                "id": "pid_b",
                "enabled": 1,
                "account": "acc_2",
                "login": "user2@163.com",
                "zone": "雅乐之邦",
                "name": "角色丙",
                "recognized_name": "角色丙",
                "manual_name": None,
                "ocr_at_edit": None,
                "uid": "87654321",
            },
        }

    def tearDown(self):
        self.db.close()

    @contextmanager
    def _fake_db(self):
        yield self.db

    @contextmanager
    def _fake_lock(self, wait=True):
        yield

    def _run_job_with_mocks(self, pid, initial_page_val="yard", verify_side_effect=None, verified_result=("角色甲", "12345678")):
        calls = {"activate": 0, "open_profile": 0, "task_run": 0, "verified": []}

        class FakeScript:
            def __init__(self, config_name=None):
                self.device = types.SimpleNamespace(
                    app_is_running=lambda: True,
                    app_start=lambda: None,
                    app_stop=lambda: None,
                    stuck_record_clear=lambda: None,
                    click_record_clear=lambda: None,
                )

        class FakeScriptTask:
            result_message = "ok"

            def __init__(self, config=None, device=None):
                pass

            def run(self):
                calls["task_run"] += 1

        fake_config = types.SimpleNamespace(
            task=None,
            task_delay=lambda *a, **k: None,
        )

        class FakeUpdatedConfig:
            def __init__(self, config_name=None):
                self.pending_task = []
                self.waiting_task = []

            def update_scheduler(self):
                pass

        fake_pending = [types.SimpleNamespace(command="DemonEncounter", next_run="2026-11-26 20:32:20")]

        def fake_activate(*args, **kwargs):
            calls["activate"] += 1
            if kwargs.get("before_verify"):
                kwargs["before_verify"]()
            return ("角色甲", "12345678") if pid == "pid_a" else ("角色丙", "87654321")

        def fake_open_profile():
            calls["open_profile"] += 1
            return "profile_img"

        def fake_wait_profile_identity(*args, **kwargs):
            if verify_side_effect is not None:
                raise verify_side_effect
            return verified_result

        frame_pages = iter(["yard", "yard"])

        def fake_frame():
            return next(frame_pages, "yard")

        def fake_kind(im):
            return im

        fake_vision = types.ModuleType("module.role_vision")
        fake_vision.activate = fake_activate
        fake_vision.frame = fake_frame
        fake_vision.kind = fake_kind
        fake_vision.initial_page = lambda: initial_page_val
        fake_vision.open_profile = fake_open_profile
        fake_vision.wait_profile_identity = fake_wait_profile_identity
        fake_vision.tap = lambda *a: None
        fake_vision.FrameUnavailable = FakeFrameUnavailable
        fake_vision.RotationError = FakeRotationError

        fake_handoff = types.ModuleType("module.role_handoff")
        fake_handoff.HandoffUnavailable = RuntimeError
        fake_handoff.prepare_switch_surface = lambda *a, **k: None
        fake_handoff.return_from_known_page = lambda *a, **k: True
        fake_handoff.mark_emulator_dirty = lambda *a, **k: None
        fake_handoff.clear_emulator_dirty = lambda *a, **k: None

        fake_store = types.ModuleType("module.role_store")
        fake_store.database = self._fake_db
        fake_store.device_lock = self._fake_lock
        fake_store.verified = lambda *a: calls["verified"].append(a)

        fake_disp = types.ModuleType("module.role_displacement")
        fake_disp.INTERRUPTED = "INTERRUPTED"
        fake_disp.OFFLINE_INTERRUPTED = "OFFLINE_INTERRUPTED"
        fake_disp.prepare = lambda r, **k: None
        fake_disp.arm = lambda r: None
        fake_disp.set_owner = lambda acc: None
        fake_disp.cooling = lambda *a, **k: {}

        fake_exc = types.ModuleType("module.exception")
        for cls_name in (
            "FosterPreflightUnclear",
            "GamePageUnknownError",
            "GameStuckError",
            "GameTooManyClickError",
            "HardStopError",
            "OrchestratorSignalError",
        ):
            setattr(fake_exc, cls_name, type(cls_name, (Exception,), {}))
        fake_exc.TaskEnd = FakeTaskEnd

        fake_quiet = types.ModuleType("module.role_quiet")
        fake_quiet.effective_windows_by_role = lambda *a, **k: {}
        fake_quiet.active_quiet_until = lambda *a, **k: (None, "")
        fake_quiet.project_task_due = lambda due, *a, **k: (due, False, "")

        fake_reauth = types.ModuleType("module.role_reauth")
        fake_reauth.clear_auth_expired = lambda *a, **k: None
        fake_reauth.mark_auth_expired = lambda *a, **k: None

        fake_script_mod = types.ModuleType("script")
        fake_script_mod.Script = FakeScript
        fake_script_mod.load_module = lambda name, path: types.SimpleNamespace(ScriptTask=FakeScriptTask)

        fake_game_ui = types.ModuleType("tasks.GameUi.game_ui")
        fake_game_ui.GameUi = object
        fake_page = types.ModuleType("tasks.GameUi.page")
        fake_page.page_main = "page_main"

        fake_profiles = types.ModuleType("module.role_profiles")
        fake_profiles.get = lambda p: self.roles[p]

        fake_board = types.ModuleType("module.role_board")
        fake_board.record = lambda *a, **k: None
        fake_board.add = lambda *a, **k: None
        fake_board.reason = lambda e: str(e)

        fake_logger = types.ModuleType("module.logger")
        fake_logger.logger = types.SimpleNamespace(
            warning=lambda *a, **k: None,
            info=lambda *a, **k: None,
            error=lambda *a, **k: None,
        )
        fake_logger.set_file_logger = lambda *a, **k: None

        with patch.dict(
            sys.modules,
            {
                "module.logger": fake_logger,
                "module.role_vision": fake_vision,
                "module.role_handoff": fake_handoff,
                "module.role_store": fake_store,
                "module.role_displacement": fake_disp,
                "module.role_quiet": fake_quiet,
                "module.role_reauth": fake_reauth,
                "module.exception": fake_exc,
                "script": fake_script_mod,
                "tasks.GameUi.game_ui": fake_game_ui,
                "tasks.GameUi.page": fake_page,
                "module.role_profiles": fake_profiles,
                "module.role_board": fake_board,
            },
        ), patch.object(rd, "database", self._fake_db), patch.object(
            rd, "device_lock", self._fake_lock
        ), patch.object(
            rd, "profiles", fake_profiles
        ), patch.object(
            rd, "board", fake_board
        ), patch.object(
            rd, "Config", FakeUpdatedConfig
        ), patch.object(
            rd, "due_tasks", return_value=(fake_config, fake_pending, None)
        ):
            status, msg = rd.run_job(pid, "DemonEncounter", "2026-11-26 20:32:20")
        return status, msg, calls

    def test_same_role_in_yard_skips_activate(self):
        self.db.execute("INSERT INTO meta VALUES ('emulator_login_account', 'acc_1')")
        self.db.execute("INSERT INTO schedule_events (pid, phase, level) VALUES ('pid_a', '结束', '信息')")
        status, _, calls = self._run_job_with_mocks("pid_a", initial_page_val="yard")
        self.assertEqual(status, "信息")
        self.assertEqual(calls["activate"], 0)
        self.assertEqual(calls["open_profile"], 1)
        self.assertEqual(calls["task_run"], 1)
        self.assertEqual(calls["verified"], [("acc_1", "渡世之风", "角色甲", "12345678")])

    def test_different_role_runs_full_activate(self):
        self.db.execute("INSERT INTO meta VALUES ('emulator_login_account', 'acc_1')")
        self.db.execute("INSERT INTO schedule_events (pid, phase, level) VALUES ('pid_a', '结束', '信息')")
        status, _, calls = self._run_job_with_mocks("pid_b", initial_page_val="yard")
        self.assertEqual(status, "信息")
        self.assertEqual(calls["activate"], 1)
        self.assertEqual(calls["open_profile"], 0)
        self.assertEqual(calls["task_run"], 1)

    def test_yard_uid_mismatch_falls_back_to_full_activate(self):
        self.db.execute("INSERT INTO meta VALUES ('emulator_login_account', 'acc_1')")
        self.db.execute("INSERT INTO schedule_events (pid, phase, level) VALUES ('pid_a', '结束', '信息')")
        status, _, calls = self._run_job_with_mocks(
            "pid_a",
            initial_page_val="yard",
            verified_result=("角色甲", "99999999"),
        )
        self.assertEqual(status, "信息")
        self.assertEqual(calls["open_profile"], 1)
        self.assertEqual(calls["activate"], 1)
        self.assertEqual(calls["task_run"], 1)

    def test_not_in_yard_runs_full_activate(self):
        self.db.execute("INSERT INTO meta VALUES ('emulator_login_account', 'acc_1')")
        self.db.execute("INSERT INTO schedule_events (pid, phase, level) VALUES ('pid_a', '结束', '信息')")
        status, _, calls = self._run_job_with_mocks("pid_a", initial_page_val="title")
        self.assertEqual(status, "信息")
        self.assertEqual(calls["open_profile"], 0)
        self.assertEqual(calls["activate"], 1)
        self.assertEqual(calls["task_run"], 1)


if __name__ == "__main__":
    unittest.main()
