import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_with_logger_stub(mod_name: str, rel_path: str, extra_stubs: dict | None = None):
    logger_mod = types.ModuleType("module.logger")
    logger_mod.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    stubs = {"module.logger": logger_mod}
    if extra_stubs:
        stubs.update(extra_stubs)
    saved = {}
    for k, v in stubs.items():
        saved[k] = sys.modules.get(k)
        sys.modules[k] = v
    try:
        spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, orig in saved.items():
            if orig is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = orig


class _FakeChannelGrid:
    """Minimal numpy-like 3D array stub so BattleStuckGuard tests work without numpy."""

    def __init__(self, fill_value: float, shape=(720, 1280, 3)):
        self.fill_value = float(fill_value)
        self.shape = shape

    def __getitem__(self, item):
        if isinstance(item, tuple) and len(item) == 2:
            return _FakeChannelGrid(self.fill_value, (36, 64, 3))
        if isinstance(item, tuple) and len(item) == 3:
            return _FakeChannelGrid(self.fill_value, (36, 64, 3))
        return self

    def astype(self, _dtype):
        return self

    def mean(self, axis=None):
        if axis == 2:
            return _FakeGrayThumb(self.fill_value, (36, 64))
        return self.fill_value


class _FakeGrayThumb:
    def __init__(self, fill_value: float, shape=(36, 64)):
        self.fill_value = float(fill_value)
        self.shape = shape

    def __sub__(self, other):
        return _FakeGrayThumb(self.fill_value - other.fill_value, self.shape)

    def __abs__(self):
        return _FakeGrayThumb(abs(self.fill_value), self.shape)

    def mean(self):
        return self.fill_value


class _FakeDevice:
    def __init__(self):
        self.detect_record = set()
        self.clear_count = 0
        self.image = None

    def stuck_record_add(self, marker):
        self.detect_record.add(str(marker))

    def stuck_record_clear(self):
        self.detect_record = set()
        self.clear_count += 1


class TestBattleStuckGuard(unittest.TestCase):
    def test_restores_battle_status_marker_after_prepare_click_clears_record(self):
        mod = _load_with_logger_stub(
            "tasks.Component.GeneralBattle.battle_stuck_guard",
            "tasks/Component/GeneralBattle/battle_stuck_guard.py",
        )
        dev = _FakeDevice()
        guard = mod.BattleStuckGuard(max_extensions=3)
        guard.arm(dev, now=100.0)
        self.assertIn("BATTLE_STATUS_S", dev.detect_record)

        # Emulate handle_control_check() wiping detect_record after clicking I_PREPARE_HIGHLIGHT
        dev.stuck_record_clear()
        self.assertEqual(dev.detect_record, set())

        guard.keep_alive(dev, now=101.0)
        self.assertIn("BATTLE_STATUS_S", dev.detect_record)

    def test_extends_only_when_frames_progress_and_respects_cap(self):
        mod = _load_with_logger_stub(
            "tasks.Component.GeneralBattle.battle_stuck_guard",
            "tasks/Component/GeneralBattle/battle_stuck_guard.py",
        )
        dev = _FakeDevice()
        guard = mod.BattleStuckGuard(
            sample_interval=30.0,
            extend_interval=100.0,
            min_mad=2.5,
            max_extensions=2,
        )
        guard.arm(dev, now=0.0)

        # Frozen frames (identical intensity 50 -> 50 -> 50) must NOT extend!
        dev.image = _FakeChannelGrid(50.0)
        self.assertFalse(guard.keep_alive(dev, now=35.0))
        self.assertFalse(guard.keep_alive(dev, now=70.0))
        self.assertFalse(guard.keep_alive(dev, now=120.0))
        self.assertEqual(guard.extensions_used, 0)
        self.assertEqual(dev.clear_count, 0)

        # Active battle frame change (50 -> 80, MAD=30 >= 2.5) grants 1st extension!
        dev.image = _FakeChannelGrid(80.0)
        self.assertTrue(guard.keep_alive(dev, now=160.0))
        self.assertEqual(guard.extensions_used, 1)
        self.assertEqual(dev.clear_count, 1)
        self.assertIn("BATTLE_STATUS_S", dev.detect_record)

        # Second change grants 2nd extension, then cap=2 stops further extensions
        dev.image = _FakeChannelGrid(110.0)
        self.assertTrue(guard.keep_alive(dev, now=270.0))
        self.assertEqual(guard.extensions_used, 2)

        dev.image = _FakeChannelGrid(140.0)
        self.assertFalse(guard.keep_alive(dev, now=400.0))
        self.assertEqual(guard.extensions_used, 2)

    def test_all_five_battle_wait_tasks_wire_battle_stuck_guard(self):
        for rel in (
            "tasks/GoldYoukai/script_task.py",
            "tasks/ExperienceYoukai/script_task.py",
            "tasks/Tako/script_task.py",
            "tasks/DemonEncounter/script_task.py",
        ):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("BattleStuckGuard", src, f"Missing BattleStuckGuard in {rel}")
        hunt_src = (ROOT / "tasks/Hunt/script_task.py").read_text(encoding="utf-8")
        self.assertIn("BATTLE_STATUS_S", hunt_src)
        self.assertIn("detect_record", hunt_src)


