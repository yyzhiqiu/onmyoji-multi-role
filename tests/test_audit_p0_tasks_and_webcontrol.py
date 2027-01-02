"""Pure-Python (+ Node harness for control.js) unit tests for Track 2 P0 fixes:

1. GameUi navigator: OCR closer moved to end + no 12x redundant screenshots in close_unknown_pages.
2. Combat screenshot throttling & guaranteed restoration in DemonEncounter / Hunt / Secret battle_wait.
3. RyouToppa has_ticket() OCR total==0 false-positive guard, single retry, and frame reuse.
4. web-control/static/control.js visibility pause/resume (12s grace), origin check, online reconnect, Enter-to-send.
5. web-control/app.py SessionStore 8s cache + async offload, scrcpy preempt budget, prepared StreamResponse headers.
6. deploy/Caddyfile.example (@oasroute system-health + default-only Cache-Control) & docker-compose USE_OCR_SERVER.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._helpers import isolated_modules, load_module_from_path, repo_path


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
        critical=lambda *a, **k: None,
        hr=lambda *a, **k: None,
        attr=lambda *a, **k: None,
    )


class _FakeTimer:
    def __init__(self, limit: float, count: int = 0):
        self.limit = limit
        self.count = count
        self._checks = 0
        self._reach_after = 100

    def start(self):
        self._checks = 0
        return self

    def reset(self):
        self._checks = 0
        return self

    def reached(self):
        self._checks += 1
        return self._checks > self._reach_after


class TestNavigatorUnknownCloserOptimization(unittest.TestCase):
    def _load_navigator(self):
        class _RuleImage:
            def __init__(self, name: str):
                self.name = name

        stubs = {
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.decorator": _stub_mod("module.base.decorator", run_once=lambda fn: fn),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=type("RC", (), {})),
            "module.atom.gif": _stub_mod("module.atom.gif", RuleGif=type("RG", (), {})),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=_RuleImage),
            "module.atom.list": _stub_mod("module.atom.list", RuleList=type("RL", (), {})),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=type("RO", (), {})),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BaseTask", (), {})),
            "tasks.Exploration": _stub_mod("tasks.Exploration", __path__=[]),
            "tasks.Exploration.assets": _stub_mod(
                "tasks.Exploration.assets",
                ExplorationAssets=type("EA", (), {"I_E_EXIT_CONFIRM": _RuleImage("I_E_EXIT_CONFIRM")}),
            ),
            "tasks.GlobalGame": _stub_mod("tasks.GlobalGame", __path__=[]),
            "tasks.GlobalGame.assets": _stub_mod(
                "tasks.GlobalGame.assets",
                GlobalGameAssets=type(
                    "GGA",
                    (),
                    {
                        "I_UI_BACK_RED": _RuleImage("I_UI_BACK_RED"),
                        "I_CHAT_CLOSE_BUTTON": _RuleImage("I_CHAT_CLOSE_BUTTON"),
                        "I_UI_CONFIRM_SAMLL": _RuleImage("I_UI_CONFIRM_SAMLL"),
                        "I_UI_CONFIRM": _RuleImage("I_UI_CONFIRM"),
                        "I_UI_BACK_YELLOW": _RuleImage("I_UI_BACK_YELLOW"),
                        "I_UI_BACK_BLUE": _RuleImage("I_UI_BACK_BLUE"),
                        "I_UI_BACK_CIRCLE": _RuleImage("I_UI_BACK_CIRCLE"),
                    },
                ),
            ),
            "tasks.ActivityShikigami": _stub_mod("tasks.ActivityShikigami", __path__=[]),
            "tasks.ActivityShikigami.assets": _stub_mod(
                "tasks.ActivityShikigami.assets",
                ActivityShikigamiAssets=type("ASA", (), {"I_SKIP_BUTTON": _RuleImage("I_SKIP_BUTTON")}),
            ),
            "tasks.SixRealms": _stub_mod("tasks.SixRealms", __path__=[]),
            "tasks.SixRealms.assets": _stub_mod(
                "tasks.SixRealms.assets",
                SixRealmsAssets=type("SRA", (), {"I_EXIT_SIXREALMS": _RuleImage("I_EXIT_SIXREALMS")}),
            ),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[str(repo_path("tasks", "GameUi"))]),
            "tasks.GameUi.action": _stub_mod(
                "tasks.GameUi.action",
                ActionSequence=type("AS", (), {}),
                ConditionalAction=type("CA", (), {}),
            ),
            "tasks.GameUi.assets": _stub_mod(
                "tasks.GameUi.assets",
                GameUiAssets=type("GUA", (), {"I_BACK_DAILY": _RuleImage("I_BACK_DAILY")}),
            ),
            "tasks.GameUi.common": _stub_mod(
                "tasks.GameUi.common",
                infer_tasks_category_from_parts=lambda *a, **k: "global",
                infer_tasks_category_from_path=lambda *a, **k: "global",
            ),
            "tasks.GameUi.matcher": _stub_mod("tasks.GameUi.matcher", collect_rule_images=lambda *a: []),
            "tasks.GameUi.page_definition": _stub_mod(
                "tasks.GameUi.page_definition",
                Page=type("Page", (), {}),
                Transition=type("Transition", (), {}),
                sort_pages_by_priority=lambda x: x,
            ),
            "tasks.GameUi.registry": _stub_mod("tasks.GameUi.registry", PageRegistry=type("PR", (), {})),
            "tasks.GameUi.session": _stub_mod("tasks.GameUi.session", NavigatorSession=type("NS", (), {})),
        }
        return stubs

    def test_ocr_closer_is_last_and_close_unknown_pages_takes_single_screenshot(self):
        stubs = self._load_navigator()
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            nav = load_module_from_path("tasks.GameUi.navigator", repo_path("tasks", "GameUi", "navigator.py"))

            closers = nav.GameUi.DEFAULT_UNKNOWN_CLOSERS
            self.assertIs(closers[-1], nav._close_optional_expansion_modal)
            self.assertEqual(closers[0].name, "I_UI_BACK_RED")

            ui = nav.GameUi.__new__(nav.GameUi)
            ui._unknown_checks_done = set()
            ui.navigator = types.SimpleNamespace(local_unknown_closers=[], unknown_close_history=[])
            ui.config = types.SimpleNamespace(
                script=types.SimpleNamespace(device=types.SimpleNamespace(control_method="adb"))
            )
            shots = []
            ocr_calls = []
            checked_order = []

            ui.device = types.SimpleNamespace(
                is_desktop=False,
                image="frame_0",
                app_is_running=lambda: True,
                get_orientation=lambda: 0,
            )

            def fake_maybe_screenshot(soft_skip=False):
                if not soft_skip or ui.device.image is None:
                    shots.append(soft_skip)
                    ui.device.image = f"frame_{len(shots)}"

            ui.maybe_screenshot = fake_maybe_screenshot
            ui.appear_then_click = lambda target, interval=None: (checked_order.append(target.name) or False)
            ui._dismiss_optional_expansion_modal = lambda: (ocr_calls.append(True) or False)

            # None match -> MUST capture only ONCE (not 12x!) and check OCR closer LAST
            self.assertFalse(ui.close_unknown_pages(skip_first_screenshot=False))
            self.assertEqual(len(shots), 1, f"Expected 1 screenshot, got {len(shots)}")
            self.assertEqual(len(ocr_calls), 1)
            self.assertEqual(checked_order[0], "I_UI_BACK_RED")
            self.assertEqual(len(checked_order), len(closers) - 1)

            # When fast template I_UI_BACK_RED matches -> OCR closer is NEVER invoked!
            shots.clear()
            ocr_calls.clear()
            checked_order.clear()
            ui.navigator.unknown_close_history.clear()
            ui.appear_then_click = lambda target, interval=None: (
                checked_order.append(target.name) or (target.name == "I_UI_BACK_RED")
            )
            with patch.object(nav.time, "sleep"):
                self.assertTrue(ui.close_unknown_pages(skip_first_screenshot=False))
            self.assertEqual(len(shots), 1)
            self.assertEqual(checked_order, ["I_UI_BACK_RED"])
            self.assertEqual(ocr_calls, [])


class TestLongBattleCombatScreenshotThrottling(unittest.TestCase):
    def _load_demon_encounter(self):
        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=property),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[str(repo_path("tasks", "Component"))]),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod(
                "tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})
            ),
            "tasks.Component.GeneralBattle": _stub_mod(
                "tasks.Component.GeneralBattle", __path__=[str(repo_path("tasks", "Component", "GeneralBattle"))]
            ),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})
            ),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object
            ),
            "tasks.Component.GeneralBattle.battle_stuck_guard": _stub_mod(
                "tasks.Component.GeneralBattle.battle_stuck_guard",
                BattleStuckGuard=type(
                    "BattleStuckGuard",
                    (),
                    {
                        "__init__": lambda self, **kw: None,
                        "arm": lambda self, dev: None,
                        "keep_alive": lambda self, dev: None,
                    },
                ),
            ),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.courtyard_hud": _stub_mod("tasks.GameUi.courtyard_hud", town_landmarks=lambda *a: False),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page",
                page_town="town",
                page_demon_encounter_realworld="de",
                page_shikigami_records="sr",
            ),
            "tasks.DemonEncounter": _stub_mod("tasks.DemonEncounter", __path__=[]),
            "tasks.DemonEncounter.config": _stub_mod(
                "tasks.DemonEncounter.config",
                BossType=object,
                DemonEncounter=object,
                convert_to_general_battle_config=lambda *a, **k: None,
            ),
            "tasks.DemonEncounter.assets": _stub_mod(
                "tasks.DemonEncounter.assets", DemonEncounterAssets=type("DEA", (), {})
            ),
            "tasks.DemonEncounter.data": _stub_mod("tasks.DemonEncounter.data", __path__=[]),
            "tasks.DemonEncounter.data.answer": _stub_mod("tasks.DemonEncounter.data.answer", Answer=object),
        }
        return stubs

    def test_demon_encounter_battle_wait_throttles_and_restores_on_win_and_error(self):
        stubs = self._load_demon_encounter()
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            mod = load_module_from_path(
                "tasks.DemonEncounter.script_task", repo_path("tasks", "DemonEncounter", "script_task.py")
            )
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            for attr in ("I_DE_WIN", "I_WIN", "I_REWARD", "I_FALSE", "I_DE_LOCATION", "I_BOSS_BACK_WHITE"):
                setattr(task, attr, attr)

            events = []
            task.device = types.SimpleNamespace(
                click_record_clear=lambda: None,
                screenshot_interval_set=lambda interval=None: events.append(("interval", interval)),
            )
            frame = {"n": 0}
            task.screenshot = lambda: frame.__setitem__("n", frame["n"] + 1)
            task.appear_then_click = lambda *a, **k: False
            task.appear = lambda t: (t == "I_DE_WIN" and frame["n"] == 2) or (t == "I_REWARD" and frame["n"] == 3)
            task.ui_click_until_disappear = lambda t: events.append(("dismiss", t))

            self.assertTrue(task.battle_wait(False))
            self.assertEqual(events[0], ("interval", "combat"))
            # Fast interval restored BEFORE dismissing I_DE_WIN
            dismiss_idx = events.index(("dismiss", "I_DE_WIN"))
            self.assertIn(("interval", None), events[1:dismiss_idx])
            self.assertEqual(events[-1], ("interval", None))

            # Exception during screenshot still restores fast interval in finally
            events.clear()
            task.screenshot = lambda: (_ for _ in ()).throw(RuntimeError("adb boom"))
            with self.assertRaises(RuntimeError):
                task.battle_wait(False)
            self.assertEqual(events[0], ("interval", "combat"))
            self.assertEqual(events[-1], ("interval", None))

            # Lightweight mock device without screenshot_interval_set does not crash
            task.device = types.SimpleNamespace(click_record_clear=lambda: None)
            frame["n"] = 0
            task.screenshot = lambda: frame.__setitem__("n", frame["n"] + 1)
            task.appear = lambda t: t == "I_FALSE"
            self.assertFalse(task.battle_wait(False))

    def test_hunt_battle_wait_throttles_combat_and_restores_on_win_fail_and_error(self):
        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=property),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page",
                page_main="m",
                page_hunt="h",
                page_hunt_kirin="hk",
                page_shikigami_records="sr",
            ),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})
            ),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object
            ),
            "tasks.Component.GeneralInvite": _stub_mod("tasks.Component.GeneralInvite", __path__=[]),
            "tasks.Component.GeneralInvite.general_invite": _stub_mod(
                "tasks.Component.GeneralInvite.general_invite", GeneralInvite=type("GI", (), {})
            ),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod(
                "tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})
            ),
            "tasks.Hunt": _stub_mod("tasks.Hunt", __path__=[str(repo_path("tasks", "Hunt"))]),
            "tasks.Hunt.assets": _stub_mod("tasks.Hunt.assets", HuntAssets=type("HA", (), {})),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            mod = load_module_from_path("tasks.Hunt.script_task", repo_path("tasks", "Hunt", "script_task.py"))
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            task.I_WIN = "I_WIN"
            task.I_FALSE = "I_FALSE"
            task.I_PREPARE_HIGHLIGHT = "I_PREPARE_HIGHLIGHT"

            events = []
            task.device = types.SimpleNamespace(
                stuck_record_add=lambda tag: None,
                stuck_record_clear=lambda: None,
                click_record_clear=lambda: None,
                screenshot_interval_set=lambda interval=None: events.append(("interval", interval)),
            )
            frame = {"n": 0}
            task.screenshot = lambda: frame.__setitem__("n", frame["n"] + 1)
            # Frame 1: prepare visible (stay fast); Frame 2: combat (throttle!); Frame 3: win (restore!)
            task.appear = lambda t, **kw: (
                (t == "I_PREPARE_HIGHLIGHT" and frame["n"] == 1)
                or (t == "I_WIN" and frame["n"] == 3)
            )
            task._prepare_button_is_bright = lambda: True
            task.appear_then_click = lambda t, **kw: t == "I_PREPARE_HIGHLIGHT"
            task.ui_click_until_disappear = lambda t: events.append(("dismiss", t))

            self.assertTrue(task.battle_wait(False))
            self.assertEqual(events[0], ("interval", "combat"))
            dismiss_idx = events.index(("dismiss", "I_WIN"))
            self.assertIn(("interval", None), events[1:dismiss_idx])
            self.assertEqual(events[-1], ("interval", None))

            # Exception restores in finally
            events.clear()
            frame["n"] = 0
            def boom_on_2():
                frame["n"] += 1
                if frame["n"] == 2:
                    raise RuntimeError("lost adb")
            task.screenshot = boom_on_2
            task.appear = lambda t, **kw: False
            with self.assertRaises(RuntimeError):
                task.battle_wait(False)
            self.assertEqual(events[0], ("interval", "combat"))
            self.assertEqual(events[-1], ("interval", None))

    def test_secret_battle_wait_throttles_combat_and_restores_on_win_fail_and_error(self):
        stubs = {
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=object),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page", page_main="m", page_secret_zones="sz", page_shikigami_records="sr"
            ),
            "tasks.Secret": _stub_mod("tasks.Secret", __path__=[str(repo_path("tasks", "Secret"))]),
            "tasks.Secret.config": _stub_mod("tasks.Secret.config", SecretConfig=object, Secret=object),
            "tasks.Secret.assets": _stub_mod("tasks.Secret.assets", SecretAssets=type("SA", (), {})),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})
            ),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object
            ),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod(
                "tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})
            ),
            "tasks.Component.GeneralBuff": _stub_mod("tasks.Component.GeneralBuff", __path__=[]),
            "tasks.Component.GeneralBuff.config_buff": _stub_mod(
                "tasks.Component.GeneralBuff.config_buff", BuffClass=object
            ),
            "tasks.WeeklyTrifles": _stub_mod("tasks.WeeklyTrifles", __path__=[]),
            "tasks.WeeklyTrifles.assets": _stub_mod(
                "tasks.WeeklyTrifles.assets", WeeklyTriflesAssets=type("WTA", (), {})
            ),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            mod = load_module_from_path("tasks.Secret.script_task", repo_path("tasks", "Secret", "script_task.py"))
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            for attr in (
                "I_PREPARE_HIGHLIGHT",
                "I_SE_BATTLE_WIN",
                "I_WIN",
                "I_REWARD",
                "I_FALSE",
                "I_SE_FIRE",
                "I_SE_PLACEMENT",
            ):
                setattr(task, attr, attr)

            events = []
            task.device = types.SimpleNamespace(
                detect_record=set(),
                stuck_record_add=lambda tag: task.device.detect_record.add(tag),
                stuck_record_clear=lambda: task.device.detect_record.clear(),
                click_record_clear=lambda: None,
                screenshot_interval_set=lambda interval=None: events.append(("interval", interval)),
            )
            frame = {"n": 0}
            task.screenshot = lambda: frame.__setitem__("n", frame["n"] + 1)
            # Frame 1: prepare clicked; Frame 2: in combat -> 'combat'; Frame 3: fail -> restore before dismiss
            task.appear_then_click = lambda t, **kw: t == "I_PREPARE_HIGHLIGHT" and frame["n"] == 1
            task.appear = lambda t: t == "I_FALSE" and frame["n"] == 3
            task.ui_click_until_disappear = lambda t, **kw: events.append(("dismiss", t))

            self.assertFalse(task.battle_wait(False))
            self.assertEqual(events[0], ("interval", "combat"))
            dismiss_idx = events.index(("dismiss", "I_FALSE"))
            self.assertIn(("interval", None), events[1:dismiss_idx])
            self.assertEqual(events[-1], ("interval", None))

            # Exception restores in finally
            events.clear()
            frame["n"] = 0
            def boom_on_2():
                frame["n"] += 1
                if frame["n"] == 2:
                    raise RuntimeError("socket closed")
            task.screenshot = boom_on_2
            task.appear_then_click = lambda t, **kw: False
            task.appear = lambda t: False
            with self.assertRaises(RuntimeError):
                task.battle_wait(False)
            self.assertEqual(events[0], ("interval", "combat"))
            self.assertEqual(events[-1], ("interval", None))


class TestRyouToppaHasTicketHardening(unittest.TestCase):
    def _load_ryou_toppa(self):
        assets_cls = type(
            "RyouToppaAssets",
            (),
            {f"I_AREA_{i}_IS_FAILURE": f"F1_{i}" for i in range(1, 9)}
            | {f"I_AREA_{i}_IS_FAILURE_NEW": f"F2_{i}" for i in range(1, 9)}
            | {f"I_AREA_{i}_FINISHED": f"D1_{i}" for i in range(1, 9)}
            | {f"I_AREA_{i}_FINISHED_NEW": f"D2_{i}" for i in range(1, 9)}
            | {f"C_AREA_{i}": f"C_{i}" for i in range(1, 9)}
            | {
                "C_SAFE_AREA": "SAFE",
                "I_TOPPA_RECORD": "RECORD",
                "I_SUCCESS_PENETRATION": "PEN",
                "I_RYOU_REWARD": "REW",
                "I_RYOU_REWARD_90": "REW90",
                "I_START_TOPPA_BUTTON": "START",
                "I_SELECT_RYOU_BUTTON": "SEL",
                "I_GUILD_ORDERS_REWARDS": "ORDERS",
                "C_SELECT_FIRST_RYOU": "FIRST",
                "O_NUMBER": None,
            },
        )
        rr_assets = type(
            "RealmRaidAssets",
            (),
            {
                "I_FIRE": "FIRE",
                "I_REALM_RAID": "RAID",
                "I_MEDAL_5": "M5",
                "I_MEDAL_4": "M4",
                "I_MEDAL_3": "M3",
                "I_MEDAL_2": "M2",
                "I_MEDAL_1": "M1",
                "I_MEDAL_0": "M0",
            },
        )
        return {
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod(
                "module.exception",
                TaskEnd=type("TaskEnd", (Exception,), {}),
                GamePageUnknownError=RuntimeError,
                CRITICAL_TASK_EXCEPTIONS=(Exception,),
            ),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=lambda x: x),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod(
                "tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})
            ),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})
            ),
            "tasks.Component.GeneralBattle.battle_wait": _stub_mod(
                "tasks.Component.GeneralBattle.battle_wait", battle_wait_strategy=lambda: (lambda fn: fn)
            ),
            "tasks.Component.config_base": _stub_mod("tasks.Component.config_base", ConfigBase=object, Time=object),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page",
                page_realm_raid="rr",
                page_main="main",
                page_kekkai_toppa="kt",
                page_shikigami_records="sr",
            ),
            "tasks.RealmRaid": _stub_mod("tasks.RealmRaid", __path__=[]),
            "tasks.RealmRaid.assets": _stub_mod("tasks.RealmRaid.assets", RealmRaidAssets=rr_assets),
            "tasks.RyouToppa": _stub_mod("tasks.RyouToppa", __path__=[]),
            "tasks.RyouToppa.assets": _stub_mod("tasks.RyouToppa.assets", RyouToppaAssets=assets_cls),
        }

    def test_has_ticket_handles_ocr_total_zero_retry_and_skips_redundant_shots(self):
        stubs = self._load_ryou_toppa()
        with isolated_modules(stubs):
            mod = load_module_from_path(
                "tasks.RyouToppa.script_task", repo_path("tasks", "RyouToppa", "script_task.py")
            )
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            task.device = types.SimpleNamespace(image="fresh_frame")
            shots = []
            waits = []
            sleeps = []
            task.screenshot = lambda: shots.append(True)
            task.wait_until_appear = lambda t: waits.append(t) or True
            task.appear = lambda t, threshold=None: t == task.I_TOPPA_RECORD

            class _FakeDT(datetime):
                current = datetime(2027, 1, 2, 14, 0, 0)

                @classmethod
                def now(cls, tz=None):
                    return cls.current

            with patch.object(mod, "datetime", _FakeDT), patch.object(
                mod.time, "sleep", side_effect=lambda s: sleeps.append(s)
            ):
                # 1) OCR miss (0, 0, 0) twice -> retries once after 0.5s with fresh screenshot, returns True!
                seq = iter([(0, 0, 0), (0, 0, 0)])
                task.O_NUMBER = types.SimpleNamespace(ocr=lambda img: next(seq))
                self.assertTrue(task.has_ticket(screenshot=False))
                self.assertEqual(waits, [])
                self.assertEqual(sleeps, [0.5])
                self.assertEqual(len(shots), 1)

                # 2) OCR miss (0, 0, 0) then genuine (0, 6, 6) -> returns False!
                shots.clear()
                sleeps.clear()
                seq = iter([(0, 0, 0), (0, 6, 6)])
                task.O_NUMBER = types.SimpleNamespace(ocr=lambda img: next(seq))
                self.assertFalse(task.has_ticket(screenshot=False))
                self.assertEqual(sleeps, [0.5])
                self.assertEqual(len(shots), 1)

                # 3) Direct call with fresh frame already showing I_TOPPA_RECORD -> zero redundant wait/shot!
                shots.clear()
                sleeps.clear()
                waits.clear()
                task.O_NUMBER = types.SimpleNamespace(ocr=lambda img: (3, 3, 6))
                self.assertTrue(task.has_ticket())
                self.assertEqual(waits, [])
                self.assertEqual(shots, [])
                self.assertEqual(sleeps, [])

                # 4) Genuine out-of-tickets (0, 6, 6) -> returns False immediately
                task.O_NUMBER = types.SimpleNamespace(ocr=lambda img: (0, 6, 6))
                self.assertFalse(task.has_ticket(screenshot=False))
                self.assertEqual(sleeps, [])

                # 5) Evening (>=21:00) -> always True without OCR
                _FakeDT.current = datetime(2027, 1, 2, 21, 5, 0)
                task.O_NUMBER = types.SimpleNamespace(
                    ocr=lambda img: (_ for _ in ()).throw(AssertionError("OCR must not run after 21:00"))
                )
                self.assertTrue(task.has_ticket())


class TestWebControlJsVisibilityAndEnterSend(unittest.TestCase):
    def test_control_js_visibility_grace_pause_resume_preempt_online_and_enter_send(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to test web-control/static/control.js")
        control_js_path = repo_path("web-control", "static", "control.js")

        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');

// Fake timers
let nowMs = 0;
let nextTimerId = 1;
const timers = new Map();
function setTimeoutFake(fn, delay) {
  const id = nextTimerId++;
  timers.set(id, { fn, at: nowMs + (Number(delay) || 0) });
  return id;
}
function clearTimeoutFake(id) {
  timers.delete(id);
}
function advanceTimers(ms) {
  const target = nowMs + ms;
  while (true) {
    let earliest = null;
    for (const [id, entry] of timers.entries()) {
      if (entry.at <= target && (!earliest || entry.at < earliest.at)) {
        earliest = { id, ...entry };
      }
    }
    if (!earliest) break;
    timers.delete(earliest.id);
    nowMs = earliest.at;
    earliest.fn();
  }
  nowMs = target;
}

function makeEl(id, extra = {}) {
  const listeners = {};
  const classes = new Set();
  return Object.assign({
    id,
    value: '',
    type: 'password',
    checked: false,
    disabled: false,
    textContent: '',
    className: '',
    style: {},
    width: 1280,
    height: 720,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
    addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
    dispatch: (ev, obj = {}) => {
      const e = Object.assign({ preventDefault() {} }, obj);
      for (const fn of (listeners[ev] || [])) fn(e);
      return e;
    },
    click() { this.dispatch('click'); },
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 1280, height: 720 }),
    getContext: () => ({ drawImage() {} }),
  }, extra);
}

const elements = {
  '#screen': makeEl('screen'),
  '#status': makeEl('status'),
  '#status .txt': makeEl('status_txt'),
  '#toast': makeEl('toast'),
  '#connBtn': makeEl('connBtn'),
  '#placeholder': makeEl('placeholder'),
  '#stage': makeEl('stage'),
  '#back': makeEl('back'),
  '#home': makeEl('home'),
  '#full': makeEl('full'),
  '#launch': makeEl('launch'),
  '#text': makeEl('text'),
  '#inputText': makeEl('inputText'),
  '#textWrap': makeEl('textWrap'),
  '#cancelText': makeEl('cancelText'),
  '#textBackdrop': makeEl('textBackdrop'),
  '#showText': makeEl('showText'),
  '#sendText': makeEl('sendText'),
  '#pasteText': makeEl('pasteText'),
  'main': makeEl('main'),
};

const winListeners = {};
const docListeners = {};
const sockets = [];

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.OPEN;
    this.sent = [];
    this.closedCount = 0;
    sockets.push(this);
  }
  send(data) { this.sent.push(data); }
  close() {
    this.readyState = FakeWebSocket.CLOSED;
    this.closedCount += 1;
  }
}

class FakeVideoDecoder {
  constructor(opts) { this.opts = opts; this.state = 'unconfigured'; this.decodeQueueSize = 0; }
  configure() { this.state = 'configured'; }
  close() { this.state = 'closed'; }
  reset() { this.state = 'unconfigured'; }
  decode() {}
}

const docClasses = new Set();
const documentObj = {
  hidden: false,
  fullscreenElement: null,
  documentElement: {
    classList: {
      add: (c) => docClasses.add(c),
      contains: (c) => docClasses.has(c),
    },
  },
  querySelector: (sel) => elements[sel] || null,
  addEventListener: (ev, fn) => { (docListeners[ev] ||= []).push(fn); },
  dispatch: (ev) => { for (const fn of (docListeners[ev] || [])) fn({}); },
};

const windowObj = {
  VideoDecoder: FakeVideoDecoder,
  addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); },
  dispatch: (ev, payload = {}) => { for (const fn of (winListeners[ev] || [])) fn(payload); },
};
windowObj.top = windowObj;

const sandbox = {
  window: windowObj,
  parent: windowObj,
  document: documentObj,
  location: { pathname: '/android/', href: 'https://panel.example.com/android/', origin: 'https://panel.example.com' },
  URL,
  TextEncoder,
  Uint8Array,
  DataView,
  WebSocket: FakeWebSocket,
  VideoDecoder: FakeVideoDecoder,
  EncodedVideoChunk: class {},
  ResizeObserver: class { observe() {} },
  fetch: async () => ({ status: 200, ok: true, json: async () => ({ ok: true }) }),
  setTimeout: setTimeoutFake,
  clearTimeout: clearTimeoutFake,
  console,
};

vm.runInNewContext(code, sandbox);

// 1) Initial connection created
assert.strictEqual(sockets.length, 1, 'Expected initial WebSocket connection');

// 2) Foreign-origin ops-pane-visibility MUST be ignored
windowObj.dispatch('message', {
  origin: 'https://evil.example',
  data: { type: 'ops-pane-visibility', active: false },
});
advanceTimers(15000);
assert.strictEqual(sockets[0].readyState, FakeWebSocket.OPEN, 'Foreign origin message must not pause stream');

// 3) Same-origin active:false starts 12s grace timer; stays open at 11s, pauses at 12s
windowObj.dispatch('message', {
  origin: 'https://panel.example.com',
  data: { type: 'ops-pane-visibility', active: false },
});
advanceTimers(11000);
assert.strictEqual(sockets[0].readyState, FakeWebSocket.OPEN, 'Stream should remain open before 12s grace');
advanceTimers(1000);
assert.strictEqual(sockets[0].readyState, FakeWebSocket.CLOSED, 'Stream should pause after 12s hidden');
assert.ok(elements['#status .txt'].textContent.includes('后台已暂停投屏'), 'Expected calm paused status');

// 4) Switching browser tab visible while paneActive is still false MUST NOT reconnect
documentObj.hidden = true;
documentObj.dispatch('visibilitychange');
documentObj.hidden = false;
documentObj.dispatch('visibilitychange');
assert.strictEqual(sockets.length, 1, 'Must stay paused while paneActive is false');

// 5) Same-origin active:true while visible immediately reconnects!
windowObj.dispatch('message', {
  origin: 'https://panel.example.com',
  data: { type: 'ops-pane-visibility', active: true },
});
assert.strictEqual(sockets.length, 2, 'Should reconnect immediately when pane becomes active');

// 6) Preemption while hidden (before 12s grace fires) -> immediately reconnects when visible again!
windowObj.dispatch('message', {
  origin: 'https://panel.example.com',
  data: { type: 'ops-pane-visibility', active: false },
});
advanceTimers(3000);
// Simulate server preempt closing socket[1]
sockets[1].readyState = FakeWebSocket.CLOSED;
if (sockets[1].onclose) sockets[1].onclose();
windowObj.dispatch('message', {
  origin: 'https://panel.example.com',
  data: { type: 'ops-pane-visibility', active: true },
});
assert.strictEqual(sockets.length, 3, 'Should reconnect after hidden preemption');

// 7) Enter on #inputText sends text; IME isComposing does NOT send
elements['#inputText'].value = 'hello123';
elements['#inputText'].dispatch('keydown', { key: 'Enter', isComposing: true });
assert.strictEqual(sockets[2].sent.length, 0, 'IME composing Enter must not send');
elements['#inputText'].dispatch('keydown', { key: 'Enter', isComposing: false });
assert.strictEqual(sockets[2].sent.length, 1, 'Enter must trigger sendText click');
assert.deepStrictEqual(JSON.parse(sockets[2].sent[0]), { type: 'text', text: 'hello123' });

// 8) Unexpected drop while visible -> window online event auto-reconnects
sockets[2].readyState = FakeWebSocket.CLOSED;
if (sockets[2].onclose) sockets[2].onclose();
windowObj.dispatch('online');
assert.strictEqual(sockets.length, 4, 'online event should auto-reconnect when visible and not manually disconnected');

// 9) Manual disconnect MUST NOT auto-reconnect on visibility change or online
elements['#connBtn'].click();
assert.strictEqual(sockets[3].readyState, FakeWebSocket.CLOSED);
documentObj.hidden = true;
documentObj.dispatch('visibilitychange');
advanceTimers(15000);
documentObj.hidden = false;
documentObj.dispatch('visibilitychange');
windowObj.dispatch('online');
assert.strictEqual(sockets.length, 4, 'Manual disconnect must never auto-reconnect');

console.log('CONTROL_JS_HARNESS_OK');
"""
        proc = subprocess.run(
            [node_bin, "-e", harness, str(control_js_path)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"control.js harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("CONTROL_JS_HARNESS_OK", proc.stdout)


class _MultiHeaders:
    def __init__(self, initial=None, *, frozen=False):
        self._items = list((initial or {}).items())
        self.frozen = frozen

    def add(self, key: str, value: str) -> None:
        if self.frozen:
            raise RuntimeError("Cannot modify headers after response is prepared")
        self._items.append((key, value))

    def get(self, key: str, default=None):
        low = key.lower()
        for k, v in reversed(self._items):
            if k.lower() == low:
                return v
        return default

    def update(self, mapping: dict[str, str]) -> None:
        if self.frozen:
            raise RuntimeError("Cannot modify headers after response is prepared")
        for k, v in mapping.items():
            self._items = [(ek, ev) for ek, ev in self._items if ek.lower() != k.lower()]
            self._items.append((k, v))


class _FakeStreamResponse:
    def __init__(self, *, prepared: bool = False, headers=None):
        self.prepared = prepared
        self.headers = _MultiHeaders(headers, frozen=prepared)


class _FakeResponse(_FakeStreamResponse):
    def __init__(self, *, text="", body=b"", status=200, content_type="text/plain", charset=None, headers=None):
        super().__init__(prepared=False, headers=headers)
        self.text = text
        self.body = body
        self.status = status
        self.content_type = content_type


class _FakeWSResponse(_FakeStreamResponse):
    def __init__(self, *, prepared: bool = True):
        super().__init__(prepared=prepared)


class _FakeHTTPExc(Exception):
    def __init__(self, location=None, text=""):
        super().__init__(text or location or "")
        self.location = location
        self.text = text


def _make_aiohttp_stub_with_stream_response():
    def _json_response(data, status=200, headers=None):
        return _FakeResponse(
            text=json.dumps(data, ensure_ascii=False),
            status=status,
            content_type="application/json",
            headers=headers,
        )

    class _FakeRouter:
        def add_get(self, *a, **k):
            pass

        def add_post(self, *a, **k):
            pass

    class _FakeApp:
        def __init__(self, middlewares=(), client_max_size=None):
            self.middlewares = list(middlewares)
            self.router = _FakeRouter()
            self.on_cleanup = []

    web_ns = types.SimpleNamespace(
        middleware=lambda fn: fn,
        Application=_FakeApp,
        StreamResponse=_FakeStreamResponse,
        Response=_FakeResponse,
        WebSocketResponse=_FakeWSResponse,
        json_response=_json_response,
        HTTPFound=_FakeHTTPExc,
        HTTPForbidden=_FakeHTTPExc,
        HTTPUnauthorized=_FakeHTTPExc,
        HTTPNotFound=_FakeHTTPExc,
        run_app=lambda *a, **k: None,
    )
    return types.SimpleNamespace(web=web_ns, WSMsgType=types.SimpleNamespace(TEXT=1, BINARY=2))


class TestWebControlAppHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.auth_file = Path(self.tmp.name) / "web-auth.json"
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(b"TestSecret!2027", salt=salt, n=16384, r=8, p=1, dklen=32)
        self.auth_file.write_text(
            json.dumps({"username": "ops", "salt": salt.hex(), "password_hash": digest.hex()}),
            encoding="utf-8",
        )
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("WEB_AUTH_FILE", "STATE_DIR", "PUBLIC_ORIGIN", "WEB_CONTROL_SKIP_INIT")
        }
        os.environ["WEB_AUTH_FILE"] = str(self.auth_file)
        os.environ["STATE_DIR"] = str(self.state_dir)
        os.environ["PUBLIC_ORIGIN"] = "https://panel.example.com"
        os.environ["WEB_CONTROL_SKIP_INIT"] = "0"

        self._ctx = isolated_modules(
            {"aiohttp": _make_aiohttp_stub_with_stream_response()},
            clear_prefixes=("web_control_p0_mod",),
        )
        self._ctx.__enter__()
        self.wc = load_module_from_path("web_control_p0_mod", repo_path("web-control", "app.py"))

    def tearDown(self):
        if getattr(self, "wc", None) and self.wc.SESSIONS is not None:
            self.wc.SESSIONS.close()
        self._ctx.__exit__(None, None, None)
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_session_store_8s_cache_hits_and_invalidations(self):
        store = self.wc.SessionStore(self.state_dir / "cache_test.sqlite", cache_ttl=8.0)
        try:
            mono = {"t": 100.0}
            with patch.object(self.wc.time, "monotonic", side_effect=lambda: mono["t"]):
                tok = store.create("ops", ttl=3600, now=1000.0)
                self.assertTrue(store.validate_cached(tok, now=1001.0))

                # Wrap DB execute to count SQL hits
                orig_conn = store._conn
                sql_calls = []

                class _SpyConn:
                    def execute(self, *a, **k):
                        sql_calls.append(a[0])
                        return orig_conn.execute(*a, **k)

                    def commit(self):
                        return orig_conn.commit()

                    def close(self):
                        return orig_conn.close()

                store._conn = _SpyConn()

                # Rapid validations within 8s TTL hit memory cache -> ZERO SQLite queries!
                for dt in (0.5, 2.0, 5.0, 7.9):
                    mono["t"] = 100.0 + dt
                    self.assertTrue(store.validate(tok, now=1000.0 + dt))
                self.assertEqual(sql_calls, [])

                # After 8s TTL expires -> queries SQLite once and re-caches
                mono["t"] = 108.5
                self.assertTrue(store.validate(tok, now=1008.5))
                self.assertEqual(len(sql_calls), 1)

                # Subsequent hit within next 8s window -> zero additional SQLite queries
                mono["t"] = 112.0
                self.assertTrue(store.validate(tok, now=1012.0))
                self.assertEqual(len(sql_calls), 1)

                # Revoke invalidates cache immediately
                self.assertTrue(store.revoke(tok))
                self.assertIsNone(store.validate_cached(tok, now=1012.5))
                self.assertFalse(store.validate(tok, now=1012.5))

                # revoke_all invalidates cache immediately
                t2 = store.create("ops", ttl=3600, now=1020.0)
                t3 = store.create("other", ttl=3600, now=1020.0)
                self.assertTrue(store.validate_cached(t2, now=1021.0))
                self.assertTrue(store.validate_cached(t3, now=1021.0))
                store.revoke_all("ops")
                self.assertIsNone(store.validate_cached(t2, now=1021.5))
                self.assertTrue(store.validate_cached(t3, now=1021.5))
                store.revoke_all()
                self.assertIsNone(store.validate_cached(t3, now=1022.0))
        finally:
            store.close()

    def test_security_middleware_skips_headers_on_prepared_stream_and_offloads_miss(self):
        tok = self.wc.SESSIONS.create("ops", ttl=3600)
        # Clear cache to force cache-miss async offload via asyncio.to_thread
        self.wc.SESSIONS._cache.clear()

        to_thread_calls = []
        orig_to_thread = asyncio.to_thread

        async def spy_to_thread(fn, *a, **k):
            to_thread_calls.append(fn)
            return await orig_to_thread(fn, *a, **k)

        req_ws = types.SimpleNamespace(
            method="GET",
            path="/ws",
            remote="127.0.0.1",
            headers=_MultiHeaders({"Origin": "https://panel.example.com"}),
            cookies={self.wc.COOKIE: tok},
        )
        req_normal = types.SimpleNamespace(
            method="GET",
            path="/panel-session",
            remote="127.0.0.1",
            headers=_MultiHeaders({}),
            cookies={self.wc.COOKIE: tok},
        )

        async def ws_handler(_req):
            # Frozen headers simulate aiohttp refusing mutation after ws.prepare()
            return _FakeWSResponse(prepared=True)

        async def normal_handler(_req):
            return _FakeResponse(status=204)

        with patch.object(self.wc.asyncio, "to_thread", side_effect=spy_to_thread):
            # 1) Cache miss -> offloaded via asyncio.to_thread, and prepared WS does NOT mutate headers
            resp_ws = asyncio.run(self.wc.security(req_ws, ws_handler))
            self.assertTrue(resp_ws.prepared)
            self.assertEqual(len(to_thread_calls), 1)

            # 2) Cache hit right after -> NO asyncio.to_thread hop, normal response gets security headers
            resp_norm = asyncio.run(self.wc.security(req_normal, normal_handler))
            self.assertEqual(len(to_thread_calls), 1)
            self.assertEqual(resp_norm.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp_norm.headers.get("Cache-Control"), "no-store")

    def test_stream_preempt_budget_aligned_with_bounded_cleanup(self):
        self.assertLessEqual(self.wc.STREAM_CLEANUP_STEP_TIMEOUT, 2.5)
        self.assertGreaterEqual(self.wc.STREAM_PREEMPT_WAIT_TIMEOUT, 12.0)

        async def _run():
            mgr = self.wc.StreamSessionManager()
            self.assertGreaterEqual(mgr._preempt_wait_timeout, 12.0)
            finished = []

            class _WS:
                closed = False

                async def send_json(self, msg):
                    pass

                async def close(self):
                    self.closed = True

            g1, cancel1, done1 = await mgr.acquire(_WS())

            async def old_cleanup():
                await cancel1.wait()
                await asyncio.sleep(0.05)
                finished.append("cleaned")
                mgr.release(g1, done1)

            t = asyncio.create_task(old_cleanup())
            g2, _, done2 = await mgr.acquire(_WS())
            # Must wait until old stream finishes cleanup before returning new generation
            self.assertEqual(finished, ["cleaned"])
            await t
            mgr.release(g2, done2)

        asyncio.run(_run())


class TestDeployCaddyAndComposeContracts(unittest.TestCase):
    def test_caddyfile_allows_system_health_and_uses_default_only_cache_control(self):
        caddy = repo_path("deploy", "Caddyfile.example").read_text(encoding="utf-8")
        m = re.search(r"@oasroute\s+path_regexp\s+allowedoas\s+(\S+)", caddy)
        self.assertIsNotNone(m)
        pat = re.compile(m.group(1))
        self.assertIsNotNone(pat.fullmatch("/role-catalog/system-health"))
        self.assertIsNone(pat.fullmatch("/role-catalog/system-health/extra"))
        self.assertIsNone(pat.fullmatch("/role-catalog/system-health/../secret"))

        self.assertIn('header ?Cache-Control "private, no-store"', caddy)
        self.assertIn('header ?Cache-Control "private, no-cache"', caddy)
        self.assertIn("query v=*", caddy)

    def test_docker_compose_exposes_use_ocr_server_env(self):
        compose = repo_path("deploy", "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("USE_OCR_SERVER:", compose)


if __name__ == "__main__":
    unittest.main()
