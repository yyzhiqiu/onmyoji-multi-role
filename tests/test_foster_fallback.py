"""Unit tests for KekkaiUtilize empty slot handling and rarity fallback cascade."""

import enum
import functools
import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT
KEKKAI_PATH = os.path.join(SRC, "tasks", "KekkaiUtilize", "script_task.py")


class _ShikigamiClass(enum.Enum):
    UR = "UR"
    SP = "SP"
    SSR = "SSR"
    SR = "SR"
    R = "R"
    N = "N"
    MATERIAL = "MATERIAL"


class _SelectFriendList(enum.Enum):
    SAME_SERVER = "SAME_SERVER"
    DIFFERENT_SERVER = "DIFFERENT_SERVER"


def _load_kekkai_module():
    for name in list(sys.modules):
        if name.startswith("tasks") or name in (
            "module.base.timer",
            "module.base.utils",
            "module.atom.image",
            "module.atom.image_grid",
            "module.logger",
            "module.exception",
            "kekkai_fallback_under_test",
        ):
            sys.modules.pop(name, None)

    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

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
    stub_mod("module", __path__=[])
    stub_mod("module.base", __path__=[])
    stub_mod("module.base.timer", Timer=object)
    stub_mod("module.base.utils", point2str=lambda *a: "")
    stub_mod("module.atom", __path__=[])
    stub_mod("module.atom.image", RuleImage=_FakeRuleImage)
    stub_mod("module.atom.image_grid", ImageGrid=object)
    stub_mod("module.logger", logger=types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        hr=lambda *a, **k: None,
    ))
    stub_mod("module.exception",
             FosterPreflightUnclear=_FakeException,
             GamePageUnknownError=_FakeException,
             GameStuckError=_FakeException,
             GameTooManyClickError=_FakeException,
             TaskEnd=_FakeException)

    stub_mod("tasks", __path__=[])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=_FakeGameUi)
    stub_mod("tasks.GameUi.default_pages", friend_foster_list=object())
    stub_mod("tasks.GameUi.page",
             page_main=object(), page_guild=object(),
             page_own_growth=object(), page_own_realm=object(),
             page_friend_realm=object(), page_friend_growth=object())
    stub_mod("tasks.Utils", __path__=[])
    stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass)
    stub_mod("tasks.KekkaiUtilize", __path__=[])
    stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("KekkaiUtilizeAssets", (), {}))
    stub_mod("tasks.KekkaiUtilize.config", UtilizeRule=object, SelectFriendList=_SelectFriendList)
    stub_mod("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a, **k: None)
    stub_mod("tasks.Component", __path__=[])
    stub_mod("tasks.Component.ReplaceShikigami", __path__=[])
    stub_mod("tasks.Component.ReplaceShikigami.replace_shikigami",
             ReplaceShikigami=type("ReplaceShikigami", (), {}))

    spec = importlib.util.spec_from_file_location("kekkai_fallback_under_test", KEKKAI_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestFosterFallback(unittest.TestCase):
    def setUp(self):
        self._saved_modules = dict(sys.modules)
        self.mod = _load_kekkai_module()
        self.ScriptTask = self.mod.ScriptTask

    def tearDown(self):
        for name in list(sys.modules):
            if name not in self._saved_modules:
                sys.modules.pop(name, None)
        for name, mod in self._saved_modules.items():
            if sys.modules.get(name) is not mod:
                sys.modules[name] = mod

    def _make_task(self, state_frames):
        obj = self.ScriptTask.__new__(self.ScriptTask)
        frames = list(state_frames)
        idx = {"i": 0}
        clicks = []
        clock = {"t": 100.0}

        def advance(dt=0.5):
            clock["t"] += dt
            return clock["t"]

        obj.I_U_CONFIRM_SMALL = "confirm_small"
        obj.I_UI_CONFIRM = "confirm"
        obj.I_UI_CONFIRM_SAMLL = "confirm_samll"
        for cls in _ShikigamiClass:
            setattr(obj, f"I_RS_{cls.value}_SELECTED", f"sel_{cls.value}")
        for i in range(1, 8):
            setattr(obj, f"C_SHIKIGAMI_LEFT_{i}", f"slot_{i}")

        obj.screenshot = lambda: advance(0.5)
        obj.appear = lambda item: str(item).startswith("sel_")
        obj.can_choose_foster = lambda: True
        obj.rarity_menu_open = lambda: False
        obj.click = lambda btn: clicks.append(btn)

        def next_states():
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return dict(frames[i])

        obj.foster_candidate_states = next_states
        return obj, clicks, clock

    def test_foster_rarity_order(self):
        self.assertEqual(
            self.ScriptTask.foster_rarity_order(_ShikigamiClass.N),
            [
                _ShikigamiClass.N,
                _ShikigamiClass.MATERIAL,
                _ShikigamiClass.R,
                _ShikigamiClass.SR,
                _ShikigamiClass.SSR,
                _ShikigamiClass.SP,
            ],
        )
        self.assertEqual(
            self.ScriptTask.foster_rarity_order(_ShikigamiClass.MATERIAL),
            [
                _ShikigamiClass.MATERIAL,
                _ShikigamiClass.R,
                _ShikigamiClass.SR,
                _ShikigamiClass.SSR,
                _ShikigamiClass.SP,
            ],
        )

    def test_partial_max_with_empty_trailing_slots_returns_no_shikigami(self):
        # 2 maxed N cards + 5 empty trailing slots (actual r2d2 scenario)
        frame = {1: "max", 2: "max", 3: "empty", 4: "empty", 5: "empty", 6: "empty", 7: "empty"}
        task, clicks, _ = self._make_task([frame, frame])

        orig_monotonic = self.mod.time.monotonic
        t = [0.0]

        def fake_mono():
            t[0] += 0.4
            return t[0]

        self.mod.time.monotonic = fake_mono
        try:
            res = task.submit_foster(7, _ShikigamiClass.N)
        finally:
            self.mod.time.monotonic = orig_monotonic

        self.assertEqual(res, "no_shikigami")
        self.assertEqual(clicks, [])

    def test_all_empty_waits_three_seconds_before_no_shikigami(self):
        empty_frame = {i: "empty" for i in range(1, 8)}
        task, _, _ = self._make_task([empty_frame])

        orig_monotonic = self.mod.time.monotonic
        ticks = [0.0]

        def fake_mono():
            ticks[0] += 0.5
            return ticks[0]

        self.mod.time.monotonic = fake_mono
        try:
            res = task.submit_foster(7, _ShikigamiClass.N)
        finally:
            self.mod.time.monotonic = orig_monotonic

        self.assertEqual(res, "no_shikigami")
        # 2 frames to stabilize previous_states + >=3.0s hold
        self.assertGreaterEqual(ticks[0], 3.5)

    def test_material_skips_max_and_clicks_available_card(self):
        # On MATERIAL tab, slots 5..7 are empty/max, slot 4 is available
        frame = {1: "max", 2: "max", 3: "busy", 4: "available", 5: "max", 6: "empty", 7: "empty"}
        after_click = {i: "busy" for i in range(1, 8)}
        task, clicks, _ = self._make_task([frame, frame, after_click])

        orig_monotonic = self.mod.time.monotonic
        ticks = [0.0]
        self.mod.time.monotonic = lambda: (ticks.__setitem__(0, ticks[0] + 0.5) or ticks[0])
        try:
            res = task.submit_foster(7, _ShikigamiClass.MATERIAL)
        finally:
            self.mod.time.monotonic = orig_monotonic

        self.assertTrue(res)
        self.assertEqual(clicks, ["slot_4"])

    def test_submit_foster_handles_stacked_reserve_shikigami_confirm(self):
        # Stage 1: click slot 4 -> I_U_CONFIRM_SMALL appears.
        # Stage 2: clicking I_U_CONFIRM_SMALL opens 「是否育成候补式神」(I_UI_CONFIRM) on top
        #          while dimmed I_U_CONFIRM_SMALL still matches underneath.
        # Must click I_UI_CONFIRM instead of re-clicking dimmed I_U_CONFIRM_SMALL,
        # and must not re-click I_U_CONFIRM_SMALL if it lingers briefly while closing.
        frame = {1: "max", 2: "max", 3: "busy", 4: "available", 5: "max", 6: "empty", 7: "empty"}
        task, clicks, _ = self._make_task([frame, frame])

        stage = {"s": "pick", "fade_frames": 0}

        def fake_appear(target):
            if target == task.I_RS_MATERIAL_SELECTED:
                return stage["s"] == "pick"
            if stage["s"] == "confirm1":
                return target == task.I_U_CONFIRM_SMALL
            if stage["s"] == "confirm2":
                # Both foreground I_UI_CONFIRM and dimmed underlying I_U_CONFIRM_SMALL match
                return target in (task.I_UI_CONFIRM, task.I_U_CONFIRM_SMALL)
            if stage["s"] == "fading":
                # Underlying dialog lingers for 2 frames (<10s) after stage-2 confirm
                stage["fade_frames"] += 1
                if stage["fade_frames"] > 2:
                    stage["s"] = "done"
                    return False
                return target == task.I_U_CONFIRM_SMALL
            return False

        def fake_click(target):
            clicks.append(target)
            if target == "slot_4":
                stage["s"] = "confirm1"
            elif target == task.I_U_CONFIRM_SMALL and stage["s"] == "confirm1":
                stage["s"] = "confirm2"
            elif target == task.I_UI_CONFIRM and stage["s"] == "confirm2":
                stage["s"] = "fading"

        task.appear = fake_appear
        task.click = fake_click

        orig_monotonic = self.mod.time.monotonic
        ticks = [0.0]
        self.mod.time.monotonic = lambda: (ticks.__setitem__(0, ticks[0] + 0.5) or ticks[0])
        try:
            res = task.submit_foster(7, _ShikigamiClass.MATERIAL)
        finally:
            self.mod.time.monotonic = orig_monotonic

        self.assertTrue(res)
        self.assertEqual(clicks, ["slot_4", "confirm_small", "confirm"])

    def test_run_utilize_cascades_through_rarities(self):
        obj = self.ScriptTask.__new__(self.ScriptTask)
        obj.switch_friend_list = lambda *a, **k: True
        obj._select_optimal_resource_card = lambda: True
        obj.friend_slot_ready = lambda: True
        obj.can_choose_foster = lambda: True
        switched = []
        submitted_calls = []

        def fake_switch(rarity, **kwargs):
            switched.append(rarity)
            return True

        def fake_submit(order, rarity):
            submitted_calls.append(rarity)
            if rarity in (_ShikigamiClass.N, _ShikigamiClass.MATERIAL):
                return "no_shikigami"
            return True

        obj.switch_shikigami_class = fake_switch
        obj.submit_foster = fake_submit

        res = obj.run_utilize(_SelectFriendList.SAME_SERVER, _ShikigamiClass.N, 7)
        self.assertTrue(res)
        self.assertEqual(switched, [_ShikigamiClass.N, _ShikigamiClass.MATERIAL, _ShikigamiClass.R])
        self.assertEqual(submitted_calls, [_ShikigamiClass.N, _ShikigamiClass.MATERIAL, _ShikigamiClass.R])

    def test_run_utilize_returns_no_shikigami_when_all_exhausted(self):
        obj = self.ScriptTask.__new__(self.ScriptTask)
        obj.switch_friend_list = lambda *a, **k: True
        obj._select_optimal_resource_card = lambda: True
        obj.friend_slot_ready = lambda: True
        obj.can_choose_foster = lambda: True
        switched = []

        obj.switch_shikigami_class = lambda r, **kw: (switched.append(r) or True)
        obj.submit_foster = lambda order, r: "no_shikigami"

        res = obj.run_utilize(_SelectFriendList.SAME_SERVER, _ShikigamiClass.N, 7)
        self.assertEqual(res, "no_shikigami")
        self.assertEqual(
            switched,
            [
                _ShikigamiClass.N,
                _ShikigamiClass.MATERIAL,
                _ShikigamiClass.R,
                _ShikigamiClass.SR,
                _ShikigamiClass.SSR,
                _ShikigamiClass.SP,
            ],
        )


if __name__ == "__main__":
    unittest.main()
