import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_module_with_stubs(module_name: str, rel_path: str, stubs: dict):
    saved = {}
    for name, mod in stubs.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    try:
        spec = importlib.util.spec_from_file_location(module_name, ROOT / rel_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for name, orig in saved.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig


class _FakeTimer:
    """Deterministic timer controlled by a counter of .reached() calls."""

    def __init__(self, limit: float):
        self.limit = limit
        self.calls = 0

    def start(self):
        return self

    def reset(self):
        self.calls = 0
        return self

    def reached(self):
        self.calls += 1
        return self.calls > 3


def _common_stubs():
    cv2_mod = types.ModuleType("cv2")
    np_mod = types.ModuleType("numpy")
    np_mod.array = object

    logger_mod = types.ModuleType("module.logger")
    logger_mod.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        hr=lambda *a, **k: None,
    )

    exc_mod = types.ModuleType("module.exception")
    exc_mod.TaskEnd = type("TaskEnd", (Exception,), {})
    exc_mod.CRITICAL_TASK_EXCEPTIONS = (exc_mod.TaskEnd,)

    timer_mod = types.ModuleType("module.base.timer")
    timer_mod.Timer = _FakeTimer

    ocr_mod = types.ModuleType("module.atom.ocr")
    ocr_mod.RuleOcr = object

    img_mod = types.ModuleType("module.atom.image")
    img_mod.RuleImage = object

    click_mod = types.ModuleType("module.atom.click")
    click_mod.RuleClick = object

    game_ui_mod = types.ModuleType("tasks.GameUi.game_ui")
    game_ui_mod.GameUi = type("GameUi", (), {})

    page_mod = types.ModuleType("tasks.GameUi.page")
    for attr in (
        "page_main",
        "page_collection",
        "page_area_boss",
        "page_secret_zones",
        "page_summon",
        "page_guild",
        "page_touch_fish",
        "page_mall",
        "page_travel",
        "page_shikigami_records",
    ):
        setattr(page_mod, attr, attr)
    page_mod.random_click = lambda **kw: "random_click"

    ocr_models_mod = types.ModuleType("module.ocr.models")
    ocr_models_mod.get_ocr_model = lambda: None

    vision_ocr_mod = types.ModuleType("module.ocr.vision_ocr")
    vision_ocr_mod.prepare_bgr_crop = lambda img, roi=None, color="rgb": img
    vision_ocr_mod.box_bounds = lambda box: (0.0, 0.0, 10.0, 10.0, 5.0, 5.0)

    return {
        "cv2": cv2_mod,
        "numpy": np_mod,
        "module.logger": logger_mod,
        "module.exception": exc_mod,
        "module.base.timer": timer_mod,
        "module.atom.ocr": ocr_mod,
        "module.atom.image": img_mod,
        "module.atom.click": click_mod,
        "module.ocr.models": ocr_models_mod,
        "module.ocr.vision_ocr": vision_ocr_mod,
        "tasks.GameUi.game_ui": game_ui_mod,
        "tasks.GameUi.page": page_mod,
    }


