"""Pure-Python unit tests for 鑫鑫子福利寮道馆 recognition, scheduling, and precheck."""
from __future__ import annotations

from datetime import datetime, time as dt_time
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from module.ocr.vision_ocr import OcrToken
from tasks.Dokan.welfare_logic import (
    WelfareCandidate,
    build_dokan_record_entry,
    classify_dokan_notice,
    collect_same_role_tasks_to_defer_after_force_close,
    compute_post_force_close_defer_target,
    compute_welfare_patrol_next_run,
    compute_welfare_wave_wait,
    find_create_dokan_anchor,
    find_defense_people_anchor,
    find_unfinished_battle_confirm_point,
    find_vote_button_ocr_center,
    format_force_close_timing_note,
    format_next_patrol_day_label,
    format_patrol_weekdays_cn,
    has_my_vote_registered,
    has_opened_daruma_basket_colors,
    is_create_dokan_button_active,
    is_dokan_daruma_basket_screen,
    is_dokan_vote_box_active,
    is_finding_dokan_map_by_ocr,
    is_master_phase_text,
    is_own_dokan_info_panel_by_ocr,
    is_strict_xin_welfare_dokan,
    is_unfinished_battle_prompt,
    is_vote_already_cast_text,
    match_right_panel_card,
    parse_card_crop_tokens,
    parse_cooldown_seconds,
    parse_detail_card,
    parse_dokan_settlement_summary,
    parse_dokan_vote_tallies,
    parse_guild_funds_wan,
    parse_hm,
    parse_patrol_weekdays,
    parse_remain_attack_count,
    parse_right_panel_bounty_cards,
    prune_dokan_record_files,
    rank_welfare_candidates,
    should_vote_battle_again,
    viewport_signature,
)


def _tok(text: str, cx: float, cy: float, w: float = 40.0, h: float = 20.0, score: float = 0.98) -> OcrToken:
    return OcrToken(
        text=text,
        score=score,
        cx=cx,
        cy=cy,
        left=cx - w / 2.0,
        top=cy - h / 2.0,
        right=cx + w / 2.0,
        bottom=cy + h / 2.0,
    )


