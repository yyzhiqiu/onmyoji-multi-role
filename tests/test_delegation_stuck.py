"""委派 check_reward() 画面卡死降级桩测试：在引擎容器内跑，cwd=/app/OnmyojiAutoScript。
测的是已部署的 tasks/Delegation/script_task.py 里的 check_reward()。

    docker exec -w /app/OnmyojiAutoScript onmyoji-oas-engine python tests/test_delegation_stuck.py

背景：2026-11-26 角色甲的委派三单全死在同一步——点“打开已完成委派”后
画面 110 秒没有任何可识别的变化，device 的 stuck 计时器（110 秒）先触发，
GameStuckError 从 screenshot() 里抛出来，run() 接住后整单失败、本轮不派新委派。
修法：check_reward() 循环里接住 screenshot() 抛出的 GameStuckError，当作没有
可领的奖励，返回已处理的数目，让本轮继续派新委派；派新委派时 enter_delegation
会先核对画面，不是委派列表就直接跳过，不会误点。

场景：
1. screenshot() 直接抛 GameStuckError → check_reward() 返回 0，不抛异常。
2. 列表页正常、无待领取项（completed_card() 为 None，静默 3 秒）→ 返回 0。
"""
from pathlib import Path
import sys, types, importlib.util, unittest

from tests._helpers import isolated_modules

OAS = str(Path(__file__).resolve().parents[1])


def stub_mod(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


class FakeGameUi:
    def __init__(self, *a, **k):
        pass


class FakeAssets:
    pass


class FakeLogger:
    def info(self, *a, **k):
        pass

    def warning(self, *a, **k):
        pass

    def hr(self, *a, **k):
        pass


class GameStuckError(Exception):
    pass


class GameTooManyClickError(Exception):
    pass


class TaskEnd(Exception):
    pass


class FakeTimer:
    def __init__(self, *a, **k):
        pass

    def start(self):
        return self

    def reached(self):
        return False

    def reset(self):
        pass

    def current(self):
        return 0.0


def _load_delegation_module():
    stubs = {}

    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        stubs[name] = m
        return m

    stub_mod("cv2")
    stub_mod("numpy")
    stub_mod("tasks", __path__=[])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=FakeGameUi)
    stub_mod("tasks.Delegation", __path__=[])
    stub_mod("tasks.Delegation.assets", DelegationAssets=FakeAssets)
    stub_mod("tasks.Delegation.config", DelegationConfig=object)
    stub_mod("tasks.Delegation.reward_screen",
             result_buttons=lambda self: [],
             dialogue_text=lambda self, **k: "",
             raw_dialogue_ocr=lambda self: "")
    stub_mod("module", __path__=[])
    stub_mod("module.logger", logger=FakeLogger())
    stub_mod("module.exception",
             GameStuckError=GameStuckError,
             GameTooManyClickError=GameTooManyClickError,
             TaskEnd=TaskEnd,
             CRITICAL_TASK_EXCEPTIONS=(TaskEnd,))
    stub_mod("module.base", __path__=[])
    stub_mod("module.base.timer", Timer=FakeTimer)
    stub_mod("tasks.GameUi.page", page_main=object(), page_delegation=object())

    with isolated_modules(stubs, clear_prefixes=("module", "tasks", "delegation_script_task")):
        spec = importlib.util.spec_from_file_location(
            "delegation_script_task", OAS + "/tasks/Delegation/script_task.py")
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        return loaded


mod = _load_delegation_module()
ScriptTask = mod.ScriptTask

# check_reward() 里用到的模板哨兵
_TEMPLATES = ["I_REWARDS_DONE", "I_UI_CONFIRM", "I_UI_CANCEL", "I_REWARDS_GET",
              "I_REWARDS_FALSE", "I_CHECK_DELEGATION", "I_REWARDS_MIN",
              "I_CHAT_1", "I_CHAT_2"]


class FakeClock:
    """每次读表前进 1 秒，让 quiet_since 的 3 秒静默能走完。"""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


def make_task(monotonic):
    task = ScriptTask(object(), object())
    for name in _TEMPLATES:
        setattr(task, name, object())
    task._clock = monotonic
    task.device = FakeDevice()
    task.goto_page = lambda page, *a, **k: None
    return task


