"""Unit tests for KekkaiActivation star-level rules, fallback modes, yield order, and UI safety."""

import datetime
import enum
import functools
import importlib.util
import os
import re
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT
CONFIG_PATH = os.path.join(SRC, "tasks", "KekkaiActivation", "config.py")
SCRIPT_PATH = os.path.join(SRC, "tasks", "KekkaiActivation", "script_task.py")
HTML_PATH = os.path.join(ROOT, "workbench", "index.html")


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


class _FakeRuleClick:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _parse_hourly_rate(text: str, resource: str):
    cleaned = re.sub(r"\s+", "", text).upper()
    m = re.fullmatch(re.escape(resource) + r"\+([1-9][0-9]*)/H", cleaned)
    return int(m.group(1)) if m else None


def _make_ocr_item(text: str, y_rel: int):
    box = [[10, y_rel], [190, y_rel], [190, y_rel + 28], [10, y_rel + 28]]
    return types.SimpleNamespace(ocr_text=text, box=box)


class _FakeTpl:
    def __init__(self, name: str, threshold: float = 0.8):
        self.name = name
        self.threshold = threshold
        self.matches = []

    def match_all_any(self, image, threshold=None, nms_threshold=0.3):
        return list(self.matches)


def _load_modules():
    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    class _FakeBaseModel:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    class _FakeGameUi:
        def __init__(self, *a, **k):
            pass

    class _FakeException(Exception):
        pass

    class _TaskEnd(Exception):
        pass

    if "cached_property" not in sys.modules:
        stub_mod("cached_property", cached_property=functools.cached_property)
    stub_mod(
        "pydantic",
        BaseModel=_FakeBaseModel,
        Field=lambda *a, **k: k.get("default"),
    )
    stub_mod("module", __path__=[])
    stub_mod("module.base", __path__=[])
    stub_mod("module.base.timer", Timer=object)
    stub_mod("module.base.utils", point2str=lambda *a: f"{a}")
    stub_mod("module.atom", __path__=[])
    stub_mod("module.atom.click", RuleClick=_FakeRuleClick)
    stub_mod("module.atom.image", RuleImage=object)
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
        TaskEnd=_TaskEnd,
        GameStuckError=_FakeException,
    )
    stub_mod("tasks", __path__=[os.path.join(SRC, "tasks")])
    stub_mod("tasks.Component", __path__=[])
    stub_mod("tasks.Component.config_scheduler", Scheduler=_FakeBaseModel)
    stub_mod("tasks.Component.config_base", ConfigBase=_FakeBaseModel, TimeDelta=datetime.timedelta)
    stub_mod("tasks.Utils", __path__=[])
    stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass)
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod(
        "tasks.GameUi.page",
        page_main=object(),
        page_guild=object(),
        page_own_realm=object(),
    )
    stub_mod("tasks.KekkaiUtilize", __path__=[])
    stub_mod("tasks.KekkaiUtilize.script_task", ScriptTask=type("KU", (), {}))

    class _FakeCardClass(str, enum.Enum):
        TAIKO6 = "taiko_6"
        TAIKO5 = "taiko_5"
        TAIKO4 = "taiko_4"
        TAIKO3 = "taiko_3"
        TAIKO = "taiko"
        FISH6 = "fish_6"
        FISH5 = "fish_5"
        FISH4 = "fish_4"
        FISH3 = "fish_3"
        FISH = "fish"
        MOON6 = "moon_6"
        MOON5 = "moon_5"
        MOON4 = "moon_4"
        MOON3 = "moon_3"
        MOON2 = "moon_2"
        MOON1 = "moon_1"

    stub_mod("tasks.KekkaiUtilize.utils", CardClass=_FakeCardClass)
    stub_mod("tasks.KekkaiActivation", __path__=[os.path.join(SRC, "tasks", "KekkaiActivation")])
    stub_mod("tasks.KekkaiActivation.assets", KekkaiActivationAssets=type("Assets", (), {}))
    stub_mod("tasks.KekkaiActivation.utils", parse_hourly_rate=_parse_hourly_rate)

    cfg_spec = importlib.util.spec_from_file_location("tasks.KekkaiActivation.config", CONFIG_PATH)
    cfg_mod = importlib.util.module_from_spec(cfg_spec)
    sys.modules["tasks.KekkaiActivation.config"] = cfg_mod
    cfg_spec.loader.exec_module(cfg_mod)

    scr_spec = importlib.util.spec_from_file_location("tasks.KekkaiActivation.script_task", SCRIPT_PATH)
    scr_mod = importlib.util.module_from_spec(scr_spec)
    sys.modules["tasks.KekkaiActivation.script_task"] = scr_mod
    scr_spec.loader.exec_module(scr_mod)

    return cfg_mod, scr_mod, _TaskEnd


