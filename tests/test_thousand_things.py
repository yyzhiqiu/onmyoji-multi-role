import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks.RichMan.thousand_things_logic import (  # noqa: E402
    BORROW_ROW1_Y,
    TT_ITEMS,
    card_ribbon_roi,
    choose_borrow_candidate_slot,
    compute_purchase_qty,
    detect_lending_columns,
    format_tt_note,
    is_card_sold_out,
    parse_modal_cost,
    parse_modal_remaining,
    parse_modal_title_matches,
    parse_weekly_limit,
    price_bar_click_point,
)


def _load_thousand_things_module():
    stubs = {}

    logger_mod = types.ModuleType("module.logger")
    logger_mod.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        hr=lambda *a, **k: None,
    )
    stubs["module.logger"] = logger_mod

    exc_mod = types.ModuleType("module.exception")
    exc_mod.TaskEnd = type("TaskEnd", (Exception,), {})
    exc_mod.CRITICAL_TASK_EXCEPTIONS = (exc_mod.TaskEnd,)
    stubs["module.exception"] = exc_mod

    vision_ocr_mod = types.ModuleType("module.ocr.vision_ocr")
    vision_ocr_mod.prepare_bgr_crop = lambda img, roi=None, color="rgb": img
    vision_ocr_mod.box_bounds = lambda box: (0.0, 0.0, 10.0, 10.0, 5.0, 5.0)
    stubs["module.ocr.vision_ocr"] = vision_ocr_mod

    game_ui_mod = types.ModuleType("tasks.GameUi.game_ui")
    game_ui_mod.GameUi = type("GameUi", (), {})
    stubs["tasks.GameUi.game_ui"] = game_ui_mod

    page_mod = types.ModuleType("tasks.GameUi.page")
    page_mod.page_travel = "page_travel"
    stubs["tasks.GameUi.page"] = page_mod

    assets_mod = types.ModuleType("tasks.RichMan.assets")

    class _Rule:
        def __init__(self, name, roi=(0, 0, 80, 80)):
            self.name = name
            self.roi_front = roi

    class _FakeAssets:
        I_TT_ENTER = _Rule("I_TT_ENTER")
        I_TT_CHECK = _Rule("I_TT_CHECK")
        I_TT_TICKET_BULE = _Rule("I_TT_TICKET_BULE", (485, 177, 85, 91))
        I_TT_BLACK = _Rule("I_TT_BLACK", (709, 179, 91, 90))
        I_TT_AP = _Rule("I_TT_AP", (939, 181, 88, 87))
        I_TT_BUY_UP = _Rule("I_TT_BUY_UP", (757, 440, 59, 57))
        I_TT_BUY_CONFIRM = _Rule("I_TT_BUY_CONFIRM", (584, 537, 53, 53))
        I_TT_BORROW = _Rule("I_TT_BORROW")
        I_TT_CONFIGURE = _Rule("I_TT_CONFIGURE")
        I_TT_CONFIRM = _Rule("I_TT_CONFIRM")
        I_TT_SHIKIGAMI_REPLACE = _Rule("I_TT_SHIKIGAMI_REPLACE")
        I_TT_BORROW_CONFIRM = _Rule("I_TT_BORROW_CONFIRM")
        I_UI_CONFIRM = _Rule("I_UI_CONFIRM")
        I_UI_CANCEL = _Rule("I_UI_CANCEL")
        I_UI_BACK_RED = _Rule("I_UI_BACK_RED")
        I_UI_REWARD = _Rule("I_UI_REWARD")

    assets_mod.RichManAssets = _FakeAssets
    stubs["tasks.RichMan.assets"] = assets_mod

    cfg_mod = types.ModuleType("tasks.RichMan.config")
    cfg_mod.ThousandThings = object
    stubs["tasks.RichMan.config"] = cfg_mod

    saved = {}
    for k, v in stubs.items():
        saved[k] = sys.modules.get(k)
        sys.modules[k] = v
    try:
        spec = importlib.util.spec_from_file_location(
            "tasks.RichMan.thousand_things",
            ROOT / "tasks" / "RichMan" / "thousand_things.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, orig in saved.items():
            if orig is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = orig


class TestThousandThingsLogic(unittest.TestCase):
    def test_sold_out_and_weekly_limit_parsers(self):
        self.assertTrue(is_card_sold_out("本周已售罄"))
        self.assertTrue(is_card_sold_out("本周已售馨"))  # actual live RapidOCR spelling
        self.assertTrue(is_card_sold_out("已售空"))
        self.assertFalse(is_card_sold_out("每周限购1"))
        self.assertEqual(parse_weekly_limit("本周已售馨"), 0)
        self.assertEqual(parse_weekly_limit("每周限购1"), 1)
        self.assertEqual(parse_weekly_limit("每周限购2"), 2)
        self.assertIsNone(parse_weekly_limit(""))

    def test_modal_title_remaining_cost_and_qty(self):
        self.assertTrue(parse_modal_title_matches("神秘的符咒 （剩余1个）", "mystery_amulet"))
        self.assertTrue(parse_modal_title_matches("御行达摩（辟片） （剩余1个）", "black_daruma_fragment"))
        self.assertTrue(parse_modal_title_matches("体力 （剩余2个）", "ap"))
        self.assertFalse(parse_modal_title_matches("樱饼 （剩余2个）", "mystery_amulet"))
        self.assertFalse(parse_modal_title_matches("吉运达摩", "black_daruma_fragment"))
        self.assertEqual(parse_modal_remaining("体力 （剩余2个）"), 2)
        self.assertEqual(parse_modal_cost("600"), 600)
        self.assertEqual(compute_purchase_qty(3900, 2000, 1), 1)
        self.assertEqual(compute_purchase_qty(1550, 300, 2), 2)
        self.assertEqual(compute_purchase_qty(500, 300, 2), 1)
        self.assertEqual(compute_purchase_qty(200, 300, 2), 0)

    def test_card_geometry_and_borrow_slot_selection(self):
        self.assertEqual(price_bar_click_point((485, 177, 85, 91)), (527, 334))
        self.assertEqual(price_bar_click_point((709, 179, 91, 90)), (754, 336))
        self.assertEqual(card_ribbon_roi((485, 177, 85, 91)), (432, 273, 622, 317))

        lending = detect_lending_columns([("正在借出", 350), ("正在借出", 475), ("正在借出", 600)])
        self.assertEqual(lending, {0, 1, 2})
        self.assertEqual(choose_borrow_candidate_slot(lending), (724, BORROW_ROW1_Y))
        # When slot 0 is not lending, pick slot 0 directly
        self.assertEqual(choose_borrow_candidate_slot({1, 2}), (350, BORROW_ROW1_Y))

    def test_note_formatting_and_i18n_contracts(self):
        self.assertEqual(
            format_tt_note(earned_status="claimed", bought_items=["神秘的符咒", "御行达摩(碎片)"], shop_checked=True),
            "千物宝库领500代币 · 买2项",
        )
        self.assertEqual(
            format_tt_note(earned_status="already_claimed", bought_items=[], shop_checked=True),
            "千物宝库本周代币已领",
        )
        self.assertEqual(
            format_tt_note(earned_status=None, bought_items=[], shop_checked=True),
            "千物宝库已巡检",
        )
        zh = json.loads((ROOT / "assets" / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
        self.assertEqual(zh.get("thousand_things"), "千物宝库")
        self.assertIn("500", zh.get("earn_money_help", ""))
        src = (ROOT / "tasks" / "RichMan" / "thousand_things.py").read_text(encoding="utf-8")
        self.assertIn("O_TT_TOTOL", src)
        self.assertNotIn("O_S_TOTAL", src)


class TestThousandThingsFlow(unittest.TestCase):
    def test_sold_out_items_skipped_without_opening_modal(self):
        mod = _load_thousand_things_module()

        class _Harness(mod.ThousandThings):
            def __init__(self):
                self.clicks = []
                self._richman_notes = []
                self.device = types.SimpleNamespace(
                    image="img",
                    click=lambda x, y, control_name="": self.clicks.append((control_name, x, y)),
                )
                self.O_TT_TOTOL = types.SimpleNamespace(ocr=lambda img: 1550)
                self._in_shop = False

            def goto_page(self, page):
                self.goto = page

            def screenshot(self):
                return "img"

            def appear(self, target):
                if target is self.I_TT_ENTER:
                    return not self._in_shop
                if target is self.I_TT_CHECK:
                    return self._in_shop
                if target in (self.I_TT_TICKET_BULE, self.I_TT_BLACK, self.I_TT_AP):
                    return self._in_shop
                return False

            def appear_then_click(self, target, interval=1.0):
                if target is self.I_TT_ENTER and not self._in_shop:
                    self._in_shop = True
                    return True
                if target is self.I_UI_BACK_RED and self._in_shop:
                    self._in_shop = False
                    return True
                return False

            def _tt_ocr_region_text(self, roi):
                return "本周已售馨"

        h = _Harness()
        con = types.SimpleNamespace(
            enable=True,
            earn_money=False,
            mystery_amulet=True,
            black_daruma_fragment=True,
            ap=False,
        )
        with patch.object(mod.time, "sleep", lambda _: None):
            h.execute_tt(con)

        # Must NEVER click price bar for sold-out items!
        self.assertEqual(h.clicks, [])
        self.assertEqual(h._richman_notes, ["千物宝库已巡检"])

    def test_modal_title_mismatch_aborts_purchase_safely(self):
        mod = _load_thousand_things_module()

        class _Harness(mod.ThousandThings):
            def __init__(self):
                self.device = types.SimpleNamespace(
                    image="img",
                    click=lambda x, y, control_name="": self._on_click(control_name),
                )
                self.O_TT_TOTOL = types.SimpleNamespace(ocr=lambda img: 3900)
                self.modal_open = False
                self.bought = False

            def _on_click(self, name):
                if name.startswith("tt_price_"):
                    self.modal_open = True
                elif name == "tt_close_buy_modal":
                    self.modal_open = False

            def screenshot(self):
                return "img"

            def appear(self, target):
                if target is self.I_TT_CHECK:
                    return not self.modal_open
                if target is self.I_TT_TICKET_BULE:
                    return True
                if target in (self.I_TT_BUY_CONFIRM, self.I_TT_BUY_UP):
                    return self.modal_open
                return False

            def appear_then_click(self, target, interval=1.0):
                if target is self.I_TT_BUY_CONFIRM and self.modal_open:
                    self.bought = True
                    return True
                return False

            def _tt_ocr_region_text(self, roi):
                if roi == (430, 115, 850, 225):
                    return "樱饼 （剩余2个）"
                return "每周限购1"

        h = _Harness()
        with patch.object(mod.time, "sleep", lambda _: None):
            ok = h.tt_buy_mystery_amulet()

        self.assertFalse(ok)
        self.assertFalse(h.bought)
        self.assertFalse(h.modal_open)

    def test_earn_money_handles_both_claimed_and_already_claimed(self):
        mod = _load_thousand_things_module()

        def run_case(emit_reward: bool):
            class _Harness(mod.ThousandThings):
                def __init__(self):
                    self.stage = "travel"
                    self.device = types.SimpleNamespace(
                        image="img",
                        click=lambda x, y, control_name="": self._on_raw_click(control_name),
                    )
                    self._clock = [100.0]

                def _on_raw_click(self, name):
                    if name == "tt_borrow_candidate":
                        self.stage = "replace_ready"

                def screenshot(self):
                    self._clock[0] += 1.0
                    return "img"

                def appear(self, target, threshold=None):
                    return {
                        "travel": target is self.I_TT_ENTER or target is self.I_TT_BORROW,
                        "borrow": target is self.I_TT_CONFIGURE or target is self.I_UI_BACK_RED,
                        "cfg": target is self.I_TT_CONFIRM,
                        "replace_ready": target is self.I_TT_SHIKIGAMI_REPLACE or target is self.I_TT_CONFIRM,
                        "replace_confirm": target is self.I_UI_CONFIRM or target is self.I_TT_SHIKIGAMI_REPLACE,
                        "after_replace": target is self.I_TT_CONFIRM,
                        "borrow_popup": target is self.I_TT_BORROW_CONFIRM,
                        "reward": target is self.I_UI_REWARD,
                    }.get(self.stage, False)

                def appear_then_click(self, target, interval=1.0):
                    if not self.appear(target):
                        return False
                    if target is self.I_TT_BORROW:
                        self.stage = "borrow"
                    elif target is self.I_TT_CONFIGURE:
                        self.stage = "cfg"
                    elif target is self.I_TT_SHIKIGAMI_REPLACE:
                        self.stage = "replace_confirm"
                    elif target is self.I_UI_CONFIRM:
                        self.stage = "after_replace"
                    elif target is self.I_TT_CONFIRM:
                        self.stage = "borrow_popup"
                    elif target is self.I_TT_BORROW_CONFIRM:
                        self.stage = "reward" if emit_reward else "borrow"
                    elif target is self.I_UI_BACK_RED:
                        self.stage = "travel"
                    return True

                def ui_reward_appear_click(self):
                    if self.stage == "reward":
                        self.stage = "borrow"
                        return True
                    return False

                def _tt_ocr_region_words(self, roi):
                    return [("正在借出", 350.0, 0.95), ("正在借出", 475.0, 0.95), ("正在借出", 600.0, 0.95)]

            h = _Harness()
            with patch.object(mod.time, "sleep", lambda _: None), patch.object(
                mod.time, "monotonic", lambda: h._clock[0]
            ):
                res = h.tt_earn_money()
            return res, h.stage

        self.assertEqual(run_case(True), ("claimed", "travel"))
        self.assertEqual(run_case(False), ("already_claimed", "travel"))


if __name__ == "__main__":
    unittest.main()
