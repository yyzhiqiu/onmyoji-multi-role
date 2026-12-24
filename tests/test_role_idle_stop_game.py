"""Unit tests for force-stopping game after idle logout when no imminent task exists."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest.mock import patch

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from module import role_idle as idle


class TestRoleIdleStopGame(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE workspace (id TEXT PRIMARY KEY, running TEXT)")
        self.db.execute("CREATE TABLE schedule_events (id INTEGER PRIMARY KEY, pid TEXT, phase TEXT, level TEXT)")
        self.db.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        self.db.execute("INSERT INTO workspace VALUES ('pid_1', '')")
        self.db.execute("INSERT INTO schedule_events VALUES (10, 'pid_1', '结束', '信息')")
        self.db.execute("INSERT INTO meta VALUES ('emulator_login_account', 'acc_1')")

    def tearDown(self):
        self.db.close()

    @contextmanager
    def _fake_db(self):
        yield self.db

    @contextmanager
    def _fake_lock(self):
        yield

    def _run_perform(self, plan_result, still_idle_result=True):
        adb_calls = []
        board_records = []

        fake_vision = types.ModuleType("module.role_vision")
        fake_vision.frame = lambda: "yard_img"
        fake_vision.kind = lambda im: "yard" if im == "yard_img" else "list"
        fake_vision.open_profile = lambda: None
        fake_vision.wait_profile_identity = lambda *a: ("角色甲", "12345678")
        fake_vision.enter_list = lambda: "list_img"
        fake_vision.adb = lambda *args: adb_calls.append(args)

        fake_board = types.ModuleType("module.role_board")
        fake_board.record = lambda *a: board_records.append(a)
        fake_board.reason = lambda e: str(e)

        fake_store = types.ModuleType("module.role_store")
        fake_store.database = self._fake_db
        fake_store.device_lock = self._fake_lock
        fake_store.Issue = RuntimeError

        fake_profiles = types.ModuleType("module.role_profiles")
        fake_profiles.get = lambda pid: {
            "id": pid,
            "account": "acc_1" if pid == "pid_1" else "acc_2",
            "problem": "",
            "recognized_name": "角色甲",
            "manual_name": None,
            "ocr_at_edit": None,
            "uid": "12345678",
        }

        fake_disp = types.ModuleType("module.role_displacement")
        fake_disp.cooling = lambda: set()

        fake_logger = types.ModuleType("module.logger")
        fake_logger.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
        fake_logger.set_file_logger = lambda *a, **k: None

        fake_module = types.ModuleType("module")
        fake_module.__path__ = [str(SRC_ROOT / "module")]
        fake_module.role_vision = fake_vision
        fake_module.role_board = fake_board
        fake_module.role_store = fake_store
        fake_module.role_profiles = fake_profiles
        fake_module.role_displacement = fake_disp
        fake_module.logger = fake_logger

        with patch.dict(
            sys.modules,
            {
                "module": fake_module,
                "module.role_vision": fake_vision,
                "module.role_board": fake_board,
                "module.role_store": fake_store,
                "module.role_profiles": fake_profiles,
                "module.role_displacement": fake_disp,
                "module.logger": fake_logger,
            },
        ), patch.object(idle, "fresh_plan", return_value=plan_result), patch.object(
            idle, "still_idle", return_value=still_idle_result
        ), patch("time.time", return_value=1000.0):
            idle.perform(10, "pid_1")

        return adb_calls, board_records

    def test_force_stops_game_when_long_idle(self):
        plan = {"ready": [], "waiting": [{"pid": "pid_1", "due": 3000.0}], "blocked": [], "service": None}
        adb_calls, board_records = self._run_perform(plan, still_idle_result=True)
        self.assertEqual(adb_calls, [("shell", "am", "force-stop", idle.PACKAGE_NAME)])
        self.assertTrue(any("已关闭游戏进程以节省资源" in rec[-1] for rec in board_records))

    def test_skips_force_stop_when_other_account_imminent(self):
        plan = {"ready": [], "waiting": [{"pid": "pid_2", "due": 1120.0}], "blocked": [], "service": None}
        adb_calls, board_records = self._run_perform(plan, still_idle_result=True)
        self.assertEqual(adb_calls, [])
        self.assertFalse(any("已关闭游戏进程" in rec[-1] for rec in board_records))

    def test_skips_force_stop_when_exit_cancelled(self):
        plan = {"ready": [], "waiting": [], "blocked": [], "service": None}
        adb_calls, _ = self._run_perform(plan, still_idle_result=False)
        self.assertEqual(adb_calls, [])


if __name__ == "__main__":
    unittest.main()
