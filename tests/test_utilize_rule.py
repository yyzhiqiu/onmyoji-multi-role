"""Unit tests for KekkaiUtilize card priority rules, taiko_first tie-breaking, and early-stop logic."""

import datetime
import enum
import functools
import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT
CONFIG_PATH = os.path.join(SRC, "tasks", "KekkaiUtilize", "config.py")
SCRIPT_PATH = os.path.join(SRC, "tasks", "KekkaiUtilize", "script_task.py")


class _ShikigamiClass(enum.Enum):
    UR = "UR"
    SP = "SP"
    SSR = "SSR"
    SR = "SR"
    R = "R"
    N = "N"
    MATERIAL = "MATERIAL"


class _FakeImageGrid:
    def __init__(self, items):
        self.items = list(items)


def _load_modules():
    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    class _FakeBaseModel:
        pass

    class _FakeGameUi:
        def __init__(self, *a, **k):
            pass

    class _FakeRuleImage:
        def __init__(self, *a, **k):
            self.name = k.get("file", "rule")

    class _FakeException(Exception):
        pass

    if "cached_property" not in sys.modules:
        stub_mod("cached_property", cached_property=functools.cached_property)
    stub_mod("pydantic", BaseModel=_FakeBaseModel, Field=lambda *a, **k: k.get("default"))
    stub_mod("module", __path__=[])
    stub_mod("module.base", __path__=[])
    stub_mod("module.base.timer", Timer=object)
    stub_mod("module.base.utils", point2str=lambda *a: "")
    stub_mod("module.atom", __path__=[])
    stub_mod("module.atom.image", RuleImage=_FakeRuleImage)
    stub_mod("module.atom.image_grid", ImageGrid=_FakeImageGrid)
    stub_mod(
        "module.logger",
        logger=types.SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
            hr=lambda *a, **k: None,
        ),
    )
    stub_mod(
        "module.exception",
        FosterPreflightUnclear=_FakeException,
        GamePageUnknownError=_FakeException,
        GameStuckError=_FakeException,
        GameTooManyClickError=_FakeException,
        TaskEnd=_FakeException,
    )

    stub_mod("tasks", __path__=[os.path.join(SRC, "tasks")])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=_FakeGameUi)
    stub_mod("tasks.GameUi.default_pages", friend_foster_list=object())
    stub_mod(
        "tasks.GameUi.page",
        page_main=object(),
        page_guild=object(),
        page_own_growth=object(),
        page_own_realm=object(),
        page_friend_realm=object(),
        page_friend_growth=object(),
    )
    stub_mod("tasks.Utils", __path__=[])
    stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass)
    stub_mod("tasks.Component", __path__=[])
    stub_mod("tasks.Component.config_scheduler", Scheduler=_FakeBaseModel)
    stub_mod("tasks.Component.config_base", ConfigBase=_FakeBaseModel, TimeDelta=datetime.timedelta)
    stub_mod("tasks.Component.ReplaceShikigami", __path__=[])
    stub_mod(
        "tasks.Component.ReplaceShikigami.replace_shikigami",
        ReplaceShikigami=type("ReplaceShikigami", (), {}),
    )
    stub_mod("tasks.KekkaiUtilize", __path__=[os.path.join(SRC, "tasks", "KekkaiUtilize")])
    stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("KekkaiUtilizeAssets", (), {}))

    class _FakeCardClass(str, enum.Enum):
        TAIKO6 = "taiko_6"
        TAIKO5 = "taiko_5"
        TAIKO4 = "taiko_4"
        TAIKO3 = "taiko_3"
        FISH6 = "fish_6"
        FISH5 = "fish_5"
        FISH4 = "fish_4"
        FISH3 = "fish_3"

    stub_mod("tasks.KekkaiUtilize.utils", CardClass=_FakeCardClass, target_to_card_class=lambda *a, **k: None)

    cfg_spec = importlib.util.spec_from_file_location("tasks.KekkaiUtilize.config", CONFIG_PATH)
    cfg_mod = importlib.util.module_from_spec(cfg_spec)
    sys.modules["tasks.KekkaiUtilize.config"] = cfg_mod
    cfg_spec.loader.exec_module(cfg_mod)

    scr_spec = importlib.util.spec_from_file_location("tasks.KekkaiUtilize.script_task", SCRIPT_PATH)
    scr_mod = importlib.util.module_from_spec(scr_spec)
    sys.modules["tasks.KekkaiUtilize.script_task"] = scr_mod
    scr_spec.loader.exec_module(scr_mod)

    return cfg_mod, scr_mod