class TestDelegationSettlementFix(unittest.TestCase):
    def test_delegation_assets_relax_rewards_get_threshold_for_shunli_dacheng(self):
        src = (ROOT / "tasks" / "Delegation" / "assets.py").read_text(encoding="utf-8")
        self.assertIn("I_REWARDS_GET = RuleImage(roi_front=(444,78,100,100), roi_back=(434,68,120,120), threshold=0.72", src)
        self.assertIn("I_REWARDS_FALSE = RuleImage(roi_front=(430,72,100,100), roi_back=(420,62,120,120), threshold=0.72", src)

    def test_settlement_continue_point_detects_dark_continue_overlay_and_rejects_done_screen(self):
        class _FakePanel:
            size = 100

            def __init__(self, med):
                self._med = med

            def max(self, axis=None):
                return self._med

        class _FakeImage:
            shape = (720, 1280, 3)

            def __init__(self, med):
                self._med = med

            def __getitem__(self, _idx):
                return _FakePanel(self._med)

        fake_np = types.ModuleType("numpy")
        fake_np.median = lambda x: x
        fake_np.ascontiguousarray = lambda x: x

        fake_ocr_word = types.SimpleNamespace(
            ocr_text="点击屏幕继续",
            score=0.99,
            box=[[86.0, 14.0], [275.0, 14.0], [275.0, 62.0], [87.0, 62.0]],
        )
        fake_models = types.ModuleType("module.ocr.models")
        fake_models.get_ocr_model = lambda: types.SimpleNamespace(
            detect_and_ocr=lambda _crop: [fake_ocr_word]
        )

        fake_assets = types.ModuleType("tasks.Delegation.assets")
        fake_assets.DelegationAssets = types.SimpleNamespace(
            I_REWARDS_DONE="I_REWARDS_DONE",
            I_D_BACK="I_D_BACK",
            I_REWARDS_CHAT="I_REWARDS_CHAT",
        )

        mod = _load_with_logger_stub(
            "tasks.Delegation.reward_screen",
            "tasks/Delegation/reward_screen.py",
            extra_stubs={
                "numpy": fake_np,
                "module.ocr.models": fake_models,
                "tasks.Delegation.assets": fake_assets,
            },
        )

        # Dark overlay without I_REWARDS_DONE -> returns center of 点击屏幕继续
        with patch.dict(sys.modules, {"module.ocr.models": fake_models}):
            task_ok = types.SimpleNamespace(
                device=types.SimpleNamespace(image=_FakeImage(40)),
                appear=lambda _target: False,
            )
            pt = mod.settlement_continue_point(task_ok)
            self.assertEqual(pt, (640, 693))

            # Bright screen (no dark overlay) -> returns None
            task_bright = types.SimpleNamespace(
                device=types.SimpleNamespace(image=_FakeImage(180)),
                appear=lambda _target: False,
            )
            self.assertIsNone(mod.settlement_continue_point(task_bright))

            # Detail screen where I_REWARDS_DONE is visible -> returns None (safety lock!)
            task_done = types.SimpleNamespace(
                device=types.SimpleNamespace(image=_FakeImage(40)),
                appear=lambda target: target == "I_REWARDS_DONE",
            )
            self.assertIsNone(mod.settlement_continue_point(task_done))