def _load_dispatcher_with_stubs():
    """Load module/role_dispatcher.py in bare Python without third-party packages."""
    stubs = {}

    filelock_mod = types.ModuleType("filelock")
    filelock_mod.FileLock = object
    filelock_mod.Timeout = type("Timeout", (Exception,), {})
    stubs["filelock"] = filelock_mod

    for name in (
        "module.role_board",
        "module.role_profiles",
        "module.config.anti_ban",
        "module.config.config",
        "module.role_store",
    ):
        stubs[name] = types.ModuleType(name)
    stubs["module.config.anti_ban"].AntiBanGuard = object
    stubs["module.config.config"].Config = object
    stubs["module.role_store"].database = lambda *a, **k: None
    stubs["module.role_store"].device_lock = lambda *a, **k: None

    saved = {}
    for name, mod in stubs.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    try:
        spec = importlib.util.spec_from_file_location(
            "_test_role_dispatcher_welfare_dokan",
            ROOT / "module" / "role_dispatcher.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for name, orig in saved.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig


class TestWelfareDokanRecognition(unittest.TestCase):
    def test_live_screenshot_tokens_approve_xin_welfare_and_reject_others(self):
        """Replays exact OCR geometry observed on live 2026 Dokan screenshot (1565x720)."""
        full_tokens = [
            _tok("200万", 1125, 36, 70, 24, 0.96),
            _tok("今日可挑战机会：2次", 730, 658, 220, 24, 0.99),
            _tok("防守人数", 520, 412, 72, 22, 0.99),
            # Right drawer (img_w=1565 -> panel_x_min=1305)
            _tok("469万", 1385, 118, 60, 20, 0.99),
            _tok("百花缭乱", 1380, 146, 80, 20, 0.99),
            _tok("321万", 1385, 260, 60, 20, 0.98),
            _tok("樱途", 1380, 288, 48, 20, 0.99),
            _tok("345万", 1385, 402, 60, 20, 0.99),
            _tok("鱼跃此时海", 1380, 430, 96, 20, 0.99),
            _tok("589万", 1385, 545, 60, 20, 0.99),
            _tok("宝丽金楼", 1380, 573, 80, 20, 0.99),
        ]
        self.assertEqual(parse_remain_attack_count(full_tokens, img_height=720), 2)
        self.assertEqual(parse_guild_funds_wan(full_tokens, img_width=1565), 200)
        self.assertEqual(find_defense_people_anchor(full_tokens), (520.0, 412.0))

        cards = parse_right_panel_bounty_cards(full_tokens, img_width=1565)
        self.assertEqual(
            viewport_signature(cards),
            (("百花缭乱", 469), ("樱途", 321), ("鱼跃此时海", 345), ("宝丽金楼", 589)),
        )

        # Card #1 (棋) -> rejected by badge filter
        has_xin_1, _, _ = parse_card_crop_tokens(
            [_tok("棋", 95, 50, 30, 30, 0.97), _tok("469万", 105, 102, 54, 18, 0.99), _tok("百花缭乱", 100, 128, 70, 18, 0.99)]
        )
        self.assertFalse(has_xin_1)

        # Card #2 (樱途 / 鑫) -> badge approved
        has_xin_2, bounty_2, name_2 = parse_card_crop_tokens(
            [_tok("鑫", 95, 50, 30, 30, 0.98), _tok("321万", 105, 102, 54, 18, 0.98), _tok("樱途", 100, 128, 42, 18, 0.99)]
        )
        self.assertTrue(has_xin_2)
        self.assertEqual(bounty_2, 321)
        self.assertEqual(name_2, "樱途")

        # Detail card (2x upscaled crop coordinates, full_scale=0.5)
        detail_2x = [
            _tok("馆主·博", 240, 42, 110, 32, 0.95),
            _tok("防守人数", 470, 44, 130, 34, 0.99),
            _tok("148人", 470, 96, 90, 32, 1.00),
            _tok("防守成功", 470, 174, 130, 34, 0.99),
            _tok("0次", 470, 224, 60, 30, 1.00),
            _tok("42万", 610, 286, 80, 32, 1.00),
        ]
        # Mask union: raw catches 3 zeros, up2 catches all 4 (or fills missing)
        mask_raw = [
            _tok("o", 50, 25, 14, 14, 0.77),
            _tok("o", 140, 25, 14, 14, 0.61),
            _tok("o", 48, 65, 14, 14, 0.70),
        ]
        mask_up2 = [
            _tok("0", 100, 50, 28, 28, 0.85),
            _tok("o", 282, 130, 28, 28, 0.51),
        ]
        detail = parse_detail_card(
            detail_2x,
            mask_raw,
            mask_up2,
            anchor_x=520.0,
            anchor_y=412.0,
            full_scale=0.5,
            mask_crop_size=(205.0, 110.0),
        )
        self.assertEqual(detail.defense_people, 148)
        self.assertEqual(detail.defense_wins, 0)
        self.assertEqual(detail.challenge_cost_wan, 42)
        self.assertEqual(detail.mask_slots, (0, 0, 0, 0))
        self.assertFalse(detail.any_mask_nonzero)
        self.assertTrue(detail.all_masks_zero)

        ok, reason = is_strict_xin_welfare_dokan(
            card_has_xin=has_xin_2,
            detail=detail,
            min_people=0,
            guild_funds_wan=200,
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_guild_name_containing_xin_cannot_spoof_non_xin_badge(self):
        # Crest says 棋 (y=48), guild name below bounty says 鑫盛集团 (y=130)
        tokens = [
            _tok("棋", 95, 48, 30, 30, 0.96),
            _tok("380万", 105, 102, 54, 18, 0.99),
            _tok("鑫盛集团", 100, 130, 72, 18, 0.99),
        ]
        has_xin, bounty, name = parse_card_crop_tokens(tokens, badge_keyword="鑫")
        self.assertFalse(has_xin)
        self.assertEqual(bounty, 380)
        self.assertEqual(name, "鑫盛集团")

    def test_strict_fail_closed_rejections(self):
        base_detail_2x = [
            _tok("防守人数", 470, 44, 130, 34, 0.99),
            _tok("120人", 470, 96, 90, 32, 0.99),
            _tok("防守成功", 470, 174, 130, 34, 0.99),
            _tok("0次", 470, 224, 60, 30, 0.99),
            _tok("42万", 610, 286, 80, 32, 0.99),
        ]
        all_zero_raw = [
            _tok("0", 50, 25, 14, 14, 0.9),
            _tok("0", 145, 25, 14, 14, 0.9),
            _tok("0", 50, 75, 14, 14, 0.9),
            _tok("0", 145, 75, 14, 14, 0.9),
        ]

        # 1. Welfare guilds with 1-4 stray barrier masters (sum < 5) are APPROVED;
        #    total >= 5 (e.g. 5 or normal guild's 11) is REJECTED fail-closed!
        d_stray_1 = parse_detail_card(
            base_detail_2x, all_zero_raw, [_tok("1", 100, 150, 24, 24, 0.8)], anchor_x=500, anchor_y=400
        )
        ok, reason = is_strict_xin_welfare_dokan(True, d_stray_1, guild_funds_wan=200)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

        d_stray_4 = parse_detail_card(
            base_detail_2x,
            [_tok("1", 50, 25), _tok("1", 145, 25), _tok("1", 50, 75), _tok("1", 145, 75)],
            [],
            anchor_x=500,
            anchor_y=400,
        )
        ok, reason = is_strict_xin_welfare_dokan(True, d_stray_4, guild_funds_wan=200)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

        d_five = parse_detail_card(
            base_detail_2x,
            [_tok("0", 50, 25), _tok("0", 145, 25), _tok("2", 50, 75), _tok("3", 145, 75)],
            [],
            anchor_x=500,
            anchor_y=400,
        )
        ok, reason = is_strict_xin_welfare_dokan(True, d_five, guild_funds_wan=200)
        self.assertFalse(ok)
        self.assertIn("mask_total=5>4", reason)

        # Single high-count quadrant in up2 (e.g. 5) overrides 0 in raw -> rejected
        for slot_idx, (ux, uy) in enumerate([(100, 50), (290, 50), (100, 150), (290, 150)]):
            d = parse_detail_card(
                base_detail_2x,
                all_zero_raw,
                [_tok("5", ux, uy, 24, 24, 0.8)],
                anchor_x=500,
                anchor_y=400,
            )
            ok, reason = is_strict_xin_welfare_dokan(True, d, guild_funds_wan=200)
            self.assertFalse(ok, f"slot {slot_idx} total=5 must be rejected")
            self.assertIn("mask_total=5>4", reason)

        # 2. Incomplete mask reading (only 3 of 4 quadrants) -> rejected fail-closed!
        d_incomplete = parse_detail_card(base_detail_2x, all_zero_raw[:3], [], anchor_x=500, anchor_y=400)
        ok, reason = is_strict_xin_welfare_dokan(True, d_incomplete, guild_funds_wan=200)
        self.assertFalse(ok)
        self.assertIn("mask_incomplete", reason)

        # 3. Real welfare guilds farmed by other guilds (abandoning at master) have defense_wins > 0
        #    (e.g. 6次 / 13次) while keeping all 4 masks strictly 0 -> MUST be APPROVED!
        wins_detail_2x = [
            _tok("防守人数", 470, 44, 130, 34, 0.99),
            _tok("168人", 470, 96, 90, 32, 0.99),
            _tok("防守成功", 470, 174, 130, 34, 0.99),
            _tok("13次", 470, 224, 60, 30, 0.99),
            _tok("54万", 610, 286, 80, 32, 0.99),
        ]
        d_wins = parse_detail_card(wins_detail_2x, all_zero_raw, [], anchor_x=500, anchor_y=400)
        ok, reason = is_strict_xin_welfare_dokan(True, d_wins, guild_funds_wan=435)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

        # 4. Insufficient guild funds -> rejected!
        d_ok = parse_detail_card(base_detail_2x, all_zero_raw, [], anchor_x=500, anchor_y=400)
        ok, reason = is_strict_xin_welfare_dokan(True, d_ok, guild_funds_wan=30)
        self.assertFalse(ok)
        self.assertEqual(reason, "insufficient_funds=30<42")

        # 5. Min people filter -> rejected when below threshold
        ok, reason = is_strict_xin_welfare_dokan(True, d_ok, min_people=150, guild_funds_wan=200)
        self.assertFalse(ok)
        self.assertEqual(reason, "people_too_few=120<150")

    def test_neighbor_map_guild_bounty_does_not_spoof_challenge_cost(self):
        """Replays exact 1280x720 live dry-run frame where a 375万 neighbor pin sat above 62万 cost."""
        detail_2x = [
            _tok("馆主·允", 232, 44, 110, 30, 0.98),
            _tok("防守人数", 466, 46, 120, 30, 0.92),
            _tok("108人", 474, 100, 90, 30, 0.80),
            _tok("375万", 704, 128, 80, 28, 0.99),  # Neighbor map pin above 「挑战」
            _tok("防守成功", 466, 178, 120, 30, 0.99),
            _tok("1次", 453, 231, 60, 28, 1.00),
            _tok("62万", 635, 312, 80, 28, 0.98),   # Actual challenge cost below 「挑战」
        ]
        mask_raw = [_tok("0", 35, 28, 16, 16, 0.84), _tok("1", 34, 69, 16, 16, 0.99), _tok("10", 126, 69, 24, 16, 1.0)]
        mask_up2 = [
            _tok("0", 70, 57, 28, 28, 0.91),
            _tok("o", 250, 57, 28, 28, 0.65),
            _tok("1", 70, 138, 28, 28, 1.0),
            _tok("10", 251, 139, 40, 28, 1.0),
        ]
        detail = parse_detail_card(
            detail_2x, mask_raw, mask_up2, anchor_x=741.0, anchor_y=411.0, full_scale=0.5, mask_crop_size=(190.0, 110.0)
        )
        self.assertEqual(detail.defense_people, 108)
        self.assertEqual(detail.defense_wins, 1)
        self.assertEqual(detail.challenge_cost_wan, 62)
        self.assertEqual(detail.mask_slots, (0, 0, 1, 10))
        self.assertTrue(detail.any_mask_nonzero)
        self.assertFalse(detail.all_masks_zero)

    def test_remain_attack_count_variants(self):
        self.assertEqual(parse_remain_attack_count([_tok("今日可挑战机会：1次", 640, 660)]), 1)
        self.assertEqual(parse_remain_attack_count([_tok("今日可挑战机会:0次", 640, 660)]), 0)
        self.assertEqual(
            parse_remain_attack_count([_tok("今日可挑战机会：", 600, 660, 140, 24), _tok("2次", 700, 660, 40, 24)]),
            2,
        )
        self.assertEqual(parse_remain_attack_count([_tok("今日道馆已挑战成功", 640, 660)]), 0)
        self.assertEqual(parse_remain_attack_count([_tok("今日已成功突破", 640, 660)]), 0)
        self.assertEqual(parse_remain_attack_count([_tok("今日道馆挑战已完成", 640, 660)]), 0)
        self.assertIsNone(parse_remain_attack_count([_tok("无关文字", 640, 660)]))

    def test_vote_already_cast_detection(self):
        self.assertTrue(is_vote_already_cast_text([_tok("已投票", 1120, 260)]))
        self.assertTrue(is_vote_already_cast_text([_tok("等待其他成员投票", 1120, 260)]))
        # Header text 「投票中」 must NOT suppress clicking active vote buttons
        self.assertFalse(is_vote_already_cast_text([_tok("投票中", 1120, 200)]))
        self.assertFalse(is_vote_already_cast_text([_tok("再战道馆", 1120, 260), _tok("保留赏金", 1120, 310)]))

    def test_live_vote_box_tallies_active_gate_and_bullseye_ocr_center(self):
        """Replays exact 2026-12-30 live VoteBefore/VoteAfter OCR tokens (1280x720)."""
        before_tokens = [
            _tok("赏金", 1109.5, 194.5, 42, 22, 0.99),
            _tok("175万", 1201.5, 195.0, 56, 22, 0.99),
            _tok("保留0", 1090.5, 227.5, 52, 22, 0.98),
            _tok("再战0", 1211.5, 228.0, 52, 22, 0.98),
            _tok("保留", 1095.0, 269.0, 42, 22, 0.99),
            _tok("赏金", 1096.0, 293.5, 42, 22, 0.99),
            _tok("再战", 1212.5, 267.5, 42, 22, 0.99),
            _tok("道馆", 1211.0, 293.0, 42, 22, 0.99),
        ]
        self.assertEqual(parse_dokan_vote_tallies(before_tokens), (0, 0))
        self.assertTrue(is_dokan_vote_box_active(before_tokens))
        self.assertFalse(has_my_vote_registered(before_tokens, want_second_round=True, baseline_target_votes=0))
        self.assertFalse(has_my_vote_registered(before_tokens, want_second_round=False, baseline_target_votes=0))

        # OCR center MUST target the diamond button (~y=280), NOT the header/tally row (y=195/228)!
        self.assertEqual(find_vote_button_ocr_center(before_tokens, button="battle_again"), (1212, 280))
        self.assertEqual(find_vote_button_ocr_center(before_tokens, button="keep_bounty"), (1096, 281))

        # After clicking 再战道馆 -> tally flips 保留0 / 再战1 -> confirmed for Round 1, NOT Round 2!
        after_again_tokens = [
            _tok("赏金", 1109.5, 194.5, 42, 22, 0.99),
            _tok("175万", 1201.5, 195.0, 56, 22, 0.99),
            _tok("保留0", 1090.5, 227.5, 52, 22, 0.98),
            _tok("再战1", 1211.5, 228.0, 52, 22, 0.98),
            _tok("保留", 1095.0, 269.0, 42, 22, 0.99),
            _tok("赏金", 1096.0, 293.5, 42, 22, 0.99),
            _tok("再战", 1212.5, 267.5, 42, 22, 0.99),
            _tok("道馆", 1211.0, 293.0, 42, 22, 0.99),
        ]
        self.assertEqual(parse_dokan_vote_tallies(after_again_tokens), (0, 1))
        self.assertTrue(is_dokan_vote_box_active(after_again_tokens))
        self.assertTrue(has_my_vote_registered(after_again_tokens, want_second_round=True, baseline_target_votes=0))
        self.assertFalse(has_my_vote_registered(after_again_tokens, want_second_round=False, baseline_target_votes=0))

        # Multi-member guild: a teammate already voted 再战1 -> baseline=1 requires tally >= 2 to confirm ours
        self.assertFalse(has_my_vote_registered(after_again_tokens, want_second_round=True, baseline_target_votes=1))
        after_teammate_tokens = [_tok("保留0", 1090.5, 227.5), _tok("再战2", 1211.5, 228.0)]
        self.assertTrue(has_my_vote_registered(after_teammate_tokens, want_second_round=True, baseline_target_votes=1))

        # Round 2 keep-bounty vote + split same-row OCR tokens ("保留" + "1")
        split_keep_tokens = [
            _tok("保留", 1075.0, 227.5, 36, 20, 0.98),
            _tok("1", 1102.0, 227.5, 14, 20, 0.98),
            _tok("再战", 1195.0, 228.0, 36, 20, 0.98),
            _tok("o", 1222.0, 228.0, 14, 20, 0.85),
        ]
        self.assertEqual(parse_dokan_vote_tallies(split_keep_tokens), (1, 0))
        self.assertTrue(has_my_vote_registered(split_keep_tokens, want_second_round=False, baseline_target_votes=0))

        # Empty/non-vote right region -> vote box is inactive (safe to settle)
        self.assertEqual(parse_dokan_vote_tallies([_tok("道馆突破", 640, 40)]), (None, None))
        self.assertFalse(is_dokan_vote_box_active([_tok("道馆突破", 640, 40)]))

    def test_opened_daruma_basket_detection_real_screenshot_and_negatives(self):
        # Exact OCR tokens & HSV ratios measured on real 2026 post-member opened Daruma basket screenshot
        real_tokens = [
            _tok("79", 215, 295, 42, 24, 0.859),
            _tok("78500", 390, 295, 86, 24, 0.963),
            _tok("16", 790, 295, 36, 24, 0.996),
            _tok("49", 955, 295, 36, 24, 0.998),
            _tok("百鬼", 1090, 230, 38, 42, 0.853),
            _tok("314", 215, 515, 48, 24, 0.995),
        ]
        self.assertTrue(has_opened_daruma_basket_colors(0.5466, 0.2229, 0.3236, 0.0437))
        self.assertTrue(
            is_dokan_daruma_basket_screen(
                real_tokens,
                warm_ratio=0.5466,
                red_ratio=0.2229,
                gold_ratio=0.3236,
                blue_beads_ratio=0.0437,
            )
        )
        # Smaller 2-item reward (coins + guild medals) still detected cleanly
        self.assertTrue(
            is_dokan_daruma_basket_screen(
                [_tok("35000", 520, 295, 80, 24, 0.95), _tok("180", 720, 295, 48, 24, 0.98)],
                warm_ratio=0.4501,
                red_ratio=0.1804,
                gold_ratio=0.2720,
                blue_beads_ratio=0.0355,
            )
        )
        # Negative 1: Low HSV ratios (normal battle / lobby / yard) -> rejected
        self.assertFalse(has_opened_daruma_basket_colors(0.0611, 0.0150, 0.0422, 0.0183))
        self.assertFalse(
            is_dokan_daruma_basket_screen(
                real_tokens, warm_ratio=0.0611, red_ratio=0.0150, gold_ratio=0.0422, blue_beads_ratio=0.0183
            )
        )
        # Negative 2: Missing blue prayer beads (orange skill/background without Daruma beads) -> rejected
        self.assertFalse(
            is_dokan_daruma_basket_screen(
                real_tokens, warm_ratio=0.50, red_ratio=0.20, gold_ratio=0.30, blue_beads_ratio=0.002
            )
        )
        # Negative 3: Closed Daruma (basket colors present, but 0 reward grid badges) -> rejected
        self.assertFalse(
            is_dokan_daruma_basket_screen(
                [_tok("胜利", 440, 120, 120, 60, 0.99)],
                warm_ratio=0.50,
                red_ratio=0.22,
                gold_ratio=0.28,
                blue_beads_ratio=0.04,
            )
        )
        # Negative 4: Dokan detail popup exclusion text -> rejected even if numbers exist
        self.assertFalse(
            is_dokan_daruma_basket_screen(
                real_tokens + [_tok("防守人数", 520, 412, 72, 22, 0.99)],
                warm_ratio=0.50,
                red_ratio=0.22,
                gold_ratio=0.28,
                blue_beads_ratio=0.04,
            )
        )

    def test_settlement_summary_record_entry_and_pruning(self):
        toks = [
            _tok("突破排名", 200, 110, score=0.98),
            _tok("赏金321万", 640, 240, score=0.97),
            _tok("勋章+85", 500, 420, score=0.92),
            _tok("金币+120000", 720, 420, score=0.94),
            _tok("噪音", 100, 100, score=0.40),
        ]
        summary = parse_dokan_settlement_summary(toks)
        self.assertEqual(summary["bounty_wan"], [321])
        self.assertIn("勋章+85", summary["highlights"])
        self.assertIn("金币+120000", summary["highlights"])
        self.assertNotIn("噪音", summary["highlights"])

        rec = build_dokan_record_entry(
            now_dt=datetime(2026, 12, 29, 20, 38, 12),
            pid="r000000000000000000000001",
            round_num=1,
            guild_name="樱途",
            bounty_wan=321,
            defense_people=148,
            challenge_cost_wan=42,
            outcome="returned_map",
            shots=[{"stage": "Rank", "archive_file": "a.jpg", "diag_task": "Dokan_R1_Rank"}],
            ocr_extracts={"Rank": summary},
        )
        self.assertEqual(rec["date"], "2026-12-29")
        self.assertEqual(rec["round"], 1)
        self.assertEqual(rec["defense_people"], 148)
        self.assertEqual(rec["shots"][0]["diag_task"], "Dokan_R1_Rank")

    def test_dokan_script_stripped_noisy_debug_checkpoints(self):
        src = Path(__file__).resolve().parents[1] / "tasks" / "Dokan" / "script_task.py"
        text = src.read_text(encoding="utf-8")
        # Intermediate debug stages removed once force-close flow stabilized
        for noisy in (
            "stage='EntryMap'",
            "stage='PreStageEnd'",
            "stage='WaveNoTarget'",
            "stage='OpenConfirm'",
            "stage='Gather'",
            "stage='BattleStart'",
            "stage='ForceCloseM2Prep'",
            "stage='ForceCloseYard'",
            "stage='MemberEnd'",
            "stage='VoteBefore'",
            "stage='VoteClick1'",
            "stage='VoteSettled'",
            "stage='LobbyExitBefore'",
            "stage='LobbyExitAfter'",
        ):
            self.assertNotIn(noisy, text, f"Noisy debug shot {noisy} should be removed")
        # Core milestone shots remain
        for keep in ("stage='Target'", "stage='ForceCloseTrigger'", "stage='VoteAfter'"):
            self.assertIn(keep, text, f"Core milestone shot {keep} must remain")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "records.jsonl").write_text("{}\n", encoding="utf-8")
            for i in range(5):
                p = root / f"2026-12-2{i}_203000_r1_rank.jpg"
                p.write_bytes(b"jpg")
            pruned = prune_dokan_record_files(root, max_files=3)
            self.assertEqual(pruned, 2)
            self.assertTrue((root / "records.jsonl").is_file())
            remaining_jpgs = sorted(p.name for p in root.glob("*.jpg"))
            self.assertEqual(len(remaining_jpgs), 3)

    def test_master_phase_text_detection(self):
        self.assertTrue(is_master_phase_text([_tok("30秒后挑战馆主", 640, 150)]))
        self.assertTrue(is_master_phase_text([_tok("第一阵容", 1120, 200)]))
        self.assertTrue(is_master_phase_text([_tok("馆主·博", 640, 100)]))
        self.assertFalse(is_master_phase_text([_tok("道馆突破", 640, 40), _tok("防守战报", 120, 660)]))

    def test_create_dokan_button_anchor_and_saturation_gate(self):
        tokens = [
            _tok("防守战报", 145, 686),
            _tok("我的道馆", 255, 686),
            _tok("建立道馆", 365, 686),
            _tok("阵容", 475, 686),
        ]
        self.assertEqual(find_create_dokan_anchor(tokens, img_height=720), (365.0, 686.0))
        # Merged RapidOCR bottom-bar token 「我的道馆建立道馆」 (left=200..right=412) -> interpolates to x=359.0
        merged_tok = OcrToken("我的道馆建立道馆", 0.96, 306.0, 679.0, 200.0, 668.0, 412.0, 690.0)
        mx, my = find_create_dokan_anchor([merged_tok], img_height=720)
        self.assertAlmostEqual(mx, 359.0, delta=1.0)
        self.assertAlmostEqual(my, 679.0, delta=0.5)
        # Measured greyed-out 「建立道馆」 inner core -> already established (False)
        self.assertFalse(is_create_dokan_button_active(mean_sat=0.021, colorful_ratio=0.001))
        # Measured colored icons from live screenshot -> needs creation (True)
        self.assertTrue(is_create_dokan_button_active(mean_sat=0.379, colorful_ratio=0.576))
        self.assertTrue(is_create_dokan_button_active(mean_sat=0.333, colorful_ratio=0.453))
        # Borderline low-saturation noise -> stays False
        self.assertFalse(is_create_dokan_button_active(mean_sat=0.12, colorful_ratio=0.05))

    def test_dokan_notice_classification_all_edge_cases(self):
        cases = [
            ("本寮尚未建立道馆，请先建立道馆", "need_create_dokan"),
            ("未建立道馆无法发起挑战", "need_create_dokan"),
            ("权限不足，只有会长或副会长可以开启道馆", "no_permission"),
            ("该道馆正在被其他阴阳寮挑战", "target_taken"),
            ("您选择的道馆已经被他人击破，请尝试挑战其他道馆。", "target_taken"),
            ("目标道馆处于保护期，暂不可挑战", "target_taken"),
            ("本寮资金不足，无法挑战", "insufficient_funds"),
            ("寮勋章不足，无法刷新", "insufficient_medals"),
            ("今日挑战次数不足", "not_open_time"),
            ("开启3分钟后才能放弃突破", "abandon_wait"),
            ("刷新冷却中，请稍后再试", "cooldown"),
            ("距离下次开启还需等待3分25秒", "cooldown"),
            ("当前有其他活动进行中", "other_activity_busy"),
        ]
        for text, expected in cases:
            cat, matched = classify_dokan_notice([_tok(text, 640, 360)])
            self.assertEqual(cat, expected, f"failed for {text}")
            self.assertTrue(matched)

        # Normal bottom-left button label 「建立道馆」 must NOT falsely trigger need_create_dokan
        cat_normal, _ = classify_dokan_notice([
            _tok("防守战报", 145, 686),
            _tok("我的道馆", 255, 686),
            _tok("建立道馆", 365, 686),
            _tok("今日可挑战机会：2次", 640, 660),
        ])
        self.assertIsNone(cat_normal)

    def test_parse_cooldown_seconds(self):
        self.assertEqual(parse_cooldown_seconds([_tok("距离下次开启还需等待3分25秒", 640, 360)]), 205)
        self.assertEqual(parse_cooldown_seconds([_tok("道馆冷却剩余 04:10", 640, 360)]), 250)
        self.assertEqual(parse_cooldown_seconds([_tok("请5分钟后再试", 640, 360)]), 300)
        self.assertEqual(parse_cooldown_seconds([_tok("冷却中，剩余45秒", 640, 360)]), 45)
        self.assertIsNone(parse_cooldown_seconds([_tok("请稍后再试", 640, 360)]))

    def test_ocr_map_fallback_detection(self):
        self.assertTrue(
            is_finding_dokan_map_by_ocr([
                _tok("建立道馆", 365, 686),
                _tok("推荐", 1020, 140),
                _tok("321万", 1180, 260),
            ])
        )
        self.assertFalse(is_finding_dokan_map_by_ocr([_tok("庭院", 100, 100), _tok("阴阳寮", 500, 500)]))

    def test_rank_welfare_candidates_prefers_most_people_then_bounty(self):
        cands = [
            WelfareCandidate("樱途", 321, 148, 42, page_index=0),
            WelfareCandidate("全职高手", 289, 175, 42, page_index=1),
            WelfareCandidate("星河", 360, 148, 42, page_index=2),
            WelfareCandidate("初雪", 210, 96, 30, page_index=0),
        ]
        ranked = rank_welfare_candidates(cands)
        self.assertEqual(
            [(c.guild_name, c.defense_people, c.bounty_wan) for c in ranked],
            [
                ("全职高手", 175, 289),
                ("星河", 148, 360),
                ("樱途", 148, 321),
                ("初雪", 96, 210),
            ],
        )
        self.assertEqual(rank_welfare_candidates([]), [])


class TestWelfareDokanScheduleAndVotes(unittest.TestCase):
    def test_patrol_window_boundaries(self):
        # Default window is now 20:20 - 21:20
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 19, 0, 0))
        self.assertFalse(in_win)
        self.assertEqual(reason, "before_window")
        self.assertEqual(nxt, datetime(2026, 12, 29, 20, 20, 0))

        # 20:19:59 -> today 20:20
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 20, 19, 59))
        self.assertFalse(in_win)
        self.assertEqual(nxt, datetime(2026, 12, 29, 20, 20, 0))

        # 20:20:00 -> pre-peak (5m), next patrol 20:25:00
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 20, 20, 0))
        self.assertTrue(in_win)
        self.assertEqual(reason, "next_patrol")
        self.assertEqual(nxt, datetime(2026, 12, 29, 20, 25, 0))

        # 20:27:00 -> crossing into 20:30 peak snaps cleanly to 20:30:00
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 20, 27, 0))
        self.assertTrue(in_win)
        self.assertEqual(reason, "next_patrol")
        self.assertEqual(nxt, datetime(2026, 12, 29, 20, 30, 0))

        # 20:30:00 -> high-frequency peak (>= 20:30 uses 2m interval)
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 20, 30, 0))
        self.assertTrue(in_win)
        self.assertEqual(reason, "next_patrol")
        self.assertEqual(nxt, datetime(2026, 12, 29, 20, 32, 0))

        # 21:17:59 -> inside window, next patrol 21:19:59 (< 21:20)
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 21, 17, 59))
        self.assertTrue(in_win)
        self.assertEqual(reason, "next_patrol")
        self.assertEqual(nxt, datetime(2026, 12, 29, 21, 19, 59))

        # 21:18:00 -> inside window now, but +2m = 21:20 -> stops patrolling, tomorrow 20:20
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 21, 18, 0))
        self.assertTrue(in_win)
        self.assertEqual(reason, "window_ended_next_patrol")
        self.assertEqual(nxt, datetime(2026, 12, 30, 20, 20, 0))

        # 21:20:00 -> outside window, tomorrow 20:20
        nxt, in_win, reason = compute_welfare_patrol_next_run(datetime(2026, 12, 29, 21, 20, 0))
        self.assertFalse(in_win)
        self.assertEqual(reason, "after_window")
        self.assertEqual(nxt, datetime(2026, 12, 30, 20, 20, 0))

        # Round 2 grace window: at 21:22 with round2_grace_min=25 and 420s CD -> stays tonight at 21:29:15!
        nxt, in_win, reason = compute_welfare_patrol_next_run(
            datetime(2026, 12, 29, 21, 22, 0),
            round2_grace_min=25,
            cooldown_seconds=420,
        )
        self.assertTrue(in_win)
        self.assertEqual(reason, "next_patrol")
        self.assertEqual(nxt, datetime(2026, 12, 29, 21, 29, 15))

        # Completed today inside window -> tomorrow 20:20
        nxt, in_win, reason = compute_welfare_patrol_next_run(
            datetime(2026, 12, 29, 20, 42, 0), completed_today=True
        )
        self.assertFalse(in_win)
        self.assertEqual(reason, "completed_today")
        self.assertEqual(nxt, datetime(2026, 12, 30, 20, 20, 0))

    def test_vote_decisions_round1_vs_round2(self):
        # Round 1 with 2 remaining -> vote 再战道馆
        self.assertTrue(should_vote_battle_again(remain_before_round=2, rounds_completed_before=0, daily_max_rounds=2))
        # Round 2 with 1 remaining -> vote 保留赏金
        self.assertFalse(should_vote_battle_again(remain_before_round=1, rounds_completed_before=1, daily_max_rounds=2))
        # Resumed directly on Round 2 (remain=1, rounds_completed_before=0) -> vote 保留赏金
        self.assertFalse(should_vote_battle_again(remain_before_round=1, rounds_completed_before=0, daily_max_rounds=2))
        # Daily max 1 -> vote 保留赏金
        self.assertFalse(should_vote_battle_again(remain_before_round=2, rounds_completed_before=0, daily_max_rounds=1))

    def test_parse_hm(self):
        self.assertEqual(parse_hm(dt_time(20, 30, 0), (19, 0)), (20, 30))
        self.assertEqual(parse_hm("21:00:00", (20, 30)), (21, 0))
        self.assertEqual(parse_hm("bad", (20, 30)), (20, 30))

    def test_prestage_and_in_place_wave_wait_cadence(self):
        # 20:25:40 -> pre-stage wait on map until 20:30:00 sharp (0 medals spent early)
        dt, act = compute_welfare_wave_wait(
            datetime(2026, 12, 31, 20, 25, 40),
            refresh_start_hm=(20, 30),
            end_hm=(21, 20),
            wave_pause_min=2,
            after_wave=False,
        )
        self.assertEqual(act, "prestage_wait")
        self.assertEqual(dt, datetime(2026, 12, 31, 20, 30, 0))

        # 20:30:00 sharp -> start Wave 1 immediately
        dt, act = compute_welfare_wave_wait(
            datetime(2026, 12, 31, 20, 30, 0),
            refresh_start_hm=(20, 30),
            end_hm=(21, 20),
            wave_pause_min=2,
            after_wave=False,
        )
        self.assertEqual(act, "wave_now")
        self.assertIsNone(dt)

        # 20:31:10 after Wave 1 (3 refreshes) -> pause 2 min in-place until 20:33:10
        dt, act = compute_welfare_wave_wait(
            datetime(2026, 12, 31, 20, 31, 10),
            refresh_start_hm=(20, 30),
            end_hm=(21, 20),
            wave_pause_min=2,
            after_wave=True,
        )
        self.assertEqual(act, "wave_pause")
        self.assertEqual(dt, datetime(2026, 12, 31, 20, 33, 10))

        # 20:59:00 with 205s dokan CD -> pause max(120, 205+15) = 220s -> 21:02:40
        dt, act = compute_welfare_wave_wait(
            datetime(2026, 12, 31, 20, 59, 0),
            refresh_start_hm=(20, 30),
            end_hm=(21, 20),
            wave_pause_min=2,
            cooldown_seconds=205,
            after_wave=True,
        )
        self.assertEqual(act, "wave_pause")
        self.assertEqual(dt, datetime(2026, 12, 31, 21, 2, 40))

        # 21:18:30 after wave (Round 1, no grace) -> +2m = 21:20:30 >= 21:20 -> stop cleanly
        dt, act = compute_welfare_wave_wait(
            datetime(2026, 12, 31, 21, 18, 30),
            refresh_start_hm=(20, 30),
            end_hm=(21, 20),
            wave_pause_min=2,
            round2_grace_min=0,
            after_wave=True,
        )
        self.assertEqual(act, "stop_window_ended")
        self.assertIsNone(dt)

        # 21:18:30 after wave (Round 2 pending, grace 25m -> 21:45) -> keeps hunting at 21:20:30!
        dt, act = compute_welfare_wave_wait(
            datetime(2026, 12, 31, 21, 18, 30),
            refresh_start_hm=(20, 30),
            end_hm=(21, 20),
            wave_pause_min=2,
            round2_grace_min=25,
            after_wave=True,
        )
        self.assertEqual(act, "wave_pause")
        self.assertEqual(dt, datetime(2026, 12, 31, 21, 20, 30))


