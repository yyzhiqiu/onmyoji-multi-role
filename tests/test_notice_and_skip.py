"""Unit tests for two-tier skip notices, acknowledge/retry, and handoff relaunch."""

import datetime
import importlib.util
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT


def _load_modules(db_file, diag_dir):
    for mod in list(sys.modules):
        if mod.startswith("module") or mod.startswith("tasks") or mod in ("script", "filelock"):
            sys.modules.pop(mod, None)

    con = sqlite3.connect(db_file)
    con.row_factory = sqlite3.Row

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

    class _RotationError(RuntimeError):
        pass

    class _GameUi:
        def __init__(self, *a, **k):
            pass

        def get_current_page(self, **k):
            return False

        def goto_page(self, *a, **k):
            pass

    class _FakeExc(Exception):
        pass

    class _FakeConfig:
        instances = {}

        def __init__(self, pid):
            self.pid = pid
            self.pending_task = [
                types.SimpleNamespace(command="Hunt", next_run=datetime.datetime(2026, 11, 28, 19, 0, 0), priority=5)
            ]
            self.waiting_task = []
            self.calls = []
            _FakeConfig.instances[pid] = self

        def update_scheduler(self):
            pass

        def task_delay(self, task=None, success=True, target=None):
            self.calls.append((task, success, target))
            if target is not None:
                dt = target
            elif not success:
                dt = datetime.datetime(2026, 11, 29, 19, 0, 0)
            else:
                dt = datetime.datetime(2026, 11, 29, 19, 0, 0)
            for t in self.pending_task:
                if t.command == task:
                    t.next_run = dt

    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    stub_mod("filelock", FileLock=_FakeLock, Timeout=TimeoutError)
    mod_pkg = stub_mod("module", __path__=[os.path.join(SRC, "module")])
    stub_mod("module.role_store",
             database=lambda: _DbCtx(),
             device_lock=lambda **k: _FakeLock(),
             D=Path(diag_dir).parent,
             verified=lambda *a, **k: None)
    stub_mod("module.config", __path__=[])
    stub_mod("module.config.utils", read_file=lambda p: {}, write_file=lambda p, d: None)
    stub_mod("module.config.config", Config=_FakeConfig)
    stub_mod("module.config.anti_ban", AntiBanGuard=object)
    stub_mod("module.logger",
             logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                          error=lambda *a, **k: None, exception=lambda *a, **k: None),
             set_file_logger=lambda *a: None)
    stub_mod("module.exception",
             FosterPreflightUnclear=_FakeExc,
             GamePageUnknownError=_FakeExc,
             GameStuckError=_FakeExc,
             GameTooManyClickError=_FakeExc,
             TaskEnd=_FakeExc)
    stub_mod("module.server", __path__=[])
    stub_mod("module.server.i18n", I18n=type("I18n", (), {"load_zh_cn": staticmethod(lambda: {"Hunt": "狩猎战", "Delegation": "式神委派"})}))
    stub_mod("module.role_displacement",
             cooling=lambda: {},
             EntryUnavailable=type("EntryUnavailable", (RuntimeError,), {}),
             SessionDisplaced=type("SessionDisplaced", (RuntimeError,), {}),
             DialogInWay=type("DialogInWay", (RuntimeError,), {}),
             GameOffline=type("GameOffline", (RuntimeError,), {}))
    stub_mod("module.role_vision",
             RotationError=_RotationError,
             FrameUnavailable=type("FrameUnavailable", (RuntimeError,), {}),
             adb=lambda *a: b"topResumedActivity=Record com.netease.onmyoji/.Client\n",
             initial_page=lambda: "title",
             wait=lambda *a: None,
             frame=lambda: None,
             kind=lambda f: "title")
    stub_mod("tasks", __path__=[])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=_GameUi)
    stub_mod("tasks.GameUi.page", page_main=object())

    # Load real modules in order
    for rel, mod_name in [
        ("module/role_board.py", "module.role_board"),
        ("module/role_profiles.py", "module.role_profiles"),
        ("module/role_handoff.py", "module.role_handoff"),
        ("module/role_dispatcher.py", "module.role_dispatcher"),
    ]:
        spec = importlib.util.spec_from_file_location(mod_name, os.path.join(SRC, rel))
        m = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = m
        spec.loader.exec_module(m)
        setattr(mod_pkg, mod_name.split(".")[-1], m)

    # Seed base tables
    con.execute("CREATE TABLE acct (id TEXT PRIMARY KEY, login TEXT, label TEXT, selected TEXT, active INTEGER, present INTEGER)")
    con.execute("CREATE TABLE role (a TEXT, zone TEXT, name TEXT, uid TEXT, present INTEGER)")
    con.execute("CREATE TABLE role_preferences (a TEXT, zone TEXT, manual_name TEXT, ocr_at_edit TEXT, archived_at INTEGER DEFAULT 0, PRIMARY KEY (a, zone))")
    con.execute("CREATE TABLE history (task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (task, due, a, zone))")
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    con.execute("CREATE TABLE workspace (id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL, enabled INTEGER NOT NULL, problem TEXT NOT NULL DEFAULT '', running TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '')")
    sys.modules["module.role_board"].initialize()
    with _DbCtx():
        sys.modules["module.role_profiles"].ensure_notices_table(con)

    pid = "r" + "a" * 24
    con.execute("INSERT INTO acct VALUES ('a1', 'l1', 'L1', 'Z1', 1, 1)")
    con.execute("INSERT INTO role VALUES ('a1', 'Z1', '角色丙', '123', 1)")
    con.execute("INSERT INTO workspace VALUES (?, 'a1', 'Z1', 1, '', '', '')", (pid,))
    con.commit()

    return (
        con,
        pid,
        sys.modules["module.role_profiles"],
        sys.modules["module.role_dispatcher"],
        sys.modules["module.role_handoff"],
        sys.modules["module.role_board"],
        _RotationError,
        _FakeConfig,
    )


