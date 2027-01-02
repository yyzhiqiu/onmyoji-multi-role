"""Pure-Python unit tests for:
1. Store Gift Room free daily gift claiming (anti-payment interlock)
2. Guild Merit Store (low-level guild X级寮解锁 compatibility + new item switches)
3. Ebisu Touch Fish smart storage (all-save & partial priority fallback when 13/14 < 14)
4. Shrine exchange slot '已兑换' recognition
5. KekkaiUtilize afternoon/evening glowing Courtyard Affairs refresh slot logic
"""
from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(mod_name: str, rel_path: str, extra_stubs: dict | None = None):
    saved = {mod_name: sys.modules.get(mod_name)}
    if extra_stubs:
        for k, v in extra_stubs.items():
            saved[k] = sys.modules.get(k)
            sys.modules[k] = v
    try:
        spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, orig in saved.items():
            if orig is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = orig


class TestGiftRoomFreeDailyGift(unittest.TestCase):
    def setUp(self):
        self.mod = _load("tasks.DailyTrifles.gift_sign_logic", "tasks/DailyTrifles/gift_sign_logic.py")
        self.Tok = self.mod.OcrToken

    def test_real_2026_daily_tab_frame_finds_free_claim_and_ignores_paid_packs(self):
        # Exact OCR coordinates captured from live 2026-12-25 Gift Room Daily screen
        tokens = [
            self.Tok("推荐", 175, 96),
            self.Tok("召唤", 315, 96),
            self.Tok("全部", 1006, 96),
            self.Tok("每日礼包", 243, 153),
            self.Tok("节气风物系列礼", 465, 153),
            self.Tok("每日优惠礼包", 688, 153),
            self.Tok("每日符咒包", 911, 153),
            self.Tok("9天后领御行达摩", 244, 284),
            self.Tok("领取", 242, 314),
            self.Tok("328", 466, 314),
            self.Tok("12", 688, 313),
            self.Tok("18", 911, 313),
        ]
        self.assertTrue(self.mod.is_in_gift_room_daily_view(tokens))
        action, pt = self.mod.find_free_daily_gift_action(tokens)
        self.assertEqual(action, "claim")
        self.assertEqual(pt, (242, 314))

    def test_rejects_paid_pack_with_digits_in_button_band(self):
        tokens = [
            self.Tok("每日礼包", 243, 153),
            self.Tok("领取", 242, 314),
            self.Tok("68", 275, 314),  # Price digit present -> MUST refuse!
        ]
        action, pt = self.mod.find_free_daily_gift_action(tokens)
        self.assertEqual(action, "unsafe")
        self.assertIsNone(pt)

    def test_detects_already_claimed_and_locates_daily_vertical_tab(self):
        tokens_claimed = [
            self.Tok("每日礼包", 243, 153),
            self.Tok("已领取", 242, 314),
        ]
        action, pt = self.mod.find_free_daily_gift_action(tokens_claimed)
        self.assertEqual(action, "already_claimed")
        self.assertIsNone(pt)

        # Live 2026 post-claim frame: 每日礼包 immediately flips from 领取 to 3魂玉 paid tier
        # while retaining the "8天后领御行达摩" countdown (OCR either reads "3" or drops the tiny
        # single digit next to the S-Jade icon) -> MUST return already_claimed & never click!
        for paid_tokens in (
            [self.Tok("每日礼包", 243, 153), self.Tok("8天后领御行达摩", 244, 283), self.Tok("3", 252, 314)],
            [self.Tok("每日礼包", 243, 153), self.Tok("8天后领御行达摩", 244, 283)],
        ):
            action2, pt2 = self.mod.find_free_daily_gift_action(paid_tokens)
            self.assertEqual(action2, "already_claimed")
            self.assertIsNone(pt2)

        # Even when OCR merges adjacent right-side tabs (日常 y≈230 + 特权 y≈335 -> box y1=195..y2=370),
        # aim at the upper quarter so we hit 日常 instead of 特权!
        tab_tokens = [self.Tok("限时", 1208, 130), self.Tok("日常", 1208, 402)]
        self.assertEqual(self.mod.find_gift_room_daily_tab(tab_tokens), (1208, 402))
        merged_tokens = [self.Tok("日常二持权", 1209, 284, 1185, 195, 1233, 370)]
        mx, my = self.mod.find_gift_room_daily_tab(merged_tokens)
        self.assertEqual(mx, 1209)
        self.assertLessEqual(my, 245)


