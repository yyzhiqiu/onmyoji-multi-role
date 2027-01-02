"""Unit and contract tests for R3: Kekkai inventory/synthesis/cross-role priority + task upgrades."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import datetime
import enum
import functools
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import types
import unittest

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path, repo_path


def _stub_mod(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


def _logger_stub() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        hr=lambda *a, **k: None,
    )


class _MemStore:
    """In-memory SQLite store matching module.role_store.database() context manager."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")

    @contextmanager
    def database(self):
        yield self.conn


class TestR3KekkaiInventoryAndProtection(unittest.TestCase):
    def test_high_star_protection_and_low_stock_evaluation(self):
        with isolated_modules():
            inv = load_module_from_path(
                "tasks.KekkaiActivation.inventory",
                repo_path("tasks", "KekkaiActivation", "inventory.py"),
            )
            self.assertTrue(inv.is_protected_card(inv.CardEntry("太鼓", 6, 8)))
            self.assertTrue(inv.is_protected_card(inv.CardEntry("太鼓", 5, 6)))
            self.assertTrue(inv.is_protected_card(inv.CardEntry("斗鱼", 5, 14)))
            self.assertTrue(inv.is_protected_card(inv.CardEntry("斗鱼", 6, 18)))
            self.assertFalse(inv.is_protected_card(inv.CardEntry("太鼓", 4, 5)))
            self.assertFalse(inv.is_protected_card(inv.CardEntry("斗鱼", 4, 10)))
            self.assertFalse(inv.is_protected_card(inv.CardEntry("太阴", 5, 0)))
            self.assertTrue(inv.is_protected_card(inv.CardEntry("太阴", 5, 0), protect_moon_high_star=True))

            # Low stock warning checks
            alert_low = inv.evaluate_inventory_alert(
                [inv.CardEntry("太鼓", 6, 8, count=1), inv.CardEntry("太阴", 4, 0, count=5)],
                min_reserve=2,
            )
            self.assertTrue(alert_low["low_stock"])
            self.assertEqual(alert_low["high_star_taiko"], 1)
            self.assertEqual(alert_low["high_star_fish"], 0)
            self.assertIn("库存不足", alert_low["message"])

            alert_ok = inv.evaluate_inventory_alert(
                [inv.CardEntry("太鼓", 6, 8, count=1), inv.CardEntry("斗鱼", 5, 14, count=2)],
                min_reserve=2,
            )
            self.assertFalse(alert_ok["low_stock"])
            self.assertEqual(alert_ok["high_star_total"], 3)
            self.assertEqual(alert_ok["message"], "")

    def test_synthesis_recommendations_never_consume_protected_cards(self):
        with isolated_modules():
            inv = load_module_from_path(
                "tasks.KekkaiActivation.inventory",
                repo_path("tasks", "KekkaiActivation", "inventory.py"),
            )
            cards = [
                inv.CardEntry("太鼓", 6, 9, count=2),
                inv.CardEntry("太鼓", 5, 7, count=2),
                inv.CardEntry("斗鱼", 6, 18, count=1),
                inv.CardEntry("斗鱼", 5, 14, count=1),
                inv.CardEntry("太阴", 4, 0, count=2),
                inv.CardEntry("太阴", 2, 0, count=4),
                inv.CardEntry("太阴", 1, 0, count=4),
            ]
            recs = inv.recommend_card_synthesis(cards, target_preference="taiko")
            self.assertGreaterEqual(len(recs), 2)
            self.assertEqual(recs[0]["strategy"], "变异升档合成")
            for rec in recs:
                self.assertEqual(len(rec["batch"]), 3)
                for item in rec["batch"]:
                    self.assertFalse(inv.is_protected_card(item))
                    self.assertNotIn((item["card_type"], item["star"]), {("太鼓", 6), ("太鼓", 5), ("斗鱼", 6), ("斗鱼", 5)})

    def test_planner_demount_protection_and_script_persistence(self):
        with isolated_modules():
            pl = load_module_from_path(
                "tasks.KekkaiActivation.planner",
                repo_path("tasks", "KekkaiActivation", "planner.py"),
            )
            self.assertTrue(pl.is_high_star_demount_protected(6, "太鼓"))
            self.assertTrue(pl.is_high_star_demount_protected(5, "斗鱼"))
            self.assertFalse(pl.is_high_star_demount_protected(4, "太鼓"))
            self.assertTrue(pl.is_high_star_demount_protected(None, "太鼓"))
            self.assertEqual(
                pl.parse_active_card_detail("太鼓17小时式神经验+2000/h勾玉+7/h"),
                {"card_type": "太鼓", "star": 5, "hourly_rate": 7},
            )
            self.assertEqual(
                pl.parse_active_card_detail("斗鱼26小时式神经验+2400/h体力每小时+18"),
                {"card_type": "斗鱼", "star": 6, "hourly_rate": 18},
            )
            self.assertEqual(
                pl.parse_active_card_detail("斗鱼18小时式神经验+2000/h体カ每小时：+14"),
                {"card_type": "斗鱼", "star": 5, "hourly_rate": 14},
            )

        class _ShikigamiClass(enum.Enum):
            N = "N"

        class _FakeBaseModel:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        store = _MemStore()
        self.addCleanup(store.conn.close)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            stubs = {
                "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
                "pydantic": _stub_mod("pydantic", BaseModel=_FakeBaseModel, Field=lambda *a, **k: k.get("default")),
                "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
                "module.base": _stub_mod("module.base", __path__=[]),
                "module.base.timer": _stub_mod("module.base.timer", Timer=object),
                "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
                "module.atom": _stub_mod("module.atom", __path__=[]),
                "module.atom.click": _stub_mod("module.atom.click", RuleClick=object),
                "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
                "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=lambda x: x),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.exception": _stub_mod("module.exception", TaskEnd=type("TaskEnd", (Exception,), {}), GameStuckError=RuntimeError),
                "module.role_profiles": _stub_mod("module.role_profiles", D=str(tmp_path)),
                "module.role_store": _stub_mod("module.role_store", database=store.database),
                "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
                "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
                "tasks.Component.config_scheduler": _stub_mod("tasks.Component.config_scheduler", Scheduler=_FakeBaseModel),
                "tasks.Component.config_base": _stub_mod("tasks.Component.config_base", ConfigBase=_FakeBaseModel, TimeDelta=datetime.timedelta),
                "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
                "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass),
                "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
                "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_guild=object(), page_own_realm=object()),
                "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[]),
                "tasks.KekkaiUtilize.script_task": _stub_mod("tasks.KekkaiUtilize.script_task", ScriptTask=type("KU", (), {})),
                "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object),
                "tasks.KekkaiActivation": _stub_mod("tasks.KekkaiActivation", __path__=[str(repo_path("tasks", "KekkaiActivation"))]),
                "tasks.KekkaiActivation.assets": _stub_mod("tasks.KekkaiActivation.assets", KekkaiActivationAssets=type("A", (), {})),
                "tasks.KekkaiActivation.utils": _stub_mod("tasks.KekkaiActivation.utils", parse_hourly_rate=lambda *a: 8),
            }
            with isolated_modules(stubs):
                cfg_mod = load_module_from_path("tasks.KekkaiActivation.config", repo_path("tasks", "KekkaiActivation", "config.py"))
                ka_mod = load_module_from_path("tasks.KekkaiActivation.script_task", repo_path("tasks", "KekkaiActivation", "script_task.py"))
                task = ka_mod.ScriptTask.__new__(ka_mod.ScriptTask)
                acfg = cfg_mod.ActivationConfig(card_type=cfg_mod.CardType.TAIKO)
                task.config = types.SimpleNamespace(
                    config_name="r000000000000000000000001",
                    kekkai_activation=types.SimpleNamespace(activation_config=acfg),
                )
                task._observed_screen_cards = {
                    ("太鼓", 6, 8, 1): {"card_type": "太鼓", "star": 6, "hourly_rate": 8, "count": 1},
                }
                task._last_selected_card = {"card_type": "太鼓", "star": 6, "hourly_rate": 8}
                task.O_CARD_ALL_TIME = types.SimpleNamespace(ocr_duration=lambda im: datetime.timedelta(hours=26))
                task.device = types.SimpleNamespace(image="frame")
                task.screenshot = lambda: None
                next_calls = []
                task.set_next_run = lambda name, **kw: next_calls.append((name, kw))

                task.schedule_active_card(newly_activated=True)
                self.assertEqual(len(next_calls), 1)
                self.assertEqual(next_calls[0][1]["server"], False)

                jsonl_path = tmp_path / "kekkai_records.jsonl"
                self.assertTrue(jsonl_path.exists())
                lines = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertEqual(lines[0]["pid"], "r000000000000000000000001")
                self.assertEqual(lines[0]["kind"], "activation")
                self.assertTrue(lines[0]["low_stock"])

                row = store.conn.execute("SELECT v FROM meta WHERE k='kekkai_inventory:r000000000000000000000001'").fetchone()
                self.assertIsNotNone(row)
                meta_obj = json.loads(row[0])
                self.assertEqual(meta_obj["high_star_taiko"], 1)
                self.assertEqual(meta_obj["active_card"]["star"], 6)

    def test_fast_path_and_partial_scan_never_raise_false_low_stock(self):
        with isolated_modules():
            inv = load_module_from_path(
                "tasks.KekkaiActivation.inventory",
                repo_path("tasks", "KekkaiActivation", "inventory.py"),
            )

            # 1) Fast-path already-active card (never opened card list): never 0/0 low_stock
            snap_fast = inv.build_inventory_snapshot(
                pid="r000000000000000000000001",
                date_str="2027-01-02",
                at_str="2027-01-02 21:54:28",
                card_type="太鼓",
                cards=[],
                active_card={"card_type": "", "star": 0, "status": "active", "newly_activated": False, "remaining_seconds": 9420},
                inventory_scanned=False,
                scan_complete=False,
                previous_snapshot={
                    "kind": "activation",
                    "inventory_scanned": False,
                    "high_star_taiko": 0,
                    "high_star_fish": 0,
                    "low_stock": True,
                    "cards": [],
                },
            )
            self.assertFalse(snap_fast["low_stock"])
            self.assertFalse(snap_fast["inventory_scanned"])
            self.assertIsNone(snap_fast["high_star_taiko"])
            self.assertIsNone(snap_fast["high_star_fish"])
            self.assertEqual(snap_fast["alert_message"], "")

            # 2) Fast-path preserves previous valid card identity & real scanned stock
            prev_valid = inv.build_inventory_snapshot(
                pid="r000000000000000000000002",
                date_str="2027-01-02",
                at_str="2027-01-02 19:15:03",
                card_type="太鼓",
                cards=[inv.CardEntry("太鼓", 6, 9, count=4), inv.CardEntry("太鼓", 5, 8, count=2)],
                active_card={"card_type": "太鼓", "star": 5, "hourly_rate": 8, "status": "active", "newly_activated": True, "remaining_seconds": 75595},
                inventory_scanned=True,
                scan_complete=False,
                scanned_types=["太鼓"],
            )
            self.assertEqual(prev_valid["high_star_taiko"], 6)
            self.assertIsNone(prev_valid["high_star_fish"])
            self.assertFalse(prev_valid["low_stock"])

            snap_followup = inv.build_inventory_snapshot(
                pid="r000000000000000000000002",
                date_str="2027-01-02",
                at_str="2027-01-02 22:15:03",
                card_type="太鼓",
                cards=[],
                active_card={"card_type": "", "star": 0, "hourly_rate": 0, "status": "active", "newly_activated": False, "remaining_seconds": 64795},
                inventory_scanned=False,
                scan_complete=False,
                previous_snapshot=prev_valid,
            )
            self.assertFalse(snap_followup["low_stock"])
            self.assertEqual(snap_followup["active_card"]["card_type"], "太鼓")
            self.assertEqual(snap_followup["active_card"]["star"], 5)
            self.assertEqual(snap_followup["high_star_taiko"], 6)
            self.assertIsNone(snap_followup["high_star_fish"])

            # 3) Partial scan that stopped early on page 1 must NOT falsely alert low_stock
            snap_partial = inv.build_inventory_snapshot(
                pid="r000000000000000000000003",
                date_str="2027-01-02",
                at_str="2027-01-02 22:20:00",
                card_type="太鼓",
                cards=[inv.CardEntry("太鼓", 6, 9, count=1)],
                inventory_scanned=True,
                scan_complete=False,
                scanned_types=["太鼓"],
            )
            self.assertFalse(snap_partial["low_stock"])
            self.assertEqual(snap_partial["high_star_taiko"], 1)
            self.assertIsNone(snap_partial["high_star_fish"])

            # 4) Complete single-tab scan with < min_reserve DOES alert accurately without fake 斗鱼 0 张
            snap_complete_low = inv.build_inventory_snapshot(
                pid="r000000000000000000000004",
                date_str="2027-01-02",
                at_str="2027-01-02 22:25:00",
                card_type="太鼓",
                cards=[inv.CardEntry("太鼓", 5, 7, count=1)],
                inventory_scanned=True,
                scan_complete=True,
                scanned_types=["太鼓"],
            )
            self.assertTrue(snap_complete_low["low_stock"])
            self.assertEqual(snap_complete_low["high_star_taiko"], 1)
            self.assertIsNone(snap_complete_low["high_star_fish"])
            self.assertIn("高星太鼓库存不足", snap_complete_low["alert_message"])
            self.assertNotIn("斗鱼", snap_complete_low["alert_message"])


