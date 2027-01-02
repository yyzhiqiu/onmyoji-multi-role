"""Pure-Python unit tests for weekly share ledger, AreaBoss/Secret inline share, and Secret planner."""
from __future__ import annotations

from datetime import datetime
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from module import role_store, weekly_share
from tasks.Secret import planner as secret_planner


def _load_with_stubs(module_name: str, rel_path: str, stubs: dict):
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
    def __init__(self, limit: float, max_calls: int = 5):
        self.limit = limit
        self.max_calls = max_calls
        self.calls = 0

    def start(self):
        return self

    def reached(self):
        self.calls += 1
        return self.calls > self.max_calls


def _base_stubs():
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
    exc_mod.GameStuckError = type("GameStuckError", (Exception,), {})
    exc_mod.CRITICAL_TASK_EXCEPTIONS = (exc_mod.TaskEnd,)

    timer_mod = types.ModuleType("module.base.timer")
    timer_mod.Timer = _FakeTimer

    ocr_mod = types.ModuleType("module.atom.ocr")
    ocr_mod.RuleOcr = object

    img_mod = types.ModuleType("module.atom.image")
    img_mod.RuleImage = object

    click_mod = types.ModuleType("module.atom.click")
    click_mod.RuleClick = object

    swipe_mod = types.ModuleType("module.atom.swipe")
    swipe_mod.RuleSwipe = object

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
        "page_shikigami_records",
    ):
        setattr(page_mod, attr, attr)
    page_mod.random_click = lambda **kw: "random_click"

    wt_assets_mod = types.ModuleType("tasks.WeeklyTrifles.assets")
    wt_assets_cls = type(
        "WeeklyTriflesAssets",
        (),
        {
            "I_WT_DAY_BATTLE": "I_WT_DAY_BATTLE",
            "I_WT_NO_DAY": "I_WT_NO_DAY",
            "I_WT_SHARE_AB": "I_WT_SHARE_AB",
            "I_WT_AB_JADE": "I_WT_AB_JADE",
            "I_WT_AB_WEIBO": "I_WT_AB_WEIBO",
            "I_WT_AB_WECHAT": "I_WT_AB_WECHAT",
            "C_WT_AB_CLICK": "C_WT_AB_CLICK",
            "I_WT_ENTER_SE": "I_WT_ENTER_SE",
            "I_WT_SE_SHARE": "I_WT_SE_SHARE",
            "I_WT_SE_WEIBO": "I_WT_SE_WEIBO",
            "I_WT_SE_WECHAT": "I_WT_SE_WECHAT",
            "I_WT_SE_JADE": "I_WT_SE_JADE",
            "I_WT_SE_RANK": "I_WT_SE_RANK",
            "I_WT_QR_CODE": "I_WT_QR_CODE",
            "C_WT_WECHAT": "C_WT_WECHAT",
        },
    )
    wt_assets_mod.WeeklyTriflesAssets = wt_assets_cls

    return {
        "cv2": cv2_mod,
        "numpy": np_mod,
        "module.logger": logger_mod,
        "module.exception": exc_mod,
        "module.base.timer": timer_mod,
        "module.atom.ocr": ocr_mod,
        "module.atom.image": img_mod,
        "module.atom.click": click_mod,
        "module.atom.swipe": swipe_mod,
        "tasks.GameUi.game_ui": game_ui_mod,
        "tasks.GameUi.page": page_mod,
        "tasks.WeeklyTrifles.assets": wt_assets_mod,
    }