class TestGuildStoreLowLevelCompatibility(unittest.TestCase):
    def setUp(self):
        self.mod = _load("_t_guild_store_logic", "tasks/RichMan/guild_store_logic.py")
        self.Tok = self.mod.OcrToken

    def test_parses_live_level3_guild_store_page1_and_page2_with_locked_banners(self):
        # Live page 1 tokens (Level 3 guild)
        p1_tokens = [
            self.Tok("440/500", 803, 29),
            self.Tok("8871", 1002, 29),
            self.Tok("240", 1203, 29),
            self.Tok("招福达摩", 380, 186),
            self.Tok("15", 392, 349),
            self.Tok("功勋礼包", 605, 186),
            self.Tok("本周剩余数量7", 605, 312),
            self.Tok("30", 616, 350),
            self.Tok("樱饼", 830, 187),
            self.Tok("本周剩余数量50", 832, 312),
            self.Tok("5", 834, 349),
            self.Tok("经验手札·中", 605, 438),
            self.Tok("本周剩余数量2", 607, 564),
            self.Tok("90", 616, 598),
            self.Tok("奉为达摩", 830, 438),
            self.Tok("本周剩余数量1", 830, 564),
            self.Tok("110", 846, 598),
        ]
        self.assertEqual(self.mod.parse_guild_merit_balance(p1_tokens), 8871)
        p1_cards = {c.spec.key: c for c in self.mod.parse_guild_store_cards(p1_tokens)}
        self.assertEqual(p1_cards["merit_gift_box"].status, "available")
        self.assertEqual(p1_cards["merit_gift_box"].remain, 7)
        self.assertEqual(p1_cards["merit_gift_box"].price, 30)
        self.assertEqual(p1_cards["white_daruma"].remain, 1)
        self.assertEqual(p1_cards["white_daruma"].price, 110)
        self.assertEqual(p1_cards["sakura_cake"].remain, 50)

        # Live page 2 tokens (Level 3 guild: 6-star soul unlocked; blue/black/skin locked at L4/L5/L6!)
        p2_tokens = [
            self.Tok("8871", 1002, 29),
            self.Tok("随机六星御魂", 380, 160),
            self.Tok("本周剩余数量2", 382, 287),
            self.Tok("200", 398, 324),
            self.Tok("神秘的符咒", 830, 161),
            self.Tok("4级寮解锁", 829, 286),
            self.Tok("120", 848, 324),
            self.Tok("御行碎片礼包", 604, 413),
            self.Tok("5级寮解锁", 605, 539),
            self.Tok("200", 622, 576),
            self.Tok("皮肤券", 829, 413),
            self.Tok("6级寮解锁", 830, 539),
            self.Tok("10", 841, 575),
        ]
        p2_cards = {c.spec.key: c for c in self.mod.parse_guild_store_cards(p2_tokens)}
        self.assertEqual(p2_cards["random_six_star_soul"].status, "available")
        self.assertEqual(p2_cards["random_six_star_soul"].remain, 2)
        self.assertEqual(p2_cards["mystery_amulet"].status, "locked")
        self.assertEqual(p2_cards["mystery_amulet"].unlock_level, 4)
        self.assertEqual(p2_cards["black_daruma_scrap"].status, "locked")
        self.assertEqual(p2_cards["black_daruma_scrap"].unlock_level, 5)
        self.assertEqual(p2_cards["skin_ticket"].status, "locked")
        self.assertEqual(p2_cards["skin_ticket"].unlock_level, 6)

        # Purchase quantities respect balance, remain, config cap, and return 0 for locked items
        self.assertEqual(self.mod.compute_purchase_quantity(p2_cards["mystery_amulet"], 2, 8871), 0)
        self.assertEqual(self.mod.compute_purchase_quantity(p2_cards["random_six_star_soul"], 2, 8871), 2)
        self.assertEqual(self.mod.compute_purchase_quantity(p2_cards["random_six_star_soul"], 2, 250), 1)
        self.assertEqual(self.mod.compute_purchase_quantity(p1_cards["sakura_cake"], 15, 8871), 15)

        # Live single-item purchase modal (奉为达摩 remain=1): centered title (639, 211) + gold merit price button (667, 521)
        modal_tokens = [
            self.Tok("奉为达摩", 639, 211),
            self.Tok("110", 667, 521),
        ]
        self.assertTrue(self.mod.is_any_guild_purchase_modal_open(modal_tokens))
        self.assertEqual(
            self.mod.find_guild_purchase_modal_button(modal_tokens, p1_cards["white_daruma"].spec, 110),
            (640, 521),
        )
        self.assertFalse(self.mod.is_any_guild_purchase_modal_open(p1_tokens))

    def test_build_wanted_guild_items_respects_all_new_and_legacy_fields(self):
        con = types.SimpleNamespace(
            enable=True,
            mystery_amulet=True,
            black_daruma_scrap=True,
            skin_ticket=5,
            random_six_star_soul=True,
            white_daruma=True,
            merit_gift_box=False,
            exp_handbook=False,
            sakura_cake=20,
        )
        wanted = self.mod.build_wanted_guild_items(con)
        self.assertEqual(
            wanted,
            {
                "sakura_cake": 20,
                "white_daruma": 1,
                "random_six_star_soul": 2,
                "mystery_amulet": 2,
                "black_daruma_scrap": 1,
                "skin_ticket": 5,
            },
        )