class TestR3KekkaiUtilizeCrossRole(unittest.TestCase):
    def test_cross_role_reservation_and_claim_exclusion(self):
        with isolated_modules():
            cr = load_module_from_path(
                "tasks.KekkaiUtilize.cross_role",
                repo_path("tasks", "KekkaiUtilize", "cross_role.py"),
            )
            now_ts = 1_700_000_000.0
            candidates = [
                {"friend_key": "f_top_taiko", "card_type": "太鼓", "hourly_rate": 76},
                {"friend_key": "f_mid_taiko", "card_type": "太鼓", "hourly_rate": 67},
                {"friend_key": "f_top_fish", "card_type": "斗鱼", "hourly_rate": 151},
                {"friend_key": "f_mid_fish", "card_type": "斗鱼", "hourly_rate": 143},
            ]

            # 1) Default (reserve_top_for_priority=False) keeps 100% backwards-compatible top picking
            pol_default = {
                "role_A": cr.UtilizePolicy(pid="role_A", role_priority=1, prefer_rule="taiko_first", reserve_top_for_priority=False),
                "role_B": cr.UtilizePolicy(pid="role_B", role_priority=5, prefer_rule="default", reserve_top_for_priority=False),
            }
            ranked_b_default = cr.rank_cross_role_candidates(
                candidates,
                role_pid="role_B",
                all_policies=pol_default,
                now_ts=now_ts,
                due_timestamps={"role_A": now_ts + 300},
            )
            self.assertEqual(ranked_b_default[0]["friend_key"], "f_top_fish")

            # 2) Opt-in reserve_top_for_priority=True yields top 6★ (76 Taiko / 151 Fish) when role_A is due soon
            pol_reserve = {
                "role_A": cr.UtilizePolicy(pid="role_A", role_priority=1, prefer_rule="taiko_first"),
                "role_B": cr.UtilizePolicy(pid="role_B", role_priority=5, prefer_rule="default", reserve_top_for_priority=True),
            }
            ranked_b_reserved = cr.rank_cross_role_candidates(
                candidates,
                role_pid="role_B",
                all_policies=pol_reserve,
                now_ts=now_ts,
                due_timestamps={"role_A": now_ts + 600},
                reserve_window_minutes=30,
            )
            keys = [c["friend_key"] for c in ranked_b_reserved]
            self.assertNotIn("f_top_taiko", keys)
            self.assertNotIn("f_top_fish", keys)
            self.assertEqual(keys[0], "f_mid_fish")

            # 3) If role_A is NOT due within reserve window, role_B may take top card
            ranked_b_far = cr.rank_cross_role_candidates(
                candidates,
                role_pid="role_B",
                all_policies=pol_reserve,
                now_ts=now_ts,
                due_timestamps={"role_A": now_ts + 4 * 3600},
                reserve_window_minutes=30,
            )
            self.assertEqual(ranked_b_far[0]["friend_key"], "f_top_fish")

            # 4) Active claim blocks same slot for other roles until TTL expires
            claims = {"f_top_fish": {"pid": "role_A", "claimed_at": now_ts - 600}}
            ranked_claimed = cr.rank_cross_role_candidates(
                candidates,
                role_pid="role_B",
                all_policies=pol_default,
                active_claims=claims,
                now_ts=now_ts,
                claim_ttl_seconds=3600.0,
            )
            self.assertNotIn("f_top_fish", [c["friend_key"] for c in ranked_claimed])
            self.assertEqual(ranked_claimed[0]["friend_key"], "f_top_taiko")

    def test_utilize_yield_persistence_lazy_contract(self):
        class _FakeBaseModel:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        class _ShikigamiClass(enum.Enum):
            N = "N"

        store = _MemStore()
        self.addCleanup(store.conn.close)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            stubs = {
                "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
                "pydantic": _stub_mod("pydantic", BaseModel=_FakeBaseModel, Field=lambda *a, **k: k.get("default")),
                "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
                "module.base": _stub_mod("module.base", __path__=[]),
                "module.base.timer": _stub_mod("module.base.timer", Timer=object),
                "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
                "module.atom": _stub_mod("module.atom", __path__=[]),
                "module.atom.image": _stub_mod("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name="x")),
                "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=lambda x: x),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.exception": _stub_mod(
                    "module.exception",
                    FosterPreflightUnclear=RuntimeError,
                    GamePageUnknownError=RuntimeError,
                    GameStuckError=RuntimeError,
                    GameTooManyClickError=RuntimeError,
                    TaskEnd=type("TaskEnd", (Exception,), {}),
                ),
                "module.role_profiles": _stub_mod("module.role_profiles", D=str(tmp_path), available=lambda: []),
                "module.role_store": _stub_mod("module.role_store", database=store.database),
                "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
                "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
                "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None})),
                "tasks.GameUi.default_pages": _stub_mod("tasks.GameUi.default_pages", friend_foster_list=object()),
                "tasks.GameUi.page": _stub_mod(
                    "tasks.GameUi.page",
                    page_main=object(), page_guild=object(), page_own_growth=object(),
                    page_own_realm=object(), page_friend_realm=object(), page_friend_growth=object(),
                ),
                "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
                "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass),
                "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
                "tasks.Component.config_scheduler": _stub_mod("tasks.Component.config_scheduler", Scheduler=_FakeBaseModel),
                "tasks.Component.config_base": _stub_mod("tasks.Component.config_base", ConfigBase=_FakeBaseModel, TimeDelta=datetime.timedelta),
                "tasks.Component.ReplaceShikigami": _stub_mod("tasks.Component.ReplaceShikigami", __path__=[]),
                "tasks.Component.ReplaceShikigami.replace_shikigami": _stub_mod("tasks.Component.ReplaceShikigami.replace_shikigami", ReplaceShikigami=type("RS", (), {})),
                "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[str(repo_path("tasks", "KekkaiUtilize"))]),
                "tasks.KekkaiUtilize.assets": _stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("A", (), {})),
                "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a, **k: None),
            }
            with isolated_modules(stubs):
                cfg_mod = load_module_from_path("tasks.KekkaiUtilize.config", repo_path("tasks", "KekkaiUtilize", "config.py"))
                ku_mod = load_module_from_path("tasks.KekkaiUtilize.script_task", repo_path("tasks", "KekkaiUtilize", "script_task.py"))
                task = ku_mod.ScriptTask.__new__(ku_mod.ScriptTask)
                ucfg = cfg_mod.UtilizeConfig(utilize_rule=cfg_mod.UtilizeRule.TAIKO_FIRST)
                task.config = types.SimpleNamespace(
                    config_name="r000000000000000000000002",
                    kekkai_utilize=types.SimpleNamespace(utilize_config=ucfg),
                )
                task.read_foster_countdown = lambda: datetime.timedelta(hours=6)
                task._last_utilized_card = {"card_type": "太鼓", "hourly_rate": 76, "friend_key": "abc123"}
                next_calls = []
                task.set_next_run = lambda **kw: next_calls.append(kw)

                self.assertTrue(task.record_utilize_time(ucfg, newly_placed=True))
                self.assertEqual(next_calls[0]["server"], False)

                jsonl_path = tmp_path / "kekkai_records.jsonl"
                self.assertTrue(jsonl_path.exists())
                rec = json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(rec["kind"], "utilize")
                self.assertEqual(rec["card_type"], "taiko")
                self.assertEqual(rec["star"], 6)
                self.assertEqual(rec["hourly_rate"], 76)
                self.assertEqual(rec["estimated_total"], 456)

                row = store.conn.execute("SELECT v FROM meta WHERE k='kekkai_yield:r000000000000000000000002'").fetchone()
                self.assertIsNotNone(row)
                claims_row = store.conn.execute("SELECT v FROM meta WHERE k='kekkai_cross_claims'").fetchone()
                self.assertIn("abc123", claims_row[0])

                # Routine recheck (newly_placed=False, _last_utilized_card=None) MUST preserve existing card yield
                task._last_utilized_card = None
                task.read_foster_countdown = lambda: datetime.timedelta(hours=3)
                self.assertTrue(task.record_utilize_time(ucfg, newly_placed=False))
                row2 = store.conn.execute("SELECT v FROM meta WHERE k='kekkai_yield:r000000000000000000000002'").fetchone()
                preserved = json.loads(row2[0])
                self.assertEqual(preserved["card_type"], "taiko")
                self.assertEqual(preserved["hourly_rate"], 76)
                self.assertEqual(preserved["remaining_hours"], 3.0)

                # Unclaimed 4★ card must NOT be falsely rejected when another role holds a claim on a different friend
                task_other = ku_mod.ScriptTask.__new__(ku_mod.ScriptTask)
                task_other.config = types.SimpleNamespace(
                    config_name="r000000000000000000000003",
                    kekkai_utilize=types.SimpleNamespace(utilize_config=ucfg),
                )
                self.assertTrue(task_other._cross_role_allows_candidate("太鼓", 45, "different_friend"))
                self.assertFalse(task_other._cross_role_allows_candidate("太鼓", 76, "abc123"))

    def test_cross_role_allows_candidate_respects_due_timestamps_and_disabled_tasks(self):
        from zoneinfo import ZoneInfo

        class _FakeBaseModel:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        class _ShikigamiClass(enum.Enum):
            N = "N"

        store = _MemStore()
        self.addCleanup(store.conn.close)
        pid_hi = "r000000000000000000000001"
        pid_lo = "r000000000000000000000002"

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir(parents=True, exist_ok=True)
            now_utc = 1_800_000_000.0
            sh_tz = ZoneInfo("Asia/Shanghai")

            def _write_role_cfg(pid: str, *, enabled: bool, offset_sec: float, priority: int, reserve: bool):
                next_dt = datetime.datetime.fromtimestamp(now_utc + offset_sec, tz=sh_tz).replace(tzinfo=None)
                payload = {
                    "kekkai_utilize": {
                        "scheduler": {"enable": enabled, "next_run": next_dt.isoformat(sep=" ")},
                        "utilize_config": {
                            "role_priority": priority,
                            "utilize_rule": "default",
                            "reserve_top_for_priority": reserve,
                            "reserve_window_minutes": 30,
                        },
                    }
                }
                (cfg_dir / f"{pid}.json").write_text(json.dumps(payload), encoding="utf-8")

            stubs = {
                "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
                "pydantic": _stub_mod("pydantic", BaseModel=_FakeBaseModel, Field=lambda *a, **k: k.get("default")),
                "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
                "module.base": _stub_mod("module.base", __path__=[]),
                "module.base.timer": _stub_mod("module.base.timer", Timer=object),
                "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
                "module.atom": _stub_mod("module.atom", __path__=[]),
                "module.atom.image": _stub_mod("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name="x")),
                "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=lambda x: x),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.exception": _stub_mod(
                    "module.exception",
                    FosterPreflightUnclear=RuntimeError,
                    GamePageUnknownError=RuntimeError,
                    GameStuckError=RuntimeError,
                    GameTooManyClickError=RuntimeError,
                    TaskEnd=type("TaskEnd", (Exception,), {}),
                ),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    D=str(rot_dir),
                    CONFIG=cfg_dir,
                    available=lambda: [{"id": pid_hi, "enabled": 1}, {"id": pid_lo, "enabled": 1}],
                ),
                "module.role_store": _stub_mod("module.role_store", database=store.database),
                "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
                "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
                "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None})),
                "tasks.GameUi.default_pages": _stub_mod("tasks.GameUi.default_pages", friend_foster_list=object()),
                "tasks.GameUi.page": _stub_mod(
                    "tasks.GameUi.page",
                    page_main=object(), page_guild=object(), page_own_growth=object(),
                    page_own_realm=object(), page_friend_realm=object(), page_friend_growth=object(),
                ),
                "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
                "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass),
                "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
                "tasks.Component.config_scheduler": _stub_mod("tasks.Component.config_scheduler", Scheduler=_FakeBaseModel),
                "tasks.Component.config_base": _stub_mod("tasks.Component.config_base", ConfigBase=_FakeBaseModel, TimeDelta=datetime.timedelta),
                "tasks.Component.ReplaceShikigami": _stub_mod("tasks.Component.ReplaceShikigami", __path__=[]),
                "tasks.Component.ReplaceShikigami.replace_shikigami": _stub_mod("tasks.Component.ReplaceShikigami.replace_shikigami", ReplaceShikigami=type("RS", (), {})),
                "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[str(repo_path("tasks", "KekkaiUtilize"))]),
                "tasks.KekkaiUtilize.assets": _stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("A", (), {})),
                "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a, **k: None),
            }
            with isolated_modules(stubs):
                cfg_mod = load_module_from_path("tasks.KekkaiUtilize.config", repo_path("tasks", "KekkaiUtilize", "config.py"))
                ku_mod = load_module_from_path("tasks.KekkaiUtilize.script_task", repo_path("tasks", "KekkaiUtilize", "script_task.py"))
                orig_time = ku_mod.time.time
                ku_mod.time.time = lambda: now_utc
                try:
                    task = ku_mod.ScriptTask.__new__(ku_mod.ScriptTask)
                    ucfg = cfg_mod.UtilizeConfig(
                        utilize_rule=cfg_mod.UtilizeRule.DEFAULT,
                        role_priority=5,
                        reserve_top_for_priority=True,
                        reserve_window_minutes=30,
                    )
                    task.config = types.SimpleNamespace(
                        config_name=pid_lo,
                        kekkai_utilize=types.SimpleNamespace(utilize_config=ucfg),
                    )
                    _write_role_cfg(pid_lo, enabled=True, offset_sec=0, priority=5, reserve=True)

                    # Case 1: Higher-priority role has KekkaiUtilize DISABLED even with imminent next_run -> do NOT reserve
                    _write_role_cfg(pid_hi, enabled=False, offset_sec=300, priority=1, reserve=False)
                    _, _, due_map = task._load_cross_role_context()
                    self.assertNotIn(pid_hi, due_map)
                    self.assertTrue(task._cross_role_allows_candidate("太鼓", 76, "friend_1"))
                    self.assertTrue(task._cross_role_allows_candidate("斗鱼", 151, "friend_2"))

                    # Case 2: Higher-priority role enabled, but scheduled 4 hours away (> 30m window) -> do NOT reserve
                    _write_role_cfg(pid_hi, enabled=True, offset_sec=4 * 3600, priority=1, reserve=False)
                    _, _, due_map = task._load_cross_role_context()
                    self.assertIn(pid_hi, due_map)
                    self.assertTrue(task._cross_role_allows_candidate("太鼓", 76, "friend_1"))
                    self.assertTrue(task._cross_role_allows_candidate("斗鱼", 151, "friend_2"))

                    # Case 3: Higher-priority role enabled AND due in 10 minutes (< 30m window) -> reserve 76/151, allow 67/143
                    _write_role_cfg(pid_hi, enabled=True, offset_sec=600, priority=1, reserve=False)
                    self.assertFalse(task._cross_role_allows_candidate("太鼓", 76, "friend_1"))
                    self.assertFalse(task._cross_role_allows_candidate("斗鱼", 151, "friend_2"))
                    self.assertTrue(task._cross_role_allows_candidate("太鼓", 67, "friend_3"))
                    self.assertTrue(task._cross_role_allows_candidate("斗鱼", 143, "friend_4"))
                finally:
                    ku_mod.time.time = orig_time


