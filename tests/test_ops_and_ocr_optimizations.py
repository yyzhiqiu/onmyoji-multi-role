"""Pure-Python tests for OCR server hardening, cloud OCR slot, combat interval,
daily SQLite/log maintenance, and Workbench asset preloading/versioning.
"""
from __future__ import annotations

import ast
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from module.ocr import cloud_ocr as cloud_ocr_mod
from module.ocr.cloud_ocr import (
    BaiduCloudOcrClient,
    BaiduOcrConfig,
    load_baidu_ocr_config,
    parse_baidu_words_result,
)
from module import role_maintenance, role_store
from module.role_clock import TZ


class _FakeImage:
    def __init__(self, h: int, w: int) -> None:
        self.shape = (h, w, 3)


class TestBaiduCloudOcr(unittest.TestCase):
    def test_disabled_by_default_when_config_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = load_baidu_ocr_config(Path(td) / "missing.json")
            self.assertFalse(cfg.enabled)
            self.assertFalse(cfg.configured)
            called = []
            client = BaiduCloudOcrClient(
                cfg,
                usage_path=Path(td) / "usage.json",
                http_post=lambda *a, **kw: called.append((a, kw)) or {},
            )
            self.assertIsNone(client.try_detect_and_ocr(_FakeImage(400, 500)))
            self.assertEqual(called, [])

    def test_parse_baidu_words_result_builds_boxes_and_filters_scores(self) -> None:
        payload = {
            "words_result": [
                {
                    "words": "道馆突破",
                    "location": {"left": 10, "top": 20, "width": 100, "height": 30},
                    "probability": {"average": 0.96},
                },
                {
                    "words": "噪点",
                    "location": {"left": 0, "top": 0, "width": 10, "height": 10},
                    "probability": {"average": 0.25},
                },
            ]
        }
        hits = parse_baidu_words_result(payload, drop_score=0.5)
        self.assertIsNotNone(hits)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["ocr_text"], "道馆突破")
        self.assertAlmostEqual(hits[0]["score"], 0.96)
        self.assertEqual(
            hits[0]["box"],
            [[10.0, 20.0], [110.0, 20.0], [110.0, 50.0], [10.0, 50.0]],
        )
        self.assertIsNone(parse_baidu_words_result({"error_code": 18, "error_msg": "qps limit"}))

    def test_area_filter_qps_limit_monthly_cap_and_error_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            usage_file = Path(td) / "ocr_cloud_usage.json"
            calls: list[str] = []

            def fake_post(url: str, *, params=None, data=None, timeout=1.5):
                calls.append(url)
                if "oauth/2.0/token" in url:
                    return {"access_token": "tok_test", "expires_in": 86400}
                return {
                    "words_result": [
                        {
                            "words": "测试文本",
                            "location": {"left": 1, "top": 2, "width": 50, "height": 20},
                            "probability": {"average": 0.92},
                        }
                    ]
                }

            cfg = BaiduOcrConfig(
                enabled=True,
                api_key="ak_dummy",
                secret_key="sk_dummy",
                endpoint="general",
                min_area=40_000,
                qps_limit=2.0,
                monthly_limit=2,
                timeout=1.0,
            )
            client = BaiduCloudOcrClient(cfg, usage_path=usage_file, http_post=fake_post)
            client._encode_jpeg = lambda _im: b"\xff\xd8\xff\xd9"  # type: ignore[method-assign]

            # Small crop skipped without hitting HTTP or quota
            self.assertIsNone(client.try_detect_and_ocr(_FakeImage(80, 100)))
            self.assertEqual(calls, [])

            # Vertical text skipped
            self.assertIsNone(client.try_detect_and_ocr(_FakeImage(300, 300), vertical=True))
            self.assertEqual(calls, [])

            # First eligible large crop hits token + OCR
            with mock.patch.object(cloud_ocr_mod.time, "monotonic", return_value=100.0):
                res1 = client.try_detect_and_ocr(_FakeImage(300, 300))
            self.assertIsNotNone(res1)
            self.assertEqual(res1[0]["ocr_text"], "测试文本")
            self.assertEqual(len(calls), 2)

            # Immediate rapid second call throttled by QPS (0.1s < 0.5s)
            with mock.patch.object(cloud_ocr_mod.time, "monotonic", return_value=100.1):
                self.assertIsNone(client.try_detect_and_ocr(_FakeImage(300, 300)))
            self.assertEqual(len(calls), 2)

            # After QPS window, second call reuses cached token (only 1 HTTP call)
            with mock.patch.object(cloud_ocr_mod.time, "monotonic", return_value=101.0):
                res2 = client.try_detect_and_ocr(_FakeImage(300, 300))
            self.assertIsNotNone(res2)
            self.assertEqual(len(calls), 3)

            # Monthly limit (2) now exhausted -> persisted across fresh client instance
            client2 = BaiduCloudOcrClient(cfg, usage_path=usage_file, http_post=fake_post)
            client2._encode_jpeg = lambda _im: b"\xff\xd8\xff\xd9"  # type: ignore[method-assign]
            with mock.patch.object(cloud_ocr_mod.time, "monotonic", return_value=200.0):
                self.assertIsNone(client2.try_detect_and_ocr(_FakeImage(300, 300)))
            self.assertEqual(len(calls), 3)

            # Network exception returns None safely
            err_client = BaiduCloudOcrClient(
                BaiduOcrConfig(enabled=True, api_key="ak", secret_key="sk", monthly_limit=10),
                usage_path=Path(td) / "err_usage.json",
                http_post=lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("boom")),
            )
            err_client._encode_jpeg = lambda _im: b"\xff\xd8\xff\xd9"  # type: ignore[method-assign]
            self.assertIsNone(err_client.try_detect_and_ocr(_FakeImage(300, 300)))