class TestTouchFishSmartStorage(unittest.TestCase):
    def setUp(self):
        self.mod = _load("_t_touch_fish_logic", "tasks/WeeklyTrifles/touch_fish_logic.py")
        self.Tok = self.mod.OcrToken

    def test_live_13_of_14_tickets_falls_back_to_highest_priority_individual_save(self):
        # Exact OCR tokens from live 2026-12-25 Touch Fish screen (13/14 tickets vs 14 total cost!)
        tokens = [
            self.Tok("13/14", 1197, 32),
            self.Tok("真·八岐大蛇", 1004, 233),
            self.Tok("储存", 1111, 234),
            self.Tok("可存2次", 979, 257),
            self.Tok("阴阳寮宴会", 1031, 326),
            self.Tok("储存", 1149, 326),
            self.Tok("可存2次", 1016, 350),
            self.Tok("首领退治", 1021, 418),
            self.Tok("储存", 1149, 418),
            self.Tok("可存1次", 1016, 442),
            self.Tok("阴界之门", 983, 511),
            self.Tok("储存", 1112, 512),
            self.Tok("可存3次", 979, 534),
            self.Tok("全部", 1156, 603),
            self.Tok("储存", 1155, 647),
        ]
        self.assertEqual(self.mod.parse_lucky_tickets(tokens), (13, 14))
        rows = self.mod.parse_touch_fish_rows(tokens)
        self.assertEqual(len(rows), 4)
        save_all_xy = self.mod.find_save_all_button(tokens)
        self.assertIsNotNone(save_all_xy)

        # With 13 tickets (< 14 total), MUST NOT give up! Must pick 阴界之门 first (priority #1, batch=3)
        action, xy, label, batch = self.mod.plan_touch_fish_action(13, rows, save_all_xy=save_all_xy, save_all_cost=14)
        self.assertEqual(action, "save_one")
        self.assertEqual(xy, (1112, 512))
        self.assertEqual(batch, 3)
        self.assertIn("阴界之门", label)

        # With 14 tickets (>= 14 total), clicks 全部储存 directly!
        action2, xy2, _, _ = self.mod.plan_touch_fish_action(14, rows, save_all_xy=save_all_xy, save_all_cost=14)
        self.assertEqual(action2, "save_all")
        self.assertEqual(xy2, save_all_xy)

        # With 1 ticket left: skips 2-ticket rows and picks 阴阳寮宴会 (only 1 ticket!)
        action3, xy3, label3, batch3 = self.mod.plan_touch_fish_action(1, rows, save_all_xy=save_all_xy, save_all_cost=14)
        self.assertEqual(action3, "save_one")
        self.assertEqual(xy3, (1149, 326))
        self.assertEqual(batch3, 1)
        self.assertIn("阴阳寮宴会", label3)

        # With 0 tickets: cleanly reports insufficient
        action4, xy4, _, batch4 = self.mod.plan_touch_fish_action(0, rows, save_all_xy=save_all_xy, save_all_cost=14)
        self.assertEqual(action4, "insufficient")
        self.assertIsNone(xy4)
        self.assertEqual(batch4, 0)

    def test_detects_last_week_blocking_overlay_and_save_dialog_controls(self):
        tokens = [self.Tok("上周存储", 646, 87), self.Tok("点击空白处关闭", 640, 698)]
        self.assertTrue(self.mod.has_last_week_overlay(tokens))
        self.assertFalse(self.mod.has_last_week_overlay([self.Tok("本周储存", 636, 196)]))

        # 奖励存储 dialog has 点击空白处关闭 too -> MUST NOT be mistaken for 上周存储 overlay!
        dialog_tokens = [
            self.Tok("奖励存储", 647, 92),
            self.Tok("+", 708, 508),
            self.Tok("储存", 673, 619),
            self.Tok("点击空白处关闭", 640, 698),
        ]
        self.assertFalse(self.mod.has_last_week_overlay(dialog_tokens))
        plus_xy, confirm_xy = self.mod.find_save_dialog_controls(dialog_tokens)
        self.assertEqual(plus_xy, (708, 508))
        self.assertEqual(confirm_xy, (673, 619))