class TestCheckRewardStuck(unittest.TestCase):
    def setUp(self):
        self._real_monotonic = mod.time.monotonic
        self.clock = FakeClock()
        mod.time.monotonic = self.clock

    def tearDown(self):
        mod.time.monotonic = self._real_monotonic

    def test_screenshot_stuck_returns_claimed(self):
        """场景 1：screenshot() 抛 GameStuckError → 返回已处理数，不抛异常。"""
        task = make_task(self.clock)

        def stuck_shot():
            raise GameStuckError("等待游戏画面变化超时")

        task.screenshot = stuck_shot
        task.appear = lambda *a, **k: False
        self.assertEqual(task.check_reward(), 0)

    def test_no_completed_items_returns_zero(self):
        """场景 2：列表页正常、无待领取项 → 静默 3 秒后返回 0。"""
        task = make_task(self.clock)
        task.screenshot = lambda: None
        check = task.I_CHECK_DELEGATION
        task.appear = lambda btn, *a, **k: btn is check
        task.completed_card = lambda: None
        self.assertEqual(task.check_reward(), 0)


class FakeWord:
    def __init__(self, text, score=0.95):
        self.ocr_text = text
        self.score = score


class FakeDevice:
    """模拟一台有 3 屏委派列表的设备：上滑进下一屏，下滑回上一屏，到底/到顶不再变。"""

    SCREENS = ({"画", "猫老大"}, {"鸟羽", "寻找耳环"}, {"接送"})

    def __init__(self):
        self.screen = 0
        self.swipes = []
        self.saved = []
        self.image = object()

    def swipe_adb(self, p1, p2, duration=1.5):
        self.swipes.append((p1, p2))
        if p1[1] > p2[1]:
            self.screen = min(self.screen + 1, len(self.SCREENS) - 1)
        else:
            self.screen = max(self.screen - 1, 0)

    def image_save(self, path):
        self.saved.append(str(path))


class FakeOcrRule:
    def __init__(self, device):
        self.device = device
        self.keyword = ""

    def detect_and_ocr(self, image, logDisplay=False):
        return [FakeWord(t) for t in sorted(self.device.SCREENS[self.device.screen])]


def make_scroll_task():
    task = ScriptTask(object(), object())
    task.device = FakeDevice()
    task.O_D_NAME = FakeOcrRule(task.device)
    task.screenshot = lambda: None
    task.appear = lambda *a, **k: False
    return task


class TestEnterDelegationScroll(unittest.TestCase):
    def test_found_on_first_screen(self):
        """场景 3：名字就在首屏 → 直接进入，不用上滑找。"""
        task = make_scroll_task()
        task.ocr_appear = lambda rule, *a, **k: rule.keyword in task.device.SCREENS[task.device.screen]
        task.active_countdown = lambda name: None
        task.appear = lambda btn, *a, **k: btn is task.I_D_START
        task.I_D_START = object()
        self.assertTrue(task.enter_delegation("画"))

    def test_found_after_scrolling(self):
        """场景 4：名字在第二屏 → 上滑一屏后找到，进入。"""
        task = make_scroll_task()
        task.ocr_appear = lambda rule, *a, **k: rule.keyword in task.device.SCREENS[task.device.screen]
        task.active_countdown = lambda name: None
        task.appear = lambda btn, *a, **k: btn is task.I_D_START
        task.I_D_START = object()
        self.assertTrue(task.enter_delegation("鸟羽"))
        self.assertEqual(task.device.screen, 1)

    def test_not_found_after_full_scroll(self):
        """场景 5：名字整张列表都没有 → 翻到底也没找到，返回 False。"""
        task = make_scroll_task()
        task.ocr_appear = lambda rule, *a, **k: rule.keyword in task.device.SCREENS[task.device.screen]
        self.assertFalse(task.enter_delegation("痕迹"))
        self.assertEqual(task.device.screen, 2)

    def test_scroll_to_top_from_middle(self):
        """场景 6：从中间屏下滑回顶部（run() 开头调一次，后面不再逐个回顶）。"""
        task = make_scroll_task()
        task.device.screen = 2
        task._last_list_names = None
        task.scroll_list_to_top()
        self.assertEqual(task.device.screen, 0)

    def test_single_pass_sweep_does_not_miss_top_cards_when_first_enabled_absent(self):
        """场景 8：首项「画」不在列表时，不能翻到底把首屏「鸟之羽 / 猫老大」全漏掉。"""
        task = make_scroll_task()
        task.device.SCREENS = (
            {"鸟之羽", "猫老大"},
            {"寻找耳环"},
            {"接送"},
        )
        task.started_names = []
        task.active_names = []
        dispatched = []

        def fake_enter(name, *, check_active=True):
            return True

        def fake_select(name):
            dispatched.append(name)
            task.started_names.append(name)

        task._active_countdown_from_words = lambda words, name: "3小时" if name == "寻找耳环" else None
        task._enter_visible_delegation = fake_enter
        task._select_shikigami_and_start = fake_select

        task._dispatch_enabled_delegations(["画", "鸟之羽", "寻找耳环", "猫老大", "接送"])
        self.assertEqual(dispatched, ["鸟之羽", "猫老大", "接送"])
        self.assertEqual(task.active_names, ["寻找耳环"])

    def test_single_pass_sweep_catches_reordered_card_after_dispatch_jump(self):
        """场景 9：派完第 2 屏卡片后若游戏重置回顶部，二轮复核能补派被重排到顶部的目标。"""
        task = make_scroll_task()
        screens = [
            {"普通任务A"},
            {"猫老大"},
            {"普通任务B"},
        ]
        task.device.SCREENS = screens
        task.started_names = []
        task.active_names = []
        dispatched = []

        def fake_enter(name, *, check_active=True):
            return True

        def fake_select(name):
            dispatched.append(name)
            task.started_names.append(name)
            if name == "猫老大":
                # 模拟派完后列表重排，「接送」出现在首屏但当前视图留在底部
                screens[0] = {"接送", "普通任务A"}
                screens[1] = {"普通任务C"}
                task.device.screen = 2

        task._active_countdown_from_words = lambda words, name: None
        task._enter_visible_delegation = fake_enter
        task._select_shikigami_and_start = fake_select

        task._dispatch_enabled_delegations(["画", "猫老大", "接送"])
        self.assertEqual(dispatched, ["猫老大", "接送"])