class TestOcrRpcHardeningAndFallback(unittest.TestCase):
    def test_rpc_source_never_uses_pickle_and_enforces_loopback(self) -> None:
        src = (ROOT / "module" / "ocr" / "rpc.py").read_text(encoding="utf-8")
        tree = ast.parse(src, filename="module/ocr/rpc.py")
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertNotIn("pickle", imported)
        self.assertNotIn("pickle.loads", src)
        self.assertNotIn("pickle.dumps", src)
        self.assertIn('host = "127.0.0.1"', src)
        self.assertIn('bind_host = "127.0.0.1" if host in ("", "0.0.0.0") else host', src)

    def test_fallback_ocr_model_recovers_transparently(self) -> None:
        fake_logger = types.SimpleNamespace(
            info=lambda *a, **kw: None,
            warning=lambda *a, **kw: None,
            error=lambda *a, **kw: None,
            exception=lambda *a, **kw: None,
        )

        class FakeTextSystem:
            def __init__(self) -> None:
                self.single_calls = 0
                self.detect_calls = 0
                self.text_recognizer = lambda crops: crops

            def ocr_single_line(self, image):
                self.single_calls += 1
                return ("local-line", 0.99)

            def detect_and_ocr(self, image, drop_score=0.5, unclip_ratio=None, box_thresh=None):
                self.detect_calls += 1
                return [("local-box", drop_score)]

        proxy_behavior = {"mode": "fail_connect", "closed": 0, "connects": 0}

        class FakeModelProxy:
            is_proxy = True

            def __init__(self, address: str, timeout: int = 15) -> None:
                proxy_behavior["connects"] += 1
                if proxy_behavior["mode"] == "fail_connect":
                    raise RuntimeError("refused")

            def close(self) -> None:
                proxy_behavior["closed"] += 1

            def ocr_single_line(self, image):
                if proxy_behavior["mode"] == "fail_call":
                    raise RuntimeError("broken pipe")
                return ("rpc-line", 0.98)

            def detect_and_ocr(self, image, drop_score=0.5, unclip_ratio=None, box_thresh=None, vertical=False):
                if proxy_behavior["mode"] == "fail_call":
                    raise RuntimeError("timeout")
                return [("rpc-box", vertical)]

        fake_mods = {
            "module.logger": types.SimpleNamespace(logger=fake_logger),
            "module.ocr.ppocr": types.SimpleNamespace(TextSystem=FakeTextSystem),
            "module.ocr.rpc": types.SimpleNamespace(ModelProxy=FakeModelProxy),
            "module.server.setting": types.SimpleNamespace(
                State=types.SimpleNamespace(
                    deploy_config=types.SimpleNamespace(
                        UseOcrServer=True,
                        OcrClientAddress="127.0.0.1:22268",
                    )
                )
            ),
        }

        spec = importlib.util.spec_from_file_location(
            "_test_isolated_ocr_models",
            str(ROOT / "module" / "ocr" / "models.py"),
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, fake_mods):
            spec.loader.exec_module(mod)
            model = mod.get_ocr_model("ch")
            # Always exposes is_proxy=True even before first connect (for SixRealms vertical OCR)
            self.assertTrue(getattr(model, "is_proxy", False))
            self.assertFalse(model.connected_to_server)

            # Server down -> falls back to local and respects retry backoff
            with mock.patch.object(mod.time, "monotonic", return_value=10.0):
                self.assertEqual(model.ocr_single_line(b"img"), ("local-line", 0.99))
            with mock.patch.object(mod.time, "monotonic", return_value=15.0):
                self.assertEqual(model.ocr_single_line(b"img"), ("local-line", 0.99))
            self.assertEqual(proxy_behavior["connects"], 1)

            # Server recovers after retry_interval -> routes via RPC
            proxy_behavior["mode"] = "ok"
            with mock.patch.object(mod.time, "monotonic", return_value=50.0):
                self.assertEqual(model.ocr_single_line(b"img"), ("rpc-line", 0.98))
                self.assertTrue(model.connected_to_server)
                self.assertEqual(model.detect_and_ocr(b"img", vertical=True), [("rpc-box", True)])

            # Transient RPC failure mid-call -> closes proxy & falls back locally
            proxy_behavior["mode"] = "fail_call"
            with mock.patch.object(mod.time, "monotonic", return_value=55.0):
                self.assertEqual(model.detect_and_ocr(b"img"), [("local-box", 0.5)])
            self.assertEqual(proxy_behavior["closed"], 1)
            self.assertFalse(model.connected_to_server)