class TestShrineAndAffairsRefresh(unittest.TestCase):
    def test_shrine_bought_text_detection(self):
        src = (ROOT / "tasks/RichMan/shrine.py").read_text(encoding="utf-8")
        start = src.index("def is_shrine_slot_bought_text(")
        end = src.index("\n\nclass Shrine(")
        ns = {}
        exec(src[start:end], ns)
        fn = ns["is_shrine_slot_bought_text"]
        self.assertTrue(fn("已兑换"))
        self.assertTrue(fn("已 兑 换"))
        self.assertTrue(fn("色兑换"))  # Real PaddleOCR read of tilted 已兑换 stamp
        self.assertTrue(fn("已获得"))
        self.assertFalse(fn("1500"))
        self.assertFalse(fn(""))
        self.assertFalse(fn(None))

    def test_shrine_logic_handles_skinned_summon_rooms_and_shrine_shelves(self):
        mod = _load("_t_shrine_logic", "tasks/RichMan/shrine_logic.py")
        Tok = mod.ShrineToken

        # 1. Skinned Summon Room OCR (including vertical 神龛 read as 神念 and free pull event button)
        summon_tokens = [
            Tok("召唤", 199, 32),
            Tok("神念", 1243, 374),
            Tok("商店", 1235, 689),
            Tok("普通召唤", 463, 699),
            Tok("免费5/10", 623, 697),
            Tok("勾玉召唤", 799, 699),
        ]
        self.assertTrue(mod.is_summon_room_tokens(summon_tokens))
        # Nudges slightly left onto shrine structure when label hugs right edge (x >= 1220)
        self.assertEqual(mod.find_summon_shrine_entry(summon_tokens), (1215, 374))

        # Custom skin where 神龛 is repositioned to mid-right and split vertically into two OCR boxes
        custom_skin_tokens = [
            Tok("召唤", 195, 35),
            Tok("召唤屋", 36, 180),
            Tok("神", 980, 290),
            Tok("龛", 984, 340),
            Tok("商店", 1230, 685),
        ]
        self.assertTrue(mod.is_summon_room_tokens(custom_skin_tokens))
        self.assertEqual(mod.find_summon_shrine_entry(custom_skin_tokens), (982, 315))

        # Courtyard lantern OCR fallback
        yard_tokens = [Tok("探索", 680, 150), Tok("召唤", 1095, 210)]
        self.assertEqual(mod.find_yard_summon_lantern(yard_tokens), (1095, 210))

        # 2. Shrine shelf frame: Black & 5-star bought (tilted 色兑换), 4-star available, balance 18503
        shrine_tokens = [
            Tok("神笼", 201, 45),
            Tok("44", 820, 30),
            Tok("35", 1015, 30),
            Tok("18503", 1193, 31),
            Tok("色兑换", 621, 202),
            Tok("色兑换", 802, 201),
            Tok("3500", 282, 331),
            Tok("200", 455, 331),
            Tok("1500", 643, 331),
            Tok("1200", 823, 331),
            Tok("200", 994, 331),
            Tok("换取", 1145, 454),
            Tok("下期", 1127, 596),
            Tok("预览", 1126, 633),
            Tok("下架时间", 567, 678),
        ]
        self.assertTrue(mod.is_shrine_page_tokens(shrine_tokens))
        self.assertFalse(mod.is_summon_room_tokens(shrine_tokens))
        self.assertEqual(mod.parse_shrine_balance(shrine_tokens), 18503)
        self.assertEqual(mod.parse_shrine_balance([Tok("12.5万", 1190, 30)]), 125000)

        st_black, xy_black, p_black = mod.inspect_shrine_slot(shrine_tokens, "black_daruma")
        self.assertEqual((st_black, xy_black, p_black), ("bought", None, 1500))
        st_w5, xy_w5, p_w5 = mod.inspect_shrine_slot(shrine_tokens, "white_daruma_five")
        self.assertEqual((st_w5, xy_w5, p_w5), ("bought", None, 1200))
        st_w4, xy_w4, p_w4 = mod.inspect_shrine_slot(shrine_tokens, "white_daruma_four")
        self.assertEqual((st_w4, xy_w4, p_w4), ("available", (994, 200), 200))

        # 3. Buy & Confirm OCR buttons work for BOTH full price (1500) and 8-折 discounted price (1200)
        self.assertEqual(
            mod.find_shrine_buy_button([Tok("1500", 865, 535)], "black_daruma"),
            (865, 535),
        )
        self.assertEqual(
            mod.find_shrine_confirm_button([Tok("1500", 635, 525)], "black_daruma"),
            (635, 525),
        )
        self.assertEqual(
            mod.find_shrine_confirm_button([Tok("1200", 635, 525)], "black_daruma"),
            (635, 525),
        )

    def test_ppocr_safe_det_pad_prevents_thin_crop_oom_and_global_summon_has_no_ocr(self):
        # 1. Extreme thin crops like 1280x95 must be padded so min-side 960 resize never explodes to 12928x960
        ppocr_src = (ROOT / "module/ocr/ppocr.py").read_text(encoding="utf-8")
        start = ppocr_src.index("def compute_safe_det_pad(")
        end = ppocr_src.index("\n\nclass TextSystem(")
        ns = {}
        exec(ppocr_src[start:end], ns)
        pad_fn = ns["compute_safe_det_pad"]

        # Normal 16:9 frame needs zero padding
        self.assertEqual(pad_fn(720, 1280), (0, 0))
        # Wide thin strip (1280x95) pads bottom up to >= 640 (aspect <= 2.0) -> prevents 4GB OOM!
        pb, pr = pad_fn(95, 1280)
        self.assertEqual(pr, 0)
        self.assertGreaterEqual(95 + pb, 640)
        self.assertLessEqual(1280 / (95 + pb), 2.0)
        # Tall thin strip (600x80) pads right up to >= 300
        pb2, pr2 = pad_fn(600, 80)
        self.assertEqual(pb2, 0)
        self.assertGreaterEqual(80 + pr2, 300)
        # Top-right shrine balance bar (68x200) pads bottom cleanly
        pb3, pr3 = pad_fn(68, 200)
        self.assertEqual(pr3, 0)
        self.assertGreaterEqual(68 + pb3, 100)

        # 2. Global page_summon recognizer must stay pure fast template (no OCR on global page scans!)
        dp_src = (ROOT / "tasks/GameUi/default_pages.py").read_text(encoding="utf-8")
        self.assertIn('page_summon = Page(GameUiAssets.I_CHECK_SUMMON, category="global")', dp_src)
        self.assertNotIn("def check_summon_page", dp_src)

    def test_kekkai_utilize_affairs_refresh_slot_boundaries(self):
        src = (ROOT / "tasks/KekkaiUtilize/script_task.py").read_text(encoding="utf-8")
        start = src.index("    @staticmethod\n    def _affairs_refresh_slot(")
        end = src.index("\n    def _has_checkin_templates(")
        fn_src = "\n".join(line[4:] for line in src[start:end].splitlines() if not line.strip().startswith("@staticmethod"))
        ns = {}
        exec(fn_src, ns)
        slot = ns["_affairs_refresh_slot"]
        self.assertIsNone(slot(0))
        self.assertIsNone(slot(11))
        self.assertEqual(slot(12), "pm")
        self.assertEqual(slot(19), "pm")
        self.assertEqual(slot(20), "eve")
        self.assertEqual(slot(23), "eve")

    def test_kekkai_utilize_gift_room_daily_free_idempotency_and_error_isolation(self):
        src = (ROOT / "tasks/KekkaiUtilize/script_task.py").read_text(encoding="utf-8")
        self.assertIn("def maybe_daily_gift_room_free(self):", src)
        self.assertIn("gift_room_free_done:", src)
        self.assertIn("getattr(con, 'gift_room_daily_free', False)", src)

        # Verify config field exists and defaults to True
        cfg_src = (ROOT / "tasks/KekkaiUtilize/config.py").read_text(encoding="utf-8")
        self.assertIn("gift_room_daily_free: bool = Field(default=True", cfg_src)

        # Exercise maybe_daily_gift_room_free method logic directly
        start = src.index("    def maybe_daily_gift_room_free(self):")
        end = src.index("\n    def _maybe_refresh_affairs_if_glowing(self):")
        fn_src = "\n".join(line[4:] for line in src[start:end].splitlines())

        class CriticalErr(Exception):
            pass

        ns = {
            "CRITICAL_TASK_EXCEPTIONS": (CriticalErr,),
            "page_main": "page_main",
            "logger": types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None),
        }
        exec(fn_src, ns)
        fn = ns["maybe_daily_gift_room_free"]

        calls = []
        marks = []

        class FakeTask:
            def __init__(self, done_today=False):
                self._done = done_today
                self.config = "cfg"
                self.device = "dev"

            def _is_gift_room_free_done_today(self):
                return self._done

            def _mark_gift_room_free_done_today(self):
                marks.append("marked")

            def goto_page(self, p):
                calls.append(("goto", p))

        # Case 1: Already done today -> 0ms skip, never imports/calls DailyTrifles
        self.assertIsNone(fn(FakeTask(done_today=True)))
        self.assertEqual(calls, [])

        # Case 2: Claims successfully -> marks today & returns summary note
        def _fake_dt_mod(return_val=None, exc=None):
            class _DT:
                def __init__(self, c, d):
                    pass

                def run_store_sign(self):
                    calls.append("run_store_sign")
                    if exc is not None:
                        raise exc
                    return return_val

            return types.SimpleNamespace(ScriptTask=_DT)

        with patch.dict(sys.modules, {"tasks.DailyTrifles.script_task": _fake_dt_mod("礼包屋每日礼包已领取")}):
            res = fn(FakeTask(done_today=False))
        self.assertEqual(res, "礼包屋免费礼包已领")
        self.assertEqual(marks, ["marked"])
        self.assertIn(("goto", "page_main"), calls)

        # Case 3: Already claimed -> marks today, returns None (quiet)
        marks.clear()
        with patch.dict(sys.modules, {"tasks.DailyTrifles.script_task": _fake_dt_mod("礼包屋每日礼包今日已领")}):
            res2 = fn(FakeTask(done_today=False))
        self.assertIsNone(res2)
        self.assertEqual(marks, ["marked"])

        # Case 4: Transient exception is isolated; critical exception propagates
        with patch.dict(sys.modules, {"tasks.DailyTrifles.script_task": _fake_dt_mod(exc=RuntimeError("ocr glitch"))}):
            self.assertIsNone(fn(FakeTask(done_today=False)))
        with patch.dict(sys.modules, {"tasks.DailyTrifles.script_task": _fake_dt_mod(exc=CriticalErr("takeover"))}):
            with self.assertRaises(CriticalErr):
                fn(FakeTask(done_today=False))

    def test_deprecated_tasks_and_dead_daily_trifles_switches_are_removed(self):
        removed_tasks = (
            "Pets",
            "TalismanPass",
            "AutoCheckinBigGod",
            "MysteryShop",
            "GuildActivityMonitor",
            "KittyShop",
            "DyeTrials",
            "BudokaiTournament",
            "FrogBoss",
            "FloatParade",
            "Quiz",
            "MetaDemon",
        )
        menu_src = (ROOT / "module/config/config_menu.py").read_text(encoding="utf-8")
        model_src = (ROOT / "module/config/config_model.py").read_text(encoding="utf-8")
        for name in removed_tasks:
            self.assertFalse((ROOT / "tasks" / name).exists(), f"deprecated dir still exists: {name}")
            self.assertNotIn(f"'{name}'", menu_src)
            self.assertNotIn(f'"{name}"', menu_src)
            self.assertNotIn(f"tasks.{name}.config", model_src)

        dt_cfg = (ROOT / "tasks/DailyTrifles/config.py").read_text(encoding="utf-8")
        dt_task = (ROOT / "tasks/DailyTrifles/script_task.py").read_text(encoding="utf-8")
        for dead in ("guild_wish", "friend_love", "luck_msg", "draw_mystery_pattern"):
            self.assertNotIn(dead, dt_cfg)
        self.assertNotIn("def run_guild_wish", dt_task)
        self.assertNotIn("def run_friend_love", dt_task)
        self.assertNotIn("def run_luck_msg", dt_task)
        self.assertIn("def run_store_sign", dt_task)
        # DailyTrifles retired from menu & scheduler (store_sign stays as internal helper for KekkaiUtilize)
        manual_src = (ROOT / "module/config/config_manual.py").read_text(encoding="utf-8")
        self.assertNotIn("'DailyTrifles'", menu_src)
        self.assertNotIn('"DailyTrifles"', menu_src)
        self.assertNotIn("DailyTrifles", manual_src)


if __name__ == "__main__":
    unittest.main()
