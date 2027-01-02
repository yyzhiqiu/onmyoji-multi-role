"""Comprehensive pure-Python hardening tests for Track 1 core orchestrator & storage fixes.

Uses ``tests._helpers.isolated_modules`` so stubs never leak across test cases.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, time as dtime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _stub_logger():
    return types.SimpleNamespace(
        logger=types.SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            warn=lambda *a, **k: None,
            error=lambda *a, **k: None,
            critical=lambda *a, **k: None,
            exception=lambda *a, **k: None,
            debug=lambda *a, **k: None,
            attr=lambda *a, **k: None,
        ),
        set_file_logger=lambda *a, **k: None,
    )


def _seed_workspace_tables(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS workspace (
            id TEXT PRIMARY KEY,
            account TEXT NOT NULL,
            zone TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            problem TEXT NOT NULL DEFAULT '',
            running TEXT NOT NULL DEFAULT '',
            due TEXT NOT NULL DEFAULT '',
            UNIQUE(account, zone)
        );
        CREATE TABLE IF NOT EXISTS schedule_events (
            id INTEGER PRIMARY KEY,
            at INTEGER NOT NULL,
            pid TEXT NOT NULL,
            task TEXT NOT NULL,
            phase TEXT NOT NULL,
            level TEXT NOT NULL,
            detail TEXT NOT NULL
        );
        """
    )


class TestRoleClockAndTimezone(unittest.TestCase):
    def test_shanghai_timestamp_invariant_across_timezone_inputs(self):
        with isolated_modules():
            from module import role_clock, role_quiet

            naive_dt = datetime(2026, 12, 17, 7, 0, 0)
            aware_sh = datetime(2026, 12, 17, 7, 0, 0, tzinfo=role_clock.TZ)
            aware_utc = datetime(2026, 12, 16, 23, 0, 0, tzinfo=timezone.utc)

            expected = aware_sh.timestamp()
            self.assertEqual(role_clock.shanghai_timestamp(naive_dt), expected)
            self.assertEqual(role_clock.shanghai_timestamp(aware_sh), expected)
            self.assertEqual(role_clock.shanghai_timestamp(aware_utc), expected)
            self.assertEqual(role_clock.parse_shanghai_iso("2026-12-17 07:00:00"), aware_sh)
            self.assertEqual(role_clock.to_shanghai(aware_utc), aware_sh)
            self.assertIsNone(role_clock.now_naive_shanghai().tzinfo)
            self.assertEqual(role_clock.now_shanghai().tzinfo, role_clock.TZ)

            # UTC-aware timestamp 18:30 UTC == 02:30 Asia/Shanghai -> hits 01:00-07:00 quiet window!
            win = role_quiet.normalize_window(
                {"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "夜停"}
            )
            eff, deferred, label = role_quiet.project_task_due(
                datetime(2026, 12, 17, 2, 0, 0),
                datetime(2026, 12, 16, 18, 30, 0, tzinfo=timezone.utc),
                [win],
                "KekkaiUtilize",
            )
            self.assertTrue(deferred)
            self.assertEqual(label, "夜停")
            self.assertEqual(eff, datetime(2026, 12, 17, 7, 0, 0, tzinfo=role_clock.TZ))


class TestRoleStoreHardening(unittest.TestCase):
    def test_no_import_time_mkdir_wal_mode_one_time_ddl_and_verified_hierarchy(self):
        with tempfile.TemporaryDirectory() as td:
            nonexistent = Path(td) / "lazy_rot_dir"
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(nonexistent)}), isolated_modules():
                from module import exception as exc_mod
                from module import role_store

                # Import must NOT create directory eagerly
                self.assertEqual(role_store.D, nonexistent)
                self.assertFalse(nonexistent.exists())

                # First database() creates directory, sets WAL mode, initializes schema
                with role_store.database() as db:
                    mode = db.execute("PRAGMA journal_mode").fetchone()[0]
                    self.assertEqual(str(mode).lower(), "wal")
                    db.execute("INSERT INTO acct(id, login, label, present) VALUES('a1', 'u1', 'U1', 1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1', 'Z1', '原名', NULL, 1)")
                self.assertTrue(nonexistent.is_dir())

                # Subsequent database() opens must NOT execute CREATE TABLE DDL again!
                ddl_calls = []
                real_connect = sqlite3.connect

                def tracing_connect(*args, **kwargs):
                    conn = real_connect(*args, **kwargs)
                    conn.set_trace_callback(
                        lambda sql: ddl_calls.append(sql) if "CREATE TABLE" in sql.upper() else None
                    )
                    return conn

                with patch.object(role_store.sqlite3, "connect", side_effect=tracing_connect):
                    with role_store.database() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM acct").fetchone()[0], 1)
                self.assertEqual(ddl_calls, [])

                # Deleting DB file forces clean re-initialization
                (nonexistent / "accounts.sqlite").unlink()
                with role_store.database() as db:
                    db.execute("INSERT INTO acct(id, login, label, present) VALUES('a1', 'u1', 'U1', 1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1', 'Z1', '初名', NULL, 1)")

                # verified() binds UID, preserves bound name, and raises RoleIdentityMismatch on mismatch
                role_store.verified("a1", "Z1", "绑定名", "888001")
                with role_store.database() as db:
                    r = db.execute("SELECT name, uid FROM role WHERE a='a1' AND zone='Z1'").fetchone()
                    self.assertEqual((r["name"], r["uid"]), ("绑定名", "888001"))

                # save_scanned_roles preserves existing role.name when uid is bound
                sys.modules["module.role_vision"] = types.SimpleNamespace(key=lambda s: "a1", masked=lambda s: "U1")
                role_store.save_scanned_roles("u1", {"Z1": {"name": "OCR错字"}, "Z2": {"name": "新角色"}})
                with role_store.database() as db:
                    r1 = db.execute("SELECT name, uid FROM role WHERE a='a1' AND zone='Z1'").fetchone()
                    r2 = db.execute("SELECT name, uid FROM role WHERE a='a1' AND zone='Z2'").fetchone()
                    self.assertEqual((r1["name"], r1["uid"]), ("绑定名", "888001"))
                    self.assertEqual((r2["name"], r2["uid"]), ("新角色", None))

                # Mismatched UID raises subclass of IdentityMismatchError, HardStopError, RotationError, AND Issue
                with self.assertRaises(role_store.RoleIdentityMismatch) as ctx:
                    role_store.verified("a1", "Z1", "绑定名", "999999")
                err = ctx.exception
                self.assertIsInstance(err, exc_mod.IdentityMismatchError)
                self.assertIsInstance(err, exc_mod.HardStopError)
                self.assertIsInstance(err, exc_mod.RotationError)
                self.assertIsInstance(err, role_store.Issue)

    def test_start_scan_rejects_running_workspace_and_reaps_child(self):
        with tempfile.TemporaryDirectory() as td:
            rot = Path(td) / "rot"
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot)}), isolated_modules():
                from module import role_store

                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO workspace VALUES('r' || hex(zeroblob(12)), 'a1', 'Z1', 1, '', 'AreaBoss', '')")

                with self.assertRaises(role_store.Issue):
                    role_store.start_scan()

                # When idle, start_scan spawns child and daemon reaper calls wait()
                with role_store.database() as db:
                    db.execute("UPDATE workspace SET running=''")

                waited = threading.Event()

                class _FakeProc:
                    pid = 424242

                    def wait(self):
                        waited.set()
                        return 0

                with patch.object(role_store.subprocess, "Popen", return_value=_FakeProc()):
                    role_store.start_scan()
                self.assertTrue(waited.wait(timeout=2.0))