class TestNoticeAndSkip(unittest.TestCase):
    def setUp(self):
        self._saved_modules = sys.modules.copy()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.tmp.name, "accounts.sqlite")
        self.diag_dir = os.path.join(self.tmp.name, "diagnostics")
        os.makedirs(self.diag_dir, exist_ok=True)
        (
            self.con,
            self.pid,
            self.rp,
            self.rd,
            self.rh,
            self.rb,
            self.RotationError,
            self.FakeConfig,
        ) = _load_modules(self.db_file, self.diag_dir)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()
        for name in list(sys.modules):
            if name not in self._saved_modules:
                sys.modules.pop(name, None)
        for name, mod in self._saved_modules.items():
            if sys.modules.get(name) is not mod:
                sys.modules[name] = mod

    def test_add_notice_ack_and_retry(self):
        shot = os.path.join(self.diag_dir, f"{self.pid}-Hunt.png")
        with open(shot, "wb") as f:
            f.write(b"PNG")
        self.rp.add_notice(self.pid, "Hunt", "等待游戏画面变化超时", kind="skipped", next_run="11-29 19:00")
        pub = self.rp.public(self.rp.get(self.pid))
        self.assertEqual(pub["notice_count"], 1)
        self.assertEqual(pub["notices"][0]["task_name"], "狩猎战")
        self.assertTrue(pub["notices"][0]["has_screenshot"])

        # Retry action clears notice and sets immediate delay
        self.rp.acknowledge(self.pid, action="retry", task="Hunt", notice_id=pub["notices"][0]["id"])
        self.assertEqual(self.rp.active_notices(self.pid), [])
        self.assertTrue(any(c[0] == "Hunt" and c[2] is not None for c in self.FakeConfig.instances[self.pid].calls))

    def test_l2_hard_stop_ack_with_resume(self):
        self.con.execute("UPDATE workspace SET enabled=0, problem='角色身份二次核对不一致' WHERE id=?", (self.pid,))
        self.rp.add_notice(self.pid, "Hunt", "角色身份二次核对不一致", kind="hard_stop")
        self.rp.acknowledge(self.pid, action="ack", resume=True)
        row = self.rp.get(self.pid)
        self.assertEqual(row["enabled"], 1)
        self.assertEqual(row["problem"], "")
        self.assertEqual(self.rp.active_notices(self.pid), [])

    def test_recover_does_not_disable_role(self):
        self.con.execute("UPDATE workspace SET running='Hunt', due='2026-11-28 19:00:00' WHERE id=?", (self.pid,))
        self.con.execute("INSERT INTO history(task,due,a,zone,status) VALUES ('Hunt','2026-11-28 19:00:00','a1','Z1','待核对')")
        self.con.commit()
        self.rp.recover()
        row = self.rp.get(self.pid)
        self.assertEqual(row["enabled"], 1)
        self.assertEqual(row["problem"], "")
        self.assertEqual(row["running"], "")
        # Non-idempotent tasks must not be blindly reset to '允许重试' (prevents double-spend).
        h = self.con.execute("SELECT status FROM history WHERE task='Hunt'").fetchone()
        self.assertEqual(h[0], "服务重启中断，待确认")

        # Idempotent tasks ('Delegation' / 'KekkaiUtilize' / 'KekkaiActivation') still allow retry.
        self.con.execute("UPDATE workspace SET running='Delegation', due='2026-11-28 19:30:00' WHERE id=?", (self.pid,))
        self.con.execute("INSERT INTO history(task,due,a,zone,status) VALUES ('Delegation','2026-11-28 19:30:00','a1','Z1','待核对')")
        self.con.commit()
        self.rp.recover()
        h2 = self.con.execute("SELECT status FROM history WHERE task='Delegation'").fetchone()
        self.assertEqual(h2[0], "允许重试")

    def test_hard_stop_error_classification_and_skip_helper(self):
        self.assertTrue(self.rd.is_hard_stop_error(self.RotationError("角色身份二次核对不一致，未执行日常")))
        self.assertFalse(self.rd.is_hard_stop_error(self.RotationError("90 秒内未能打开网易用户中心")))
        self.assertFalse(self.rd.is_hard_stop_error(RuntimeError("等待游戏画面变化超时")))

        row = self.rp.get(self.pid)
        job = ("Hunt", "2026-11-28 19:00:00", "a1", "Z1")
        level, summary = self.rd._skip_task_with_notice(
            self.pid, row, "Hunt", "2026-11-28 19:00:00", job, None, None, RuntimeError("等待游戏画面变化超时")
        )
        self.assertEqual(level, "提醒")
        self.assertIn("已跳过本轮", summary)
        self.assertEqual(self.rp.get(self.pid)["enabled"], 1)
        self.assertEqual(self.rp.get(self.pid)["problem"], "")
        notices = self.rp.active_notices(self.pid)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["kind"], "skipped")
        h = self.con.execute("SELECT status FROM history WHERE task='Hunt'").fetchone()
        self.assertEqual(h[0], "已跳过：等待游戏画面变化超时")

    def test_reserve_relaunch_accepts_switch_retry(self):
        self.con.execute("INSERT INTO meta VALUES ('emulator_login_account', 'a1')")
        self.rb.add(self.con, self.pid, "KekkaiUtilize", "切号重试", "提醒", "切号核验异常，已重启游戏")
        self.con.commit()
        self.assertTrue(self.rh.reserve_relaunch())
        # Second call for same event_id returns False
        self.assertFalse(self.rh.reserve_relaunch())


if __name__ == "__main__":
    unittest.main()