class TestKekkaiActivationRule(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("tasks", "module", "pydantic")):
                sys.modules.pop(k, None)
        self.cfg_mod, self.scr_mod, self.TaskEnd = _load_modules()
        self.CardType = self.cfg_mod.CardType
        self.CardStarRule = self.cfg_mod.CardStarRule
        self.CardOrder = self.cfg_mod.CardOrder
        self.ScriptTask = self.scr_mod.ScriptTask

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def _make_task(
        self,
        *,
        card_type=None,
        taiko_star_rule=None,
        taiko_order=None,
        fish_star_rule=None,
        fish_order=None,
    ):
        task = self.ScriptTask.__new__(self.ScriptTask)
        cfg = self.cfg_mod.ActivationConfig(
            card_type=card_type or self.CardType.TAIKO,
            taiko_star_rule=taiko_star_rule or self.CardStarRule.STAR_6_THEN_5,
            taiko_order=taiko_order or self.CardOrder.LOWEST,
            fish_star_rule=fish_star_rule or self.CardStarRule.STAR_6_ONLY,
            fish_order=fish_order or self.CardOrder.HIGHEST,
        )
        task.config = types.SimpleNamespace(
            kekkai_activation=types.SimpleNamespace(activation_config=cfg)
        )
        task.device = types.SimpleNamespace(image="frame", swipe_adb=lambda *a, **k: None)
        task.screenshot = lambda: None
        task.O_CHECK_CARD_NUMBER = types.SimpleNamespace(roi=(305, 153, 107, 481), detect_and_ocr=lambda im: [])
        task.O_CARD_ALL_TIME = None
        for name in (
            "I_CARDS_KAIKO_6", "I_CARDS_KAIKO_5", "I_CARDS_KAIKO_4", "I_CARDS_KAIKO_3",
            "I_CARDS_FISH_6", "I_CARDS_FISH_5", "I_CARDS_FISH_4", "I_CARDS_FISH_3",
        ):
            setattr(task, name, _FakeTpl(name, threshold=0.85 if "4" in name else 0.8))
        task.I_A_CARD_KAIKO = "tab_taiko"
        task.I_A_CARD_FISH = "tab_fish"
        task.C_A_SELECT_CARD_LIST = "dropdown"
        task.I_A_ACTIVATE_YELLOW = "activate_yellow"
        task.next_runs = []
        task.set_next_run = lambda task_name=None, **kw: task.next_runs.append((task_name, kw))
        return task

    @staticmethod
    def _set_screen_cards(task, single_type, rows):
        """rows: list of (star, text, abs_cy) aligned within screen ROI y>=153."""
        for name in (
            "I_CARDS_KAIKO_6", "I_CARDS_KAIKO_5", "I_CARDS_KAIKO_4", "I_CARDS_KAIKO_3",
            "I_CARDS_FISH_6", "I_CARDS_FISH_5", "I_CARDS_FISH_4", "I_CARDS_FISH_3",
        ):
            getattr(task, name).matches = []
        prefix = "I_CARDS_KAIKO_" if str(getattr(single_type, "value", single_type)) == "太鼓" else "I_CARDS_FISH_"
        ocr_items = []
        roi_y = task.O_CHECK_CARD_NUMBER.roi[1]
        for star, text, abs_cy in rows:
            tpl = getattr(task, f"{prefix}{star}")
            tpl.matches.append((0.95, 192, abs_cy - 35, 88, 70))
            ocr_items.append(_make_ocr_item(text, abs_cy - roi_y - 14))
        task.O_CHECK_CARD_NUMBER.detect_and_ocr = lambda im: ocr_items

    def _wire_screen_sequence(self, task, single_type, screens):
        idx = {"i": 0}
        snaps = []
        for k, _ in enumerate(screens):
            snaps.append(f"snap_{k}")

        def load_current():
            i = min(idx["i"], len(screens) - 1)
            self._set_screen_cards(task, single_type, screens[i])

        task.screenshot = load_current
        task._list_snapshot = lambda: snaps[min(idx["i"], len(snaps) - 1)]

        swipes = []

        def fake_swipe(direction="down", distance=410):
            swipes.append((direction, distance))
            if direction == "down" and idx["i"] + 1 < len(screens):
                idx["i"] += 1
            elif direction == "up" and idx["i"] > 0:
                idx["i"] -= 1

        task._swipe_card_list = fake_swipe
        return swipes

    def test_defaults_and_star_plans(self):
        cfg_cls = self.cfg_mod.ActivationConfig
        self.assertEqual(cfg_cls.card_type, self.CardType.TAIKO)
        self.assertEqual(cfg_cls.taiko_star_rule, self.CardStarRule.STAR_6_THEN_5)
        self.assertEqual(cfg_cls.taiko_order, self.CardOrder.LOWEST)
        self.assertEqual(cfg_cls.fish_star_rule, self.CardStarRule.STAR_6_ONLY)
        self.assertEqual(cfg_cls.fish_order, self.CardOrder.HIGHEST)
        self.assertFalse(hasattr(cfg_cls, "min_taiko_num"))
        self.assertFalse(hasattr(cfg_cls, "min_fish_num"))
        self.assertEqual([c.value for c in self.CardType], ["太鼓", "斗鱼", "taiko_then_fish", "fish_then_taiko"])
        self.assertEqual([s.value for s in self.CardStarRule], ["6_only", "6_then_5", "5_then_6", "5_only"])

        star_plan = self.ScriptTask._star_search_plan
        self.assertEqual(star_plan(self.CardStarRule.STAR_6_ONLY), [6])
        self.assertEqual(star_plan(self.CardStarRule.STAR_6_THEN_5), [6, 5])
        self.assertEqual(star_plan(self.CardStarRule.STAR_5_THEN_6), [5, 6])
        self.assertEqual(star_plan(self.CardStarRule.STAR_5_ONLY), [5])
        with self.assertRaises(ValueError):
            star_plan("4_only")

    def test_detect_star_icons_deduplicates_row_by_highest_score(self):
        task = self._make_task(card_type=self.CardType.TAIKO)
        task.I_CARDS_KAIKO_6.matches = [(0.96, 192, 170, 89, 73)]  # cy=206.5
        task.I_CARDS_KAIKO_5.matches = [
            (0.82, 192, 180, 88, 58),  # cy=209.0 (overlaps row 1 -> dropped)
            (0.91, 192, 320, 88, 58),  # cy=349.0 (row 2 -> kept)
        ]
        icons = task._detect_star_icons("frame", self.CardType.TAIKO)
        self.assertEqual([(star, round(score, 2)) for star, score, _ in icons], [(6, 0.96), (5, 0.91)])

    def test_pair_cards_with_stars_respects_gap_and_never_guesses(self):
        ocr_rows = [
            _make_ocr_item("勾玉+8/H", 50),    # abs cy = 153 + 64 = 217
            _make_ocr_item("勾玉+8/H", 170),   # abs cy = 153 + 184 = 337
            _make_ocr_item("勾玉+7/H", 340),   # abs cy = 153 + 354 = 507 (unpaired)
        ]
        icons = [(6, 0.95, 210.0), (5, 0.92, 330.0)]
        paired = self.ScriptTask._pair_cards_with_stars(ocr_rows, "勾玉", 153, icons, max_y_gap=65.0)
        self.assertEqual([(star, rate) for star, rate, _ in paired], [(6, 8), (5, 8)])

    def test_6_only_lowest_distinguishes_same_rate_6_vs_5_star(self):
        task = self._make_task(
            card_type=self.CardType.TAIKO,
            taiko_star_rule=self.CardStarRule.STAR_6_ONLY,
            taiko_order=self.CardOrder.LOWEST,
        )
        screens = [
            [
                (6, "勾玉+9/H", 200),
                (6, "勾玉+9/H", 320),
                (6, "勾玉+8/H", 440),
            ],
            [
                (6, "勾玉+8/H", 200),  # 6★ 8/H -> MUST pick this
                (5, "勾玉+8/H", 320),  # 5★ 8/H -> same rate, must NOT pick
                (5, "勾玉+7/H", 440),
            ],
        ]
        swipes = self._wire_screen_sequence(task, self.CardType.TAIKO, screens)
        click, res, rate, star = task.check_card_num(self.CardType.TAIKO)
        self.assertEqual((res, rate, star), ("勾玉", 8, 6))
        self.assertEqual(swipes, [("down", 340)])
        self.assertLess(click.roi_front[1], 250)

    def test_6_only_highest_picks_top_6_star_immediately(self):
        task = self._make_task(
            card_type=self.CardType.FISH,
            fish_star_rule=self.CardStarRule.STAR_6_ONLY,
            fish_order=self.CardOrder.HIGHEST,
        )
        screens = [
            [
                (6, "体力+16/H", 200),
                (6, "体力+18/H", 320),
                (6, "体力+17/H", 440),
            ],
        ]
        swipes = self._wire_screen_sequence(task, self.CardType.FISH, screens)
        click, res, rate, star = task.check_card_num(self.CardType.FISH)
        self.assertEqual((res, rate, star), ("体力", 18, 6))
        self.assertEqual(swipes, [])
        self.assertAlmostEqual(click.roi_front[1], 306, delta=5)

    def test_6_only_stops_immediately_when_only_5_star_seen(self):
        task = self._make_task(
            card_type=self.CardType.FISH,
            fish_star_rule=self.CardStarRule.STAR_6_ONLY,
            fish_order=self.CardOrder.HIGHEST,
        )
        screens = [
            [(5, "体力+16/H", 200), (5, "体力+15/H", 320)],
            [(5, "体力+14/H", 200)],
        ]
        swipes = self._wire_screen_sequence(task, self.CardType.FISH, screens)
        self.assertIsNone(task.check_card_num(self.CardType.FISH))
        self.assertEqual(swipes, [])

    def test_6_then_5_falls_back_to_5_star_without_reset_when_no_6_star(self):
        task = self._make_task(
            card_type=self.CardType.TAIKO,
            taiko_star_rule=self.CardStarRule.STAR_6_THEN_5,
            taiko_order=self.CardOrder.LOWEST,
        )
        resets = []
        task._select_card_type_filter = lambda ct: resets.append(ct)
        screens = [
            [(5, "勾玉+8/H", 200), (5, "勾玉+7/H", 320), (4, "勾玉+6/H", 440)],
        ]
        swipes = self._wire_screen_sequence(task, self.CardType.TAIKO, screens)
        click, res, rate, star = task.check_card_num(self.CardType.TAIKO)
        self.assertEqual((res, rate, star), ("勾玉", 7, 5))
        self.assertEqual(resets, [])
        self.assertEqual(swipes, [])

    def test_5_then_6_scrolls_past_many_6_stars_and_resets_if_no_5_star(self):
        # Case A: 5 pages of 6★ followed by 5★ -> keeps scrolling (>3 swipes) and picks 5★
        task = self._make_task(
            card_type=self.CardType.TAIKO,
            taiko_star_rule=self.CardStarRule.STAR_5_THEN_6,
            taiko_order=self.CardOrder.LOWEST,
        )
        screens_with_5 = [
            [(6, "勾玉+9/H", 220), (6, "勾玉+9/H", 360)],
            [(6, "勾玉+9/H", 220), (6, "勾玉+8/H", 360)],
            [(6, "勾玉+8/H", 220), (6, "勾玉+8/H", 360)],
            [(6, "勾玉+8/H", 220), (6, "勾玉+7/H", 360)],
            [(5, "勾玉+8/H", 220), (5, "勾玉+7/H", 360), (4, "勾玉+6/H", 500)],
        ]
        swipes = self._wire_screen_sequence(task, self.CardType.TAIKO, screens_with_5)
        _, res, rate, star = task.check_card_num(self.CardType.TAIKO)
        self.assertEqual((res, rate, star), ("勾玉", 7, 5))
        self.assertEqual(len(swipes), 4)

        # Case B: Only 6★ and 4★ exist (no 5★) -> resets to top and selects 6★
        task2 = self._make_task(
            card_type=self.CardType.TAIKO,
            taiko_star_rule=self.CardStarRule.STAR_5_THEN_6,
            taiko_order=self.CardOrder.LOWEST,
        )
        screens_no_5 = [
            [(6, "勾玉+9/H", 220), (6, "勾玉+8/H", 360)],
            [(4, "勾玉+6/H", 220)],
        ]
        idx = {"i": 0}
        snaps = ["s0", "s1"]
        task2.screenshot = lambda: self._set_screen_cards(task2, self.CardType.TAIKO, screens_no_5[idx["i"]])
        task2._list_snapshot = lambda: snaps[idx["i"]]

        def fake_swipe(direction="down", distance=410):
            if direction == "down":
                idx["i"] = 1
            elif direction == "up":
                idx["i"] = 0

        task2._swipe_card_list = fake_swipe
        resets = []

        def fake_reset(ct):
            resets.append(ct)
            idx["i"] = 0

        task2._select_card_type_filter = fake_reset

        _, res, rate, star = task2.check_card_num(self.CardType.TAIKO)
        self.assertEqual((res, rate, star), ("勾玉", 8, 6))
        self.assertEqual(resets, [self.CardType.TAIKO])

    def test_lowest_overshoot_boundary_swipes_back_up(self):
        task = self._make_task(
            card_type=self.CardType.TAIKO,
            taiko_star_rule=self.CardStarRule.STAR_6_ONLY,
            taiko_order=self.CardOrder.LOWEST,
        )
        screens = [
            [(6, "勾玉+9/H", 200), (6, "勾玉+8/H", 340)],
            [(5, "勾玉+8/H", 200), (5, "勾玉+7/H", 340)],
        ]
        swipes = self._wire_screen_sequence(task, self.CardType.TAIKO, screens)
        click, res, rate, star = task.check_card_num(self.CardType.TAIKO)
        self.assertEqual((res, rate, star), ("勾玉", 8, 6))
        self.assertEqual(swipes, [("down", 340), ("up", 260)])
        self.assertAlmostEqual(click.roi_front[1], 326, delta=5)

    def test_taiko_then_fish_strictly_follows_fish_star_and_order_rules(self):
        task = self._make_task(
            card_type=self.CardType.TAIKO_THEN_FISH,
            taiko_star_rule=self.CardStarRule.STAR_6_THEN_5,
            taiko_order=self.CardOrder.LOWEST,
            fish_star_rule=self.CardStarRule.STAR_6_ONLY,
            fish_order=self.CardOrder.HIGHEST,
        )
        dropdown_shown = []
        clicked = []

        def fake_appear(target):
            if target == "activate_yellow":
                return True
            if target in ("tab_taiko", "tab_fish"):
                cnt = dropdown_shown.count(target)
                dropdown_shown.append(target)
                return cnt < 2
            return False

        task.appear = fake_appear
        task.appear_then_click = lambda target, **k: (clicked.append(target), True)[1]
        task.click = lambda target, **k: (clicked.append(target), True)[1]

        class _FakeImg:
            def __getitem__(self, key):
                return self

            def copy(self):
                return self

        task.device = types.SimpleNamespace(image=_FakeImg())

        current_type = {"t": self.CardType.TAIKO}
        orig_select = task._select_card_type_filter

        def tracked_select(st):
            current_type["t"] = st
            return orig_select(st)

        task._select_card_type_filter = tracked_select
        task._list_snapshot = lambda: "snap_same"
        task._swipe_card_list = lambda **k: None

        def dynamic_screenshot():
            if current_type["t"] == self.CardType.TAIKO:
                # Only 4★ Taiko available -> no 6★/5★ Taiko -> fallback to Fish
                self._set_screen_cards(task, self.CardType.TAIKO, [(4, "勾玉+6/H", 220)])
            else:
                # Fish page has 6★ (16/H & 18/H) and 5★ (15/H)
                self._set_screen_cards(
                    task,
                    self.CardType.FISH,
                    [(6, "体力+16/H", 200), (6, "体力+18/H", 320), (5, "体力+15/H", 440)],
                )

        task.screenshot = dynamic_screenshot
        task.O_CARD_ALL_TIME = types.SimpleNamespace(ocr_duration=lambda im: datetime.timedelta(hours=27))
        sys.modules["module.ocr"] = types.ModuleType("module.ocr")
        sys.modules["module.ocr.models"] = types.SimpleNamespace(
            get_ocr_model=lambda: types.SimpleNamespace(
                detect_and_ocr=lambda im: [
                    types.SimpleNamespace(ocr_text="6星斗鱼"),
                    types.SimpleNamespace(ocr_text="体力+18/H"),
                ]
            )
        )

        orig_sleep = self.scr_mod.time.sleep
        self.scr_mod.time.sleep = lambda *_: None
        try:
            task.screening_card(self.CardType.TAIKO_THEN_FISH)
        finally:
            self.scr_mod.time.sleep = orig_sleep

        row_clicks = [c for c in clicked if isinstance(c, _FakeRuleClick)]
        self.assertEqual(len(row_clicks), 1)
        # Picked 6★ Fish +18/H (cy=320) strictly following fish_star_rule=6_only + fish_order=highest
        self.assertAlmostEqual(row_clicks[0].roi_front[1], 306, delta=5)

        # Also verify when Fish only has 5★ while fish_star_rule=6_only -> skips 5★ and reports both rules
        def screenshot_no_eligible_fish():
            if current_type["t"] == self.CardType.TAIKO:
                self._set_screen_cards(task, self.CardType.TAIKO, [(4, "勾玉+6/H", 220)])
            else:
                self._set_screen_cards(task, self.CardType.FISH, [(5, "体力+16/H", 200)])

        task.screenshot = screenshot_no_eligible_fish
        dropdown_shown.clear()
        orig_sleep = self.scr_mod.time.sleep
        self.scr_mod.time.sleep = lambda *_: None
        try:
            with self.assertRaises(self.TaskEnd):
                task.screening_card(self.CardType.TAIKO_THEN_FISH)
        finally:
            self.scr_mod.time.sleep = orig_sleep

        self.assertIn("太鼓（先 6★ 后 5★）或斗鱼（仅挂 6★）", task.result_message)

    def test_duration_matches_star_and_missing_duration_safe(self):
        fn = self.ScriptTask._duration_matches_star
        self.assertTrue(fn(datetime.timedelta(hours=27), 6))
        self.assertFalse(fn(datetime.timedelta(hours=23), 6))
        self.assertTrue(fn(datetime.timedelta(hours=23), 5))
        self.assertTrue(fn(datetime.timedelta(hours=18), 5))
        self.assertTrue(fn(datetime.timedelta(hours=17), 5))
        self.assertTrue(fn(datetime.timedelta(hours=16), 5))
        self.assertFalse(fn(datetime.timedelta(hours=15), 5))
        self.assertFalse(fn(datetime.timedelta(hours=27), 5))

        exp_parse = self.ScriptTask._parse_preview_exp
        exp_match = self.ScriptTask._exp_matches_star
        self.assertEqual(exp_parse("太鼓17小时式神经验+2000/h勾玉+6/h"), 2000)
        self.assertEqual(exp_parse("太鼓16小时式神经验+1600/h勾玉+6/h"), 1600)
        self.assertEqual(exp_parse("太鼓26小时式神经验+2400/h勾玉+8/h"), 2400)
        self.assertTrue(exp_match(2000, 5))
        self.assertTrue(exp_match(2400, 5))
        self.assertFalse(exp_match(1600, 5))
        self.assertTrue(exp_match(2400, 6))
        self.assertFalse(exp_match(2000, 6))

        # Preview check when O_CARD_ALL_TIME returns None/zero must still succeed
        task = self._make_task(card_type=self.CardType.TAIKO, taiko_star_rule=self.CardStarRule.STAR_6_ONLY)
        task.appear = lambda target: target == "activate_yellow"
        task.appear_then_click = lambda target, **k: True
        task.click = lambda target, **k: True
        task._select_card_type_filter = lambda ct: None
        task._find_card_of_star = lambda ct, star, order: ((_FakeRuleClick(roi_front=(300, 200, 80, 28)), "勾玉", 8, 6), False)

        class _FakeImg:
            def __getitem__(self, key):
                return self

            def copy(self):
                return self

        task.device = types.SimpleNamespace(image=_FakeImg())
        task.O_CARD_ALL_TIME = types.SimpleNamespace(ocr_duration=lambda im: None)
        sys.modules["module.ocr"] = types.ModuleType("module.ocr")
        sys.modules["module.ocr.models"] = types.SimpleNamespace(
            get_ocr_model=lambda: types.SimpleNamespace(
                detect_and_ocr=lambda im: [
                    types.SimpleNamespace(ocr_text="太鼓"),
                    types.SimpleNamespace(ocr_text="勾玉+8/H"),
                ]
            )
        )
        orig_sleep = self.scr_mod.time.sleep
        self.scr_mod.time.sleep = lambda *_: None
        try:
            task.screening_card(self.CardType.TAIKO)
        finally:
            self.scr_mod.time.sleep = orig_sleep

    def test_preview_hours_cross_check_and_exit_confirm(self):
        self.assertEqual(self.ScriptTask._parse_preview_hours("5星太鼓19小时勾玉+7/H"), 19)
        self.assertEqual(self.ScriptTask._parse_preview_hours("6星太鼓26小时勾玉+8/H"), 26)
        self.assertEqual(self.ScriptTask._parse_preview_hours("太鼓剩余18:59:56"), 18)

        # Expecting 6★ but preview reads 19小时 (<25h) -> rejected and hits 45s timeout cleanly
        task = self._make_task(card_type=self.CardType.TAIKO, taiko_star_rule=self.CardStarRule.STAR_6_ONLY)
        task.appear = lambda target: target == "activate_yellow"
        task.appear_then_click = lambda target, **k: True
        task.click = lambda target, **k: True
        task._select_card_type_filter = lambda ct: None
        task._find_card_of_star = lambda ct, star, order: ((_FakeRuleClick(roi_front=(300, 200, 80, 28)), "勾玉", 8, 6), False)

        class _FakeImg:
            def __getitem__(self, key):
                return self

            def copy(self):
                return self

        task.device = types.SimpleNamespace(image=_FakeImg())
        sys.modules["module.ocr"] = types.ModuleType("module.ocr")
        sys.modules["module.ocr.models"] = types.SimpleNamespace(
            get_ocr_model=lambda: types.SimpleNamespace(
                detect_and_ocr=lambda im: [
                    types.SimpleNamespace(ocr_text="太鼓"),
                    types.SimpleNamespace(ocr_text="19小时"),
                    types.SimpleNamespace(ocr_text="勾玉+8/H"),
                ]
            )
        )
        ticks = iter([0.0, 0.0, 50.0])
        orig_mono = self.scr_mod.time.monotonic
        orig_sleep = self.scr_mod.time.sleep
        self.scr_mod.time.monotonic = lambda: next(ticks, 100.0)
        self.scr_mod.time.sleep = lambda *_: None
        try:
            with self.assertRaises(Exception):
                task.screening_card(self.CardType.TAIKO)
        finally:
            self.scr_mod.time.monotonic = orig_mono
            self.scr_mod.time.sleep = orig_sleep

        # Exit loop in run() MUST cancel demount dialog via OCR '取消' and NEVER click confirm
        exit_task = self._make_task(card_type=self.CardType.TAIKO)
        cfg = exit_task.config.kekkai_activation.activation_config
        cfg.exchange_before = False
        cfg.exchange_max = False
        cfg.shikigami_class = _ShikigamiClass.N
        exit_task.goto_page = lambda *a, **k: None
        exit_task.goto_realm = lambda *a, **k: None
        exit_task.harvest_card = lambda *a, **k: None
        exit_task.run_activation = lambda *a, **k: True
        exit_task.back_guild = lambda *a, **k: None
        exit_task.I_UI_CANCEL = "cancel_btn"
        exit_task.I_UI_CONFIRM_SAMLL = "confirm_small"
        exit_task.I_UI_CONFIRM = "confirm"
        exit_task.I_UI_BACK_RED = "back_red"

        clicked_exit = []
        cancel_taps = []
        eval_calls = {"n": 0}
        modal_dismissed = {"done": False}

        def eval_realm(_self):
            eval_calls["n"] += 1
            return eval_calls["n"] >= 3

        self.scr_mod.page_own_realm = types.SimpleNamespace(
            recognizer=types.SimpleNamespace(evaluate=eval_realm)
        )
        exit_task.appear = lambda target: (target == "confirm_small" and not modal_dismissed["done"])
        exit_task.appear_then_click = lambda target, **k: (
            (clicked_exit.append(target), True)[1] if target == "back_red" else False
        )
        exit_task.device = types.SimpleNamespace(
            image=_FakeImg(),
            click=lambda x=0, y=0, control_name=None: (
                cancel_taps.append((x, y, control_name)),
                modal_dismissed.__setitem__("done", True),
            ),
        )
        sys.modules["module.ocr.models"] = types.SimpleNamespace(
            get_ocr_model=lambda: types.SimpleNamespace(
                detect_and_ocr=lambda im: [
                    types.SimpleNamespace(ocr_text="删除结界卡，确定吗？", box=[[100, 90], [300, 90], [300, 120], [100, 120]]),
                    types.SimpleNamespace(ocr_text="取消", box=[[120, 180], [190, 180], [190, 220], [120, 220]]),
                    types.SimpleNamespace(ocr_text="确认", box=[[330, 180], [395, 180], [395, 220], [330, 220]]),
                ]
            )
        )
        orig_sleep = self.scr_mod.time.sleep
        self.scr_mod.time.sleep = lambda *_: None
        try:
            with self.assertRaises(self.TaskEnd):
                exit_task.run()
        finally:
            self.scr_mod.time.sleep = orig_sleep

        self.assertNotIn("confirm_small", clicked_exit)
        self.assertNotIn("confirm", clicked_exit)
        # Cancel OCR box center: (380 + 155, 220 + 200) = (535, 420)
        self.assertEqual(cancel_taps, [(535, 420, "取消卸下结界卡")])
        self.assertEqual(clicked_exit, ["back_red"])

    def test_workbench_ui_star_rules_and_no_min_threshold(self):
        from tests._workbench_assets import read_workbench_bundle

        html = read_workbench_bundle()
        for token in (
            "taiko_star_rule",
            "fish_star_rule",
            "taiko_order",
            "fish_order",
            "syncRvFieldVisibility",
            "oas-i18n-zh-v10",
        ):
            self.assertIn(token, html)
        self.assertNotIn("min_taiko_num", html)
        self.assertNotIn("min_fish_num", html)


if __name__ == "__main__":
    unittest.main()