class TestWeeklyShareLedger(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_d = role_store.D
        role_store.D = Path(self._tmp.name)
        role_store.reset_db_init_cache()

    def tearDown(self):
        role_store.D = self._orig_d
        role_store.reset_db_init_cache()
        self._tmp.cleanup()

    def test_iso_week_boundary_resets_on_monday_midnight_shanghai(self):
        sun_late = datetime(2027, 1, 3, 23, 59, 59)
        mon_start = datetime(2027, 1, 4, 0, 0, 0)
        self.assertEqual(weekly_share.weekly_share_week_key(sun_late), "2026-W53")
        self.assertEqual(weekly_share.weekly_share_week_key(mon_start), "2027-W01")

        self.assertFalse(weekly_share.has_shared_this_week("role_a", "area_boss", now_dt=sun_late))
        self.assertTrue(weekly_share.mark_shared_this_week("role_a", "area_boss", now_dt=sun_late))
        self.assertTrue(weekly_share.has_shared_this_week("role_a", "area_boss", now_dt=sun_late))
        # Different role or kind stays independent
        self.assertFalse(weekly_share.has_shared_this_week("role_b", "area_boss", now_dt=sun_late))
        self.assertFalse(weekly_share.has_shared_this_week("role_a", "secret", now_dt=sun_late))
        # New ISO week resets cleanly on Monday 00:00
        self.assertFalse(weekly_share.has_shared_this_week("role_a", "area_boss", now_dt=mon_start))

    def test_invalid_kind_or_empty_pid_is_safe_noop(self):
        self.assertEqual(weekly_share.weekly_share_meta_key("", "area_boss"), "")
        self.assertEqual(weekly_share.weekly_share_meta_key("role_a", "invalid"), "")
        self.assertFalse(weekly_share.has_shared_this_week("", "area_boss"))
        self.assertFalse(weekly_share.mark_shared_this_week("", "area_boss"))


class TestSecretPlannerParsers(unittest.TestCase):
    def test_parse_secret_total_time_cleared_rejects_empty_and_uncleared(self):
        self.assertFalse(secret_planner.parse_secret_total_time_cleared(""))
        self.assertFalse(secret_planner.parse_secret_total_time_cleared("   "))
        self.assertFalse(secret_planner.parse_secret_total_time_cleared("总耗时尚未通"))
        self.assertFalse(secret_planner.parse_secret_total_time_cleared("总耗时 尚未通关"))
        self.assertFalse(secret_planner.parse_secret_total_time_cleared("未通关"))
        self.assertFalse(secret_planner.parse_secret_total_time_cleared("总耗时"))
        self.assertTrue(secret_planner.parse_secret_total_time_cleared("总耗时04：22"))
        self.assertTrue(secret_planner.parse_secret_total_time_cleared("总耗时 11:13"))

    def test_extract_secret_unpassed_layer_matches_only_unpassed_not_locked(self):
        # Real OCR geometry from 1280x720 uncleared Secret Zone
        tokens = [
            {"text": "妖刀·壹式", "left": 216, "top": 153, "right": 340, "bottom": 178},
            {"text": "00:45", "left": 440, "top": 188, "right": 526, "bottom": 218},
            {"text": "妖刀·贰式", "left": 211, "top": 287, "right": 340, "bottom": 314},
            {"text": "未通关", "left": 442, "top": 328, "right": 515, "bottom": 354},
            {"text": "妖刀·叁式", "left": 214, "top": 422, "right": 340, "bottom": 447},
            {"text": "未解锁", "left": 441, "top": 463, "right": 517, "bottom": 490},
            {"text": "妖刀·肆式", "left": 215, "top": 560, "right": 340, "bottom": 582},
            {"text": "未解锁", "left": 442, "top": 598, "right": 517, "bottom": 625},
        ]
        hit = secret_planner.extract_secret_unpassed_layer(tokens)
        self.assertIsNotNone(hit)
        layer, bbox = hit
        self.assertEqual(layer, 2)
        self.assertEqual(bbox, (442, 328, 73, 26))

        # Locked-only list must return None
        locked_only = [
            {"text": "妖刀·叁式", "left": 214, "top": 422, "right": 340, "bottom": 447},
            {"text": "未解锁", "left": 441, "top": 463, "right": 517, "bottom": 490},
        ]
        self.assertIsNone(secret_planner.extract_secret_unpassed_layer(locked_only))

    def test_extract_secret_unpassed_layer_handles_layer_10(self):
        tokens = [
            {"text": "妖刀·玖式", "left": 213, "top": 377, "right": 340, "bottom": 400},
            {"text": "00:38", "left": 471, "top": 415, "right": 525, "bottom": 436},
            {"text": "妖刀·拾式", "left": 217, "top": 512, "right": 341, "bottom": 536},
            {"text": "未通关", "left": 442, "top": 548, "right": 518, "bottom": 574},
        ]
        hit = secret_planner.extract_secret_unpassed_layer(tokens)
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], 10)

    def test_next_monday_secret_target(self):
        sat = datetime(2027, 1, 2, 18, 30, 0)
        self.assertEqual(secret_planner.next_monday_secret_target(sat), datetime(2027, 1, 4, 10, 0, 0))
        mon = datetime(2027, 1, 4, 10, 15, 0)
        self.assertEqual(secret_planner.next_monday_secret_target(mon), datetime(2027, 1, 11, 10, 0, 0))

    def test_should_share_secret_gate(self):
        self.assertTrue(secret_planner.should_share_secret(cleared_all=True, already_shared_this_week=False))
        self.assertFalse(secret_planner.should_share_secret(cleared_all=False, already_shared_this_week=False))
        self.assertFalse(secret_planner.should_share_secret(cleared_all=True, already_shared_this_week=True))