class TestDemonEncounterQuizAndSettlement(unittest.TestCase):
    def test_all_five_dec_2026_production_questions_answered_accurately(self):
        mod = _load_with_logger_stub(
            "tasks.DemonEncounter.data.answer",
            "tasks/DemonEncounter/data/answer.py",
        )
        mod.Answer._loaded_sig = None
        mod.Answer.question_cache.clear()
        ans = mod.Answer()

        cases = [
            ("购买永久勾玉卡需要多少勾玉？", ["999", "666", "520"], 2),
            ("根据御魂描述，以下哪种御魂的4件套效果触发方式与其他选项不同？", ["雪幽魂", "返魂香", "反枕"], 2),
            ("赤影妖刀姬使用满级「赤影一瞬」击杀非召唤物敌人，会产生哪种效果？", ["获得新的回合", "获得护盾", "回复生命"], 1),
            ("有愚人节活动皮肤「晴明达摩」的达摩是？", ["御行达摩", "大吉达摩", "招福达摩"], 3),
            ("经验妖怪和金币妖怪恢复1次挑战次数的时间是每天的0点和？", ["12点", "18点", "5点"], 1),
        ]
        for question, options, expected_idx in cases:
            got = ans.answer_one(question, options)
            self.assertEqual(got, expected_idx, f"Wrong answer for {question!r}: got {got}")

        # Second Answer() instantiation reuses cached index without re-opening CSV
        with patch("builtins.open", side_effect=AssertionError("Should reuse cached data.csv")):
            ans2 = mod.Answer()
            self.assertEqual(ans2.answer_one("购买永久勾玉卡需要多少勾玉", ["999", "666", "520"]), 2)

    def test_claim_red_dharma_exits_cleanly_when_de_award_appears_without_reward_banner(self):
        src = (ROOT / "tasks/DemonEncounter/script_task.py").read_text(encoding="utf-8")
        start = src.index("    def _claim_red_dharma(")
        end = src.index("\n    def execute_lantern(")
        fn_src = "\n".join(line[4:] for line in src[start:end].splitlines())
        logs = []
        ns = {
            "time": types.SimpleNamespace(monotonic=lambda: 100.0, sleep=lambda _s: None),
            "logger": types.SimpleNamespace(
                info=lambda msg, *a, **k: logs.append(("info", msg)),
                warning=lambda msg, *a, **k: logs.append(("warn", msg)),
            ),
        }
        exec(fn_src, ns)
        claim = ns["_claim_red_dharma"]

        # Simulate: click red dharma once -> I_DE_AWARD immediately appears without I_UI_REWARD
        state = {"claimed": False, "clicks": []}
        fake_self = types.SimpleNamespace(
            I_DE_AWARD="de_award",
            I_DE_RED_DHARMA="de_red_dharma",
            I_UI_REWARD="ui_reward",
            screenshot=lambda: None,
            ui_reward_appear_click=lambda: False,
            appear=lambda target, **kw: target == "de_award" and state["claimed"],
            appear_then_click=lambda target, **kw: (
                state["clicks"].append(target) or state.__setitem__("claimed", True) or True
                if target == "de_red_dharma"
                else False
            ),
        )
        ok = claim(fake_self, timeout=15.0)
        self.assertTrue(ok)
        self.assertEqual(state["clicks"], ["de_red_dharma"])
        self.assertEqual([lvl for lvl, _ in logs], ["info"])