class TestCombatIntervalAndRecvChunk(unittest.TestCase):
    def test_recv_all_default_chunk_size_is_256k(self) -> None:
        src = (ROOT / "module" / "device" / "method" / "utils.py").read_text(encoding="utf-8")
        tree = ast.parse(src, filename="module/device/method/utils.py")
        fn = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "recv_all"
        )
        defaults = dict(zip(
            [a.arg for a in fn.args.args[-len(fn.args.defaults):]],
            fn.args.defaults,
        ))
        self.assertIsInstance(defaults["chunk_size"], ast.Constant)
        self.assertEqual(defaults["chunk_size"].value, 262144)

    def test_battle_wait_switches_combat_interval_and_restores_in_finally(self) -> None:
        src = (ROOT / "tasks" / "Component" / "GeneralBattle" / "battle_wait.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(src, filename="battle_wait.py")
        methods = {
            n.name: ast.get_source_segment(src, n) or ""
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef)
        }
        self.assertIn("_set_screenshot_interval_safe('combat')", methods["_bw_prepare_default"])
        self.assertIn("_set_screenshot_interval_safe()", methods["_bw_success_default"])
        self.assertIn("_set_screenshot_interval_safe()", methods["_bw_success_soul"])
        self.assertIn("_set_screenshot_interval_safe()", methods["_bw_success_activity"])
        self.assertIn("_set_screenshot_interval_safe()", methods["_bw_failure_default"])
        bw_src = methods["battle_wait_with_strategy"]
        self.assertIn("finally:", bw_src)
        self.assertIn("self._set_screenshot_interval_safe()", bw_src)