class TestInlineShareActions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_d = role_store.D
        role_store.D = Path(self._tmp.name)
        role_store.reset_db_init_cache()

    def tearDown(self):
        role_store.D = self._orig_d
        role_store.reset_db_init_cache()
        self._tmp.cleanup()

    def _load_share_actions(self):
        return _load_with_stubs("wt_share_actions_test", "tasks/WeeklyTrifles/share_actions.py", _base_stubs())

    def _make_stub_task(self, pid: str = "r_test_01"):
        t = types.SimpleNamespace()
        t.config = types.SimpleNamespace(config_name=pid)
        for name in (
            "I_UI_BACK_RED", "I_UI_BACK_BLUE", "I_UI_BACK_YELLOW", "I_CHECK_EXPLORATION", "I_SE_FIRE",
        ):
            setattr(t, name, name)
        t.visited = []
        t.clicks = []
        t.goto_page = lambda p: t.visited.append(p)
        t.screenshot = lambda: None
        t.wait_until_stable = lambda *a, **k: None
        t.ui_reward_appear_click = lambda: False
        t.appear = lambda a: False
        t.appear_then_click = lambda a, *args, **kw: False
        t.click = lambda a, **kw: False
        return t

    def test_area_boss_inline_shares_once_per_week_and_skips_second_call(self):
        mod = self._load_share_actions()
        t = self._make_stub_task("r_ab_role")
        state = {"step": 0, "jade": True, "bar": False}

        def appear(a):
            if a == "I_WT_AB_WEIBO":
                return state["bar"]
            if a == "I_WT_AB_JADE":
                return state["jade"]
            if a == "I_WT_DAY_BATTLE":
                return state["step"] >= 3
            return False

        def appear_then_click(a, *args, **kw):
            t.clicks.append(a)
            if a == "I_WT_DAY_BATTLE" and state["step"] == 0:
                state["step"] = 1
                return True
            if a == "I_WT_SHARE_AB" and state["step"] == 1:
                state["step"] = 2
                state["bar"] = True
                return True
            if a == "I_WT_AB_WEIBO" and state["step"] == 2:
                state["jade"] = False
                state["step"] = 3
                return True
            return False

        t.appear = appear
        t.appear_then_click = appear_then_click

        with patch("time.sleep"):
            claimed, status = mod.share_area_boss_inline(t, force_goto=False)
        self.assertTrue(claimed)
        self.assertEqual(status, "地鬼已领")
        self.assertTrue(weekly_share.has_shared_this_week("r_ab_role", "area_boss"))

        # Second call in same ISO week skips immediately with ZERO clicks and ZERO navigation!
        t.clicks.clear()
        t.visited.clear()
        claimed2, status2 = mod.share_area_boss_inline(t, force_goto=True)
        self.assertFalse(claimed2)
        self.assertEqual(status2, "地鬼本周已分享(跳过)")
        self.assertEqual(t.clicks, [])
        self.assertEqual(t.visited, [])

    def test_secret_inline_prefers_weibo_waits_bar_return_and_dedups(self):
        mod = self._load_share_actions()
        t = self._make_stub_task("r_se_role")
        # Simulate real Onmyoji Secret Weibo share:
        # frame 0: inside Secret with I_WT_SE_SHARE
        # frame 1: after clicking I_WT_SE_SHARE -> popup shows I_WT_SE_WEIBO + I_WT_SE_JADE
        # frame 2: click I_WT_SE_WEIBO -> poster capture hides BOTH bar & jade
        # frame 3: bar returns (I_WT_SE_WEIBO=True), jade is GONE (I_WT_SE_JADE=False)!
        state = {"popup": False, "capturing": False, "jade": True, "clicks": []}

        def appear(a):
            if a == "I_WT_SE_SHARE":
                return not state["popup"]
            if a == "I_WT_SE_WEIBO":
                return state["popup"] and not state["capturing"]
            if a == "I_WT_SE_JADE":
                return state["popup"] and not state["capturing"] and state["jade"]
            return False

        def appear_then_click(a, *args, **kw):
            state["clicks"].append(a)
            if a == "I_WT_SE_SHARE":
                state["popup"] = True
                return True
            if a == "I_WT_SE_WEIBO":
                state["capturing"] = True
                state["jade"] = False
                return True
            return False

        shot_count = {"n": 0}
        def screenshot():
            shot_count["n"] += 1
            if state["capturing"] and shot_count["n"] >= 6:
                state["capturing"] = False

        t.appear = appear
        t.appear_then_click = appear_then_click
        t.screenshot = screenshot

        with patch("time.sleep"):
            claimed, status = mod.share_secret_inline(t, already_inside=True, exit_to_main=True)
        self.assertTrue(claimed)
        self.assertEqual(status, "秘闻已领")
        self.assertIn("I_WT_SE_WEIBO", state["clicks"])
        self.assertTrue(weekly_share.has_shared_this_week("r_se_role", "secret"))

        # Subsequent WeeklyTrifles call skips completely without entering page_secret_zones!
        t.visited.clear()
        claimed2, status2 = mod.share_secret_inline(t, already_inside=False, exit_to_main=True)
        self.assertFalse(claimed2)
        self.assertEqual(status2, "秘闻本周已分享(跳过)")
        self.assertEqual(t.visited, [])

    def test_secret_inline_does_not_share_or_mark_when_not_cleared(self):
        mod = self._load_share_actions()
        t = self._make_stub_task("r_se_uncleared")
        t.appear = lambda a: a == "I_WT_SE_RANK"  # rank visible, NO share button!

        with patch("time.sleep"):
            claimed, status = mod.share_secret_inline(t, already_inside=True, exit_to_main=True)
        self.assertFalse(claimed)
        self.assertEqual(status, "秘闻未打")
        self.assertFalse(weekly_share.has_shared_this_week("r_se_uncleared", "secret"))