class TestDispatcherDokanPrecheck(unittest.TestCase):
    def test_precheck_fixed_window_for_welfare_dokan(self):
        dispatcher = _load_dispatcher_with_stubs()
        self.assertIn("Dokan", dispatcher._NARROW_WINDOW_TASKS)
        self.assertIn("Dokan", dispatcher.SOFT_DEFER_MINUTES)
        # Dokan needs enough task budget for 20:25 pre-stage + 2 full rounds without premature SIGKILL
        self.assertGreaterEqual(dispatcher.task_timeout_seconds("Dokan"), 100 * 60)

        wcfg = types.SimpleNamespace(
            enable=True,
            patrol_start_time=dt_time(20, 30, 0),
            patrol_end_time=dt_time(21, 0, 0),
            patrol_interval_minutes=5,
        )
        cfg_enabled = types.SimpleNamespace(
            model=types.SimpleNamespace(dokan=types.SimpleNamespace(welfare_dokan_config=wcfg))
        )

        # Before 20:30 -> skip login and jump to today 20:30
        res = dispatcher._precheck_fixed_window_target("Dokan", cfg_enabled, datetime(2026, 12, 29, 14, 0, 0))
        self.assertIsNotNone(res)
        self.assertEqual(res[0], datetime(2026, 12, 29, 20, 30, 0))
        self.assertIn("免切号", res[1])

        # Inside 20:30-21:00 -> allow execution
        self.assertIsNone(
            dispatcher._precheck_fixed_window_target("Dokan", cfg_enabled, datetime(2026, 12, 29, 20, 35, 0))
        )

        # At/after 21:00 -> skip login and jump to tomorrow 20:30
        res_after = dispatcher._precheck_fixed_window_target("Dokan", cfg_enabled, datetime(2026, 12, 29, 21, 0, 0))
        self.assertIsNotNone(res_after)
        self.assertEqual(res_after[0], datetime(2026, 12, 30, 20, 30, 0))
        self.assertIn("免切号", res_after[1])

        # Disabled welfare mode -> precheck does not interfere with legacy Dokan
        cfg_disabled = types.SimpleNamespace(
            model=types.SimpleNamespace(
                dokan=types.SimpleNamespace(welfare_dokan_config=types.SimpleNamespace(enable=False))
            )
        )
        self.assertIsNone(
            dispatcher._precheck_fixed_window_target("Dokan", cfg_disabled, datetime(2026, 12, 29, 14, 0, 0))
        )

    def test_welfare_dokan_hold_preempt_and_stay_online(self):
        dispatcher = _load_dispatcher_with_stubs()
        now_ts = 1_800_000_000.0

        # 1. Hold non-Dokan choice when welfare Dokan is due within 6 minutes
        plan_hold = {
            "ready": [{"pid": "r2", "task": "Delegation", "due": now_ts - 5}],
            "waiting": [{"pid": "r1", "task": "Dokan", "due": now_ts + 180, "welfare_dokan": True}],
        }
        other_choice = (datetime(2026, 12, 29, 20, 17, 0), 5, "acct2", "zone2", "r2", "Delegation")
        self.assertAlmostEqual(dispatcher.welfare_dokan_hold_seconds(now_ts, plan_hold, other_choice), 180.0)

        # Do not hold when choice itself IS the due welfare Dokan
        plan_ready = {
            "ready": [{"pid": "r1", "task": "Dokan", "due": now_ts - 1, "welfare_dokan": True}],
            "waiting": [],
        }
        dokan_choice = (datetime(2026, 12, 29, 20, 20, 0), 5, "acct1", "zone1", "r1", "Dokan")
        self.assertEqual(dispatcher.welfare_dokan_hold_seconds(now_ts, plan_ready, dokan_choice), 0.0)

        # 2. Safe preemption: preempt normal tasks (KekkaiUtilize/Delegation), never sensitive tasks
        self.assertIsNotNone(dispatcher.should_preempt_for_welfare_dokan("r2", "KekkaiUtilize", plan_ready, now_ts))
        self.assertIsNotNone(dispatcher.should_preempt_for_welfare_dokan("r2", "Delegation", plan_ready, now_ts))
        for protected in ("Dokan", "KekkaiActivation", "RichMan", "Hunt", "DemonEncounter"):
            self.assertIsNone(dispatcher.should_preempt_for_welfare_dokan("r2", protected, plan_ready, now_ts))

        # 3. Stay online during patrol window in role_idle (even when another account has an earlier task)
        from tests._helpers import isolated_modules
        import module.role_idle as role_idle
        fake_profiles = types.SimpleNamespace(get=lambda pid: {"account": "acct1" if pid == "r1" else "acct2"})
        with isolated_modules({"module.role_profiles": fake_profiles}):
            plan_patrol = {
                "ready": [],
                "waiting": [
                    {"pid": "r2", "task": "Delegation", "due": now_ts + 60},
                    {"pid": "r1", "task": "Dokan", "due": now_ts + 300, "welfare_dokan": True},
                ],
            }
            self.assertTrue(role_idle.has_upcoming_welfare_dokan(plan_patrol, now_ts, "acct1"))
            self.assertFalse(role_idle.still_idle(plan_patrol, now_ts, "acct1"))
            # Different account should NOT stay online for acct1's Dokan
            self.assertFalse(role_idle.has_upcoming_welfare_dokan(plan_patrol, now_ts, "acct2"))
            # Tomorrow's Dokan (> 45m away) allows normal idle logout
            plan_tomorrow = {
                "ready": [],
                "waiting": [{"pid": "r1", "task": "Dokan", "due": now_ts + 86400, "welfare_dokan": True}],
            }
            self.assertFalse(role_idle.has_upcoming_welfare_dokan(plan_tomorrow, now_ts, "acct1"))
            self.assertTrue(role_idle.still_idle(plan_tomorrow, now_ts, "acct1"))

    def test_own_dokan_info_panel_and_unfinished_battle_prompt(self):
        # Post-creation own-dokan info window (已建立 / 道馆管理 / 阵容配置 / 防守阴阳师)
        info_toks = [
            _tok("总成员数: 25人", 300, 200),
            _tok("已建立", 205, 530),
            _tok("道馆管理", 310, 520),
            _tok("阵容配置", 310, 590),
            _tok("防守阴阳师", 820, 320),
        ]
        self.assertTrue(is_own_dokan_info_panel_by_ocr(info_toks))
        # Confirm-create modal is NOT the post-creation info panel
        modal_toks = [
            _tok("确定消耗70创建道馆?", 640, 250),
            _tok("返回", 516, 434),
            _tok("建立", 823, 434),
        ]
        self.assertFalse(is_own_dokan_info_panel_by_ocr(modal_toks))

        # Unfinished battle resume prompt after force-close -> must click right-side 「是」/「确定」, NEVER 「否」
        resume_yes_no = [
            _tok("您有未完成的战斗，是否继续？", 640, 300),
            _tok("否", 515, 435),
            _tok("是", 760, 435),
        ]
        self.assertTrue(is_unfinished_battle_prompt(resume_yes_no))
        self.assertEqual(find_unfinished_battle_confirm_point(resume_yes_no), (760, 435))

        resume_split = [
            _tok("检测到上次战斗未结束", 640, 280),
            _tok("是否继续", 640, 320),
            _tok("取消", 510, 430),
            _tok("确定", 755, 432),
        ]
        self.assertTrue(is_unfinished_battle_prompt(resume_split))
        self.assertEqual(find_unfinished_battle_confirm_point(resume_split), (755, 432))

        # Routine courtyard/announcement screen must NOT falsely match
        yard_toks = [
            _tok("探索", 640, 320),
            _tok("阴阳寮", 560, 620),
            _tok("确定", 750, 430),
        ]
        self.assertFalse(is_unfinished_battle_prompt(yard_toks))
        # Modal with only left-side 「否」 must return None
        self.assertIsNone(find_unfinished_battle_confirm_point([_tok("否", 515, 435), _tok("取消", 760, 435)]))

    def test_force_close_timing_note_and_record_entry(self):
        done_rep = {"round": 1, "wait_minutes": 10, "finished_on_return": True, "extra_finish_seconds": 0}
        self.assertEqual(format_force_close_timing_note(done_rep), "第1场大退等10分钟重进已打完")
        unfinished_rep = {"round": 1, "wait_minutes": 10, "finished_on_return": False, "extra_finish_seconds": 95}
        self.assertEqual(
            format_force_close_timing_note(unfinished_rep),
            "第1场大退等10分钟重进未打完（续打补清95秒）",
        )
        final_rep = {"round": 2, "mode": "final_round_no_wait"}
        self.assertEqual(format_force_close_timing_note(final_rep), "")
        entry = build_dokan_record_entry(
            now_dt=datetime(2027, 1, 1, 20, 48, 0),
            pid="r000000000000000000000001",
            round_num=1,
            guild_name="测试福利寮",
            bounty_wan=450,
            defense_people=160,
            challenge_cost_wan=50,
            outcome="returned_map",
            shots=[],
            ocr_extracts={},
            force_close_report=unfinished_rep,
        )
        self.assertEqual(entry["force_close"]["finished_on_return"], False)
        self.assertEqual(entry["force_close"]["extra_finish_seconds"], 95)

    def test_post_force_close_same_role_deferral(self):
        now_dt = datetime(2027, 1, 1, 20, 58, 12, 500000)
        # Default wait_minutes=10 -> max(15, 10+5) = 15m -> 21:13:12
        self.assertEqual(
            compute_post_force_close_defer_target(now_dt, datetime(2027, 1, 1, 20, 36, 28), wait_minutes=10),
            datetime(2027, 1, 1, 21, 13, 12),
        )
        # Task due in 4 minutes still inside 15m safety window -> deferred
        self.assertEqual(
            compute_post_force_close_defer_target(now_dt, datetime(2027, 1, 1, 21, 2, 0), wait_minutes=10),
            datetime(2027, 1, 1, 21, 13, 12),
        )
        # Task already scheduled past safety window -> untouched (None)
        self.assertIsNone(
            compute_post_force_close_defer_target(now_dt, datetime(2027, 1, 1, 21, 15, 0), wait_minutes=10)
        )
        # Larger wait_minutes=14 -> buffer scales to 14+5 = 19m -> 21:17:12
        self.assertEqual(
            compute_post_force_close_defer_target(now_dt, datetime(2027, 1, 1, 21, 15, 0), wait_minutes=14),
            datetime(2027, 1, 1, 21, 17, 12),
        )
        # Small wait_minutes=3 -> respects 15m minimum floor
        self.assertEqual(
            compute_post_force_close_defer_target(now_dt, datetime(2027, 1, 1, 21, 10, 0), wait_minutes=3),
            datetime(2027, 1, 1, 21, 13, 12),
        )
        # Batch collection skips Dokan/Restart/Script/GlobalGame, deduplicates, and preserves future tasks
        tasks = [
            ("Dokan", datetime(2027, 1, 1, 20, 25, 0)),
            ("Restart", datetime(2027, 1, 1, 20, 0, 0)),
            ("KekkaiUtilize", datetime(2027, 1, 1, 20, 36, 28)),
            ("KekkaiUtilize", datetime(2027, 1, 1, 20, 36, 28)),
            ("Delegation", datetime(2027, 1, 1, 21, 5, 0)),
            ("KekkaiActivation", datetime(2027, 1, 2, 3, 13, 41)),
        ]
        deferred = collect_same_role_tasks_to_defer_after_force_close(tasks, now_dt, wait_minutes=10)
        self.assertEqual(
            deferred,
            [
                ("KekkaiUtilize", datetime(2027, 1, 1, 20, 36, 28), datetime(2027, 1, 1, 21, 13, 12)),
                ("Delegation", datetime(2027, 1, 1, 21, 5, 0), datetime(2027, 1, 1, 21, 13, 12)),
            ],
        )

    def test_live_20270101_bounty_5537_salvage_fuzzy_backtrack_and_double_wan_cost(self):
        """Replays exact 2027-01-01 R2_target OCR tokens where 553万->5537, 时光荏苒->时光在尊, and 51万->51万万."""
        drawer_tokens = [
            _tok("300万", 1185.5, 119.8, 56, 21, 0.990),
            _tok("咸鱼", 1163.0, 146.0, 44, 24, 0.985),
            _tok("2", 1208.8, 209.0, 18, 22, 0.981),
            _tok("509万", 1186.0, 266.0, 56, 20, 0.988),
            _tok("桃花源", 1163.0, 292.5, 62, 23, 0.991),
            _tok("鑫", 1163.0, 365.5, 42, 55, 0.866),
            _tok("5537", 1185.8, 412.2, 56, 22, 0.860),
            _tok("时光在尊", 1163.5, 439.0, 72, 22, 0.717),
            _tok("鑫", 1162.8, 512.0, 42, 54, 0.985),
            _tok("411万", 1186.0, 558.5, 56, 23, 0.981),
            _tok("车厘子", 1163.5, 585.0, 62, 24, 0.970),
        ]
        cards = parse_right_panel_bounty_cards(drawer_tokens, img_width=1280)
        self.assertEqual(
            [(c.guild_name, c.bounty_wan) for c in cards],
            [("咸鱼", 300), ("桃花源", 509), ("时光在尊", 553), ("车厘子", 411)],
        )
        # Backtrack target recorded on Phase 1 as ("时光", 553) MUST match ("时光在尊", 553)
        matched = match_right_panel_card(cards, "时光", 553)
        self.assertIsNotNone(matched)
        self.assertEqual(matched.bounty_wan, 553)
        self.assertEqual(matched.guild_name, "时光在尊")
        # Unrelated guild name with same bounty must NOT falsely match
        self.assertIsNone(match_right_panel_card(cards, "完全无关寮", 553))

        # Detail card with overlapping background map glyph producing "51万万" must still parse cost=51
        detail_full = [
            _tok("防守人数", 730, 400, 80, 24),
            _tok("99人", 730, 436, 48, 22),
            _tok("防守成功", 730, 480, 80, 24),
            _tok("1次", 730, 514, 36, 22),
            _tok("51万万", 812, 546, 68, 24),
        ]
        masks_zero = [
            _tok("0", 50, 25, 16, 16),
            _tok("0", 150, 25, 16, 16),
            _tok("0", 50, 80, 16, 16),
            _tok("0", 150, 80, 16, 16),
        ]
        info = parse_detail_card(
            detail_full,
            masks_zero,
            [],
            anchor_x=730,
            anchor_y=400,
            full_scale=1.0,
        )
        self.assertEqual(info.defense_people, 99)
        self.assertEqual(info.defense_wins, 1)
        self.assertEqual(info.challenge_cost_wan, 51)
        self.assertTrue(info.all_masks_zero)

    def test_patrol_weekdays_schedule_and_dispatcher_precheck(self):
        # Flexible weekday parsing (CSV, compact digits, Chinese names, daily defaults)
        self.assertEqual(parse_patrol_weekdays("1,3,5"), frozenset({1, 3, 5}))
        self.assertEqual(parse_patrol_weekdays("246"), frozenset({2, 4, 6}))
        self.assertEqual(parse_patrol_weekdays("周一、周三、周五"), frozenset({1, 3, 5}))
        self.assertEqual(parse_patrol_weekdays("周日"), frozenset({7}))
        self.assertEqual(parse_patrol_weekdays(""), frozenset({1, 2, 3, 4, 5, 6, 7}))
        self.assertEqual(format_patrol_weekdays_cn("1,3,5"), "周一、周三、周五")
        self.assertEqual(format_patrol_weekdays_cn("1,2,3,4,5,6,7"), "每天")

        # 2027-01-01 is Friday (isoweekday=5), 2027-01-02 is Saturday (6), 2027-01-04 is Monday (1)
        fri_2030 = datetime(2027, 1, 1, 20, 30, 0)
        # Account A (1,3,5): Friday 20:30 is in window; once completed_today -> jumps straight to Monday 20:25
        nxt_a, in_win_a, reason_a = compute_welfare_patrol_next_run(
            fri_2030, start_hm=(20, 25), end_hm=(21, 20), interval_min=2, allowed_weekdays="1,3,5"
        )
        self.assertTrue(in_win_a)
        self.assertEqual(reason_a, "next_patrol")
        done_a, in_done_a, done_reason_a = compute_welfare_patrol_next_run(
            fri_2030,
            start_hm=(20, 25),
            end_hm=(21, 20),
            completed_today=True,
            allowed_weekdays="1,3,5",
        )
        self.assertFalse(in_done_a)
        self.assertEqual(done_reason_a, "completed_today")
        self.assertEqual(done_a, datetime(2027, 1, 4, 20, 25, 0))
        self.assertEqual(format_next_patrol_day_label(fri_2030, done_a), "01-04 20:25（周一）")

        # Account B (2,4,6): Friday 20:30 is skipped -> jumps directly to Saturday 20:25
        nxt_b, in_win_b, reason_b = compute_welfare_patrol_next_run(
            fri_2030, start_hm=(20, 25), end_hm=(21, 20), allowed_weekdays="2,4,6"
        )
        self.assertFalse(in_win_b)
        self.assertEqual(reason_b, "weekday_skipped")
        self.assertEqual(nxt_b, datetime(2027, 1, 2, 20, 25, 0))
        self.assertEqual(format_next_patrol_day_label(fri_2030, nxt_b), "明日 20:25")

        # Dispatcher precheck skips disallowed weekday with zero account switch AND
        # _is_welfare_dokan_task suppresses hold/preempt on non-allowed weekdays
        rd = _load_dispatcher_with_stubs()

        wcfg_246 = types.SimpleNamespace(
            enable=True,
            patrol_weekdays="2,4,6",
            patrol_start_time=dt_time(20, 25, 0),
            patrol_end_time=dt_time(21, 20, 0),
            patrol_interval_minutes=2,
            daily_max_rounds=2,
        )
        cfg_246 = types.SimpleNamespace(
            model=types.SimpleNamespace(
                dokan=types.SimpleNamespace(
                    welfare_dokan_config=wcfg_246,
                    attack_count_config=types.SimpleNamespace(attack_date="2027-01-01", remain_attack_count=2),
                )
            )
        )
        pre = rd._precheck_fixed_window_target("Dokan", cfg_246, fri_2030)
        self.assertIsNotNone(pre)
        self.assertEqual(pre[0], datetime(2027, 1, 2, 20, 25, 0))
        self.assertIn("不在福利寮道馆计划日", pre[1])
        self.assertIn("免切号", pre[1])
        self.assertFalse(rd._is_welfare_dokan_task(cfg_246, "Dokan", due_dt=fri_2030))
        self.assertTrue(rd._is_welfare_dokan_task(cfg_246, "Dokan", due_dt=datetime(2027, 1, 2, 20, 25, 0)))


if __name__ == "__main__":
    unittest.main()
