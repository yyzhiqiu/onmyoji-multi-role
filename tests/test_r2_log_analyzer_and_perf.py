"""R2 unit tests & deterministic offline benchmarks for log analyzer and performance fixes.

Uses ``tests._helpers.isolated_modules`` so stubs never leak across test cases.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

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
        ),
        set_file_logger=lambda *a, **k: None,
    )


class TestRoleLogAnalyzer(unittest.TestCase):
    def test_privacy_masking_and_7d_metrics_aggregation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "log"
            rot_dir = root / "rotation"
            diag_dir = rot_dir / "diagnostics"
            log_dir.mkdir()
            diag_dir.mkdir(parents=True)

            pid_a = "r" + "a" * 24
            pid_b = "r" + "b" * 24
            sh_tz = ZoneInfo("Asia/Shanghai")
            now_epoch = int(datetime(2026, 12, 25, 20, 0, 0, tzinfo=sh_tz).timestamp())

            # Recent 7d log for pid_a with full-switch + fast-relay + OCR drift + retry + PII
            log_a = log_dir / f"2026-12-25_{pid_a}.txt"
            log_a.write_text(
                "\n".join([
                    "2026-12-25 10:00:00 INFO 角色任务 | 雅乐之邦 · 测试甲 | KekkaiUtilize | 核对角色",
                    "2026-12-25 10:00:40 INFO 角色列表暂未稳定，正在重新读取",
                    "2026-12-25 10:01:10 INFO 切号核验异常，已重启游戏 token=secret123456 user=alice@example.org",
                    "2026-12-25 10:01:55 INFO 角色任务 | 身份核对成功，开始 KekkaiUtilize",
                    "2026-12-25 10:04:00 INFO 角色任务 | 雅乐之邦 · 测试甲 | KekkaiUtilize | 结束",
                    "2026-12-25 10:05:00 INFO 角色任务 | 雅乐之邦 · 测试甲 | AreaBoss | 核对角色",
                    "2026-12-25 10:05:03 INFO 角色任务 | 同角色 10 分钟内连续任务且已在庭院，直接复用已核实身份",
                    "2026-12-25 10:05:06 INFO 角色任务 | 身份核对成功，开始 AreaBoss",
                    "2026-12-25 10:06:00 INFO rss_mb=312.5 server=198.51.100.42 phone=13800138000",
                    "2026-12-25 10:07:00 INFO 同号顺带等待 | 约 40s 后有任务到期",
                ]),
                encoding="utf-8",
            )

            # Old log (>7d) must be excluded
            old_log = log_dir / f"2026-12-01_{pid_b}.txt"
            old_log.write_text(
                "2026-12-01 09:00:00 INFO 角色任务 | 渡世之风 · 测试乙 | Hunt | 核对角色\n"
                "2026-12-01 09:05:00 INFO 角色任务 | 身份核对成功，开始 Hunt\n",
                encoding="utf-8",
            )

            # Recent log for pid_b with OOM & precheck
            log_b = log_dir / f"2026-12-24_{pid_b}.txt"
            log_b.write_text(
                "\n".join([
                    "2026-12-24 12:00:00 INFO 窗口预检免切号 | DemonEncounter | 未到 17:00",
                    "2026-12-24 18:00:00 INFO 角色任务 | 渡世之风 · 测试乙 | Hunt | 核对角色",
                    "2026-12-24 18:02:00 INFO 角色任务 | 身份核对成功，开始 Hunt",
                    "2026-12-24 18:04:00 ERROR 执行期间脚本容器内存不足，任务进程已终止 oom_kill",
                ]),
                encoding="utf-8",
            )

            # Diagnostic images
            (diag_dir / f"{pid_a}-KekkaiUtilize.jpg").write_bytes(b"X" * 2048)
            (diag_dir / f"{pid_b}-Hunt.png").write_bytes(b"Y" * 1024)

            db = sqlite3.connect(":memory:")
            db.row_factory = sqlite3.Row
            db.executescript(
                """
                CREATE TABLE workspace(id TEXT PRIMARY KEY, account TEXT, zone TEXT, enabled INTEGER);
                CREATE TABLE role(a TEXT, zone TEXT, name TEXT, uid TEXT, present INTEGER);
                CREATE TABLE schedule_events(id INTEGER PRIMARY KEY, at INTEGER, pid TEXT, task TEXT, phase TEXT, level TEXT, detail TEXT);
                """
            )
            db.execute("INSERT INTO workspace VALUES(?, 'acct_real_1', '雅乐之邦', 1)", (pid_a,))
            db.execute("INSERT INTO workspace VALUES(?, 'acct_real_2', '渡世之风', 1)", (pid_b,))
            db.execute("INSERT INTO role VALUES('acct_real_1', '雅乐之邦', '测试甲', '1001', 1)")
            db.execute("INSERT INTO role VALUES('acct_real_2', '渡世之风', '测试乙', '1002', 1)")
            # Duplicate of log_a switch (must dedup) + one DB-only switch + one DB handoff stall
            t_base = int(datetime(2026, 12, 25, 10, 0, 0, tzinfo=sh_tz).timestamp())
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'KekkaiUtilize','准备','信息','p')", (t_base, pid_a))
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'KekkaiUtilize','执行任务','信息','r')", (t_base + 115, pid_a))
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'RichMan','准备','信息','p')", (now_epoch - 300, pid_b))
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'RichMan','执行任务','信息','r')", (now_epoch - 220, pid_b))
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'Hunt','等待模拟器','提醒','模拟器交接等待：198.51.100.42 超时')", (now_epoch - 100, pid_b))
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, '空闲退出','空闲退出','信息','退出')", (now_epoch - 50, pid_a))

            with isolated_modules({"module.logger": _stub_logger()}):
                from module import role_log_analyzer as rla

                fixed_ts = datetime(2026, 12, 25, 20, 0, 0, tzinfo=rla.TZ).timestamp()
                report = rla.analyze_logs(
                    log_dir=log_dir,
                    rotation_dir=rot_dir,
                    db=db,
                    days=7,
                    now_ts=fixed_ts,
                )
                md = rla.format_markdown_report(report)

            db.close()

            # Verify R6 privacy masking across BOTH JSON report & Markdown output
            serialized = json.dumps(report, ensure_ascii=False) + "\n" + md
            for forbidden in (pid_a, pid_b, "alice@example.org", "198.51.100.42", "13800138000", "secret123456", "测试甲", "测试乙", "acct_real_1"):
                self.assertNotIn(forbidden, serialized)

            self.assertEqual(report["roles"], ["role_A", "role_B"])
            self.assertEqual(report["sources"]["log_files"], 2)  # excludes 2026-12-01 log!
            self.assertEqual(report["switching"]["overall"]["count"], 4)  # 115s, 6s, 120s, 80s
            self.assertEqual(report["switching"]["fast_relay"]["count"], 1)
            self.assertEqual(report["switching"]["full_switch"]["count"], 3)
            self.assertGreaterEqual(report["switching"]["overall"]["p95_sec"], 115.0)
            self.assertGreaterEqual(report["ocr_drift"]["total"], 1)
            self.assertEqual(report["idle_wait_overhead"]["idle_exit_count"], 1)
            self.assertEqual(report["idle_wait_overhead"]["window_precheck_count"], 1)
            self.assertEqual(report["idle_wait_overhead"]["same_role_wait_count"], 1)
            self.assertEqual(report["idle_wait_overhead"]["handoff_wait_count"], 1)
            self.assertGreaterEqual(report["memory_oom"]["oom_count"], 1)
            self.assertEqual(report["memory_oom"]["peak_rss_mb"], 312.5)
            self.assertEqual(report["memory_oom"]["diag_count"], 2)
            self.assertEqual(report["memory_oom"]["diag_kb"], 3)
            self.assertIn("切号耗时分布", md)


class TestR2PerfBenchmarksAndOptimizations(unittest.TestCase):
    def test_role_board_unified_snapshot_reduces_reads_3x_to_1x(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            pids = [f"r{i:024x}" for i in range(1, 21)]
            sample_payload = {
                "kekkai_utilize": {
                    "scheduler": {"enable": True, "next_run": "2026-12-25 18:00:00"},
                    "utilize_config": {"gift_room_daily_free": True, "daily_mail_claim": True},
                },
                "area_boss": {"scheduler": {"enable": True, "next_run": "2026-12-25 19:00:00"}},
                "demon_encounter": {"scheduler": {"enable": True, "next_run": "2026-12-25 17:00:00"}},
                "hunt": {"scheduler": {"enable": False, "next_run": "2026-12-25 19:00:00"}},
                "rich_man": {"scheduler": {"enable": True, "next_run": "2026-12-26 08:00:00"}},
                "weekly_trifles": {"scheduler": {"enable": False, "next_run": "2026-12-27 08:00:00"}},
            }
            encoded = json.dumps(sample_payload)
            for pid in pids:
                (cfg_dir / f"{pid}.json").write_text(encoded, encoding="utf-8")

            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(
                    read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                    write_file=lambda p, d: None,
                ),
                "module.server.i18n": types.SimpleNamespace(
                    I18n=types.SimpleNamespace(load_zh_cn=lambda: {})
                ),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_board, role_profiles

                role_profiles.CONFIG = cfg_dir
                role_board._ROLE_CONFIG_SNAPSHOT_CACHE.clear()
                role_board._NEXT_RUN_CACHE.clear()
                role_board._TASK_FLAGS_CACHE.clear()
                role_board._MATRIX_ROLE_CACHE.clear()

                json_loads_calls = 0
                orig_loads = role_board.json.loads

                def counting_loads(s, *a, **k):
                    nonlocal json_loads_calls
                    json_loads_calls += 1
                    return orig_loads(s, *a, **k)

                with patch.object(role_board.json, "loads", side_effect=counting_loads):
                    t0 = time.perf_counter()
                    for pid in pids:
                        flags = role_board._read_task_flags(pid)
                        matrix = role_board._read_role_matrix_tasks(pid)
                        runs = role_board._read_enabled_task_runs(pid)
                        self.assertTrue(flags["KekkaiUtilize"])
                        self.assertTrue(matrix["AreaBoss"]["enable"])
                        self.assertEqual(len(runs), 4)
                    unified_elapsed_ms = (time.perf_counter() - t0) * 1000.0

                # 20 roles * 3 views = 60 view reads, but ONLY 20 JSON parses!
                self.assertEqual(json_loads_calls, len(pids))

                # Second pass with unchanged mtime hits cache with 0 additional JSON parses
                with patch.object(role_board.json, "loads", side_effect=counting_loads):
                    for pid in pids:
                        role_board._read_task_flags(pid)
                        role_board._read_role_matrix_tasks(pid)
                        role_board._read_enabled_task_runs(pid)
                self.assertEqual(json_loads_calls, len(pids))
                self.assertGreaterEqual(unified_elapsed_ms, 0.0)

    def test_handoff_prepare_switch_surface_eliminates_redundant_frames_and_falls_back(self):
        fake_img = types.SimpleNamespace(shape=(720, 1280, 3))
        frame_calls = {"n": 0}
        init_with_frame_calls = {"n": 0}
        init_only_calls = {"n": 0}

        def fake_frame():
            frame_calls["n"] += 1
            return fake_img

        def fake_init_with_frame():
            init_with_frame_calls["n"] += 1
            return ("other", fake_img) if init_with_frame_calls["n"] == 1 else ("title", fake_img)

        def fake_init_only():
            init_only_calls["n"] += 1
            return "other" if init_only_calls["n"] == 1 else "title"

        stubs = {
            "cv2": types.SimpleNamespace(matchTemplate=lambda *a, **k: None),
            "numpy": types.SimpleNamespace(ascontiguousarray=lambda x: x),
            "module.logger": _stub_logger(),
            "module.exception": types.SimpleNamespace(
                GamePageUnknownError=RuntimeError,
                GameStuckError=RuntimeError,
                GameTooManyClickError=RuntimeError,
            ),
            "module.ocr": types.ModuleType("module.ocr"),
            "module.ocr.models": types.SimpleNamespace(get_ocr_model=lambda: None),
            "module.role_board": types.SimpleNamespace(record=lambda *a, **k: None, reason=str),
            "module.role_displacement": types.SimpleNamespace(
                EntryUnavailable=type("EntryUnavailable", (RuntimeError,), {}),
                cooling=lambda: {},
            ),
            "module.role_store": types.SimpleNamespace(database=lambda: None),
            "module.role_vision": types.SimpleNamespace(
                RotationError=RuntimeError,
                adb=lambda *a, **k: b"",
                initial_page=fake_init_only,
                initial_page_with_frame=fake_init_with_frame,
                wait=lambda *a, **k: ("title", fake_img),
                frame=fake_frame,
                tap=lambda *a, **k: None,
            ),
            "tasks": types.ModuleType("tasks"),
            "tasks.GameUi": types.ModuleType("tasks.GameUi"),
            "tasks.GameUi.game_ui": types.SimpleNamespace(
                GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None})
            ),
            "tasks.GameUi.page": types.SimpleNamespace(page_main=object()),
        }

        with isolated_modules(stubs):
            notices = load_module_from_path("module.login_notices", REPO_ROOT / "module/login_notices.py")
            handoff = load_module_from_path("module.role_handoff", REPO_ROOT / "module/role_handoff.py")

            with patch.object(notices, "is_resource_updating", return_value=False), patch.object(
                notices, "client_restart_update_prompt", return_value=None
            ), patch.object(handoff, "return_from_known_page", return_value=False):
                handoff.prepare_switch_surface("r1", "Hunt", object(), object())

            # With initial_page_with_frame, ZERO redundant frame() calls!
            self.assertEqual(init_with_frame_calls["n"], 2)
            self.assertEqual(frame_calls["n"], 0)
            self.assertEqual(init_only_calls["n"], 0)

            # Fallback when role_vision lacks initial_page_with_frame (stubbed test compatibility)
            delattr(sys.modules["module.role_vision"], "initial_page_with_frame")
            with patch.object(notices, "is_resource_updating", return_value=False), patch.object(
                notices, "client_restart_update_prompt", return_value=None
            ), patch.object(handoff, "return_from_known_page", return_value=False):
                handoff.prepare_switch_surface("r1", "Hunt", object(), object())
            self.assertEqual(init_only_calls["n"], 2)
            self.assertEqual(frame_calls["n"], 2)

    def test_dispatcher_single_sqlite_state_cached_config_and_guard_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            pid = "r" + "1" * 24
            (cfg_dir / f"{pid}.json").write_text("{}", encoding="utf-8")

            db_path = rot_dir / "accounts.sqlite"
            con_init = sqlite3.connect(db_path)
            con_init.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
            con_init.execute("INSERT INTO meta VALUES('emulator_login_account', 'acct_1')")
            now_ts = time.time()
            con_init.execute(
                "INSERT INTO meta VALUES('verified_yard_role', ?)",
                (json.dumps({"pid": pid, "account": "acct_1", "uid": "101", "at": now_ts}),),
            )
            con_init.commit()
            con_init.close()

            open_calls = {"n": 0}

            @contextmanager
            def counting_db():
                open_calls["n"] += 1
                c = sqlite3.connect(db_path)
                c.row_factory = sqlite3.Row
                try:
                    with c:
                        yield c
                finally:
                    c.close()

            config_inits = {"n": 0}

            class _CountingConfig:
                def __init__(self, p):
                    config_inits["n"] += 1
                    self.pid = p

            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config": types.ModuleType("module.config"),
                "module.config.config": types.SimpleNamespace(Config=_CountingConfig),
                "module.config.anti_ban": types.SimpleNamespace(AntiBanGuard=object),
                "module.role_store": types.SimpleNamespace(
                    D=rot_dir,
                    database=counting_db,
                    device_lock=lambda **k: _DummyLock(),
                    verified=lambda *a, **k: None,
                ),
                "module.role_profiles": types.SimpleNamespace(D=rot_dir, CONFIG=cfg_dir),
                "module.role_board": types.SimpleNamespace(add=lambda *a, **k: None, record=lambda *a, **k: None, reason=str),
            }
            with isolated_modules(stubs):
                from module import role_dispatcher as rd
                from module.config import anti_ban

                # 1. Single SQLite open for both emulator account + verified yard pid
                acct, warm_pid = rd._current_emulator_state(expected_account="acct_1", now_epoch=now_ts + 5)
                self.assertEqual((acct, warm_pid), ("acct_1", pid))
                self.assertEqual(open_calls["n"], 1)

                # 2. _get_cached_config reuses Config(pid) when file mtime is unchanged
                cache = {}
                c1 = rd._get_cached_config(cache, pid)
                c2 = rd._get_cached_config(cache, pid)
                c3 = rd._get_cached_config(cache, pid)
                self.assertIs(c1, c2)
                self.assertIs(c2, c3)
                self.assertEqual(config_inits["n"], 1)

                # 3. _snapshot_guards avoids copy.deepcopy when guard state hasn't changed
                real_guard_cls = load_module_from_path("module.config.anti_ban_real", REPO_ROOT / "module/config/anti_ban.py").AntiBanGuard
                live_guard = {pid: real_guard_cls()}
                snap_state = {}
                with patch.object(rd.copy, "deepcopy", side_effect=AssertionError("must not call deepcopy")):
                    s1 = rd._snapshot_guards(live_guard, snap_state)
                    s2 = rd._snapshot_guards(live_guard, snap_state)
                    self.assertIs(s1, s2)
                    # Mutating live guard invalidates snapshot and builds a fresh shallow clone cleanly
                    live_guard[pid].record_active(12.5)
                    s3 = rd._snapshot_guards(live_guard, snap_state)
                    self.assertIsNot(s3, s2)
                    self.assertAlmostEqual(s3[pid]._active_seconds_today, 12.5)
                    self.assertAlmostEqual(s2[pid]._active_seconds_today, 0.0)

    def test_role_vision_adaptive_polling_and_initial_page_with_frame(self):
        stubs = {
            "cv2": types.SimpleNamespace(
                TM_SQDIFF_NORMED=1,
                TM_CCOEFF_NORMED=5,
                COLOR_BGR2RGB=4,
                imread=lambda *a: None,
            ),
            "numpy": types.SimpleNamespace(ascontiguousarray=lambda x: x),
            "module.ocr": types.ModuleType("module.ocr"),
            "module.ocr.models": types.SimpleNamespace(get_ocr_model=lambda: None),
            "module.logger": _stub_logger(),
        }
        with isolated_modules(stubs):
            rv = load_module_from_path("module.role_vision", REPO_ROOT / "module/role_vision.py")

            self.assertEqual(rv._FOLLOW_TAP_RETRY_SECONDS, 8.0)
            self.assertEqual(rv._adaptive_poll_sleep(0.0), 0.45)
            self.assertEqual(rv._adaptive_poll_sleep(9.9), 0.45)
            self.assertEqual(rv._adaptive_poll_sleep(10.0), 0.70)

            fake_im = types.SimpleNamespace(shape=(720, 1280, 3))

            class _NoNotice:
                def handle(self, *a, **k):
                    return False

            sys.modules["module.login_notices"] = types.SimpleNamespace(LoginNotices=_NoNotice)
            rv.frame = lambda: fake_im
            rv.kind = lambda im: "yard"

            page, im = rv.initial_page_with_frame()
            self.assertEqual(page, "yard")
            self.assertIs(im, fake_im)
            self.assertEqual(rv.initial_page(), "yard")

    def test_login_notices_shares_single_rgb_conversion_per_frame(self):
        ascontig_calls = {"n": 0}

        class _Img:
            shape = (720, 1280, 3)
            size = 720 * 1280 * 3

            def __getitem__(self, key):
                return self

        def fake_ascontig(x):
            ascontig_calls["n"] += 1
            return x

        stubs = {
            "cv2": types.SimpleNamespace(
                TM_SQDIFF_NORMED=1,
                inRange=lambda *a, **k: _Img(),
                countNonZero=lambda *a, **k: 0,
                matchTemplate=lambda *a, **k: types.SimpleNamespace(min=lambda: 1.0),
                imread=lambda *a, **k: None,
            ),
            "numpy": types.SimpleNamespace(ascontiguousarray=fake_ascontig),
            "module.logger": _stub_logger(),
            "module.ocr": types.ModuleType("module.ocr"),
            "module.ocr.models": types.SimpleNamespace(get_ocr_model=lambda: None),
            "tasks": types.ModuleType("tasks"),
            "tasks.GlobalGame": types.ModuleType("tasks.GlobalGame"),
            "tasks.GlobalGame.assets": types.SimpleNamespace(
                GlobalGameAssets=types.SimpleNamespace(I_G_ACCEPT=types.SimpleNamespace(match=lambda rgb: False))
            ),
            "tasks.GameUi": types.ModuleType("tasks.GameUi"),
            "tasks.GameUi.courtyard_hud": types.SimpleNamespace(courtyard_actions=lambda view: False),
            "tasks.Component": types.ModuleType("tasks.Component"),
            "tasks.Component.GeneralBuff": types.ModuleType("tasks.Component.GeneralBuff"),
            "tasks.Component.GeneralBuff.assets": types.SimpleNamespace(
                GeneralBuffAssets=types.SimpleNamespace(I_CLOUD=types.SimpleNamespace(match=lambda rgb: False))
            ),
        }
        with isolated_modules(stubs):
            ln = load_module_from_path("module.login_notices", REPO_ROOT / "module/login_notices.py")
            with patch.object(ln, "_matches", return_value=False):
                self.assertIsNone(ln._notice(_Img()))
            # Previously converted BGR->RGB 3 separate times; now exactly 1 conversion
            self.assertEqual(ascontig_calls["n"], 1)


if __name__ == "__main__":
    unittest.main()