class TestR3GameplayModuleUpgrades(unittest.TestCase):
    def test_guild_banquet_planner_fixes_wraparound(self):
        with isolated_modules():
            pl = load_module_from_path("tasks.GuildBanquet.planner", repo_path("tasks", "GuildBanquet", "planner.py"))
            # Wraparound case: day_1=Saturday (5), day_2=Wednesday (2)
            # On Thursday 2027-01-07 10:00 (weekday=3), next should be Saturday 2027-01-09 19:00 (delta=2)
            thu = datetime.datetime(2027, 1, 7, 10, 0, 0)
            nxt, chosen_t, delta = pl.plan_next_banquet_run(
                thu,
                "星期六",
                datetime.time(19, 0),
                "星期三",
                datetime.time(20, 0),
            )
            self.assertEqual(nxt, datetime.datetime(2027, 1, 9, 19, 0))
            self.assertEqual(chosen_t, datetime.time(19, 0))
            self.assertEqual(delta, 2)

            # On Saturday 2027-01-09 20:00 (after 19:00), next should be Wednesday 2027-01-13 20:00 (delta=4)
            sat_late = datetime.datetime(2027, 1, 9, 20, 0, 0)
            nxt2, chosen_t2, delta2 = pl.plan_next_banquet_run(
                sat_late,
                5,
                datetime.time(19, 0),
                2,
                datetime.time(20, 0),
            )
            self.assertEqual(nxt2, datetime.datetime(2027, 1, 13, 20, 0))
            self.assertEqual(chosen_t2, datetime.time(20, 0))
            self.assertEqual(delta2, 4)

            self.assertEqual(pl.compute_banquet_start_time_from_end(datetime.datetime(2027, 1, 9, 19, 15, 20)), datetime.time(19, 0))
            self.assertTrue(pl.is_banquet_window_expired(datetime.datetime(2027, 1, 9, 22, 0)))
            self.assertFalse(pl.is_banquet_window_expired(datetime.datetime(2027, 1, 9, 21, 59)))

    def test_hunt_planner_kirin_and_netherworld_windows(self):
        with isolated_modules():
            pl = load_module_from_path("tasks.Hunt.planner", repo_path("tasks", "Hunt", "planner.py"))
            kt = datetime.time(19, 0)
            nt = datetime.time(17, 0)

            # Thursday (Kirin) at 05:30 -> wait_today 19:00
            thu_early = datetime.datetime(2027, 1, 7, 5, 30)
            res1 = pl.evaluate_hunt_schedule(thu_early, kt, nt)
            self.assertEqual(res1["mode"], "kirin")
            self.assertEqual(res1["action"], "wait_today")
            self.assertEqual(res1["next_target"], datetime.datetime(2027, 1, 7, 19, 0))

            # Thursday at 23:30 -> wait_tomorrow (Friday Netherworld 17:00)
            thu_late = datetime.datetime(2027, 1, 7, 23, 30)
            res2 = pl.evaluate_hunt_schedule(thu_late, kt, nt)
            self.assertTrue(res2["kirin_day"])
            self.assertFalse(res2["tomorrow_kirin_day"])
            self.assertEqual(res2["action"], "wait_tomorrow")
            self.assertEqual(res2["next_target"], datetime.datetime(2027, 1, 8, 17, 0))

            # Sunday at 18:00 -> run Netherworld, tomorrow_target = Monday Kirin 19:00
            sun_ok = datetime.datetime(2027, 1, 10, 18, 0)
            res3 = pl.evaluate_hunt_schedule(sun_ok, kt, nt)
            self.assertEqual(res3["mode"], "netherworld")
            self.assertEqual(res3["action"], "run")
            self.assertEqual(res3["tomorrow_target"], datetime.datetime(2027, 1, 11, 19, 0))

    def test_secret_planner_buff_and_layer_policy(self):
        with isolated_modules():
            pl = load_module_from_path("tasks.Secret.planner", repo_path("tasks", "Secret", "planner.py"))
            p1 = pl.decide_secret_action(1, layer_9=False, layer_10=False, gold_50=True, gold_100=True, first_battle=True)
            self.assertEqual(p1["action"], "battle")
            self.assertEqual(p1["buff_mode"], "open")
            self.assertEqual(p1["buffs"], ["gold_50", "gold_100"])
            self.assertFalse(p1["next_first_battle"])

            p6 = pl.decide_secret_action(6, layer_9=True, layer_10=False, gold_50=True, gold_100=False, first_battle=False)
            self.assertEqual(p6["action"], "battle")
            self.assertEqual(p6["buff_mode"], "close")
            self.assertEqual(p6["buffs"], ["gold_50_close"])

            p9_stop = pl.decide_secret_action(9, layer_9=False, layer_10=False, gold_50=False, gold_100=False, first_battle=False)
            self.assertEqual(p9_stop["action"], "stop")
            self.assertEqual(p9_stop["reason"], "layer_9_disabled")

            p10_go = pl.decide_secret_action(10, layer_9=True, layer_10=True, gold_50=False, gold_100=False, first_battle=False)
            self.assertEqual(p10_go["action"], "battle")
            self.assertTrue(p10_go["stop_after_battle"])

            mon_early = datetime.datetime(2027, 1, 4, 7, 30)
            defer, tgt = pl.is_monday_maintenance_window(mon_early)
            self.assertTrue(defer)
            self.assertEqual(tgt, datetime.datetime(2027, 1, 4, 9, 0))
            self.assertEqual(pl.is_monday_maintenance_window(datetime.datetime(2027, 1, 4, 8, 5)), (False, None))

    def test_true_orochi_and_upgraded_scripts_have_no_unbounded_while_and_use_shanghai_clock(self):
        for rel in (
            "tasks/GuildBanquet/script_task.py",
            "tasks/Hunt/script_task.py",
            "tasks/Secret/script_task.py",
            "tasks/TrueOrochi/script_task.py",
        ):
            src = repo_path(rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel, feature_version=(3, 10))
            for node in ast.walk(tree):
                if isinstance(node, ast.While) and isinstance(node.test, ast.Constant) and node.test.value in (1, True):
                    self.fail(f"Unbounded while loop at {rel}:{node.lineno}")
            self.assertIn("now_naive_shanghai", src, f"{rel} should use now_naive_shanghai")
            self.assertIn("CRITICAL_TASK_EXCEPTIONS", src, f"{rel} should guard CRITICAL_TASK_EXCEPTIONS")

        secret_src = repo_path("tasks", "Secret", "script_task.py").read_text(encoding="utf-8")
        secret_tree = ast.parse(secret_src, filename="tasks/Secret/script_task.py", feature_version=(3, 10))
        print_calls = [
            n.lineno for n in ast.walk(secret_tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
        ]
        self.assertEqual(print_calls, [])

        # Verify TrueOrochi check_times passes server=False with Shanghai timestamp
        stubs = {
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("G", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_shikigami_records=object()),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})),
            "tasks.Component.GeneralInvite": _stub_mod("tasks.Component.GeneralInvite", __path__=[]),
            "tasks.Component.GeneralInvite.general_invite": _stub_mod("tasks.Component.GeneralInvite.general_invite", GeneralInvite=type("GI", (), {})),
            "tasks.Component.GeneralRoom": _stub_mod("tasks.Component.GeneralRoom", __path__=[]),
            "tasks.Component.GeneralRoom.general_room": _stub_mod("tasks.Component.GeneralRoom.general_room", GeneralRoom=type("GR", (), {})),
            "tasks.Orochi": _stub_mod("tasks.Orochi", __path__=[]),
            "tasks.Orochi.script_task": _stub_mod("tasks.Orochi.script_task", ScriptTask=type("O", (), {})),
            "tasks.Orochi.config": _stub_mod("tasks.Orochi.config", Layer=types.SimpleNamespace(TEN=10)),
            "tasks.Orochi.page": _stub_mod("tasks.Orochi.page", page_orochi=object()),
            "tasks.Exploration": _stub_mod("tasks.Exploration", __path__=[]),
            "tasks.Exploration.page": _stub_mod("tasks.Exploration.page", page_gameplay=object()),
            "tasks.TrueOrochi": _stub_mod("tasks.TrueOrochi", __path__=[str(repo_path("tasks", "TrueOrochi"))]),
            "tasks.TrueOrochi.assets": _stub_mod("tasks.TrueOrochi.assets", TrueOrochiAssets=type("TA", (), {})),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            to_mod = load_module_from_path("tasks.TrueOrochi.script_task", repo_path("tasks", "TrueOrochi", "script_task.py"))
            t = to_mod.ScriptTask.__new__(to_mod.ScriptTask)
            t.config = types.SimpleNamespace(
                true_orochi=types.SimpleNamespace(
                    scheduler=types.SimpleNamespace(
                        success_interval=datetime.timedelta(days=7),
                        failure_interval=datetime.timedelta(days=1),
                    )
                )
            )
            calls = []
            t.set_next_run = lambda **kw: calls.append(kw)
            t.check_times(True)
            self.assertEqual(calls[0]["task"], "TrueOrochi")
            self.assertEqual(calls[0]["server"], False)


