"""Pure-Python unit tests for RichMan Charisma Seimei Fan gifting & anti-jade safety interlocks."""
from __future__ import annotations

import json
import types
import unittest

from tests._helpers import isolated_modules, load_module_from_path, repo_path
from tasks.RichMan.mall import charisma_logic as logic


class TestCharismaLogic(unittest.TestCase):
    def test_parse_weekly_charisma_variants(self):
        # Standard initial state
        w0 = logic.parse_weekly_charisma(["赠礼可得", "本周获得", "0/1460"])
        self.assertIsNotNone(w0)
        self.assertEqual((w0.earned, w0.gain, w0.cap), (0, None, 1460))
        self.assertFalse(w0.is_capped)
        self.assertEqual(w0.remaining, 1460)

        # Real PaddleOCR typo observed on live device: 'O(+1460)/1460'
        w1 = logic.parse_weekly_charisma(["本周获得", "O(+1460)/1460"])
        self.assertIsNotNone(w1)
        self.assertEqual((w1.earned, w1.gain, w1.cap), (0, 1460, 1460))
        self.assertFalse(w1.is_capped)

        # Post-gift capped state: '1460(+0)/1460'
        w2 = logic.parse_weekly_charisma("本周获得 1460(+0)/1460")
        self.assertIsNotNone(w2)
        self.assertEqual((w2.earned, w2.gain, w2.cap), (1460, 0, 1460))
        self.assertTrue(w2.is_capped)
        self.assertEqual(w2.remaining, 0)

        # Partial progress
        w3 = logic.parse_weekly_charisma("400（+1060）／1460")
        self.assertIsNotNone(w3)
        self.assertEqual((w3.earned, w3.gain, w3.cap), (400, 1060, 1460))
        self.assertFalse(w3.is_capped)

        self.assertIsNone(logic.parse_weekly_charisma("无数字文本"))

    def test_parse_send_button_and_quantity(self):
        s1 = logic.parse_send_button(["1752000 赠送"])
        self.assertTrue(s1.has_send)
        self.assertEqual(s1.cost, 1752000)

        s2 = logic.parse_send_button("24000 赠送")
        self.assertTrue(s2.has_send)
        self.assertEqual(s2.cost, 24000)

        s3 = logic.parse_send_button("赠送")
        self.assertTrue(s3.has_send)
        self.assertIsNone(s3.cost)

        self.assertEqual(logic.parse_gift_quantity(["73"]), 73)
        self.assertEqual(logic.parse_gift_quantity("1"), 1)
        self.assertIsNone(logic.parse_gift_quantity("0"))
        self.assertIsNone(logic.parse_gift_quantity("1752000"))

    def test_should_gift_seimei_fan_smart_trigger(self):
        # Disabled -> never gift
        self.assertFalse(logic.should_gift_seimei_fan(False, True, 2, True, 1, 0))
        # Enabled, both items still available (need 1040), only 100 charisma -> MUST gift
        self.assertTrue(logic.should_gift_seimei_fan(True, True, 2, True, 1, 100))
        # Enabled, already have 1560 >= 1040 -> skip gifting (save gold!)
        self.assertFalse(logic.should_gift_seimei_fan(True, True, 2, True, 1, 1560))
        # Exact boundary 1040 == 1040 -> skip gifting
        self.assertFalse(logic.should_gift_seimei_fan(True, True, 2, True, 1, 1040))
        # Only 1 black scrap remaining (320) + 0 blue -> need 320, have 100 -> gift
        self.assertTrue(logic.should_gift_seimei_fan(True, True, 1, True, 0, 100))
        # Both items sold out (0 remaining) -> skip gifting
        self.assertFalse(logic.should_gift_seimei_fan(True, True, 0, True, 0, 0))
        # Neither shop item checked, but gift_seimei_fan explicitly enabled -> farm charisma
        self.assertTrue(logic.should_gift_seimei_fan(True, False, 0, False, 0, 5000))

    def test_verify_seimei_fan_send_safety_blocks_every_jade_or_invalid_case(self):
        good_send = logic.SendButtonState(cost=1752000, has_send=True)
        good_weekly = logic.WeeklyCharismaCap(earned=0, gain=1460, cap=1460)

        ok, msg = logic.verify_seimei_fan_send_safety(
            73, good_send, good_weekly, fan_selected=True, other_selected=False, gold_icon_ok=True
        )
        self.assertTrue(ok, msg)

        # 1. Jade gift selected (e.g. 30 jade * 73 = 2190, or 12 jade, or 6 jade) -> BLOCKED!
        ok, _ = logic.verify_seimei_fan_send_safety(
            73,
            logic.SendButtonState(cost=2190, has_send=True),
            good_weekly,
            fan_selected=True,
            other_selected=False,
            gold_icon_ok=True,
        )
        self.assertFalse(ok)

        # 2. Missing gold coin icon on send button -> BLOCKED!
        ok, _ = logic.verify_seimei_fan_send_safety(
            73, good_send, good_weekly, fan_selected=True, other_selected=False, gold_icon_ok=False
        )
        self.assertFalse(ok)

        # 3. 晴明扇 not highlighted -> BLOCKED!
        ok, _ = logic.verify_seimei_fan_send_safety(
            73, good_send, good_weekly, fan_selected=False, other_selected=False, gold_icon_ok=True
        )
        self.assertFalse(ok)

        # 4. Another card (e.g. jade row 2) highlighted -> BLOCKED!
        ok, _ = logic.verify_seimei_fan_send_safety(
            73, good_send, good_weekly, fan_selected=True, other_selected=True, gold_icon_ok=True
        )
        self.assertFalse(ok)

        # 5. Weekly charisma already capped (1460(+0)/1460) -> BLOCKED!
        ok, _ = logic.verify_seimei_fan_send_safety(
            1,
            logic.SendButtonState(cost=24000, has_send=True),
            logic.WeeklyCharismaCap(earned=1460, gain=0, cap=1460),
            fan_selected=True,
            other_selected=False,
            gold_icon_ok=True,
        )
        self.assertFalse(ok)

    def test_ui_text_classifiers(self):
        self.assertTrue(logic.is_tutorial_overlay(["「阵容助手」新增「社区」功能", "点击任意位置继续"]))
        self.assertTrue(logic.is_tutorial_overlay(["点击赠送礼物按钮可对投稿人赠送礼物", "一点击任意位置继续"]))
        self.assertTrue(logic.is_reward_popup(["获得奖励", "1460"]))
        self.assertTrue(logic.is_gift_drawer_open(["赠送对象：", "晴明扇", "本周获得", "0/1460"]))
        self.assertTrue(logic.is_community_list_ready(["斗技社区", "计算", "前往投稿"]))
        self.assertTrue(logic.is_lineup_helper_page(["阵容助手", "官方", "社区"]))
        self.assertTrue(logic.has_insufficient_gold_hint(["金币不足，无法赠送"]))

    def test_config_template_i18n_and_assets_contracts(self):
        tpl = json.loads(repo_path("config", "template.json").read_text(encoding="utf-8"))
        self.assertIn("gift_seimei_fan", tpl["rich_man"]["charisma"])
        zh_assets = json.loads(repo_path("assets", "i18n", "zh-CN.json").read_text(encoding="utf-8"))
        self.assertIn("gift_seimei_fan", zh_assets)
        self.assertIn("gift_seimei_fan_help", zh_assets)
        mod_zh_path = repo_path("module", "config", "i18n", "zh-CN.json")
        if mod_zh_path.is_file():
            zh = json.loads(mod_zh_path.read_text(encoding="utf-8"))
            self.assertIn("gift_seimei_fan", zh)
            self.assertIn("gift_seimei_fan_help", zh)
        wb_i18n = repo_path("workbench", "js", "core", "i18n.js").read_text(encoding="utf-8")
        self.assertIn("gift_seimei_fan", wb_i18n)

        # All charisma PNG templates exist and I_CH_BLUE/I_CH_BLACK have margin in roiBack
        img_json = json.loads(repo_path("tasks", "RichMan", "mall", "charisma", "image.json").read_text(encoding="utf-8"))
        by_name = {item["itemName"]: item for item in img_json}
        for key in ("ch_blue", "ch_black", "ch_check_blue", "ch_lineup_helper", "ch_gift_box", "ch_seimei_fan", "ch_send_gold_coin"):
            self.assertIn(key, by_name)
            png = repo_path("tasks", "RichMan", "mall", "charisma", by_name[key]["imageName"])
            self.assertTrue(png.is_file(), f"Missing template {png}")
            rf = [int(x) for x in by_name[key]["roiFront"].split(",")]
            rb = [int(x) for x in by_name[key]["roiBack"].split(",")]
            self.assertGreater(rb[2], rf[2], f"{key} roiBack width must exceed roiFront")
            self.assertGreater(rb[3], rf[3], f"{key} roiBack height must exceed roiFront")