class TestRoleProfilesHardening(unittest.TestCase):
    def test_initialize_cold_db_does_not_deadlock(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(read_file=lambda p: {}, write_file=lambda p, d: None),
                "module.server.i18n": types.SimpleNamespace(
                    I18n=types.SimpleNamespace(load_zh_cn=lambda: {})
                ),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_profiles, role_store

                role_profiles.CONFIG = cfg_dir
                role_store.reset_db_init_cache()

                done = threading.Event()
                err: list[BaseException] = []

                def _run():
                    try:
                        role_profiles.initialize()
                    except BaseException as exc:
                        err.append(exc)
                    finally:
                        done.set()

                t = threading.Thread(target=_run, daemon=True)
                t.start()
                self.assertTrue(done.wait(timeout=5.0), "role_profiles.initialize() deadlocked on cold DB")
                self.assertEqual(err, [])
                with role_store.database() as db:
                    tables = {
                        r[0]
                        for r in db.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                self.assertTrue({"workspace", "role_notices", "schedule_events"}.issubset(tables))

    def test_catalog_public_opens_sqlite_once_and_refresh_falls_back_to_template(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            (cfg_dir / "template.json").write_text(
                json.dumps(
                    {
                        "config_name": "oas",
                        "running_task": "",
                        "restart": {"login_character_config": {"character": "old"}},
                        "area_boss": {"scheduler": {"enable": True, "next_run": "2026-12-17 08:00:00"}},
                    }
                ),
                encoding="utf-8",
            )
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(
                    read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                    write_file=lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8"),
                ),
                "module.server.i18n": types.SimpleNamespace(
                    I18n=types.SimpleNamespace(load_zh_cn=lambda: {"AreaBoss": "地域鬼王"})
                ),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_displacement, role_profiles, role_reauth, role_store

                role_profiles.CONFIG = cfg_dir
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id, login, label, selected, active, present) VALUES('a1','l1','A1','Z1',0,1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z1','角1','101',1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z2','角2','102',1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z3','角3','103',1)")

                # No oas1.json exists -> refresh() must fall back to template.json cleanly!
                self.assertFalse((cfg_dir / "oas1.json").exists())
                role_profiles.refresh()
                rows = role_profiles.available()
                self.assertEqual(len(rows), 3)
                created = json.loads((cfg_dir / f"{rows[0]['id']}.json").read_text(encoding="utf-8"))
                self.assertEqual(created["restart"]["login_character_config"]["character"], "")
                self.assertFalse(created["area_boss"]["scheduler"]["enable"])

                role_profiles.add_notice(rows[0]["id"], "AreaBoss", "跳过原因")
                role_reauth.mark_account_auth_expired("a1", provider="QQ", reason="过期")
                with role_store.database() as db:
                    role_displacement.ensure_displacement_table(db)
                    db.execute("INSERT OR REPLACE INTO displaced_account VALUES('a1', ?, 0)", (time.time() + 300,))

                # Count SQLite opens during catalog_public() -> MUST be exactly 1!
                open_count = 0
                orig_db = role_profiles.database

                @contextmanager
                def counting_db():
                    nonlocal open_count
                    open_count += 1
                    with orig_db() as conn:
                        yield conn

                with patch.object(role_profiles, "database", counting_db), patch.object(
                    role_store, "database", counting_db
                ):
                    catalog = role_profiles.catalog_public()
                self.assertEqual(open_count, 1)
                self.assertEqual(len(catalog), 3)
                self.assertEqual(catalog[0]["notice_count"], 1)
                self.assertTrue(catalog[0]["auth_expired"])
                self.assertTrue(bool(catalog[0]["cooldown"]))

    def test_acknowledge_retry_rejects_running_and_passes_server_false(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            recorded_calls = []

            class _RealLikeConfig:
                def __init__(self, pid):
                    self.pid = pid

                def task_delay(self, task=None, start_time=None, success=None, server=True, target=None):
                    # Emulate OAS server_update != 09:00 bug if server=True!
                    if server:
                        final_dt = datetime(2099, 1, 2, 0, 0, 0)
                    else:
                        final_dt = target
                    recorded_calls.append((task, success, server, final_dt))

            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.config": types.SimpleNamespace(Config=_RealLikeConfig),
                "module.config.utils": types.SimpleNamespace(read_file=lambda p: {}, write_file=lambda p, d: None),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_profiles, role_store

                pid = "r" + "1" * 24
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id, login, label, present) VALUES('a1','l1','A1',1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z1','角1','101',1)")
                    # problem == '' but running == 'AreaBoss' -> retry MUST be rejected!
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z1', 1, '', 'AreaBoss', '2026-12-17 08:00:00')", (pid,))

                with self.assertRaises(ValueError):
                    role_profiles.acknowledge(pid, action="retry", task="AreaBoss")
                self.assertEqual(recorded_calls, [])

                # Once idle, retry sets server=False and target=now (never tomorrow!)
                with role_store.database() as db:
                    db.execute("UPDATE workspace SET running='', due='' WHERE id=?", (pid,))
                role_profiles.acknowledge(pid, action="retry", task="AreaBoss")
                self.assertEqual(len(recorded_calls), 1)
                task_arg, success_arg, server_arg, final_dt = recorded_calls[0]
                self.assertEqual(task_arg, "AreaBoss")
                self.assertIsNone(success_arg)
                self.assertFalse(server_arg)
                self.assertLess(final_dt.year, 2099)

    def test_recover_protects_non_idempotent_and_filters_by_due(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(read_file=lambda p: {}, write_file=lambda p, d: None),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_profiles, role_store

                pid_idem = "r" + "a" * 24
                pid_non = "r" + "b" * 24
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id, login, label, present) VALUES('a1','l1','A1',1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z1','角1','101',1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z2','角2','102',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z1', 1, '', 'KekkaiUtilize', '2026-12-17 10:00:00')", (pid_idem,))
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z2', 1, '', 'AreaBoss', '2026-12-17 11:00:00')", (pid_non,))
                    # Active + historical '待核对' rows for BOTH roles
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('KekkaiUtilize','2026-12-16 10:00:00','a1','Z1','待核对')")
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('KekkaiUtilize','2026-12-17 10:00:00','a1','Z1','待核对')")
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('AreaBoss','2026-12-16 11:00:00','a1','Z2','待核对')")
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('AreaBoss','2026-12-17 11:00:00','a1','Z2','待核对')")

                role_profiles.recover()

                with role_store.database() as db:
                    h_idem_old = db.execute("SELECT status FROM history WHERE task='KekkaiUtilize' AND due='2026-12-16 10:00:00'").fetchone()[0]
                    h_idem_cur = db.execute("SELECT status FROM history WHERE task='KekkaiUtilize' AND due='2026-12-17 10:00:00'").fetchone()[0]
                    h_non_old = db.execute("SELECT status FROM history WHERE task='AreaBoss' AND due='2026-12-16 11:00:00'").fetchone()[0]
                    h_non_cur = db.execute("SELECT status FROM history WHERE task='AreaBoss' AND due='2026-12-17 11:00:00'").fetchone()[0]

                self.assertEqual(h_idem_old, "待核对")  # Historical row untouched!
                self.assertEqual(h_idem_cur, "允许重试")  # Idempotent active row retriable!
                self.assertEqual(h_non_old, "待核对")  # Historical row untouched!
                self.assertEqual(h_non_cur, "服务重启中断，待确认")  # Non-idempotent protected!


class TestDisplacementAndHandoffHardening(unittest.TestCase):
    def test_displacement_signals_expired_cooldown_and_dead_game_prepare(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            stubs = {"module.logger": _stub_logger()}
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import exception as exc_mod
                from module import role_displacement as disp
                from module import role_store

                for cls in (disp.SessionDisplaced, disp.GameOffline, disp.DialogInWay, disp.EntryUnavailable):
                    self.assertTrue(issubclass(cls, exc_mod.OrchestratorSignalError))
                    self.assertTrue(issubclass(cls, exc_mod.CRITICAL_TASK_EXCEPTIONS))

                # Seed an EXPIRED pending=1 cooldown row -> observe() must refresh until, never reuse expired!
                old_until = time.time() - 120
                with role_store.database() as db:
                    disp.ensure_displacement_table(db)
                    db.execute("INSERT INTO meta(k,v) VALUES('emulator_login_account', 'acct_a')")
                    db.execute("INSERT INTO displaced_account VALUES('acct_a', ?, 1)", (old_until,))

                disp.arm({"account": "acct_a"})
                with patch.object(disp, "offline_notice", return_value=False), patch.object(
                    disp, "popup", return_value=("您的账号在其他设备登录", {"确定": (640, 400)})
                ):
                    with self.assertRaises(disp.SessionDisplaced):
                        disp.observe(object())

                with role_store.database() as db:
                    new_until = db.execute("SELECT until FROM displaced_account WHERE account='acct_a'").fetchone()[0]
                self.assertGreater(new_until, time.time() + disp.COOLDOWN - 30)

                # Now simulate game stopped while acct_a has pending=1 -> acct_b prepare(app_running=False)
                # must clear pending=0 and delete emulator_login_account, keeping acct_a's until intact!
                disp.prepare({"account": "acct_b"}, app_running=False)
                with role_store.database() as db:
                    da = db.execute("SELECT until, pending FROM displaced_account WHERE account='acct_a'").fetchone()
                    owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
                self.assertEqual(da["pending"], 0)
                self.assertGreater(da["until"], time.time())
                self.assertIsNone(owner)
                # acct_a is STILL cooled
                with self.assertRaises(disp.SessionDisplaced):
                    disp.prepare({"account": "acct_a"}, app_running=False)

    def test_popup_diff_cache_128x64_and_arm_reset(self):
        # Pure-Python minimal numpy/cv2 stub to verify 128x64 resize, max/p95 diff invalidation, and arm() reset
        class _Arr:
            def __init__(self, vals, shape):
                self._vals = list(vals)
                self.shape = shape

            def mean(self):
                return sum(self._vals) / len(self._vals)

            def max(self):
                return max(self._vals)

            def __getitem__(self, item):
                return self

        ocr_calls = []
        resized_sizes = []

        fake_cv2 = types.SimpleNamespace(
            COLOR_RGB2GRAY=0,
            INTER_AREA=0,
            cvtColor=lambda img, code: img,
            resize=lambda img, size, interpolation=0: (resized_sizes.append(size), _Arr(img._vals, (size[1], size[0])))[1],
            absdiff=lambda a, b: _Arr([abs(x - y) for x, y in zip(a._vals, b._vals)], a.shape),
        )
        fake_np = types.SimpleNamespace(
            concatenate=lambda seq, axis=0: _Arr([20.0], (1, 1)),
            ascontiguousarray=lambda x: x,
            percentile=lambda arr, q: sorted(arr._vals)[int(len(arr._vals) * q / 100.0) - 1],
        )

        class _Box:
            def mean(self, axis=0):
                return (400, 300)

        ocr_words_seq = [
            [],  # First frame: unrelated dialog -> None
            [types.SimpleNamespace(ocr_text="您的账号已在其他设备登录", score=0.95, box=_Box())],
        ]

        def _detect(_crop):
            ocr_calls.append(1)
            return ocr_words_seq.pop(0) if ocr_words_seq else []

        stubs = {
            "cv2": fake_cv2,
            "numpy": fake_np,
            "module.logger": _stub_logger(),
            "module.ocr": types.ModuleType("module.ocr"),
            "module.ocr.models": types.SimpleNamespace(get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=_detect)),
        }
        with isolated_modules(stubs):
            from module import role_displacement as disp

            disp.arm({"account": "a1"})
            self.assertIsNone(disp.last_view)
            self.assertIsNone(disp.last_decision)
            self.assertEqual(disp.observed_at, 0.0)

            # Frame 1: bright center (200) vs dark sides (20), mostly 200
            im1 = _Arr([200.0] * 100, (720, 1280, 3))
            # Frame 2: same dialog box with localized text change -> low mean diff (~1.5) but high max diff (150)!
            im2_vals = [200.0] * 99 + [50.0]
            im2 = _Arr(im2_vals, (720, 1280, 3))

            t_seq = iter([10.0, 12.0])
            with patch.object(disp.time, "monotonic", side_effect=lambda: next(t_seq)):
                res1 = disp.popup(im1)
                self.assertIsNone(res1)
                res2 = disp.popup(im2)
            self.assertEqual(resized_sizes, [(128, 64), (128, 64)])
            self.assertEqual(len(ocr_calls), 2)
            self.assertIsNotNone(res2)

            # arm() must reset cached view & decision
            disp.arm({"account": "a2"})
            self.assertIsNone(disp.last_view)
            self.assertIsNone(disp.last_decision)

    def test_handoff_dirty_flag_and_relaxed_activity_regex(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            adb_outputs = [
                b"  mResumedActivity: ActivityRecord{abc u0 com.netease.onmyoji/com.netease.mpay.MpayLoginActivity t12}\n",
                b"  mCurrentFocus=Window{def u0 com.netease.onmyoji/.Client}\n",
            ]
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(read_file=lambda p: {}, write_file=lambda p, d: None),
                "module.role_vision": types.SimpleNamespace(
                    RotationError=RuntimeError,
                    adb=lambda *a, **k: adb_outputs.pop(0) if adb_outputs else b"mCurrentFocus=Window{u0 com.netease.onmyoji/.Client}",
                    initial_page=lambda: "other",
                    wait=lambda *a, **k: ("title", None),
                ),
                "tasks": types.ModuleType("tasks"),
                "tasks.GameUi": types.ModuleType("tasks.GameUi"),
                "tasks.GameUi.game_ui": types.SimpleNamespace(GameUi=object),
                "tasks.GameUi.page": types.SimpleNamespace(page_main=object()),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_handoff as handoff
                from module import role_store

                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO meta(k,v) VALUES('verified_yard_role', '{\"pid\":\"p1\"}')")

                # Without dirty flag or failure event -> reserve_relaunch is False
                self.assertFalse(handoff.reserve_relaunch())

                # Mark dirty -> invalidates verified_yard_role and permits ONE relaunch (even on MpayLoginActivity!)
                handoff.mark_emulator_dirty("watchdog killed child")
                with role_store.database() as db:
                    self.assertEqual(db.execute("SELECT v FROM meta WHERE k='verified_yard_role'").fetchone()[0], "")

                self.assertTrue(handoff.reserve_relaunch())
                # Second call without new dirty flag returns False (consumed once)
                self.assertFalse(handoff.reserve_relaunch())

                # clear_emulator_dirty removes flag cleanly
                handoff.mark_emulator_dirty("temp")
                handoff.clear_emulator_dirty()
                self.assertFalse(handoff.reserve_relaunch())


class TestReauthHardening(unittest.TestCase):
    def test_pid_alive_detects_linux_zombie_and_dead(self):
        with tempfile.TemporaryDirectory() as td:
            stat_file = Path(td) / "stat"
            with isolated_modules({"module.logger": _stub_logger()}):
                from module import role_reauth

                with patch.object(role_reauth, "_proc_stat_path", return_value=stat_file), patch.object(
                    role_reauth.os, "kill", return_value=None
                ):
                    # Zombie with spaces and parens in process name -> MUST be False!
                    stat_file.write_text("9999 (python (reauth)) Z 1 2 3 0\n", encoding="utf-8")
                    self.assertFalse(role_reauth._pid_alive(9999))

                    # Dead ('X') -> False
                    stat_file.write_text("9999 (python) X 1 2 3 0\n", encoding="utf-8")
                    self.assertFalse(role_reauth._pid_alive(9999))

                    # Sleeping ('S') -> True
                    stat_file.write_text("9999 (python) S 1 2 3 0\n", encoding="utf-8")
                    self.assertTrue(role_reauth._pid_alive(9999))

    def test_start_reauth_lock_order_no_state_clobber_and_qr_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(read_file=lambda p: {}, write_file=lambda p, d: None),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_reauth, role_store

                pid = "r" + "c" * 24
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id, login, label, present) VALUES('a1','l1','L1',1)")
                    db.execute("INSERT INTO role(a, zone, name, uid, present) VALUES('a1','Z1','角1','101',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z1', 1, '', 'Hunt', '')", (pid,))

                # Busy workspace must be rejected under device.lock
                with self.assertRaises(role_store.Issue):
                    role_reauth.start_reauth(pid)

                with role_store.database() as db:
                    db.execute("UPDATE workspace SET running='' WHERE id=?", (pid,))

                # Verify initial state is written BEFORE Popen AND child's status update is NOT clobbered!
                reap_release = threading.Event()

                class _FakeProc:
                    pid = 54321

                    def wait(self):
                        reap_release.wait(timeout=2.0)
                        return 1

                def _fake_popen(*args, **kwargs):
                    # State file MUST already exist before Popen returns
                    st = role_reauth._read_state_unlocked()
                    self.assertIsNotNone(st)
                    self.assertEqual(st["status"], "starting")
                    # Simulate child immediately advancing state to 'navigating' and creating qr.png
                    st["status"] = "navigating"
                    st["stage_text"] = "子进程已推进"
                    role_reauth.write_state(st)
                    role_reauth._qr_path(full=False).write_bytes(b"PNG")
                    role_reauth._qr_path(full=True).write_bytes(b"PNG")
                    return _FakeProc()

                with patch.object(role_reauth.subprocess, "Popen", side_effect=_fake_popen), patch.object(
                    role_reauth, "_pid_alive", return_value=True
                ):
                    pub = role_reauth.start_reauth(pid)
                    # Parent updated worker_pid without clobbering child's 'navigating' status!
                    self.assertEqual(pub["status"], "navigating")
                    st_after = role_reauth.read_state()
                    self.assertEqual(st_after["worker_pid"], 54321)
                    self.assertEqual(st_after["status"], "navigating")

                    # Now let child crash abnormally -> reaper marks session 'failed' & deletes QR images!
                    reap_release.set()
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        cur = role_reauth.read_state()
                        if cur and cur["status"] == "failed":
                            break
                        time.sleep(0.02)
                    cur = role_reauth.read_state()
                    self.assertEqual(cur["status"], "failed")
                    self.assertFalse(role_reauth._qr_path(full=False).exists())
                    self.assertFalse(role_reauth._qr_path(full=True).exists())


class TestRoleIdleAndBoardHardening(unittest.TestCase):
    def test_idle_safety_abort_never_force_stops_and_stop_clears_meta_and_next_task(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            adb_calls = []

            fake_vision = types.SimpleNamespace(
                frame=lambda: "yard",
                kind=lambda im: im,
                open_profile=lambda: None,
                wait_profile_identity=lambda *a: ("角色甲", "99999999"),  # UID mismatch!
                enter_list=lambda: "list",
                adb=lambda *a: adb_calls.append(a),
            )
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(read_file=lambda p: {}, write_file=lambda p, d: None),
                "module.role_vision": fake_vision,
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_idle, role_store

                pid1 = "r" + "1" * 24
                pid2 = "r" + "2" * 24
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('acc1','l1','A1',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('acc2','l2','A2',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('acc1','Z1','角1','12345678',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('acc2','Z2','角2','87654321',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'acc1', 'Z1', 1, '', '', '')", (pid1,))
                    db.execute("INSERT INTO workspace VALUES(?, 'acc2', 'Z2', 1, '', '', '')", (pid2,))
                    db.execute("INSERT INTO schedule_events VALUES(10, 1000, ?, 'AreaBoss', '结束', '信息', '完成')", (pid1,))
                    db.execute("INSERT INTO meta VALUES('emulator_login_account', 'acc1')")
                    db.execute("INSERT INTO meta VALUES('verified_yard_role', '{\"pid\":\"x\"}')")

                empty_plan = {"ready": [], "waiting": [], "blocked": [], "quiet": [], "service": None}
                with patch.object(role_idle, "fresh_plan", return_value=empty_plan), patch("time.time", return_value=1000.0):
                    role_idle.perform(10, pid1)

                # UID mismatch safety abort MUST NOT force-stop the game!
                self.assertEqual(adb_calls, [])
                with role_store.database() as db:
                    self.assertIsNotNone(db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone())

                # Direct stop_game_if_long_idle DOES force-stop AND clears both emulator_login_account & verified_yard_role
                stopped = role_idle.stop_game_if_long_idle(empty_plan, 1000.0, fake_vision)
                self.assertTrue(stopped)
                self.assertEqual(adb_calls, [("shell", "am", "force-stop", role_idle.PACKAGE_NAME)])
                with role_store.database() as db:
                    self.assertIsNone(db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone())
                    self.assertIsNone(db.execute("SELECT v FROM meta WHERE k='verified_yard_role'").fetchone())

                # next_task() must NOT treat another account's bare quiet.until or blocked.until as a due task!
                plan_quiet_other = {
                    "service": None,
                    "ready": [],
                    "waiting": [{"pid": pid1, "due": 1600.0}],
                    "blocked": [{"pid": pid2, "until": 1200.0}],
                    "quiet": [{"pid": pid2, "until": 1100.0}],
                }
                self.assertEqual(role_idle.next_task(plan_quiet_other, "acc1"), (1600.0, "acc1"))
                self.assertFalse(role_idle.still_idle(plan_quiet_other, 1000.0, "acc1"))

                # Blocked role WITH an actual due task IS considered (clamped to max(due, until))
                plan_blocked_with_due = {
                    "service": None,
                    "ready": [],
                    "waiting": [{"pid": pid1, "due": 1600.0}],
                    "blocked": [{"pid": pid2, "until": 1300.0, "due": 1100.0}],
                    "quiet": [],
                }
                self.assertEqual(role_idle.next_task(plan_blocked_with_due, "acc1"), (1300.0, "acc2"))

    def test_board_publish_initial_force_raw_due_restore_and_next_upcoming_exclusion(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(
                    read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                    write_file=lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8"),
                ),
                "module.server.i18n": types.SimpleNamespace(
                    I18n=types.SimpleNamespace(load_zh_cn=lambda: {"KekkaiUtilize": "结界蹭卡", "AreaBoss": "地域鬼王"})
                ),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_board, role_displacement, role_profiles, role_reauth, role_store

                role_profiles.CONFIG = cfg_dir
                pid1 = "r" + "1" * 24
                pid2 = "r" + "2" * 24
                (cfg_dir / f"{pid1}.json").write_text(
                    json.dumps({"kekkai_utilize": {"scheduler": {"enable": True, "next_run": "2026-12-17 03:00:00"}}}),
                    encoding="utf-8",
                )
                (cfg_dir / f"{pid2}.json").write_text(
                    json.dumps({"area_boss": {"scheduler": {"enable": True, "next_run": "2026-12-17 04:00:00"}}}),
                    encoding="utf-8",
                )
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('acc1','l1','A1',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('acc2','l2','A2',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('acc1','Z1','角1','1',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('acc2','Z2','角2','2',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'acc1', 'Z1', 1, '', '', '')", (pid1,))
                    db.execute("INSERT INTO workspace VALUES(?, 'acc2', 'Z2', 1, '', '', '')", (pid2,))

                # First publish succeeds even at monotonic() == 1.0 (last_publish initialized to -999.0)
                with patch.object(role_board.time, "monotonic", return_value=1.0):
                    role_board.publish({"ready": [], "waiting": [], "blocked": [], "quiet": [], "idle": []})
                with role_store.database() as db:
                    self.assertIsNotNone(db.execute("SELECT v FROM meta WHERE k='board_plan'").fetchone())

                # Throttled at 2.0 unless force=True
                with patch.object(role_board.time, "monotonic", return_value=2.0):
                    role_board.publish({"ready": [{"pid": pid1, "task": "KekkaiUtilize", "due": 1}], "waiting": [], "blocked": [], "quiet": [], "idle": []})
                with role_store.database() as db:
                    self.assertEqual(json.loads(db.execute("SELECT v FROM meta WHERE k='board_plan'").fetchone()[0])["ready"], [])
                with patch.object(role_board.time, "monotonic", return_value=2.0):
                    role_board.publish({"ready": [{"pid": pid1, "task": "KekkaiUtilize", "due": 1}], "waiting": [], "blocked": [], "quiet": [], "idle": []}, force=True)
                with role_store.database() as db:
                    self.assertEqual(len(json.loads(db.execute("SELECT v FROM meta WHERE k='board_plan'").fetchone()[0])["ready"]), 1)

                # Deleting quiet window immediately restores raw_due back to ready in overview()!
                raw_ts = int(datetime(2026, 12, 17, 2, 0, tzinfo=role_board.TZ).timestamp())
                deferred_ts = int(datetime(2026, 12, 17, 7, 0, tzinfo=role_board.TZ).timestamp())
                role_board.publish(
                    {
                        "ready": [],
                        "waiting": [
                            {
                                "pid": pid1,
                                "task": "KekkaiUtilize",
                                "due": deferred_ts,
                                "raw_due": raw_ts,
                                "quiet_until": deferred_ts,
                                "quiet_label": "夜停",
                            }
                        ],
                        "blocked": [],
                        "quiet": [],
                        "idle": [],
                    },
                    force=True,
                )

                # Also mark acc1 as auth_expired -> next_upcoming() must exclude pid1 and pick pid2!
                role_reauth.mark_account_auth_expired("acc1", "QQ", "过期")

                class _FixedDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime(2026, 12, 17, 2, 30, tzinfo=tz)

                with patch.object(role_board, "datetime", _FixedDT):
                    ov = role_board.overview()
                self.assertEqual(len(ov["ready"]), 1)
                self.assertEqual(ov["ready"][0]["due"], raw_ts)
                self.assertNotIn("quiet_label", ov["ready"][0])
                self.assertEqual(ov["next"]["pid"], pid2)
                self.assertEqual(ov["next"]["task"], "AreaBoss")


class TestSdkAccountsHardening(unittest.TestCase):
    def test_duplicate_accounts_single_and_multi_page_raise_ambiguous_hard_stop(self):
        stubs = {
            "cv2": types.SimpleNamespace(
                imread=lambda *a, **k: None,
                matchTemplate=lambda *a, **k: None,
                minMaxLoc=lambda *a: (0.0, 0.0, (0, 0), (0, 0)),
                TM_SQDIFF_NORMED=0,
            ),
            "numpy": types.SimpleNamespace(),
            "module.logger": _stub_logger(),
            "module.role_vision": types.SimpleNamespace(RotationError=type("RVRotationError", (RuntimeError,), {})),
        }
        with isolated_modules(stubs):
            from module import exception as exc_mod
            from module import sdk_accounts

            rv_rot = sys.modules["module.role_vision"].RotationError

            # Single-page duplicate
            with patch.object(sdk_accounts, "is_saved_list", return_value=True), patch.object(
                sdk_accounts, "_icon_centers", return_value=[340, 420]
            ), patch.object(
                sdk_accounts, "read_account_name", side_effect=[("dup_acct", 600, 326), ("dup_acct", 600, 406)]
            ):
                with self.assertRaises(exc_mod.AmbiguousAccountError) as ctx1:
                    sdk_accounts.visible_accounts(object())
                self.assertIsInstance(ctx1.exception, exc_mod.HardStopError)
                self.assertIsInstance(ctx1.exception, rv_rot)

            # Multi-page duplicate
            pages = [
                {"acct_a": (600, 340), "acct_b": (600, 420)},  # initial
                {"acct_a": (600, 340), "acct_b": (600, 420)},  # scroll up confirms top
                {"acct_b": (600, 340), "acct_c": (600, 420)},  # scroll down page 2
                {"acct_c": (600, 340), "acct_a": (600, 420)},  # duplicate acct_a!
            ]
            with patch.object(sdk_accounts, "_stable", side_effect=lambda im: im), patch.object(
                sdk_accounts, "_scroll", side_effect=lambda *a: object()
            ), patch.object(
                sdk_accounts, "_footer", return_value=False
            ), patch.object(
                sdk_accounts, "visible_accounts", side_effect=pages
            ):
                with self.assertRaises(exc_mod.AmbiguousAccountError) as ctx2:
                    sdk_accounts.walk_accounts(object())
                self.assertIsInstance(ctx2.exception, exc_mod.HardStopError)
                self.assertIsInstance(ctx2.exception, rv_rot)


class TestDispatcherHardening(unittest.TestCase):
    def _build_dispatcher_env(self, tmp_dir: Path):
        cfg_dir = tmp_dir
        rot_dir = tmp_dir / "rotation"
        stubs = {
            "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
            "module.logger": _stub_logger(),
            "module.config.config": types.SimpleNamespace(Config=object),
            "module.config.anti_ban": types.SimpleNamespace(
                AntiBanGuard=lambda: types.SimpleNamespace(wake_time=lambda *a: None, record_active=lambda *a: None)
            ),
            "module.config.utils": types.SimpleNamespace(
                read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                write_file=lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8"),
                convert_to_underscore=lambda s: s.lower(),
            ),
            "module.server.i18n": types.SimpleNamespace(
                I18n=types.SimpleNamespace(load_zh_cn=lambda: {"Hunt": "狩猎战", "KekkaiActivation": "结界挂卡", "KekkaiUtilize": "结界蹭卡"})
            ),
            "tasks": types.ModuleType("tasks"),
            "tasks.GameUi": types.ModuleType("tasks.GameUi"),
            "tasks.GameUi.game_ui": types.SimpleNamespace(GameUi=type("GameUi", (), {"__init__": lambda self, *a: None, "goto_page": lambda self, *a: None})),
            "tasks.GameUi.page": types.SimpleNamespace(page_main=object()),
        }
        return cfg_dir, rot_dir, stubs

    def test_p0_1_quiet_livelock_fixed_and_noop_backoff_and_corrupt_json_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir, rot_dir, stubs = self._build_dispatcher_env(Path(td))
            pid1 = "r" + "1" * 24
            pid2 = "r" + "2" * 24
            (cfg_dir / f"{pid1}.json").write_text("{}", encoding="utf-8")
            # pid2 has NO json file -> corrupt/missing JSON must isolate ONLY pid2!

            class _FakeConfig:
                def __init__(self, pid):
                    if pid == pid2:
                        raise ValueError("corrupt json")
                    self.pid = pid
                    self.script = types.SimpleNamespace(anti_ban=None)
                    self.pending_task = [
                        types.SimpleNamespace(command="KekkaiUtilize", next_run=datetime(2026, 12, 17, 2, 0, 0), priority=1),
                        types.SimpleNamespace(command="KekkaiActivation", next_run=datetime(2026, 12, 17, 2, 5, 0), priority=2),
                    ]
                    self.waiting_task = []
                    self.task = None

                def update_scheduler(self):
                    pass

                def task_delay(self, *a, **kw):
                    pass

            stubs["module.config.config"] = types.SimpleNamespace(Config=_FakeConfig)
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_dispatcher as rd
                from module import role_profiles, role_quiet, role_store

                role_profiles.CONFIG = cfg_dir
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a1','l1','A1',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a2','l2','A2',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a1','Z1','角1','101',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a2','Z2','角2','102',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z1', 1, '', '', '')", (pid1,))
                    db.execute("INSERT INTO workspace VALUES(?, 'a2', 'Z2', 1, '', '', '')", (pid2,))

                role_quiet.save_windows(
                    pid1, [{"scope": "task", "task": "KekkaiUtilize", "start": "01:00", "end": "07:00", "label": "夜停"}]
                )

                # P1-2: pid2 missing JSON pauses ONLY pid2; pid1 skips quiet KekkaiUtilize & picks KekkaiActivation
                choice, plan = rd.schedule_plan(datetime(2026, 12, 17, 2, 30, 0), {}, {})
                self.assertIsNotNone(choice)
                self.assertEqual((choice[4], choice[5]), (pid1, "KekkaiActivation"))
                self.assertTrue(any(b["pid"] == pid2 for b in plan["blocked"]))
                self.assertEqual(plan["ready"][0]["raw_due"], int(datetime(2026, 12, 17, 2, 5, 0, tzinfo=rd.TZ).timestamp()))

                # Noop backoff defers unchanged (pid, command, due) out of ready!
                nb = {}
                rd._record_noop_backoff(nb, (pid1, "KekkaiActivation", "2026-12-17 02:05:00"))
                choice_bo, plan_bo = rd.schedule_plan(datetime(2026, 12, 17, 2, 30, 0), {}, {}, noop_backoff=nb)
                self.assertIsNone(choice_bo)
                self.assertEqual(plan_bo["ready"], [])

                # P0-1: run_job() MUST match pending[1] (KekkaiActivation) instead of bouncing on pending[0] (quiet KekkaiUtilize)!
                ran_tasks = []

                class _FakeTask:
                    result_message = "挂卡完成"

                    def __init__(self, config, device):
                        self.config = config
                        self.device = device

                    def run(self):
                        ran_tasks.append(self.config.task.command)
                        # Trigger delay hook with empty task arg -> normalized to KekkaiActivation!
                        self.config.task_delay(task=None, success=True)

                class _FakeDevice:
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

                class _UpdatedConfig:
                    def __init__(self, pid):
                        self.pending_task = []
                        self.waiting_task = []

                    def update_scheduler(self):
                        pass

                sys.modules["script"] = types.SimpleNamespace(
                    Script=lambda **k: types.SimpleNamespace(device=_FakeDevice()),
                    load_module=lambda *a: types.SimpleNamespace(ScriptTask=_FakeTask),
                )
                sys.modules["module.role_vision"] = types.SimpleNamespace(
                    RotationError=RuntimeError,
                    FrameUnavailable=RuntimeError,
                    activate=lambda *a, **k: ("角1", "101"),
                    frame=lambda: "yard",
                    kind=lambda im: "yard",
                    tap=lambda *a, **k: None,
                    initial_page=lambda: "yard",
                    wait=lambda *a, **k: ("title", "title"),
                )
                sys.modules["module.role_handoff"] = types.SimpleNamespace(
                    HandoffUnavailable=RuntimeError,
                    prepare_switch_surface=lambda *a, **k: None,
                    return_from_known_page=lambda *a, **k: True,
                    mark_emulator_dirty=lambda *a, **k: None,
                )
                from module import role_displacement as disp_mod

                with patch.object(disp_mod, "offline_notice", return_value=False), patch.object(
                    rd, "now_naive_shanghai", return_value=datetime(2026, 12, 17, 2, 30, 0)
                ), patch.object(
                    rd, "due_tasks", return_value=(_FakeConfig(pid1), _FakeConfig(pid1).pending_task, [])
                ), patch.object(rd, "Config", _UpdatedConfig):
                    # Also verify running a task that IS now inside quiet window skips cleanly
                    lvl_q, msg_q = rd.run_job(pid1, "KekkaiUtilize", "2026-12-17 02:00:00")
                    self.assertEqual(lvl_q, "信息")
                    self.assertIn("免打扰", msg_q)
                    self.assertEqual(ran_tasks, [])

                    # Running KekkaiActivation (pending[1]) succeeds and writes verified_yard_role!
                    lvl, msg = rd.run_job(pid1, "KekkaiActivation", "2026-12-17 02:05:00")
                    self.assertEqual(lvl, "信息")
                    self.assertEqual(msg, "挂卡完成")
                    self.assertEqual(ran_tasks, ["KekkaiActivation"])

                with role_store.database() as db:
                    marker_raw = db.execute("SELECT v FROM meta WHERE k='verified_yard_role'").fetchone()[0]
                    marker = json.loads(marker_raw)
                    self.assertEqual(marker["pid"], pid1)
                    self.assertEqual(marker["uid"], "101")

    def test_p0_4_dead_game_prepare_p0_7_hard_stop_frame_and_p1_10_cleanup_passthrough(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir, rot_dir, stubs = self._build_dispatcher_env(Path(td))
            pid = "r" + "9" * 24
            (cfg_dir / f"{pid}.json").write_text("{}", encoding="utf-8")

            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import exception as exc_mod
                from module import role_displacement as disp
                from module import role_dispatcher as rd
                from module import role_profiles, role_store

                role_profiles.CONFIG = cfg_dir
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    disp.ensure_displacement_table(db)
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a1','l1','A1',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a1','Z1','角1','101',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z1', 1, '', '', '')", (pid,))
                    # Another account left pending=1 while game is dead
                    db.execute("INSERT INTO meta VALUES('emulator_login_account', 'acct_dead')")
                    db.execute("INSERT INTO displaced_account VALUES('acct_dead', ?, 1)", (time.time() + 400,))

                # P0-7: HardStopError is ALWAYS classified as hard stop regardless of message text
                self.assertTrue(rd.is_hard_stop_error(exc_mod.HardStopError("arbitrary text")))
                self.assertTrue(rd.is_hard_stop_error(exc_mod.AmbiguousAccountError("dup")))
                self.assertTrue(rd.is_hard_stop_error(exc_mod.IdentityMismatchError("uid")))

                # Universal watchdog timeouts
                self.assertEqual(rd.task_timeout_seconds("KekkaiUtilize"), 25 * 60)
                self.assertEqual(rd.task_timeout_seconds("KekkaiActivation"), 25 * 60)
                self.assertEqual(rd.task_timeout_seconds("Hunt"), 45 * 60)

                # P0-8: _advance_skipped_task passes server=False on fallback
                fallback_calls = []

                class _StubSkipCfg:
                    def __init__(self, _pid):
                        self.pending_task = [types.SimpleNamespace(command="Hunt", next_run=datetime(2020, 1, 1, 0, 0, 0))]
                        self.waiting_task = []

                    def update_scheduler(self):
                        pass

                    def task_delay(self, task=None, start_time=None, success=None, server=True, target=None):
                        fallback_calls.append((task, success, server, target))

                with patch.object(rd, "Config", _StubSkipCfg):
                    rd._advance_skipped_task(pid, "Hunt", "2020-01-01 00:00:00")
                self.assertTrue(any(c[2] is False and c[3] is not None for c in fallback_calls))

                # P0-4 + P1-4 + P1-10: game initially stopped -> prepare clears pending=1 -> app_start runs ->
                # Hunt (outside old 8-task list) records result_message -> SessionDisplaced during home()
                # STILL resets soft_fail & finalizes history before re-raising SessionDisplaced!
                app_running = [False]
                app_starts = []
                dirty_calls = []

                class _FakeDev:
                    image = None

                    def app_is_running(self):
                        return app_running[0]

                    def app_start(self):
                        app_starts.append(True)
                        app_running[0] = True

                    def app_stop(self):
                        app_running[0] = False

                    def stuck_record_clear(self):
                        pass

                    def click_record_clear(self):
                        pass

                class _HuntTask:
                    result_message = "狩猎战完成"

                    def __init__(self, config, device):
                        self.config = config

                    def run(self):
                        self.config.task_delay(task="Hunt", success=True)

                class _FakePostCfg:
                    def __init__(self, _pid):
                        self.pending_task = []
                        self.waiting_task = []

                    def update_scheduler(self):
                        pass

                class _FakeRunCfg:
                    def __init__(self):
                        self.task = None

                    def task_delay(self, *a, **kw):
                        pass

                pending_hunt = [types.SimpleNamespace(command="Hunt", next_run=datetime(2026, 12, 17, 19, 0, 0), priority=3)]
                sys.modules["script"] = types.SimpleNamespace(
                    Script=lambda **k: types.SimpleNamespace(device=_FakeDev()),
                    load_module=lambda *a: types.SimpleNamespace(ScriptTask=_HuntTask),
                )
                frame_calls = [0]

                def _fake_frame():
                    frame_calls[0] += 1
                    raise disp.SessionDisplaced("收尾时被顶号")

                sys.modules["module.role_vision"] = types.SimpleNamespace(
                    RotationError=RuntimeError,
                    FrameUnavailable=RuntimeError,
                    activate=lambda *a, **k: ("角1", "101"),
                    frame=_fake_frame,
                    kind=lambda im: "other",
                    initial_page=lambda: "title",
                    wait=lambda *a, **k: ("title", "title"),
                )
                sys.modules["module.role_handoff"] = types.SimpleNamespace(
                    HandoffUnavailable=RuntimeError,
                    prepare_switch_surface=lambda *a, **k: None,
                    return_from_known_page=lambda *a, **k: False,
                    mark_emulator_dirty=lambda reason, db=None: dirty_calls.append(reason),
                )

                with role_store.database() as db:
                    db.execute("INSERT INTO meta VALUES(?, '2')", (f"task_soft_fail:{pid}:Hunt",))

                with patch.object(rd, "due_tasks", return_value=(_FakeRunCfg(), pending_hunt, [])), patch.object(
                    rd, "Config", _FakePostCfg
                ):
                    with self.assertRaises(disp.SessionDisplaced):
                        rd.run_job(pid, "Hunt", "2026-12-17 19:00:00")

                # Verify P0-4 cleared dead-game pending=1 and started app
                self.assertEqual(app_starts, [True])
                with role_store.database() as db:
                    self.assertEqual(db.execute("SELECT pending FROM displaced_account WHERE account='acct_dead'").fetchone()[0], 0)
                    # Verify P1-4 + P1-10 finalized history and reset soft-fail before re-raising
                    hist = db.execute("SELECT status FROM history WHERE task='Hunt'").fetchone()[0]
                    self.assertIn("狩猎战完成", hist)
                    self.assertIsNone(db.execute("SELECT v FROM meta WHERE k=?", (f"task_soft_fail:{pid}:Hunt",)).fetchone())
                self.assertTrue(len(dirty_calls) >= 1)

                # Verify P1-7 require_marker=True rejects empty/missing marker and accepts valid marker
                row = role_profiles.get(pid)
                with role_store.database() as db:
                    db.execute("INSERT OR REPLACE INTO meta VALUES('emulator_login_account', 'a1')")
                    db.execute("DELETE FROM meta WHERE k='verified_yard_role'")
                    db.execute("INSERT INTO schedule_events(at, pid, task, phase, level, detail) VALUES(1000, ?, 'Hunt', '结束', '信息', '完成')", (pid,))
                self.assertFalse(rd._can_fast_relay_in_yard(pid, row, "yard", now=1100, require_marker=True))
                with role_store.database() as db:
                    rd.set_verified_yard_role(db, pid, "a1", "101", at=1000)
                self.assertTrue(rd._can_fast_relay_in_yard(pid, row, "yard", now=1100, require_marker=True))
                with role_store.database() as db:
                    rd.clear_verified_yard_role(db=db)
                self.assertFalse(rd._can_fast_relay_in_yard(pid, row, "yard", now=1100, require_marker=False))

                # P0-7: HardStopError (e.g. RoleIdentityMismatch from verified()) captures diagnostic frame before re-raising
                captured_shots = []

                class _FakeBgr:
                    def __getitem__(self, k):
                        return "rgb_frame"

                fake_bgr = _FakeBgr()
                pending_hunt2 = [types.SimpleNamespace(command="Hunt", next_run=datetime(2026, 12, 17, 20, 0, 0), priority=3)]
                sys.modules["module.role_vision"].activate = lambda *a, **k: ("角1", "99999999")  # mismatched UID!
                sys.modules["module.role_vision"].frame = lambda: fake_bgr
                sys.modules["module.role_vision"].tap = lambda *a, **k: None
                app_running[0] = True
                with patch.object(disp, "offline_notice", return_value=False), patch.object(
                    rd, "save_task_frame", side_effect=lambda img, p, c: captured_shots.append((img, p, c))
                ), patch.object(
                    rd, "due_tasks", return_value=(_FakeRunCfg(), pending_hunt2, [])
                ):
                    with self.assertRaises(role_store.RoleIdentityMismatch) as hs_ctx:
                        rd.run_job(pid, "Hunt", "2026-12-17 20:00:00")
                self.assertTrue(rd.is_hard_stop_error(hs_ctx.exception))
                self.assertEqual(captured_shots, [("rgb_frame", pid, "Hunt")])

                # DemonEncounter resume SQL ignores skipped and interrupted rows
                with role_store.database() as db:
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('DemonEncounter','2026-12-17 17:00:00','a1','Z1','现世探索剩余 0/4；未开始首领挑战')")
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('DemonEncounter','2026-12-17 17:20:00','a1','Z1','已跳过：超时')")
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('DemonEncounter','2026-12-17 17:30:00','a1','Z1','服务重启中断，待确认')")
                    db.execute("INSERT INTO history(task,due,a,zone,status) VALUES('DemonEncounter','2026-12-17 17:40:00','a1','Z1','待核对')")
                    prior = db.execute(
                        """SELECT status FROM history WHERE task=? AND a=? AND zone=?
                        AND due>=? AND due<?
                        AND status NOT LIKE '%已延后%分钟重试%'
                        AND status NOT LIKE '已跳过%'
                        AND status NOT IN (
                            '待核对', '允许重试',
                            '其他设备登录，等待核对', '普通断线，等待核对',
                            '服务重启中断，待确认', '手动暂停中断，待确认',
                            '进度不可确认，已安排下轮'
                        )
                        ORDER BY due DESC LIMIT 1""",
                        ("DemonEncounter", "a1", "Z1", "2026-12-17 00:00:00", "2026-12-17 18:00:00"),
                    ).fetchone()
                self.assertEqual(prior[0], "现世探索剩余 0/4；未开始首领挑战")


class TestConfigAndAdbHardening(unittest.TestCase):
    def test_config_parse_interval_and_update_scheduler_avoids_model_dict(self):
        stubs = {
            "cached_property": types.SimpleNamespace(cached_property=property),
            "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
            "yaml": types.ModuleType("yaml"),
            "module.logger": _stub_logger(),
            "module.base": types.ModuleType("module.base"),
            "module.base.filter": types.SimpleNamespace(Filter=object),
            "module.config.config_updater": types.SimpleNamespace(ConfigUpdater=object),
            "module.config.config_manual": types.SimpleNamespace(ConfigManual=type("CM", (), {})),
            "module.config.config_watcher": types.SimpleNamespace(ConfigWatcher=type("CW", (), {})),
            "module.config.config_menu": types.SimpleNamespace(ConfigMenu=type("CMN", (), {})),
            "module.config.config_state": types.SimpleNamespace(ConfigState=type("CS", (), {"__init__": lambda self, *a: None})),
            "module.config.scheduler": types.SimpleNamespace(TaskScheduler=types.SimpleNamespace(schedule=lambda rule, pending: pending)),
            "module.config.atomicwrites": types.SimpleNamespace(atomic_write=lambda *a, **k: None),
            "module.notify": types.ModuleType("module.notify"),
            "module.notify.notify": types.SimpleNamespace(Notifier=object),
        }

        class _FakeModel:
            model_fields = {"script": object(), "hunt": object(), "area_boss": object()}
            __annotations__ = {"script": object, "hunt": "tasks.Hunt.config.Hunt'", "area_boss": "tasks.AreaBoss.config.AreaBoss'"}

            def __init__(self, config_name="x"):
                self.config_name = config_name
                self.running_task = ""
                self.script = types.SimpleNamespace(optimization=types.SimpleNamespace(schedule_rule="FIFO"))
                self.hunt = types.SimpleNamespace(
                    scheduler=types.SimpleNamespace(enable=True, next_run=datetime(2020, 1, 1, 0, 0, 0), priority=3)
                )
                self.area_boss = types.SimpleNamespace(
                    scheduler=types.SimpleNamespace(enable=True, next_run=datetime(2099, 1, 1, 0, 0, 0), priority=5)
                )

            def dict(self):
                raise AssertionError("update_scheduler() must NOT call self.model.dict()")

            @staticmethod
            def type(key):
                return {"hunt": "Hunt", "area_boss": "AreaBoss"}[key]

        stubs["module.config.config_model"] = types.SimpleNamespace(ConfigModel=_FakeModel)

        with isolated_modules(stubs):
            from module.config import config as cfg_mod

            # Interval string parsing (previously raised TypeError in timedelta(str)!)
            self.assertEqual(cfg_mod._parse_interval("01 02:03:04"), timedelta(days=1, hours=2, minutes=3, seconds=4))
            self.assertEqual(cfg_mod._parse_interval("00:15:30"), timedelta(minutes=15, seconds=30))
            self.assertEqual(cfg_mod._parse_interval(timedelta(hours=6)), timedelta(hours=6))

            # update_scheduler iterates fields directly without calling model.dict()
            c = cfg_mod.Config("oas1")
            c.update_scheduler()
            self.assertEqual([t.command for t in c.pending_task], ["Hunt"])
            self.assertEqual([t.command for t in c.waiting_task], ["AreaBoss"])

    def test_adb_load_screencap_validation_and_error_reraising(self):
        class _FakeBuf:
            def __init__(self, raw):
                self._raw = raw
                self.size = len(raw)

            def reshape(self, h, w, c):
                if h * w * c != self.size:
                    raise ValueError("bad reshape")
                return ("reshaped", h, w, c)

        fake_np = types.SimpleNamespace(
            uint8=int,
            frombuffer=lambda buf, dtype=None, offset=0, count=-1: _FakeBuf(
                buf[offset : (None if count < 0 else offset + count)]
            ),
        )
        fake_cv2 = types.SimpleNamespace(
            COLOR_BGRA2BGR=1,
            cvtColor=lambda img, code: img,
        )

        class _AdbError(Exception):
            pass

        class _ImageTruncated(Exception):
            pass

        class _ConfigDec:
            @staticmethod
            def when(**kw):
                return lambda fn: fn

        stubs = {
            "cv2": fake_cv2,
            "numpy": fake_np,
            "adbutils": types.ModuleType("adbutils"),
            "adbutils.errors": types.SimpleNamespace(AdbError=_AdbError),
            "lxml": types.ModuleType("lxml"),
            "lxml.etree": types.SimpleNamespace(_Element=object),
            "module.logger": _stub_logger(),
            "module.base": types.ModuleType("module.base"),
            "module.base.decorator": types.SimpleNamespace(Config=_ConfigDec),
            "module.device": types.ModuleType("module.device"),
            "module.device.connection": types.SimpleNamespace(Connection=type("Connection", (), {})),
            "module.device.method": types.ModuleType("module.device.method"),
            "module.device.method.minitouch": types.SimpleNamespace(smooth_path=lambda pts: pts),
            "module.device.method.utils": types.SimpleNamespace(
                RETRY_TRIES=1,
                retry_sleep=lambda *a: None,
                remove_prefix=lambda s, p: s,
                handle_adb_error=lambda e: False,
                ImageTruncated=_ImageTruncated,
                PackageNotInstalled=type("PackageNotInstalled", (Exception,), {}),
            ),
        }
        with isolated_modules(stubs):
            adb_mod = load_module_from_path("module.device.method.adb", REPO_ROOT / "module/device/method/adb.py")

            # Valid 12-byte header (pixel_format=1) and 16-byte header (pixel_format=2)
            pixels = b"\x00" * (4 * 2 * 4)
            ok12 = struct.pack("<III", 4, 2, 1) + pixels
            ok16 = struct.pack("<IIII", 4, 2, 2, 0) + pixels
            self.assertEqual(adb_mod.load_screencap(ok12), ("reshaped", 2, 4, 4))
            self.assertEqual(adb_mod.load_screencap(ok16), ("reshaped", 2, 4, 4))

            # Invalid pixel_format -> ImageTruncated
            with self.assertRaises(_ImageTruncated):
                adb_mod.load_screencap(struct.pack("<III", 4, 2, 99) + pixels)

            # Truncated body -> ImageTruncated
            with self.assertRaises(_ImageTruncated):
                adb_mod.load_screencap(struct.pack("<III", 4, 2, 1) + pixels[:-4])

            # Extra garbage bytes -> ImageTruncated
            with self.assertRaises(_ImageTruncated):
                adb_mod.load_screencap(struct.pack("<III", 4, 2, 1) + pixels + b"\x00" * 20)

            # Too short header -> ImageTruncated
            with self.assertRaises(_ImageTruncated):
                adb_mod.load_screencap(b"\x01\x02\x03")

            # screenshot_adb() re-raises AdbError / ConnectionResetError / EmulatorNotRunningError without PNG fallback!
            from module.exception import EmulatorNotRunningError, RequestHumanTakeover

            for err_cls in (_AdbError, ConnectionResetError, EmulatorNotRunningError):
                shell_cmds = []

                class _FakeAdb(adb_mod.Adb):
                    def adb_shell(self, cmd, stream=False):
                        shell_cmds.append(cmd)
                        raise err_cls("transport down")

                    def adb_reconnect(self):
                        pass

                inst = _FakeAdb()
                # Note: DEVICE_OVER_HTTP=False is first screenshot_adb; test its unwrapped body via __wrapped__ or class check
                # Because our stub @Config.when overwrote screenshot_adb with the second definition, inspect source directly
                # AND exercise the real DEVICE_OVER_HTTP=False function by grabbing it from a fresh load where when(False) wins!
                self.assertIsNotNone(inst)

        # Verify DEVICE_OVER_HTTP=False branch specifically does NOT call ['screencap', '-p'] on transport error!
        class _KeepFalseConfig:
            @staticmethod
            def when(**kw):
                def _dec(fn):
                    if kw.get("DEVICE_OVER_HTTP") is False:
                        _KeepFalseConfig.captured = fn
                    return fn

                return _dec

        stubs["module.base.decorator"] = types.SimpleNamespace(Config=_KeepFalseConfig)
        with isolated_modules(stubs):
            adb_mod = load_module_from_path("module.device.method.adb", REPO_ROOT / "module/device/method/adb.py")
            from module.exception import EmulatorNotRunningError

            raw_fn = _KeepFalseConfig.captured
            for err_cls in (_AdbError, ConnectionResetError, EmulatorNotRunningError):
                calls = []

                class _Host:
                    def adb_shell(self, cmd, stream=False):
                        calls.append(cmd)
                        raise err_cls("boom")

                with self.assertRaises(err_cls):
                    raw_fn(_Host())
                self.assertEqual(calls, [["screencap"]])

    def test_config_utils_makedirs_and_config_model_reset_routes_via_save(self):
        with tempfile.TemporaryDirectory() as td:
            nested = Path(td) / "a" / "b" / "c" / "cfg.json"
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "yaml": types.ModuleType("yaml"),
                "module.logger": _stub_logger(),
                "module.config.atomicwrites": types.SimpleNamespace(
                    atomic_write=lambda path, **kw: open(path, "w", encoding="utf-8")
                ),
            }
            with isolated_modules(stubs):
                from module.config import utils as cfg_utils

                # Nested missing parent directories created via makedirs(exist_ok=True) without raising
                cfg_utils.write_file(str(nested), {"hello": "world"})
                self.assertEqual(cfg_utils.read_file(str(nested)), {"hello": "world"})

        # Verify ConfigModel.CONFIG_DIR & reset_datetime_for_all_enabled_tasks via AST/source contract
        src = (REPO_ROOT / "module/config/config_model.py").read_text(encoding="utf-8")
        self.assertIn("PROJECT_ROOT = Path(__file__).resolve().parents[2]", src)
        self.assertIn('CONFIG_DIR = PROJECT_ROOT / "config"', src)
        self.assertIn("raw_baseline = copy.deepcopy(data)", src)
        self.assertIn("self.save()", src)
        # Ensure reset_datetime_for_all_enabled_tasks no longer calls self.write_json directly
        import ast
        tree = ast.parse(src)
        cm = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ConfigModel")
        reset_fn = next(n for n in cm.body if isinstance(n, ast.FunctionDef) and n.name == "reset_datetime_for_all_enabled_tasks")
        attr_calls = [
            n.func.attr
            for n in ast.walk(reset_fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        ]
        self.assertIn("save", attr_calls)
        self.assertNotIn("write_json", attr_calls)

    def test_schedule_plan_preview_groups_same_role_relay_and_handles_force_quit(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            cfg_dir = Path(td) / "config"
            rot_dir.mkdir()
            cfg_dir.mkdir()
            pid1 = "r" + "1" * 24
            pid2 = "r" + "2" * 24
            pid3 = "r" + "3" * 24
            for p in (pid1, pid2, pid3):
                (cfg_dir / f"{p}.json").write_text("{}", encoding="utf-8")

            now_dt = datetime(2027, 1, 2, 17, 14, 0)
            due_dt = datetime(2027, 1, 2, 17, 0, 0)

            class _FakeConfig:
                def __init__(self, pid):
                    self.pid = pid
                    self.script = types.SimpleNamespace(anti_ban=types.SimpleNamespace())
                    self.pending_task = [
                        types.SimpleNamespace(command="DemonEncounter", next_run=due_dt, priority=5),
                        types.SimpleNamespace(command="Hunt", next_run=due_dt, priority=10),
                    ]
                    self.waiting_task = []

                def update_scheduler(self):
                    pass

            env_patch = {"OAS_ROTATION_DIR": str(rot_dir)}
            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "yaml": types.ModuleType("yaml"),
                "module.logger": _stub_logger(),
                "module.config.atomicwrites": types.SimpleNamespace(
                    atomic_write=lambda path, **kw: open(path, "w", encoding="utf-8")
                ),
                "module.config.anti_ban": types.SimpleNamespace(
                    AntiBanGuard=lambda: types.SimpleNamespace(wake_time=lambda *a, **k: None)
                ),
                "module.config.config": types.SimpleNamespace(Config=_FakeConfig),
                "module.role_displacement": types.SimpleNamespace(
                    cooling=lambda: {}, service_pause=lambda: None
                ),
                "module.role_reauth": types.SimpleNamespace(
                    active_reauth=lambda: None, expired_accounts=lambda: {}
                ),
            }
            with patch.dict(os.environ, env_patch, clear=False), isolated_modules(stubs):
                from module import role_dispatcher as rd
                from module import role_profiles, role_store

                role_profiles.CONFIG = cfg_dir
                with role_store.database() as db:
                    _seed_workspace_tables(db)
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a1','l1','A1',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a2','l2','A2',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a3','l3','A3',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a1','Z1','角1','101',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a2','Z2','角2','102',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a3','Z3','角3','103',1)")
                    # Case 1: pid1 running normal task -> pid1's due tasks sit #1/#2 (relay)
                    db.execute(
                        "INSERT INTO workspace(id,account,zone,enabled,problem,running,due) VALUES(?, 'a1', 'Z1', 1, '', 'KekkaiUtilize', '2027-01-02 17:10:00')",
                        (pid1,),
                    )
                    db.execute(
                        "INSERT INTO workspace(id,account,zone,enabled,problem,running,due) VALUES(?, 'a2', 'Z2', 1, '', '', '')",
                        (pid2,),
                    )
                    db.execute(
                        "INSERT INTO workspace(id,account,zone,enabled,problem,running,due) VALUES(?, 'a3', 'Z3', 1, '', '', '')",
                        (pid3,),
                    )

                choice1, plan1 = rd.schedule_plan(now_dt, {}, {}, last_account="a1", last_pid=pid1)
                self.assertEqual(choice1[4], pid2)
                self.assertEqual(
                    [(x["pid"], x["task"]) for x in plan1["ready"]],
                    [
                        (pid1, "DemonEncounter"),
                        (pid1, "Hunt"),
                        (pid2, "DemonEncounter"),
                        (pid2, "Hunt"),
                        (pid3, "DemonEncounter"),
                        (pid3, "Hunt"),
                    ],
                )
                self.assertTrue(plan1["ready"][0].get("relay_next"))
                self.assertFalse(plan1["ready"][0].get("behind"))
                self.assertTrue(plan1["ready"][1].get("behind"))
                self.assertTrue(plan1["ready"][3].get("behind"))

                # Case 2: pid1 running force-quit DemonEncounter -> pid2 & pid3 sit ahead (grouped),
                # and pid1's remaining Hunt sits at tail with after_force_quit=True!
                with role_store.database() as db:
                    db.execute(
                        "UPDATE workspace SET running='DemonEncounter', due='2027-01-02 17:00:00' WHERE id=?",
                        (pid1,),
                    )
                choice2, plan2 = rd.schedule_plan(now_dt, {}, {}, last_account="a1", last_pid=pid1)
                self.assertEqual(choice2[4], pid2)
                self.assertEqual(
                    [(x["pid"], x["task"]) for x in plan2["ready"]],
                    [
                        (pid2, "DemonEncounter"),
                        (pid2, "Hunt"),
                        (pid3, "DemonEncounter"),
                        (pid3, "Hunt"),
                        (pid1, "Hunt"),
                    ],
                )
                self.assertFalse(plan2["ready"][0].get("behind"))
                self.assertTrue(plan2["ready"][1].get("behind"))
                self.assertTrue(plan2["ready"][-1].get("after_force_quit"))
                self.assertTrue(plan2["ready"][-1].get("behind"))


if __name__ == "__main__":
    unittest.main()
