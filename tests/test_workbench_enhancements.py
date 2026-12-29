"""Unit tests for Kekkai rule summary tags, cross-role config copy, and log pruning."""

import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT if os.path.isdir(os.path.join(ROOT, "src")) else ROOT
HTML_PATH = (
    os.path.join(ROOT, "workbench", "index.html")
    if os.path.isfile(os.path.join(ROOT, "workbench", "index.html"))
    else os.path.join(ROOT, "ops-workbench", "index.html")
)


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _load_role_profiles(cfg_dir: Path):
    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError)
    stub_mod("module", __path__=[os.path.join(SRC, "module")])
    stub_mod("module.config", __path__=[])
    stub_mod(
        "module.config.utils",
        read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
        write_file=lambda p, d: Path(p).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8"),
    )
    stub_mod(
        "module.role_store",
        D=cfg_dir,
        database=lambda: None,
    )
    stub_mod("module.role_displacement", cooling=lambda: {})

    spec = importlib.util.spec_from_file_location("module.role_profiles", os.path.join(SRC, "module", "role_profiles.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["module.role_profiles"] = mod
    spec.loader.exec_module(mod)
    mod.CONFIG = cfg_dir
    return mod


def _load_dispatcher_mod(db_fn=None, cooling_fn=None):
    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError)
    stub_mod("module", __path__=[os.path.join(SRC, "module")])
    stub_mod("module.config", __path__=[])
    stub_mod("module.config.config", Config=object)
    stub_mod("module.config.anti_ban", AntiBanGuard=object)
    stub_mod("module.logger", logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None, exception=lambda *a, **k: None), set_file_logger=lambda *a: None)
    stub_mod("module.exception", FosterPreflightUnclear=Exception, GamePageUnknownError=Exception, GameStuckError=Exception, GameTooManyClickError=Exception, TaskEnd=Exception)
    stub_mod("module.role_store", database=db_fn or (lambda: None), device_lock=lambda **k: _DummyLock(), verified=lambda *a, **k: None, D=Path("/tmp"))
    stub_mod("module.role_profiles", D=Path("/tmp"))
    stub_mod("module.role_board", add=lambda *a, **k: None, record=lambda *a, **k: None, reason=lambda e: str(e))
    stub_mod("module.role_displacement", EntryUnavailable=Exception, cooling=cooling_fn or (lambda: {}), service_pause=lambda: None)
    stub_mod("module.role_handoff", HandoffUnavailable=Exception, prepare_switch_surface=lambda *a, **k: None, return_from_known_page=lambda *a, **k: False)
    stub_mod("module.role_vision", FrameUnavailable=Exception, RotationError=Exception, AuthExpiredError=Exception)
    stub_mod("tasks", __path__=[])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=object)
    stub_mod("tasks.GameUi.page", page_main=object())

    spec = importlib.util.spec_from_file_location("module.role_dispatcher", os.path.join(SRC, "module", "role_dispatcher.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["module.role_dispatcher"] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_prune_fn():
    return _load_dispatcher_mod().prune_old_logs


class TestWorkbenchEnhancements(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")) or k == "filelock":
                sys.modules.pop(k, None)

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_kekkai_rule_summaries_and_read_rule_tags(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rp = _load_role_profiles(cfg_dir)
            pid = "r" + "a" * 24
            data = {
                "kekkai_activation": {
                    "scheduler": {"enable": True},
                    "activation_config": {
                        "card_type": "taiko_then_fish",
                        "taiko_star_rule": "6_then_5",
                        "taiko_order": "lowest",
                        "fish_star_rule": "6_only",
                        "fish_order": "highest",
                    },
                },
                "kekkai_utilize": {
                    "scheduler": {"enable": True},
                    "utilize_config": {
                        "utilize_rule": "taiko_first",
                        "select_friend_list": "same_then_cross",
                        "shikigami_class": "MATERIAL",
                    },
                },
            }
            (cfg_dir / f"{pid}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tags = rp.read_rule_tags(pid)
            self.assertEqual(
                tags,
                [
                    "挂卡: 太鼓(先6后5·低)→斗鱼(仅6★·高)",
                    "蹭卡: 优先太鼓 · 先同后跨 · 素材",
                ],
            )

            # Disabled tasks do not clutter home tags, but read_kekkai_summaries still returns them
            data["kekkai_activation"]["scheduler"]["enable"] = False
            (cfg_dir / f"{pid}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            # Bump mtime to bust cache deterministically
            os.utime(cfg_dir / f"{pid}.json", (time.time() + 10, time.time() + 10))
            self.assertEqual(rp.read_rule_tags(pid), ["蹭卡: 优先太鼓 · 先同后跨 · 素材"])
            sums = rp.read_kekkai_summaries(pid)
            self.assertEqual(sums["KekkaiActivation"], (False, "太鼓(先6后5·低)→斗鱼(仅6★·高)"))

    def test_copy_task_groups_never_touches_scheduler(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rp = _load_role_profiles(cfg_dir)
            dst_pid = "r" + "b" * 24
            original = {
                "kekkai_activation": {
                    "scheduler": {"enable": False, "next_run": "2026-12-10 08:00:00", "priority": 2},
                    "activation_config": {"card_type": "太鼓", "taiko_star_rule": "6_only"},
                }
            }
            (cfg_dir / f"{dst_pid}.json").write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

            ok = rp.copy_task_groups(
                dst_pid,
                "kekkai_activation",
                {
                    "scheduler": {"enable": True, "next_run": "2026-12-09 00:00:00"},  # MUST be ignored!
                    "activation_config": {
                        "card_type": "taiko_then_fish",
                        "taiko_star_rule": "5_only",
                        "fish_star_rule": "6_only",
                    },
                },
            )
            self.assertTrue(ok)
            updated = json.loads((cfg_dir / f"{dst_pid}.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["kekkai_activation"]["scheduler"], original["kekkai_activation"]["scheduler"])
            self.assertEqual(updated["kekkai_activation"]["activation_config"]["card_type"], "taiko_then_fish")
            self.assertEqual(updated["kekkai_activation"]["activation_config"]["taiko_star_rule"], "5_only")

    def test_prune_old_logs_removes_only_expired_txt_and_png(self):
        prune = _load_prune_fn()
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ss = base / "screenshots"
            ss.mkdir()
            old_txt = base / "2026-10-01_role.txt"
            new_txt = base / "2026-12-08_role.txt"
            keep_other = base / "keep.json"
            old_png = ss / "delegation-stuck-old.png"
            new_png = ss / "delegation-stuck-new.png"
            for f in (old_txt, new_txt, keep_other, old_png, new_png):
                f.write_text("x", encoding="utf-8")
            old_ts = time.time() - 45 * 86400
            for f in (old_txt, keep_other, old_png):
                os.utime(f, (old_ts, old_ts))

            res = prune(base, keep_days=30)
            self.assertEqual(res, {"logs": 1, "screenshots": 1})
            self.assertFalse(old_txt.exists())
            self.assertFalse(old_png.exists())
            self.assertTrue(new_txt.exists())
            self.assertTrue(new_png.exists())
            self.assertTrue(keep_other.exists())

    def test_extended_task_rule_summaries_while_home_tags_stay_kekkai_only(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rp = _load_role_profiles(cfg_dir)
            pid = "r" + "d" * 24
            data = {
                "kekkai_utilize": {
                    "scheduler": {"enable": True},
                    "utilize_config": {"utilize_rule": "default", "select_friend_list": "same_server", "shikigami_class": "N"},
                },
                "area_boss": {
                    "scheduler": {"enable": True},
                    "boss": {"reward_floor": "普通-1级", "boss_number": 3, "use_collect": True, "boss_reward": True},
                },
                "delegation": {
                    "scheduler": {"enable": True},
                    "delegation_config": {
                        "miyoshino_painting": True,
                        "bird_feather": True,
                        "find_earring": True,
                        "cat_boss": True,
                        "strange_trace": False,
                    },
                },
                "demon_encounter": {
                    "scheduler": {"enable": True},
                    "best_demon_boss_config": {"best_demon_shinkirou_select": True},
                    "box_buy_config": {"box_buy_sushi": True, "box_buy_amulet": True},
                    "demon_soul_config": {"enable": True},
                },
                "hunt": {
                    "scheduler": {"enable": False},
                    "hunt_time": {"kirin_time": "19:00:00", "netherworld_time": "19:05:00"},
                },
            }
            (cfg_dir / f"{pid}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            sums = rp.read_task_summaries(pid)
            self.assertEqual(sums["AreaBoss"], (True, "普通-1级 · 3只 · 优先收藏 · 领奖励"))
            self.assertEqual(sums["Delegation"], (True, "弥助的画 / 鸟之羽 / 寻找耳环 等4项"))
            self.assertEqual(sums["DemonEncounter"], (True, "极逢魔 · 买体力 · 买蓝票 · 换御魂"))
            self.assertEqual(sums["Hunt"], (False, "麒麟 19:00 · 阴界 19:05"))
            # Home role cards remain Kekkai-only to avoid card clutter
            self.assertEqual(rp.read_rule_tags(pid), ["蹭卡: 优先斗鱼 · 同区 · N"])

    def test_can_fast_relay_in_yard_invariants_and_db_pruning(self):
        import contextlib
        import sqlite3
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "accounts.sqlite"
            init_conn = sqlite3.connect(db_path)
            init_conn.executescript(
                """
                CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE schedule_events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL, task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE history(task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT);
                """
            )
            init_conn.commit()
            init_conn.close()

            @contextlib.contextmanager
            def fake_db():
                c = sqlite3.connect(db_path)
                c.row_factory = sqlite3.Row
                try:
                    with c:
                        yield c
                finally:
                    c.close()

            cooled = {}
            disp = _load_dispatcher_mod(db_fn=fake_db, cooling_fn=lambda: cooled)
            pid = "r" + "e" * 24
            row = {"id": pid, "account": "acc1", "name": "角色甲", "recognized_name": "角色甲", "uid": "12345678"}

            with fake_db() as db:
                db.execute("INSERT INTO meta VALUES('emulator_login_account', 'acc1')")
                db.execute(
                    "INSERT INTO schedule_events(at, pid, task, phase, level, detail) VALUES(?, ?, 'AreaBoss', '结束', '信息', '完成')",
                    (1000, pid),
                )
                # Current job's own preparation events should NOT block fast relay
                db.execute(
                    "INSERT INTO schedule_events(at, pid, task, phase, level, detail) VALUES(?, ?, 'Delegation', '准备', '信息', '已领取')",
                    (1120, pid),
                )

            self.assertTrue(disp._can_fast_relay_in_yard(pid, row, "yard", now=1300))
            # > 10 minutes -> must fall back to profile verification
            self.assertFalse(disp._can_fast_relay_in_yard(pid, row, "yard", now=1601))
            # Page is profile (not yard) -> false
            self.assertFalse(disp._can_fast_relay_in_yard(pid, row, "profile", now=1300))
            # Missing uid -> false
            self.assertFalse(disp._can_fast_relay_in_yard(pid, {**row, "uid": ""}, "yard", now=1300))
            # Account in cooldown -> false
            cooled["acc1"] = 9999
            self.assertFalse(disp._can_fast_relay_in_yard(pid, row, "yard", now=1300))
            cooled.clear()

            # Intervening event from another role or idle logout -> false
            with fake_db() as db:
                db.execute(
                    "INSERT INTO schedule_events(at, pid, task, phase, level, detail) VALUES(?, ?, '空闲退出', '准备', '信息', '退出')",
                    (1250, pid),
                )
            self.assertFalse(disp._can_fast_relay_in_yard(pid, row, "yard", now=1300))

            # Test DB pruning & stray CLI log pruning
            now_utc = datetime.now(timezone.utc)
            old_stamp = (now_utc - timedelta(days=45)).strftime("%Y-%m-%d %H:%M:%S")
            new_stamp = now_utc.strftime("%Y-%m-%d %H:%M:%S")
            with fake_db() as db:
                db.execute("INSERT INTO history VALUES('AreaBoss','d1','acc1','z1','完成',?)", (old_stamp,))
                db.execute("INSERT INTO history VALUES('AreaBoss','d2','acc1','z1','待核对',?)", (old_stamp,))
                db.execute("INSERT INTO history VALUES('AreaBoss','d3','acc1','z1','完成',?)", (new_stamp,))
                db.execute("INSERT INTO meta VALUES('daily_checkin_done:r1', '2026-01-01')")
                db.execute(
                    "INSERT INTO meta VALUES('daily_checkin_done:r2', ?)",
                    ((now_utc + timedelta(hours=8)).strftime("%Y-%m-%d"),),
                )
            pruned_db = disp.prune_old_db_records(keep_days=30)
            self.assertEqual(pruned_db, {"history": 1, "checkin_meta": 1})
            with fake_db() as db:
                rem = [r["due"] for r in db.execute("SELECT due FROM history ORDER BY due").fetchall()]
                self.assertEqual(rem, ["d2", "d3"])

            log_dir = Path(td) / "logs"
            log_dir.mkdir()
            stray = log_dir / "2026-12-10_-.txt"
            normal_2d = log_dir / "2026-12-10_role.txt"
            for f in (stray, normal_2d):
                f.write_text("x", encoding="utf-8")
                ts_2d = time.time() - 2 * 86400
                os.utime(f, (ts_2d, ts_2d))
            self.assertEqual(disp.prune_old_logs(log_dir, keep_days=30), {"logs": 1, "screenshots": 0})
            self.assertFalse(stray.exists())
            self.assertTrue(normal_2d.exists())

    def test_workbench_html_contains_copy_sheet_rule_tags_and_box_buy_amulet(self):
        from tests._workbench_assets import read_workbench_bundle

        if not os.path.isfile(HTML_PATH):
            self.skipTest("ops-workbench HTML is served by Caddy on host, not mounted inside engine container")
        html = read_workbench_bundle()
        for token in (
            "copySheet",
            "rvCopyToRoles",
            "copy_to",
            "rv-t-rule",
            "box_buy_amulet",
            "oas-i18n-zh-v10",
            "openShotGallery",
            "data-open-shot-gallery",
            "Dokan_R1_VoteBefore",
            "organizeTaskGroups",
            "partitionCatalogAllView",
            "data-rv-group-toggle",
            "data-rv-fold-toggle",
            "rvMoreCatsTog",
            "logSheetHist",
            "parseRecentLogPayload",
            "data-rv-run-now",
            "digestCard",
            "buildDigestView",
            "data-digest-toggle",
        ):
            self.assertIn(token, html)
        for hidden_token in ("role-tags", "panel.html", "rvLegacy", "原版面板"):
            self.assertNotIn(hidden_token, html)


if __name__ == "__main__":
    unittest.main()