class TestCourtyardScrollHelper(unittest.TestCase):
    def _load_open_helper(self):
        src = (ROOT / "tasks/GameUi/default_pages.py").read_text(encoding="utf-8")
        # Extract open_courtyard_scroll_entry without importing full page graph / cv2
        start = src.index("def open_courtyard_scroll_entry(")
        end = src.index("\ndef handle_login_page(")
        ns = {
            "GameUiAssets": types.SimpleNamespace(
                I_MAIN_SCROLL_CLOSE=types.SimpleNamespace(name="scroll_close"),
                I_MAIN_GOTO_GUILD=types.SimpleNamespace(name="guild", roi_front=(495, 590, 50, 22)),
                I_MAIN_GOTO_TEAM=types.SimpleNamespace(name="team"),
                I_MAIN_GOTO_COLLECTION=types.SimpleNamespace(name="collection", roi_front=(70, 590, 36, 41)),
                I_MAIN_GOTO_MALL=types.SimpleNamespace(name="mall", roi_front=(664, 661, 40, 18)),
                I_MAIN_GOTO_TRAVEL=types.SimpleNamespace(name="travel", roi_front=(170, 590, 64, 61)),
            )
        }
        exec(src[start:end], ns)
        return ns

    def test_already_open_clicks_target_directly(self):
        ns = self._load_open_helper()
        clicks = []
        assets = ns["GameUiAssets"]
        task = types.SimpleNamespace(
            appear=lambda a: a is assets.I_MAIN_GOTO_COLLECTION,
            appear_then_click=lambda a, interval=0: clicks.append(("scroll", a.name)) or True,
            screenshot=lambda: None,
            device=types.SimpleNamespace(click=lambda **kw: clicks.append(("click", kw["control_name"]))),
        )
        with patch("time.sleep"):
            self.assertTrue(ns["open_collection"](task))
        self.assertEqual(clicks, [("click", "打开庭院卷轴中的图鉴")])

    def test_closed_scroll_opens_then_clicks_target(self):
        ns = self._load_open_helper()
        state = {"open": False}
        clicks = []
        assets = ns["GameUiAssets"]

        def appear(a):
            return state["open"] and a is assets.I_MAIN_GOTO_MALL

        def appear_then_click(a, interval=0):
            clicks.append(("scroll", a.name))
            state["open"] = True
            return True

        task = types.SimpleNamespace(
            appear=appear,
            appear_then_click=appear_then_click,
            screenshot=lambda: None,
            device=types.SimpleNamespace(click=lambda **kw: clicks.append(("click", kw["control_name"]))),
        )
        with patch("time.sleep"):
            self.assertTrue(ns["open_mall"](task))
        self.assertEqual(
            clicks,
            [("scroll", "scroll_close"), ("click", "打开庭院卷轴中的商店")],
        )

    def test_all_scroll_pages_use_night_safe_condition(self):
        src = (ROOT / "tasks/GameUi/default_pages.py").read_text(encoding="utf-8")
        self.assertIn("page_main_or_courtyard = any_of(GameUiAssets.I_CHECK_MAIN, courtyard_controls)", src)
        self.assertNotIn("condition=GameUiAssets.I_CHECK_MAIN", src)
        self.assertIn('key="page_main->page_collection", arrival_timeout=35.0', src)
        self.assertIn('key="page_main->page_mall_recommend", arrival_timeout=35.0', src)
        self.assertIn('key="page_main->page_travel", arrival_timeout=35.0', src)


class TestWeeklyTriflesHardening(unittest.TestCase):
    def _load_wt(self):
        stubs = _common_stubs()
        wt_assets = types.ModuleType("tasks.WeeklyTrifles.assets")
        wt_assets.WeeklyTriflesAssets = type("WeeklyTriflesAssets", (), {})
        stubs["tasks.WeeklyTrifles.assets"] = wt_assets
        return _load_module_with_stubs("wt_test", "tasks/WeeklyTrifles/script_task.py", stubs)

    def _make_task(self, mod):
        t = mod.ScriptTask.__new__(mod.ScriptTask)
        for name in (
            "I_WT_LOGO", "I_WT_SHIKIAGMI", "I_WT_SHARE", "I_WT_COLLECT_WECHAT", "I_WT_COLLECT_WEIBO",
            "I_WT_QR_CODE", "C_WT_WECHAT", "I_UI_BACK_RED", "I_UI_BACK_YELLOW",
            "I_UI_BACK_BLUE", "I_CHECK_EXPLORATION", "I_WT_DAY_BATTLE", "I_WT_NO_DAY",
            "C_WT_AB_CLICK", "I_WT_SHARE_AB", "I_WT_AB_WECHAT", "I_WT_AB_WEIBO", "I_WT_AB_JADE",
            "I_WT_ENTER_SE", "I_WT_SE_SHARE", "I_WT_SE_WECHAT", "I_WT_SE_JADE",
            "I_WT_SE_RANK", "I_WT_OPEN_FOLD_WINDOW", "I_WT_FOLD_WINDOW",
        ):
            setattr(t, name, name)
        t.visited = []
        t.goto_page = lambda p: t.visited.append(p)
        t.screenshot = lambda: None
        t.wait_until_stable = lambda *a, **k: None
        t.ui_reward_appear_click = lambda: False
        t.appear = lambda a: False
        t.appear_then_click = lambda a, *args, **kw: False
        t.click = lambda a, **kw: False
        t.set_next_run = lambda **kw: t.visited.append(("next_run", kw))
        return t

    def test_run_skips_broken_amulet_when_zero(self):
        mod = self._load_wt()
        t = self._make_task(mod)
        t.config = types.SimpleNamespace(
            weekly_trifles=types.SimpleNamespace(
                trifles=types.SimpleNamespace(
                    share_collect=True,
                    share_area_boss=True,
                    share_secret=True,
                    save_touch_fish=False,
                    broken_amulet=0,
                )
            )
        )
        t._share_collect = lambda: "图鉴已领"
        t._share_area_boss = lambda: "地鬼已领"
        t._share_secret = lambda: "秘闻已领"
        t._broken_amulet = lambda n: (_ for _ in ()).throw(AssertionError("should not summon"))
        TaskEnd = sys.modules.get("module.exception")
        with self.assertRaises(Exception) as ctx:
            t.run()
        self.assertEqual(type(ctx.exception).__name__, "TaskEnd")
        self.assertEqual(t.result_message, "图鉴已领 · 地鬼已领 · 秘闻已领")
        self.assertIn("page_main", t.visited)

    def test_share_secret_exits_via_goto_page_main(self):
        mod = self._load_wt()
        t = self._make_task(mod)
        t.appear = lambda a: a in ("I_WT_SE_WECHAT",)  # no jade -> already obtained
        t.ui_click = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not raw ui_click I_CHECK_MAIN"))
        status = t._share_secret()
        self.assertEqual(status, "秘闻本周已领")
        self.assertEqual(t.visited, ["page_secret_zones", "page_main"])

    def test_share_area_boss_prioritizes_share_and_day_battle_before_fixed_click(self):
        mod = self._load_wt()
        t = self._make_task(mod)
        calls = []
        step = {"n": 0}

        def appear(a):
            if step["n"] >= 2 and a == "I_WT_AB_WECHAT":
                return True
            return False

        def appear_then_click(a, interval=0):
            if step["n"] == 0 and a == "I_WT_DAY_BATTLE":
                calls.append(a)
                step["n"] = 1
                return True
            if step["n"] == 1 and a == "I_WT_SHARE_AB":
                calls.append(a)
                step["n"] = 2
                return True
            return False

        def click(a, interval=0):
            calls.append(a)
            return True

        t.appear = appear
        t.appear_then_click = appear_then_click
        t.click = click
        with patch("time.sleep"):
            status = t._share_area_boss()
        self.assertEqual(calls, ["I_WT_DAY_BATTLE", "I_WT_SHARE_AB"])
        self.assertEqual(status, "地鬼本周已领")

    def test_click_share_returns_true_on_direct_reward(self):
        mod = self._load_wt()
        t = self._make_task(mod)
        t.ui_reward_appear_click = lambda: True
        self.assertTrue(t.click_share("I_WT_COLLECT_WECHAT"))

    def test_click_share_times_out_cleanly(self):
        mod = self._load_wt()
        t = self._make_task(mod)
        self.assertFalse(t.click_share("I_WT_COLLECT_WEIBO"))

    def test_click_share_returns_true_when_weekly_badge_clears(self):
        mod = self._load_wt()
        t = self._make_task(mod)
        state = {"badge": True}
        t.appear = lambda a: state["badge"] if a == "I_WT_AB_JADE" else False

        def click_btn(btn, interval=0):
            state["badge"] = False
            return True

        t.appear_then_click = click_btn
        self.assertTrue(t.click_share("I_WT_AB_WEIBO", check_badge="I_WT_AB_JADE"))