class TestCheckRewardStuckScreenshot(unittest.TestCase):
    def test_stuck_saves_screenshot_and_returns_to_list(self):
        """场景 7：screenshot() 卡死 → 存截图、尝试回列表、返回已处理数。"""
        task = make_task(FakeClock())

        def stuck_shot():
            raise GameStuckError("等待游戏画面变化超时")

        task.screenshot = stuck_shot
        task.appear = lambda *a, **k: False
        task.device = FakeDevice()
        calls = []
        task.goto_page = lambda page, *a, **k: calls.append(page)
        self.assertEqual(task.check_reward(), 0)
        self.assertEqual(len(task.device.saved), 1)
        self.assertTrue(task.device.saved[0].startswith("log/screenshots/delegation-stuck-"))
        self.assertEqual(calls, [mod.page_delegation])

    def test_check_reward_clears_click_record_when_dialogue_advances(self):
        """场景 10：连领多单委派对白推进时清空设备连点记录，避免误触 Too many click。"""
        task = make_task(FakeClock())
        real_mono = mod.time.monotonic
        real_dlg = mod.dialogue_text
        real_btns = mod.result_buttons
        clock = {"t": 0.0}

        def tick():
            clock["t"] += 2.0
            return clock["t"]

        clears = []
        clicks = []
        state = {"stage": "list_done", "dlg_idx": 0}
        dialogues = ["第一句对白", "第二句对白", "第三句对白"]

        def fake_click(**kw):
            action = kw["control_name"]
            clicks.append(action)
            if action == "打开已完成委派":
                state["stage"] = "dialogue"
            elif action == "继续委派对白":
                state["dlg_idx"] += 1
                if state["dlg_idx"] >= len(dialogues):
                    state["stage"] = "complete_btn"
            elif action == "完成任务":
                state["stage"] = "list_empty"

        task.device.click_record_clear = lambda: clears.append("click")
        task.device.stuck_record_clear = lambda: clears.append("stuck")
        task.device.click = fake_click
        task.screenshot = lambda: None
        task.completed_card = lambda: (500, 300) if state["stage"] == "list_done" else None

        def fake_appear(btn, *a, **k):
            if btn is task.I_CHECK_DELEGATION:
                return state["stage"] in ("list_done", "list_empty")
            return False

        task.appear = fake_appear
        mod.time.monotonic = tick
        mod.result_buttons = lambda _t: [(640, 500)] if state["stage"] == "complete_btn" else []
        mod.dialogue_text = lambda _t, **kw: (
            dialogues[state["dlg_idx"]]
            if state["stage"] == "dialogue" and state["dlg_idx"] < len(dialogues)
            else ""
        )
        try:
            claimed = task.check_reward()
        finally:
            mod.time.monotonic = real_mono
            mod.dialogue_text = real_dlg
            mod.result_buttons = real_btns

        self.assertEqual(claimed, 1)
        self.assertEqual(clicks.count("继续委派对白"), 3)
        # Cleared click_record on each distinct dialogue advance AND when completing the item
        self.assertGreaterEqual(clears.count("click"), 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