class TestCharismaFlow(unittest.TestCase):
    def _load_charisma(self):
        class _BaseFP:
            pass

        stubs = {
            "module": types.ModuleType("module"),
            "module.logger": types.ModuleType("module.logger"),
            "module.ocr": types.ModuleType("module.ocr"),
            "module.ocr.models": types.ModuleType("module.ocr.models"),
            "tasks": types.ModuleType("tasks"),
            "tasks.GameUi": types.ModuleType("tasks.GameUi"),
            "tasks.GameUi.page": types.ModuleType("tasks.GameUi.page"),
            "tasks.RichMan": types.ModuleType("tasks.RichMan"),
            "tasks.RichMan.config": types.ModuleType("tasks.RichMan.config"),
            "tasks.RichMan.mall": types.ModuleType("tasks.RichMan.mall"),
            "tasks.RichMan.mall.friendship_points": types.ModuleType("tasks.RichMan.mall.friendship_points"),
        }
        stubs["module"].__path__ = [str(repo_path("module"))]
        stubs["module.ocr"].__path__ = [str(repo_path("module", "ocr"))]
        stubs["tasks"].__path__ = [str(repo_path("tasks"))]
        stubs["tasks.RichMan"].__path__ = [str(repo_path("tasks", "RichMan"))]
        stubs["tasks.RichMan.mall"].__path__ = [str(repo_path("tasks", "RichMan", "mall"))]
        stubs["module.logger"].logger = types.SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
            hr=lambda *a, **k: None,
        )
        stubs["module.ocr.models"].get_ocr_model = lambda: None
        stubs["tasks.GameUi.page"].page_main = "page_main"
        stubs["tasks.GameUi.page"].page_mall = "page_mall"
        stubs["tasks.GameUi.page"].page_shikigami_records = "page_shikigami_records"
        stubs["tasks.RichMan.config"].Charisma = object
        stubs["tasks.RichMan.mall.friendship_points"].FriendshipPoints = _BaseFP

        with isolated_modules(stubs, clear_prefixes=("module", "tasks")):
            return load_module_from_path(
                "tasks.RichMan.mall.charisma",
                repo_path("tasks", "RichMan", "mall", "charisma.py"),
            )

    def test_execute_charisma_gifts_when_low_and_buys_after_return(self):
        mod = self._load_charisma()
        ch = mod.Charisma()
        ch._richman_notes = []
        ch.I_MALL_RESOURCE_CHARISMA = "res_ch"
        ch.O_MALL_RESOURCE_5 = "ocr_5"
        ch.I_CH_BLACK = "black_btn"
        ch.I_CH_BLUE = "blue_btn"
        ch.I_CH_CHECK_BLUE = "blue_chk"
        ch.device = types.SimpleNamespace(image="img")

        balances = iter([100, 1560])
        money_ocr = types.SimpleNamespace(ocr=lambda _img: next(balances))
        calls = []

        ch._enter_charisma = lambda: (calls.append("enter_charisma") or True)
        ch.screenshot = lambda: calls.append("shot")
        ch.resolve_mall_resource_ocr = lambda *a: money_ocr
        ch.appear = lambda asset: asset in ("black_btn", "blue_btn")
        ch._special_check_remain = lambda asset: 2 if asset == "black_btn" else 1
        ch._gift_seimei_fan_in_lineup_helper = lambda: (calls.append("gift_fan"), ("gifted", 1460))[1]
        ch.goto_page = lambda page, **k: calls.append(("goto", page))
        ch.buy_mall_more = lambda **k: (calls.append(("buy_black", k["buy_number"])), True)[1]
        ch.buy_mall_one = lambda **k: (calls.append("buy_blue"), True)[1]

        con = types.SimpleNamespace(
            enable=True,
            gift_seimei_fan=True,
            black_daruma_scrap=True,
            mystery_amulet=True,
        )
        ch.execute_charisma(con)

        self.assertIn("gift_fan", calls)
        self.assertIn(("goto", "page_mall"), calls)
        self.assertIn(("buy_black", 2), calls)
        self.assertIn("buy_blue", calls)
        self.assertEqual(ch._richman_notes, ["晴明扇+1460魅力", "魅力买2项"])

    def test_execute_charisma_skips_gifting_when_balance_already_sufficient(self):
        mod = self._load_charisma()
        ch = mod.Charisma()
        ch._richman_notes = []
        ch.I_MALL_RESOURCE_CHARISMA = "res_ch"
        ch.O_MALL_RESOURCE_5 = "ocr_5"
        ch.I_CH_BLACK = "black_btn"
        ch.I_CH_BLUE = "blue_btn"
        ch.I_CH_CHECK_BLUE = "blue_chk"
        ch.device = types.SimpleNamespace(image="img")

        money_ocr = types.SimpleNamespace(ocr=lambda _img: 1560)
        gifted = []
        ch._enter_charisma = lambda: True
        ch.screenshot = lambda: None
        ch.resolve_mall_resource_ocr = lambda *a: money_ocr
        ch.appear = lambda asset: asset in ("black_btn", "blue_btn")
        ch._special_check_remain = lambda asset: 2 if asset == "black_btn" else 1
        ch._gift_seimei_fan_in_lineup_helper = lambda: (gifted.append(1), ("gifted", 1460))[1]
        ch.buy_mall_more = lambda **k: True
        ch.buy_mall_one = lambda **k: True

        con = types.SimpleNamespace(
            enable=True,
            gift_seimei_fan=True,
            black_daruma_scrap=True,
            mystery_amulet=True,
        )
        ch.execute_charisma(con)

        self.assertEqual(gifted, [])
        self.assertEqual(ch._richman_notes, ["魅力买2项"])


if __name__ == "__main__":
    unittest.main()