class TestSecretScriptTaskFlow(unittest.TestCase):
    def _load_secret_task(self):
        stubs = _base_stubs()
        sec_cfg = types.ModuleType("tasks.Secret.config")
        sec_cfg.SecretConfig = object
        sec_cfg.Secret = object
        stubs["tasks.Secret.config"] = sec_cfg

        sec_assets = types.ModuleType("tasks.Secret.assets")
        sec_assets.SecretAssets = type(
            "SecretAssets",
            (),
            {
                "I_SE_ENTER": "I_SE_ENTER",
                "I_SE_FIRE": "I_SE_FIRE",
                "I_SE_PLACEMENT": "I_SE_PLACEMENT",
                "I_SE_FINISHED_1": "I_SE_FINISHED_1",
                "I_SE_BATTLE_WIN": "I_SE_BATTLE_WIN",
                "O_SE_TOTAL_TIME": types.SimpleNamespace(ocr_single=lambda img: ""),
                "O_SE_NO_PASS": types.SimpleNamespace(ocr=lambda img: (0, 0, 0, 0)),
                "O_SE_JADE": types.SimpleNamespace(roi=[0, 0, 10, 10], ocr=lambda img: 0),
                "O_SE_GOLD": types.SimpleNamespace(ocr=lambda img: 0),
                "C_SE_CLICK_LAYER": types.SimpleNamespace(roi_front=(0, 0, 10, 10)),
                "S_SE_DOWN_SEIPE": "S_SE_DOWN_SEIPE",
            },
        )
        stubs["tasks.Secret.assets"] = sec_assets

        gb_mod = types.ModuleType("tasks.Component.GeneralBattle.general_battle")
        gb_mod.GeneralBattle = type("GeneralBattle", (), {})
        stubs["tasks.Component.GeneralBattle.general_battle"] = gb_mod

        gbc_mod = types.ModuleType("tasks.Component.GeneralBattle.config_general_battle")
        gbc_mod.GeneralBattleConfig = object
        stubs["tasks.Component.GeneralBattle.config_general_battle"] = gbc_mod

        ss_mod = types.ModuleType("tasks.Component.SwitchSoul.switch_soul")
        ss_mod.SwitchSoul = type("SwitchSoul", (), {})
        stubs["tasks.Component.SwitchSoul.switch_soul"] = ss_mod

        buff_mod = types.ModuleType("tasks.Component.GeneralBuff.config_buff")
        buff_mod.BuffClass = types.SimpleNamespace(
            GOLD_50="GOLD_50", GOLD_100="GOLD_100",
            GOLD_50_CLOSE="GOLD_50_CLOSE", GOLD_100_CLOSE="GOLD_100_CLOSE",
        )
        stubs["tasks.Component.GeneralBuff.config_buff"] = buff_mod

        return _load_with_stubs("secret_task_test", "tasks/Secret/script_task.py", stubs)

    def _make_secret_task(self, mod, *, layer_9=True, layer_10=True):
        t = mod.ScriptTask.__new__(mod.ScriptTask)
        sc = types.SimpleNamespace(
            secret_gold_50=False,
            secret_gold_100=False,
            layer_9=layer_9,
            layer_10=layer_10,
        )
        gb = types.SimpleNamespace(lock_team_enable=False)
        sw = types.SimpleNamespace(enable=False, enable_switch_by_name=False)
        secret_obj = types.SimpleNamespace(secret_config=sc, general_battle=gb, switch_soul=sw)
        t.config = types.SimpleNamespace(
            config_name="r_sec_test",
            secret=secret_obj,
            model=types.SimpleNamespace(secret=secret_obj),
        )
        t.device = types.SimpleNamespace(image=None)
        t.I_UI_BACK_BLUE = "I_UI_BACK_BLUE"
        t.I_UI_BACK_YELLOW = "I_UI_BACK_YELLOW"
        t.I_CHAT_CLOSE_BUTTON = "I_CHAT_CLOSE_BUTTON"
        t.visited = []
        t.next_run_calls = []
        t.share_calls = []
        t.check_time = lambda: None
        t.goto_page = lambda p: t.visited.append(p)
        t.screenshot = lambda: None
        t.ui_click = lambda *a, **k: True
        t.set_next_run = lambda **kw: t.next_run_calls.append(kw)
        t._enter_secret_zone = lambda timeout=25.0: True
        t._wait_return_secret_screen = lambda timeout=18.0: True
        t._is_secret_fully_cleared = lambda: False
        t.appear = lambda a: a == "I_SE_FIRE"
        t.click_battle = lambda: True
        t._try_weekly_share_secret = lambda *, cleared_all: (
            t.share_calls.append(cleared_all) or ("秘闻每周分享已领" if cleared_all else "")
        )
        return t

    def test_secret_shares_when_layer_10_cleared(self):
        mod = self._load_secret_task()
        t = self._make_secret_task(mod, layer_9=True, layer_10=True)
        layers = iter([9, 10])
        t.find_battle = lambda: next(layers, None)
        t.run_general_battle = lambda cfg, buff=None: True

        with self.assertRaises(Exception) as ctx:
            t.run()
        self.assertEqual(type(ctx.exception).__name__, "TaskEnd")
        self.assertEqual(t.share_calls, [True])
        self.assertIn("秘闻已通关", t.result_message)
        self.assertIn("秘闻每周分享已领", t.result_message)

    def test_secret_does_NOT_share_when_battle_fails_midway(self):
        mod = self._load_secret_task()
        t = self._make_secret_task(mod, layer_9=True, layer_10=True)
        layers = iter([8, 9])
        t.find_battle = lambda: next(layers, None)
        results = iter([True, False])
        t.run_general_battle = lambda cfg, buff=None: next(results)

        with self.assertRaises(Exception) as ctx:
            t.run()
        self.assertEqual(type(ctx.exception).__name__, "TaskEnd")
        # Not cleared -> MUST NOT call weekly share!
        self.assertEqual(t.share_calls, [])
        self.assertIn("秘闻未通关", t.result_message)
        self.assertNotIn("分享已领", t.result_message)

    def test_secret_does_NOT_share_when_layer_9_disabled(self):
        mod = self._load_secret_task()
        t = self._make_secret_task(mod, layer_9=False, layer_10=False)
        t.find_battle = lambda: 9
        t.run_general_battle = lambda cfg, buff=None: (_ for _ in ()).throw(AssertionError("should stop before 9"))

        with self.assertRaises(Exception) as ctx:
            t.run()
        self.assertEqual(type(ctx.exception).__name__, "TaskEnd")
        self.assertEqual(t.share_calls, [])
        self.assertIn("9 层前停止", t.result_message)

    def test_secret_battle_wait_restores_battle_status_marker_after_prepare_click(self):
        mod = self._load_secret_task()
        t = self._make_secret_task(mod)
        detect_rec = set()
        t.device = types.SimpleNamespace(
            detect_record=detect_rec,
            stuck_record_add=lambda key: detect_rec.add(key),
            stuck_record_clear=lambda: detect_rec.clear(),
            click_record_clear=lambda: None,
        )
        t.I_PREPARE_HIGHLIGHT = "I_PREPARE_HIGHLIGHT"
        t.I_WIN = "I_WIN"
        t.I_REWARD = "I_REWARD"
        t.I_FALSE = "I_FALSE"
        t.ui_click_until_disappear = lambda *a, **k: True

        step = {"n": 0, "had_marker_on_shot2": False}
        def screenshot():
            step["n"] += 1
            if step["n"] == 2:
                step["had_marker_on_shot2"] = "BATTLE_STATUS_S" in detect_rec

        def appear_then_click(btn, interval=0):
            if btn == "I_PREPARE_HIGHLIGHT" and step["n"] == 1:
                # Simulate device.handle_control_check clearing detect_record on click!
                detect_rec.clear()
                return True
            return False

        t.screenshot = screenshot
        t.appear_then_click = appear_then_click
        t.appear = lambda btn: btn == "I_SE_BATTLE_WIN" and step["n"] >= 2

        self.assertTrue(t.battle_wait(False))
        self.assertTrue(step["had_marker_on_shot2"])

    def test_area_boss_inline_share_only_runs_when_completed_positive(self):
        stubs = _base_stubs()
        for mod_name, attr in (
            ("tasks.base_task", ("BaseTask",)),
            ("tasks.Component.GeneralBattle.general_battle", ("GeneralBattle",)),
            ("tasks.Component.GeneralBattle.battle", ("Battle",)),
            ("tasks.Component.SwitchSoul.switch_soul", ("SwitchSoul",)),
            ("tasks.AreaBoss.assets", ("AreaBossAssets",)),
        ):
            m = types.ModuleType(mod_name)
            for a in attr:
                setattr(m, a, type(a, (), {}))
            stubs[mod_name] = m
        bw = types.ModuleType("tasks.Component.GeneralBattle.battle_wait")
        bw.battle_wait_strategy = lambda **kw: None
        bw.battle_wait_options = lambda **kw: None
        stubs["tasks.Component.GeneralBattle.battle_wait"] = bw
        ab_cfg = types.ModuleType("tasks.AreaBoss.config_boss")
        ab_cfg.AreaBossFloor = types.SimpleNamespace(NORMAL_LV1="普通-1级", ONE="1", TEN="10", NORMAL_LV60="60")
        stubs["tasks.AreaBoss.config_boss"] = ab_cfg

        ab_mod = _load_with_stubs("area_boss_inline_test", "tasks/AreaBoss/script_task.py", stubs)
        t = ab_mod.ScriptTask.__new__(ab_mod.ScriptTask)
        t.config = types.SimpleNamespace(
            config_name="r_ab_test",
            area_boss=types.SimpleNamespace(
                general_battle=types.SimpleNamespace(lock_team_enable=False),
                boss=types.SimpleNamespace(
                    boss_reward=False,
                    reward_floor=types.SimpleNamespace(value="普通-1级"),
                ),
                switch_soul=types.SimpleNamespace(enable=False, enable_switch_by_name=False),
            ),
        )
        for attr in ("I_BATTLE_1", "I_BATTLE_2", "I_BATTLE_3"):
            setattr(t, attr, attr)
        t.goto_page = lambda p: None
        t._get_dynamic_boss_count = lambda: 1
        t.set_next_run = lambda **kw: None

        # Case 1: completed == 0 -> MUST NOT call _try_weekly_share_area_boss
        share_called = []
        t.boss_fight = lambda b: False
        t._try_weekly_share_area_boss = lambda: share_called.append(True) or "地鬼每周分享已领"
        with self.assertRaises(Exception) as ctx0:
            t.run()
        self.assertEqual(type(ctx0.exception).__name__, "TaskEnd")
        self.assertEqual(share_called, [])
        self.assertNotIn("地鬼每周分享已领", t.result_message)

        # Case 2: completed == 1 -> calls _try_weekly_share_area_boss and appends note
        t.boss_fight = lambda b: True
        with self.assertRaises(Exception) as ctx1:
            t.run()
        self.assertEqual(type(ctx1.exception).__name__, "TaskEnd")
        self.assertEqual(share_called, [True])
        self.assertIn("地鬼每周分享已领", t.result_message)


if __name__ == "__main__":
    unittest.main()
