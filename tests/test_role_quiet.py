import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from module import role_quiet
from module import role_idle


class TestRoleQuietCore(unittest.TestCase):
    def test_normalize_validation(self):
        wins = role_quiet.normalize_windows([
            {"scope": "role", "start": "20:00", "end": "22:30", "label": "晚间手动玩"},
            {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "后半夜不寄养"},
        ])
        self.assertEqual(len(wins), 2)
        self.assertTrue(wins[0]["same_account"])
        self.assertFalse(wins[1]["same_account"])
        self.assertEqual(wins[1]["task"], "KekkaiUtilize")

        with self.assertRaises(ValueError):
            role_quiet.normalize_windows([{"scope": "role", "start": "08:00", "end": "08:00"}])
        with self.assertRaises(ValueError):
            role_quiet.normalize_windows([{"scope": "task", "task": "", "start": "01:00", "end": "07:00"}])
        with self.assertRaises(ValueError):
            role_quiet.normalize_windows([{"scope": "role", "start": "25:00", "end": "07:00"}])

    def test_same_day_and_overnight_windows(self):
        role_win = role_quiet.normalize_window(
            {"scope": "role", "start": "20:00", "end": "22:30", "label": "手动玩"}
        )
        overnight = role_quiet.normalize_window(
            {"scope": "task", "task": "KekkaiUtilize", "start": "23:30", "end": "07:00", "label": "后半夜不寄养"}
        )
        # Inside same-day window
        u, lbl = role_quiet.active_quiet_until(datetime(2026, 12, 16, 20, 15), [role_win], task=None)
        self.assertEqual(u, datetime(2026, 12, 16, 22, 30))
        self.assertEqual(lbl, "手动玩")
        # At exact end boundary -> not active
        u, _ = role_quiet.active_quiet_until(datetime(2026, 12, 16, 22, 30), [role_win], task=None)
        self.assertIsNone(u)

        # Overnight before midnight -> next day 07:00
        u, lbl = role_quiet.active_quiet_until(datetime(2026, 12, 16, 23, 45), [overnight], task="KekkaiUtilize")
        self.assertEqual(u, datetime(2026, 12, 17, 7, 0))
        self.assertEqual(lbl, "后半夜不寄养")

        # Overnight after midnight -> same day 07:00
        u, _ = role_quiet.active_quiet_until(datetime(2026, 12, 17, 2, 15), [overnight], task="KekkaiUtilize")
        self.assertEqual(u, datetime(2026, 12, 17, 7, 0))

        # Task-level window does not block role-level check or other tasks
        self.assertEqual(role_quiet.active_quiet_until(datetime(2026, 12, 17, 2, 15), [overnight], task=None), (None, ""))
        self.assertEqual(
            role_quiet.active_quiet_until(datetime(2026, 12, 17, 2, 15), [overnight], task="KekkaiActivation"),
            (None, ""),
        )

    def test_overlapping_windows_chain_to_final_wake(self):
        wins = role_quiet.normalize_windows([
            {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "05:00", "label": "前半段"},
            {"scope": "task", "task": "KekkaiUtilize", "start": "04:30", "end": "07:00", "label": "后半段"},
        ])
        u, lbl = role_quiet.active_quiet_until(datetime(2026, 12, 17, 2, 0), wins, task="KekkaiUtilize")
        self.assertEqual(u, datetime(2026, 12, 17, 7, 0))
        self.assertEqual(lbl, "前半段")

    def test_project_task_due_both_current_and_future(self):
        wins = role_quiet.normalize_windows([
            {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "后半夜不寄养"},
        ])
        # Already due at 02:00, now is 02:30 -> deferred to 07:00
        eff, deferred, lbl = role_quiet.project_task_due(
            datetime(2026, 12, 17, 2, 0), datetime(2026, 12, 17, 2, 30), wins, "KekkaiUtilize"
        )
        self.assertEqual(eff, datetime(2026, 12, 17, 7, 0))
        self.assertTrue(deferred)
        self.assertEqual(lbl, "后半夜不寄养")

        # Future due at 02:00 while now is 21:00 -> pre-projected to 07:00
        eff, deferred, _ = role_quiet.project_task_due(
            datetime(2026, 12, 17, 2, 0), datetime(2026, 12, 16, 21, 0), wins, "KekkaiUtilize"
        )
        self.assertEqual(eff, datetime(2026, 12, 17, 7, 0))
        self.assertTrue(deferred)

        # At 07:00:01 -> immediately runnable (original due preserved, not deferred)
        eff, deferred, _ = role_quiet.project_task_due(
            datetime(2026, 12, 17, 2, 0), datetime(2026, 12, 17, 7, 0, 1), wins, "KekkaiUtilize"
        )
        self.assertEqual(eff, datetime(2026, 12, 17, 2, 0))
        self.assertFalse(deferred)

    def test_effective_windows_same_account_sharing(self):
        rows = [
            {
                "id": "r" + "1" * 24,
                "account": "acc_a",
                "name": "主号",
                "quiet_windows": json.dumps([
                    {"scope": "role", "start": "20:00", "end": "22:00", "same_account": True, "label": "手动玩"},
                    {"scope": "role", "start": "12:00", "end": "13:00", "same_account": False, "label": "仅本角"},
                    {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00"},
                ]),
            },
            {"id": "r" + "2" * 24, "account": "acc_a", "name": "同号小号", "quiet_windows": "[]"},
            {"id": "r" + "3" * 24, "account": "acc_b", "name": "别号", "quiet_windows": "[]"},
        ]
        eff = role_quiet.effective_windows_by_role(rows)
        # Sibling on acc_a inherits only same_account=True role window
        sib = eff["r" + "2" * 24]
        self.assertEqual(len(sib), 1)
        self.assertEqual(sib[0]["start"], "20:00")
        self.assertEqual(sib[0]["inherited_from"], "主号")
        # Different account inherits nothing
        self.assertEqual(eff["r" + "3" * 24], [])

    def test_role_idle_includes_quiet_until(self):
        plan = {
            "service": None,
            "ready": [],
            "waiting": [],
            "blocked": [],
            "quiet": [{"pid": "r" + "1" * 24, "until": 10000, "reason": "手动玩"}],
        }
        self.assertEqual(role_idle.next_due(plan), 10000.0)


class TestRoleQuietSchedulerIntegration(unittest.TestCase):
    def test_manage_set_quiet_and_schedule_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rot = tmp_path / "rotation"
            rot.mkdir(parents=True)

            # Stub heavy config/filelock/logger deps if needed
            saved_mods = {}
            for mod_name in ("filelock", "module.config.config", "module.config.utils", "module.role_displacement", "module.role_reauth"):
                saved_mods[mod_name] = sys.modules.get(mod_name)

            disp_mod = types.ModuleType("module.role_displacement")
            disp_mod.cooling = lambda: {}
            disp_mod.service_pause = lambda: None
            sys.modules["module.role_displacement"] = disp_mod

            reauth_mod = types.ModuleType("module.role_reauth")
            reauth_mod.active_reauth = lambda: None
            reauth_mod.expired_accounts = lambda: {}
            sys.modules["module.role_reauth"] = reauth_mod

            class _FakeLock:
                def __init__(self, *a, **k):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            fl_mod = types.ModuleType("filelock")
            fl_mod.FileLock = _FakeLock
            fl_mod.Timeout = TimeoutError
            sys.modules["filelock"] = fl_mod

            util_mod = types.ModuleType("module.config.utils")
            util_mod.read_file = lambda p: json.loads(Path(p).read_text(encoding="utf-8"))
            util_mod.write_file = lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8")
            sys.modules["module.config.utils"] = util_mod

            # Fake Config returning predictable pending tasks per pid
            task_map = {}

            class _FakeAntiBan:
                enable = False

            class _FakeConfig:
                def __init__(self, pid):
                    self.pid = pid
                    self.script = types.SimpleNamespace(anti_ban=_FakeAntiBan())
                    self.pending_task = []
                    self.waiting_task = []
                def update_scheduler(self):
                    self.pending_task, self.waiting_task = task_map.get(self.pid, ([], []))

            cfg_mod = types.ModuleType("module.config.config")
            cfg_mod.Config = _FakeConfig
            sys.modules["module.config.config"] = cfg_mod

            try:
                all_saved_mods = dict(sys.modules)
                import importlib
                from zoneinfo import ZoneInfo
                from module import role_store, role_profiles, role_dispatcher
                orig_d = role_store.D
                orig_pd = role_profiles.D
                orig_pcfg = role_profiles.CONFIG
                role_store.D = rot
                role_profiles.D = rot
                role_profiles.CONFIG = tmp_path

                pid1 = "r" + "a" * 24
                pid2 = "r" + "b" * 24
                for pid in (pid1, pid2):
                    (tmp_path / f"{pid}.json").write_text("{}", encoding="utf-8")

                with role_store.database() as db:
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('acc1','l1','A1',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('acc2','l2','A2',1)")
                    db.execute("INSERT INTO role(a,zone,name,present) VALUES('acc1','区一','角色一',1)")
                    db.execute("INSERT INTO role(a,zone,name,present) VALUES('acc2','区二','角色二',1)")
                    db.execute("""CREATE TABLE IF NOT EXISTS workspace (
                        id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL,
                        enabled INTEGER NOT NULL, problem TEXT NOT NULL DEFAULT '',
                        running TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '',
                        UNIQUE(account,zone))""")
                    db.execute("INSERT INTO workspace(id,account,zone,enabled) VALUES(?,?,?,1)", (pid1, "acc1", "区一"))
                    db.execute("INSERT INTO workspace(id,account,zone,enabled) VALUES(?,?,?,1)", (pid2, "acc2", "区二"))

                # Save quiet windows via profiles.manage with copy_to_pids
                role_profiles.manage(
                    pid1,
                    "set_quiet",
                    quiet_windows=[
                        {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "后半夜不寄养"},
                    ],
                    copy_to_pids=[pid2],
                )
                self.assertEqual(len(role_quiet.load_windows_map().get(pid2, [])), 1)

                # At 02:30: pid1 has KekkaiUtilize (quiet-blocked) AND KekkaiActivation (runnable!)
                # pid2 has role-level quiet 02:00-04:00 -> goes to plan['quiet'], NOT plan['blocked']!
                role_profiles.manage(
                    pid2,
                    "set_quiet",
                    quiet_windows=[{"scope": "role", "start": "02:00", "end": "04:00", "label": "夜休"}],
                )
                task_map[pid1] = (
                    [
                        types.SimpleNamespace(command="KekkaiUtilize", next_run=datetime(2026, 12, 17, 2, 0), priority=2),
                        types.SimpleNamespace(command="KekkaiActivation", next_run=datetime(2026, 12, 17, 2, 10), priority=3),
                    ],
                    [],
                )
                task_map[pid2] = (
                    [types.SimpleNamespace(command="AreaBoss", next_run=datetime(2026, 12, 17, 2, 5), priority=2)],
                    [],
                )

                choice, plan = role_dispatcher.schedule_plan(datetime(2026, 12, 17, 2, 30), {}, {})
                # Must skip KekkaiUtilize and pick KekkaiActivation for pid1!
                self.assertIsNotNone(choice)
                self.assertEqual(choice[4], pid1)
                self.assertEqual(choice[5], "KekkaiActivation")
                # KekkaiUtilize placed in waiting with projected 07:00 due & quiet_label
                self.assertEqual(len(plan["waiting"]), 1)
                self.assertEqual(plan["waiting"][0]["task"], "KekkaiUtilize")
                self.assertEqual(plan["waiting"][0]["quiet_label"], "后半夜不寄养")
                self.assertEqual(
                    plan["waiting"][0]["due"],
                    int(datetime(2026, 12, 17, 7, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()),
                )
                # pid2 is in plan['quiet'], NOT in plan['blocked'] (zero red alert!)
                self.assertEqual(plan["blocked"], [])
                self.assertEqual(len(plan["quiet"]), 1)
                self.assertEqual(plan["quiet"][0]["pid"], pid2)
                self.assertEqual(plan["quiet"][0]["reason"], "夜休")

                # Syncing pid1's new rule to pid2 must MERGE-APPEND and preserve pid2's own "夜休" rule
                role_profiles.manage(
                    pid1,
                    "set_quiet",
                    quiet_windows=[
                        {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "后半夜不寄养"},
                        {"scope": "task", "task": "Delegation", "start": "03:00", "end": "06:00", "label": "夜停委派"},
                    ],
                    copy_to_pids=[pid2],
                )
                pid2_rules = role_quiet.load_windows_map().get(pid2, [])
                pid2_keys = {(w["scope"], w["task"], w["start"], w["end"]) for w in pid2_rules}
                self.assertIn(("role", "", "02:00", "04:00"), pid2_keys)
                self.assertIn(("task", "KekkaiUtilize", "01:00", "07:00"), pid2_keys)
                self.assertIn(("task", "Delegation", "03:00", "06:00"), pid2_keys)
                self.assertEqual(len(pid2_rules), 3)

                # role_board.overview() must live-project quiet roles and deferred ready tasks even from a stale board_plan
                from module import role_board
                orig_tr = role_board.translations
                orig_dt = role_board.datetime
                role_board.translations = lambda: {"KekkaiUtilize": "结界蹭卡", "AreaBoss": "地域鬼王"}

                class _FixedDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime(2026, 12, 17, 2, 30, tzinfo=tz)

                role_board.datetime = _FixedDT
                try:
                    with role_store.database() as db:
                        db.execute("""CREATE TABLE IF NOT EXISTS schedule_events(
                            id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL,
                            task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL)""")
                        stale_due = int(datetime(2026, 12, 17, 2, 20, tzinfo=role_board.TZ).timestamp())
                        stale_plan = {
                            "at": stale_due,
                            "ready": [
                                {"pid": pid1, "task": "KekkaiUtilize", "due": stale_due},
                                {"pid": pid2, "task": "AreaBoss", "due": stale_due},
                            ],
                            "waiting": [],
                            "blocked": [],
                            "quiet": [],
                            "idle": [],
                        }
                        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('board_plan', ?)", (json.dumps(stale_plan),))
                    ov = role_board.overview()
                    self.assertEqual(ov["ready"], [])
                    self.assertEqual(len(ov["quiet"]), 1)
                    self.assertEqual(ov["quiet"][0]["pid"], pid2)
                    self.assertEqual(ov["quiet"][0]["reason"], "夜休")
                    self.assertEqual(len(ov["waiting"]), 1)
                    self.assertEqual(ov["waiting"][0]["pid"], pid1)
                    self.assertEqual(ov["waiting"][0]["task"], "KekkaiUtilize")
                    self.assertEqual(ov["waiting"][0]["quiet_label"], "后半夜不寄养")
                    self.assertEqual(
                        ov["waiting"][0]["due"],
                        int(datetime(2026, 12, 17, 7, 0, tzinfo=role_board.TZ).timestamp()),
                    )
                finally:
                    role_board.translations = orig_tr
                    role_board.datetime = orig_dt
            finally:
                role_store.D = orig_d
                role_profiles.D = orig_pd
                role_profiles.CONFIG = orig_pcfg
                for k in list(sys.modules):
                    if k not in all_saved_mods and (k == "module" or k.startswith("module.") or k in saved_mods):
                        sys.modules.pop(k, None)
                for k, v in all_saved_mods.items():
                    if sys.modules.get(k) is not v:
                        sys.modules[k] = v
                for k, v in saved_mods.items():
                    if v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = v

    def test_merge_windows_preserves_existing_and_deduplicates(self):
        existing = [
            {"scope": "role", "start": "20:00", "end": "22:00", "label": "大号手动玩"},
        ]
        incoming = [
            {"scope": "role", "start": "20:00", "end": "22:00", "label": "重复规则"},
            {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "后半夜不寄养"},
        ]
        merged = role_quiet.merge_windows(existing, incoming)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["label"], "大号手动玩")
        self.assertEqual(merged[1]["task"], "KekkaiUtilize")

    def test_workbench_html_contains_quiet_sheet_controls(self):
        from tests._workbench_assets import read_workbench_bundle

        html = read_workbench_bundle()
        for token in (
            "quietSheet",
            "rvQuietBtn",
            "rvTaskQuietBtn",
            "set_quiet",
            "qtPresetFoster",
            "qtPresetEvening",
            "hasOpenSheet",
            "data-quiet-open",
            "draftDirty",
            "effective_next_run",
        ):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()