class TestDailyMaintenance(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_d = role_store.D
        role_maintenance.reset_maintenance_cache()
        role_store.reset_db_init_cache()

    def tearDown(self) -> None:
        role_store.D = self._orig_d
        role_maintenance.reset_maintenance_cache()
        role_store.reset_db_init_cache()

    def test_backup_rotation_pruning_and_once_per_day_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rot_dir = root / "rotation"
            log_dir = root / "log"
            diag_dir = rot_dir / "diagnostics"
            backup_dir = rot_dir / "backups"
            log_dir.mkdir(parents=True)
            (log_dir / "old_nested").mkdir(parents=True)
            (diag_dir / "old_case").mkdir(parents=True)

            role_store.D = rot_dir
            with role_store.database() as db:
                db.execute("REPLACE INTO meta VALUES('sample_key', 'sample_val')")

            now_dt = datetime(2027, 1, 15, 4, 0, 0, tzinfo=TZ)
            now_ts = now_dt.timestamp()

            # Pre-seed 8 older backups -> after adding 2027-01-15, oldest 2 should be pruned (keep 7)
            backup_dir.mkdir(parents=True, exist_ok=True)
            for day in range(7, 15):
                (backup_dir / f"accounts-2027-01-{day:02d}.sqlite").write_bytes(b"old")

            # Logs: one 20-day-old file in nested dir (delete + rmdir), one 3-day-old (keep)
            old_log = log_dir / "old_nested" / "2026-12-20_gui.txt"
            old_log.write_text("stale", encoding="utf-8")
            os.utime(old_log, (now_ts - 20 * 86400, now_ts - 20 * 86400))

            recent_log = log_dir / "2027-01-12_gui.txt"
            recent_log.write_text("fresh", encoding="utf-8")
            os.utime(recent_log, (now_ts - 3 * 86400, now_ts - 3 * 86400))

            # Diagnostics: one 25-day-old (delete + rmdir), one 10-day-old (keep)
            old_diag = diag_dir / "old_case" / "shot.png"
            old_diag.write_bytes(b"png")
            os.utime(old_diag, (now_ts - 25 * 86400, now_ts - 25 * 86400))

            recent_diag = diag_dir / "fresh.json"
            recent_diag.write_text("{}", encoding="utf-8")
            os.utime(recent_diag, (now_ts - 10 * 86400, now_ts - 10 * 86400))

            # First run executes maintenance
            summary = role_maintenance.maybe_run_daily_maintenance(
                now_dt=now_dt,
                log_dir=log_dir,
            )
            self.assertIsNotNone(summary)
            self.assertEqual(summary["day"], "2027-01-15")
            self.assertEqual(summary["backups_pruned"], 2)
            self.assertEqual(summary["logs_pruned"], 1)
            self.assertEqual(summary["diags_pruned"], 1)

            kept_backups = sorted(p.name for p in backup_dir.glob("accounts-*.sqlite"))
            self.assertEqual(len(kept_backups), 7)
            self.assertEqual(kept_backups[-1], "accounts-2027-01-15.sqlite")
            self.assertEqual(kept_backups[0], "accounts-2027-01-09.sqlite")

            # Verify hot SQLite backup contains actual committed data
            con = sqlite3.connect(str(backup_dir / "accounts-2027-01-15.sqlite"))
            try:
                val = con.execute("SELECT v FROM meta WHERE k='sample_key'").fetchone()[0]
                self.assertEqual(val, "sample_val")
            finally:
                con.close()

            self.assertFalse(old_log.exists())
            self.assertFalse((log_dir / "old_nested").exists())
            self.assertTrue(recent_log.exists())
            self.assertFalse(old_diag.exists())
            self.assertFalse((diag_dir / "old_case").exists())
            self.assertTrue(recent_diag.exists())

            # Second run same day -> skipped via memory cache
            self.assertIsNone(
                role_maintenance.maybe_run_daily_maintenance(now_dt=now_dt, log_dir=log_dir)
            )
            # Even after cache reset -> skipped via SQLite meta['last_maintenance_day']
            role_maintenance.reset_maintenance_cache()
            self.assertIsNone(
                role_maintenance.maybe_run_daily_maintenance(now_dt=now_dt, log_dir=log_dir)
            )

            # Next day -> runs again
            next_dt = datetime(2027, 1, 16, 4, 0, 0, tzinfo=TZ)
            summary2 = role_maintenance.maybe_run_daily_maintenance(
                now_dt=next_dt,
                log_dir=log_dir,
            )
            self.assertIsNotNone(summary2)
            self.assertEqual(summary2["day"], "2027-01-16")
            self.assertEqual(len(list(backup_dir.glob("accounts-*.sqlite"))), 7)

    def test_prune_old_files_enforces_48h_safety_floor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fresh = root / "just_now.txt"
            fresh.write_text("keep", encoding="utf-8")
            now_ts = datetime(2027, 1, 15, 12, 0, 0, tzinfo=TZ).timestamp()
            os.utime(fresh, (now_ts - 3600, now_ts - 3600))
            deleted = role_maintenance.prune_old_files(root, keep_days=1, now_ts=now_ts)
            self.assertEqual(deleted, 0)
            self.assertTrue(fresh.exists())


class TestWorkbenchPreloadAndVersioning(unittest.TestCase):
    def test_modulepreload_targets_exist_and_avoid_double_fetch(self) -> None:
        html = (ROOT / "workbench" / "index.html").read_text(encoding="utf-8")
        preloads = re.findall(r'<link\s+rel="modulepreload"\s+href="([^"]+)"', html)
        self.assertGreaterEqual(len(preloads), 10)

        main_script = re.search(r'<script\s+type="module"\s+src="([^"]+)"', html)
        self.assertIsNotNone(main_script)
        main_src = main_script.group(1)
        self.assertIn(main_src, preloads)

        for href in preloads:
            clean = href.split("?", 1)[0]
            self.assertTrue(clean.startswith("./js/"), f"Unexpected preload path: {href}")
            disk_path = ROOT / "workbench" / clean[2:]
            self.assertTrue(disk_path.is_file(), f"Missing modulepreload file: {disk_path}")
            if clean != "./js/main.js":
                self.assertNotIn("?", href, f"Sub-module preload must not add ?v= query: {href}")

    def test_stamp_workbench_assets_only_bumps_entry_assets(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "stamp_workbench_assets",
            str(ROOT / "scripts" / "stamp_workbench_assets.py"),
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        html = (ROOT / "workbench" / "index.html").read_text(encoding="utf-8")
        stamped, count = mod.stamp_html(html, "abc12345")
        # 6 CSS + theme-boot.js + modulepreload main.js + script main.js = 9
        self.assertEqual(count, 9)
        self.assertIn('./css/tokens.css?v=abc12345"', stamped)
        self.assertIn('./js/theme-boot.js?v=abc12345"', stamped)
        self.assertIn('<link rel="modulepreload" href="./js/main.js?v=abc12345" />', stamped)
        self.assertIn('<script type="module" src="./js/main.js?v=abc12345"></script>', stamped)
        self.assertIn('<link rel="modulepreload" href="./js/state/store.js" />', stamped)


if __name__ == "__main__":
    unittest.main()
