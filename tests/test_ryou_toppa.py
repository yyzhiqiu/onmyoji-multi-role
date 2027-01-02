"""Unit tests for RyouToppa scheduling, bottom-of-list stop, and popup cleanup."""
from __future__ import annotations

from datetime import datetime, timedelta
import types
import unittest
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
        attr=lambda *a, **k: None,
    )


def _load_ryou_toppa():
    assets_cls = type(
        "RyouToppaAssets",
        (),
        {
            f"I_AREA_{i}_IS_FAILURE": f"F1_{i}" for i in range(1, 9)
        }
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
    stubs = {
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
        "module.base.timer": _stub_mod("module.base.timer", Timer=object),
        "tasks": _stub_mod("tasks", __path__=[]),
        "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
        "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
        "tasks.Component.SwitchSoul.switch_soul": _stub_mod("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})),
        "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
        "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})),
        "tasks.Component.GeneralBattle.battle_wait": _stub_mod("tasks.Component.GeneralBattle.battle_wait", battle_wait_strategy=lambda: (lambda fn: fn)),
        "tasks.Component.config_base": _stub_mod("tasks.Component.config_base", ConfigBase=object, Time=object),
        "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
        "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
        "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_realm_raid="rr", page_main="main", page_kekkai_toppa="kt", page_shikigami_records="sr"),
        "tasks.RealmRaid": _stub_mod("tasks.RealmRaid", __path__=[]),
        "tasks.RealmRaid.assets": _stub_mod("tasks.RealmRaid.assets", RealmRaidAssets=rr_assets),
        "tasks.RyouToppa": _stub_mod("tasks.RyouToppa", __path__=[]),
        "tasks.RyouToppa.assets": _stub_mod("tasks.RyouToppa.assets", RyouToppaAssets=assets_cls),
    }
    return stubs


class TestRyouToppaHardening(unittest.TestCase):
    def test_schedule_retry_uses_one_hour_during_daytime_and_snaps_2101(self):
        stubs = _load_ryou_toppa()
        with isolated_modules(stubs):
            mod = load_module_from_path("tasks.RyouToppa.script_task", repo_path("tasks", "RyouToppa", "script_task.py"))
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            calls = []
            tomorrow_calls = []
            task.set_next_run = lambda **kw: calls.append(kw)
            task.plan_tomorrow_ryoutoppa = lambda: tomorrow_calls.append(True)

            class _FakeDT(datetime):
                current = datetime(2027, 1, 2, 10, 15, 0)

                @classmethod
                def now(cls, tz=None):
                    return cls.current

            with patch.object(mod, "datetime", _FakeDT):
                # Daytime out of tickets -> +1h with server=False
                task._schedule_retry_or_tomorrow(no_ticket=True)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["server"], False)
                self.assertEqual(calls[0]["target"], datetime(2027, 1, 2, 11, 15, 0))

                # Crossing 21:00 -> snaps to 21:01 (unlimited evening window)
                _FakeDT.current = datetime(2027, 1, 2, 20, 35, 0)
                task._schedule_retry_or_tomorrow(no_ticket=True)
                self.assertEqual(calls[1]["target"], datetime(2027, 1, 2, 21, 1, 0))

                # Evening exhausted -> schedules tomorrow
                _FakeDT.current = datetime(2027, 1, 2, 22, 40, 0)
                task._schedule_retry_or_tomorrow(no_ticket=False)
                self.assertEqual(len(tomorrow_calls), 1)

                # Evening-only custom_time (22:00) never retries during daytime: jumps straight to tonight 22:00
                custom_calls = []
                task.custom_next_run = lambda **kw: custom_calls.append(kw)
                task.config = types.SimpleNamespace(
                    ryou_toppa=types.SimpleNamespace(
                        raid_config=types.SimpleNamespace(
                            next_ryoutoppa_time=types.SimpleNamespace(hour=22, minute=0, second=0)
                        )
                    )
                )
                _FakeDT.current = datetime(2027, 1, 2, 14, 0, 0)
                task._schedule_retry_or_tomorrow(no_ticket=False)
                self.assertEqual(len(custom_calls), 1)
                self.assertEqual(custom_calls[0]["time_delta"], 0)
                self.assertEqual(custom_calls[0]["custom_time"].hour, 22)

    def test_dispatcher_gives_ryou_toppa_extended_timeout(self):
        with isolated_modules():
            src = repo_path("module", "role_dispatcher.py").read_text(encoding="utf-8")
            self.assertIn("RYOU_TOPPA_TASK_TIMEOUT_SECONDS = 130 * 60", src)
            self.assertIn("if command == 'RyouToppa':", src)

    def test_attack_area_dismisses_popup_on_click_failure(self):
        stubs = _load_ryou_toppa()
        with isolated_modules(stubs):
            mod = load_module_from_path("tasks.RyouToppa.script_task", repo_path("tasks", "RyouToppa", "script_task.py"))
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            task.config = types.SimpleNamespace(
                ryou_toppa=types.SimpleNamespace(
                    raid_config=types.SimpleNamespace(random_delay=False),
                    general_battle_config=types.SimpleNamespace(),
                )
            )
            clicked = []
            task.screenshot = lambda: None
            task.appear = lambda target, threshold=None: target == task.I_TOPPA_RECORD
            task.appear_then_click = lambda target, **kw: (clicked.append(target) or True) if target == "FIRE" else False
            task.click = lambda target, **kw: (clicked.append(target) or True)

            with patch.object(mod.time, "sleep", lambda *a: None):
                ok = task.attack_area(0, skip_check=True)

            self.assertFalse(ok)
            self.assertEqual(clicked[-1], task.C_SAFE_AREA)
            self.assertEqual(clicked.count("FIRE"), 5)

    def test_check_area_state_distinguishes_finished_failed_and_available(self):
        stubs = _load_ryou_toppa()
        with isolated_modules(stubs):
            mod = load_module_from_path("tasks.RyouToppa.script_task", repo_path("tasks", "RyouToppa", "script_task.py"))
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            task.screenshot = lambda: None

            task.appear = lambda target, threshold=None: target == "D1_1"
            self.assertEqual(task._check_area_state(0), "finished")
            self.assertFalse(task.check_area(0))

            task.appear = lambda target, threshold=None: target == "F1_2"
            self.assertEqual(task._check_area_state(1), "failed")
            self.assertFalse(task.check_area(1))

            task.appear = lambda target, threshold=None: False
            self.assertEqual(task._check_area_state(2), "available")
            self.assertTrue(task.check_area(2))

    def test_attack_area_suppresses_area_reclick_right_after_fire(self):
        stubs = _load_ryou_toppa()
        with isolated_modules(stubs):
            mod = load_module_from_path("tasks.RyouToppa.script_task", repo_path("tasks", "RyouToppa", "script_task.py"))
            task = mod.ScriptTask.__new__(mod.ScriptTask)
            task.config = types.SimpleNamespace(
                ryou_toppa=types.SimpleNamespace(
                    raid_config=types.SimpleNamespace(random_delay=False),
                    general_battle_config=types.SimpleNamespace(lock_team_enable=True, green_enable=False, preset_enable=False),
                )
            )
            # Frame sequence:
            # 0 (first frame reused): I_TOPPA_RECORD visible, no FIRE -> clicks C_1
            # 1: I_TOPPA_RECORD visible, FIRE visible -> clicks FIRE
            # 2: I_TOPPA_RECORD STILL visible (loading fade), FIRE gone -> MUST NOT re-click C_1!
            # 3: I_TOPPA_RECORD gone -> enters battle!
            state = {"frame": 0, "entered": False}
            clicked = []

            def fake_screenshot():
                state["frame"] += 1

            def fake_appear(target, threshold=None):
                if target == task.I_TOPPA_RECORD:
                    return state["frame"] < 3
                return False

            def fake_atc(target, **kw):
                if target == "FIRE" and state["frame"] == 1:
                    clicked.append("FIRE")
                    return True
                return False

            def fake_click(target, **kw):
                clicked.append(target)
                return True

            task.screenshot = fake_screenshot
            task.appear = fake_appear
            task.appear_then_click = fake_atc
            task.click = fake_click
            task.run_general_battle = lambda config=None: (state.__setitem__("entered", True) or True)

            t_now = [100.0]

            def fake_mono():
                t_now[0] += 0.4
                return t_now[0]

            with patch.object(mod.time, "sleep", lambda *a: None), patch.object(mod.time, "monotonic", fake_mono):
                ok = task.attack_area(0, skip_check=True, first_screenshot=False)

            self.assertTrue(ok)
            self.assertTrue(state["entered"])
            self.assertEqual(clicked, ["C_1", "FIRE"])
            # Locked team without green/preset skips redundant battle_before wait
            self.assertTrue(task.battle_before(None, task.config.ryou_toppa.general_battle_config))