class TestCourtyardScrollReliability(unittest.TestCase):
    def _load_scroll_helpers(self):
        src = (ROOT / "tasks/GameUi/default_pages.py").read_text(encoding="utf-8")
        start = src.index("def open_courtyard_scroll_entry(")
        end = src.index("\ndef handle_login_page(")
        ns = {
            "GameUiAssets": types.SimpleNamespace(
                I_MAIN_SCROLL_CLOSE=types.SimpleNamespace(name="scroll_close"),
                I_MAIN_GOTO_GUILD=types.SimpleNamespace(name="guild", roi_front=(495, 590, 50, 22)),
                I_MAIN_GOTO_TEAM=types.SimpleNamespace(name="team", roi_front=(395, 590, 38, 48)),
                I_MAIN_GOTO_COLLECTION=types.SimpleNamespace(name="collection", roi_front=(70, 590, 36, 41)),
                I_MAIN_GOTO_MALL=types.SimpleNamespace(name="mall", roi_front=(664, 661, 40, 18)),
                I_MAIN_GOTO_TRAVEL=types.SimpleNamespace(name="travel", roi_front=(170, 590, 64, 61)),
            )
        }
        exec(src[start:end], ns)
        return ns

    def test_open_team_opens_closed_scroll_and_waits_until_position_stabilizes(self):
        ns = self._load_scroll_helpers()
        assets = ns["GameUiAssets"]
        # Simulate scroll sliding left across frames before stabilizing at x=395
        positions = iter([(620, 590, 38, 48), (480, 590, 38, 48), (395, 590, 38, 48), (395, 590, 38, 48)])
        state = {"open": False}
        clicks = []

        def screenshot():
            if state["open"]:
                try:
                    assets.I_MAIN_GOTO_TEAM.roi_front = next(positions)
                except StopIteration:
                    pass

        def appear(a):
            return state["open"] and a is assets.I_MAIN_GOTO_TEAM

        def appear_then_click(a, interval=0):
            clicks.append(("scroll", a.name))
            state["open"] = True
            return True

        task = types.SimpleNamespace(
            appear=appear,
            appear_then_click=appear_then_click,
            screenshot=screenshot,
            device=types.SimpleNamespace(click=lambda **kw: clicks.append(("click", kw["x"], kw["y"], kw["control_name"]))),
        )
        with patch("time.sleep"):
            self.assertTrue(ns["open_team"](task))
        self.assertEqual(clicks[0], ("scroll", "scroll_close"))
        # Must click stabilized center (395 + 19 = 414), NOT sliding position 620+19
        self.assertEqual(clicks[1], ("click", 414, 614, "打开庭院卷轴中的组队"))

    def test_retry_open_guild_fires_only_after_cooldown_and_accepts_mall_sibling(self):
        ns = self._load_scroll_helpers()
        assets = ns["GameUiAssets"]
        clicks = []
        now = {"t": 100.0}
        task = types.SimpleNamespace(
            appear=lambda a: a in (assets.I_MAIN_GOTO_GUILD, assets.I_MAIN_GOTO_MALL),
            appear_then_click=lambda a, interval=0: False,
            screenshot=lambda: None,
            device=types.SimpleNamespace(click=lambda **kw: clicks.append(kw["control_name"])),
        )
        with patch("time.sleep"), patch("time.monotonic", side_effect=lambda: now["t"]):
            self.assertTrue(ns["open_guild"](task))
            self.assertEqual(clicks, ["打开庭院卷轴中的阴阳寮"])

            # At +5s: still within cooldown -> must NOT re-click during normal scene load
            now["t"] = 105.0
            self.assertFalse(ns["retry_open_guild_if_stalled"](task))
            self.assertEqual(len(clicks), 1)

            # At +15s: still stuck on courtyard -> re-clicks once and resets cooldown
            now["t"] = 115.0
            self.assertTrue(ns["retry_open_guild_if_stalled"](task))
            self.assertEqual(clicks, ["打开庭院卷轴中的阴阳寮", "重试打开庭院卷轴中的阴阳寮"])

            now["t"] = 120.0
            self.assertFalse(ns["retry_open_guild_if_stalled"](task))

    def test_default_pages_wires_open_team_and_while_waiting_retries(self):
        src = (ROOT / "tasks/GameUi/default_pages.py").read_text(encoding="utf-8")
        self.assertIn('page_main.connect(page_team, open_team, key="page_main->page_team"', src)
        self.assertIn("while_waiting=retry_open_guild_if_stalled", src)
        self.assertIn("while_waiting=retry_open_team_if_stalled", src)


if __name__ == "__main__":
    unittest.main()