class TestUtilizeRule(unittest.TestCase):
    def setUp(self):
        self._saved_modules = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("tasks", "module", "pydantic")):
                sys.modules.pop(k, None)
        self.cfg_mod, self.scr_mod = _load_modules()
        self.UtilizeRule = self.cfg_mod.UtilizeRule
        self.ScriptTask = self.scr_mod.ScriptTask

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved_modules:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved_modules)

    def test_utilize_rule_enum_values(self):
        values = [item.value for item in self.UtilizeRule]
        self.assertEqual(values, ["default", "taiko_first", "kaiko", "fish"])

    def test_pick_optimal_resource_value_tiers_and_tie_breakers(self):
        pick = self.ScriptTask._pick_optimal_resource
        default_rule = self.UtilizeRule.DEFAULT
        taiko_first = self.UtilizeRule.TAIKO_FIRST

        # 76 太鼓 (tier 0) beats 134 斗鱼 (tier 2) under BOTH rules
        self.assertEqual(pick(default_rule, 134, 76), ("太鼓", 76))
        self.assertEqual(pick(taiko_first, 134, 76), ("太鼓", 76))

        # 151 斗鱼 vs 76 太鼓 (both tier 0): tie-broken by rule
        self.assertEqual(pick(default_rule, 151, 76), ("斗鱼", 151))
        self.assertEqual(pick(taiko_first, 151, 76), ("太鼓", 76))

        # 134 斗鱼 vs 67 太鼓 (both tier 2): tie-broken by rule
        self.assertEqual(pick(default_rule, 134, 67), ("斗鱼", 134))
        self.assertEqual(pick(taiko_first, 134, 67), ("太鼓", 67))

        # 143 斗鱼 (tier 1) beats 67 太鼓 (tier 2) under BOTH rules
        self.assertEqual(pick(default_rule, 143, 67), ("斗鱼", 143))
        self.assertEqual(pick(taiko_first, 143, 67), ("斗鱼", 143))

        # 67 太鼓 (tier 2) beats 126 斗鱼 (tier 3) under BOTH rules
        self.assertEqual(pick(default_rule, 126, 67), ("太鼓", 67))
        self.assertEqual(pick(taiko_first, 126, 67), ("太鼓", 67))

        # 101 斗鱼 vs 59 太鼓 (both tier 4)
        self.assertEqual(pick(default_rule, 101, 59), ("斗鱼", 101))
        self.assertEqual(pick(taiko_first, 101, 59), ("太鼓", 59))

        # 84 斗鱼 vs 50 太鼓 (both tier 5)
        self.assertEqual(pick(default_rule, 84, 50), ("斗鱼", 84))
        self.assertEqual(pick(taiko_first, 84, 50), ("太鼓", 50))

        # None / below presets
        self.assertIsNone(pick(default_rule, 0, 0))
        self.assertIsNone(pick(taiko_first, 80, 40))

    def test_pick_optimal_resource_zero_value_skips_warning(self):
        warnings = []
        self.scr_mod.logger.warning = lambda msg, *a, **k: warnings.append(msg)
        res = self.ScriptTask._pick_optimal_resource(self.UtilizeRule.TAIKO_FIRST, 0, 67)
        self.assertEqual(res, ("太鼓", 67))
        self.assertEqual(warnings, [])

    def test_should_early_stop(self):
        stop = self.ScriptTask._should_early_stop
        default_rule = self.UtilizeRule.DEFAULT
        taiko_first = self.UtilizeRule.TAIKO_FIRST

        # taiko_first skips early-stop on 151 斗鱼 to keep looking for 76 太鼓
        self.assertFalse(stop(taiko_first, "斗鱼", 151, 151))
        self.assertTrue(stop(taiko_first, "太鼓", 76, 76))
        self.assertFalse(stop(taiko_first, "太鼓", 67, 76))

        # default early-stops on either max tier card
        self.assertTrue(stop(default_rule, "斗鱼", 151, 151))
        self.assertTrue(stop(default_rule, "太鼓", 76, 76))

    def test_order_targets_for_taiko_first(self):
        task = self.ScriptTask.__new__(self.ScriptTask)
        task.I_U_TAIKO_6 = "T6"
        task.I_U_TAIKO_5 = "T5"
        task.I_U_FISH_6 = "F6"
        task.I_U_FISH_5 = "F5"
        task.config = types.SimpleNamespace(
            kekkai_utilize=types.SimpleNamespace(
                utilize_config=types.SimpleNamespace(utilize_rule=self.UtilizeRule.TAIKO_FIRST)
            )
        )
        grid = task.order_targets
        self.assertEqual(grid.items, ["T6", "F6", "T5", "F5"])

    def test_collect_realm_box_exp_clean_close_without_warning(self):
        task = self.ScriptTask.__new__(self.ScriptTask)
        task.device = types.SimpleNamespace(image="frame")
        task.I_BOX_EXP_MAX = "box_exp_max"
        task.I_EXP_EXTRACT = "exp_extract"
        task.I_UI_REWARD = "ui_reward"
        task.I_UI_CONFIRM = "ui_confirm"
        task.I_UI_CANCEL = "ui_cancel"
        task.I_UI_BACK_RED = "ui_back_red"
        task.C_UI_REWARD = "c_ui_reward"
        task.O_BOX_EXP = types.SimpleNamespace(ocr=lambda im: (120000, 40000, 160000))
        task.result_message = "已核实新寄养位被占用，剩余 5:59:28"

        step = {"n": 0}
        max_icon_present = {"v": True}

        def fake_screenshot():
            step["n"] += 1
            if step["n"] >= 3:
                max_icon_present["v"] = False

        def fake_appear(target):
            if step["n"] == 1:
                return target == "box_exp_max"
            if step["n"] == 2:
                return target == "exp_extract"
            return False

        clicks = []
        task.screenshot = fake_screenshot
        task.appear = fake_appear
        task.click = lambda target: clicks.append(target)
        task.close_realm_box = lambda name, req: None

        self.scr_mod.page_own_realm = types.SimpleNamespace(
            recognizer=types.SimpleNamespace(evaluate=lambda _self: step["n"] in (1, 3))
        )
        warnings = []
        self.scr_mod.logger.warning = lambda msg, *a, **k: warnings.append(msg)

        task.collect_realm_box("经验盒", ("box_exp_max", "box_exp"), "exp_extract", exp_waste=True)
        self.assertEqual(clicks, ["box_exp_max", "exp_extract"])
        self.assertFalse(getattr(task, "cleanup_warning", False))
        self.assertNotIn("经验盒未确认领取", task.result_message)
        self.assertEqual(warnings, [])

    def test_collect_realm_box_closes_stray_modal_before_opening_box(self):
        task = self.ScriptTask.__new__(self.ScriptTask)
        task.device = types.SimpleNamespace(image="frame")
        task.I_BOX_AP = "box_ap"
        task.I_AP_EXTRACT = "ap_extract"
        task.I_UI_REWARD = "ui_reward"
        task.I_UI_CONFIRM = "ui_confirm"
        task.I_UI_CANCEL = "ui_cancel"
        task.I_UI_BACK_RED = "ui_back_red"
        task.C_UI_REWARD = "c_ui_reward"

        # Screen starts on stray realm card modal (I_UI_BACK_RED visible, not page_own_realm).
        # Closing it returns to page_own_realm where box_ap is not present -> clean return.
        state = {"stray_open": True}
        clicks = []

        def fake_appear(target):
            if state["stray_open"]:
                return target == "ui_back_red"
            return False

        def fake_click(target):
            clicks.append(target)
            if target == "ui_back_red":
                state["stray_open"] = False

        task.screenshot = lambda: None
        task.appear = fake_appear
        task.click = fake_click
        task.close_realm_box = lambda name, req: None

        self.scr_mod.page_own_realm = types.SimpleNamespace(
            recognizer=types.SimpleNamespace(evaluate=lambda _self: not state["stray_open"])
        )

        task.collect_realm_box("体力盒", ("box_ap",), "ap_extract")
        self.assertEqual(clicks, ["ui_back_red"])


if __name__ == "__main__":
    unittest.main()