class TestRichManHardening(unittest.TestCase):
    def _load_richman_modules(self):
        stubs = _common_stubs()
        rm_assets = types.ModuleType("tasks.RichMan.assets")
        rm_assets.RichManAssets = type("RichManAssets", (), {})
        stubs["tasks.RichMan.assets"] = rm_assets

        rm_cfg = types.ModuleType("tasks.RichMan.config")
        for attr in (
            "RichMan", "Bondlings", "Charisma", "Consignment",
            "FriendshipPoints", "HonorRoom", "MedalRoom", "Scales",
            "SpecialRoom", "GuildStore", "Shrine", "ThousandThings",
        ):
            setattr(rm_cfg, attr, object)
        stubs["tasks.RichMan.config"] = rm_cfg

        buy_mod = types.ModuleType("tasks.Component.Buy.buy")
        buy_mod.Buy = type("Buy", (), {})
        stubs["tasks.Component.Buy.buy"] = buy_mod

        enum_mod = types.ModuleType("tasks.Utils.config_enum")
        enum_mod.DemonClass = types.SimpleNamespace(ODOKURO="ODOKURO")
        stubs["tasks.Utils.config_enum"] = enum_mod

        # Load navbar first so sub-modules inherit the real resolve_mall_resource_ocr
        navbar_mod = _load_module_with_stubs("rm_navbar_t", "tasks/RichMan/mall/navbar.py", stubs)
        stubs["tasks.RichMan.mall.navbar"] = navbar_mod

        special_mod = _load_module_with_stubs("rm_special_t", "tasks/RichMan/mall/special.py", stubs)
        stubs["tasks.RichMan.mall.special"] = special_mod

        fp_mod = _load_module_with_stubs("rm_fp_t", "tasks/RichMan/mall/friendship_points.py", stubs)
        stubs["tasks.RichMan.mall.friendship_points"] = fp_mod

        for name, path in (
            ("tasks.RichMan.mall.medal", "tasks/RichMan/mall/medal.py"),
            ("tasks.RichMan.mall.charisma", "tasks/RichMan/mall/charisma.py"),
            ("tasks.RichMan.mall.consignment", "tasks/RichMan/mall/consignment.py"),
            ("tasks.RichMan.mall.scales", "tasks/RichMan/mall/scales.py"),
            ("tasks.RichMan.mall.honor", "tasks/RichMan/mall/honor.py"),
            ("tasks.RichMan.mall.bondlings", "tasks/RichMan/mall/bondlings.py"),
        ):
            stubs[name] = _load_module_with_stubs(name.replace(".", "_") + "_t", path, stubs)

        mall_mod = _load_module_with_stubs("rm_mall_t", "tasks/RichMan/mall/mall.py", stubs)
        return navbar_mod, fp_mod, mall_mod

    def test_resolve_mall_resource_ocr_falls_back(self):
        navbar_mod, _, _ = self._load_richman_modules()
        nav = navbar_mod.MallNavbar.__new__(navbar_mod.MallNavbar)
        nav.device = types.SimpleNamespace(image="frame")
        icon = types.SimpleNamespace(name="medal", build_mall_resource_ocr=lambda img: None)
        self.assertEqual(nav.resolve_mall_resource_ocr(icon, fallback_ocr="fallback"), "fallback")

        icon_ok = types.SimpleNamespace(name="medal", build_mall_resource_ocr=lambda img: "dynamic")
        self.assertEqual(nav.resolve_mall_resource_ocr(icon_ok, fallback_ocr="fallback"), "dynamic")

    def test_mall_skips_entering_when_all_subrooms_disabled(self):
        _, _, mall_mod = self._load_richman_modules()
        m = mall_mod.Mall.__new__(mall_mod.Mall)
        off = types.SimpleNamespace(enable=False)
        m.config = types.SimpleNamespace(
            rich_man=types.SimpleNamespace(
                consignment=off, scales=off, bondlings=off,
                special_room=off, honor_room=off, friendship_points=off,
                medal_room=off, charisma=off,
            )
        )
        m.goto_page = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should skip page_mall"))
        m.execute_mall()

    def test_buy_mall_guards_none_ocr_and_allows_single_item(self):
        _, fp_mod, _ = self._load_richman_modules()
        fp = fp_mod.FriendshipPoints.__new__(fp_mod.FriendshipPoints)
        fp.screenshot = lambda: None
        fp.appear = lambda a: True
        fp._special_check_remain = lambda a: 5
        fp.device = types.SimpleNamespace(image="img")

        btn = types.SimpleNamespace(name="test_btn")
        self.assertFalse(fp.buy_mall_one(btn, btn, None, 100))
        self.assertIsNone(fp.buy_mall_more(btn, False, None, 2, 99, 100))

        bought = []
        fp.buy_one_or_more = lambda b, c, number=None: bought.append(number) or True
        ocr_one = types.SimpleNamespace(ocr=lambda img: 120)
        with patch("time.sleep"):
            fp.buy_mall_more(btn, False, ocr_one, 5, 99, 100)
        self.assertEqual(bought, [1])

    def test_special_breaks_early_for_totem_only_and_caps_swipes(self):
        _, fp_mod, _ = self._load_richman_modules()
        sp = fp_mod.Special.__new__(fp_mod.Special)
        sp._enter_special = lambda: None
        sp.screenshot = lambda: None
        sp.I_SP_BUY_TOTEM = "totem"
        sp.I_SP_BUY_MEDIUM = "medium"
        sp.I_SP_BUY_LOW = "low"
        sp.I_SP_SWIPE_CHECK = "bottom"
        sp.S_SP_DOWN = "down"
        swipes = []
        sp.swipe = lambda s, interval=0: swipes.append(s) or True
        sp.appear = lambda a: a == "totem"
        sp._special_totom = lambda en: True
        sp._richman_notes = []
        con = types.SimpleNamespace(enable=True, totem_pass=True, medium_bondling_discs=0, low_bondling_discs=0)
        with patch("time.sleep"):
            sp.execute_special(con)
        self.assertEqual(swipes, [])
        self.assertEqual(sp._richman_notes, ["特殊买御灵券"])

        # Cap swipes when totem never appears
        swipes.clear()
        sp._richman_notes.clear()
        sp.appear = lambda a: False
        with patch("time.sleep"):
            sp.execute_special(con)
        self.assertEqual(len(swipes), 6)
        self.assertEqual(sp._richman_notes, ["特殊已巡检"])


if __name__ == "__main__":
    unittest.main()