class TestR3ExclusionAndContracts(unittest.TestCase):
    def test_lazy_imports_in_kekkai_scripts(self):
        for rel in ("tasks/KekkaiActivation/script_task.py", "tasks/KekkaiUtilize/script_task.py"):
            src = repo_path(rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel, feature_version=(3, 10))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("role_profiles", alias.name)
                        self.assertNotIn("role_store", alias.name)
                elif isinstance(node, ast.ImportFrom):
                    mod_name = node.module or ""
                    self.assertNotIn("role_profiles", mod_name)
                    self.assertNotIn("role_store", mod_name)
                    for alias in node.names:
                        self.assertNotIn(alias.name, ("role_profiles", "role_store"))

    def test_zh_cn_i18n_contains_new_kekkai_keys(self):
        required_keys = (
            "protect_star_threshold",
            "protect_moon_high_star",
            "low_stock_threshold",
            "synthesis_preference",
            "role_priority",
            "reserve_top_for_priority",
            "reserve_window_minutes",
        )
        i18n_js = repo_path("workbench", "js", "core", "i18n.js").read_text(encoding="utf-8")
        for key in required_keys:
            self.assertIn(f"{key}:", i18n_js)
            self.assertIn(f"{key}_help:", i18n_js)
        zh_path = repo_path("module", "config", "i18n", "zh-CN.json")
        if zh_path.is_file():
            data = json.loads(zh_path.read_text(encoding="utf-8"))
            for key in required_keys:
                self.assertIn(key, data)
                self.assertIn(f"{key}_help", data)

    def test_strict_r3_exclusion_zero_changes_to_exclusive_tasks(self):
        git_dir = REPO_ROOT / ".git"
        if not git_dir.exists():
            self.skipTest(".git directory not present")
        out = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_ROOT),
            text=True,
        )
        forbidden = (
            "tasks/GoldYoukai/",
            "tasks/ExperienceYoukai/",
            "tasks/Nian/",
            "tasks/Tako/",
        )
        for line in out.splitlines():
            path_part = line[3:].strip()
            for prefix in forbidden:
                self.assertFalse(
                    path_part.startswith(prefix),
                    f"Exclusive R3 task directory touched: {line}",
                )


if __name__ == "__main__":
    unittest.main()
