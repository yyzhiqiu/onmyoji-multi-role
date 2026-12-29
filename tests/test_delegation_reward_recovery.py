"""Unit tests for Delegation reward dialogue recovery, early no-progress timeout, and backoff."""

import importlib.util
import os
import sqlite3
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT
DELEGATION_SCRIPT = os.path.join(SRC, "tasks", "Delegation", "script_task.py")


def _load_delegation_script():
    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    class _FakeExc(Exception):
        pass

    class _FakeArray:
        def __init__(self, fill=0, shape=(720, 1280, 3)):
            self._fill = fill
            self._shape = shape

        def __getitem__(self, item):
            return self

        def max(self, axis=None):
            return self

    stub_mod(
        "numpy",
        zeros=lambda shape, dtype=None: _FakeArray(0, shape),
        full=lambda shape, val, dtype=None: _FakeArray(val, shape),
        median=lambda arr: float(arr._fill),
        ascontiguousarray=lambda arr: arr,
    )
    stub_mod("cv2")
    stub_mod("module", __path__=[os.path.join(SRC, "module")])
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
        GameStuckError=_FakeExc,
        GameTooManyClickError=_FakeExc,
        TaskEnd=_FakeExc,
    )
    stub_mod("module.base", __path__=[])
    stub_mod("module.base.timer", Timer=object)
    stub_mod("module.ocr", __path__=[])
    stub_mod("module.ocr.models", get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=lambda *_: [], ocr_single_line=lambda *_: ("", 0.0)))
    stub_mod("tasks", __path__=[os.path.join(SRC, "tasks")])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None}))
    stub_mod("tasks.GameUi.page", page_main=object(), page_delegation=object())
    stub_mod("tasks.Delegation", __path__=[os.path.join(SRC, "tasks", "Delegation")])
    stub_mod("tasks.Delegation.config", DelegationConfig=object)
    assets = type(
        "DelegationAssets",
        (),
        {
            "I_REWARDS_DONE": "rewards_done",
            "I_REWARDS_GET": "rewards_get",
            "I_REWARDS_FALSE": "rewards_false",
            "I_CHECK_DELEGATION": "check_delegation",
            "I_REWARDS_MIN": "rewards_min",
            "I_CHAT_1": "chat_1",
            "I_CHAT_2": "chat_2",
            "I_UI_CONFIRM": "ui_confirm",
            "I_UI_CANCEL": "ui_cancel",
            "I_REWARDS_CHAT": "rewards_chat",
            "I_D_BACK": "d_back",
        },
    )
    stub_mod("tasks.Delegation.assets", DelegationAssets=assets)

    rs_calls = []

    def fake_dialogue_text(task, *, min_cjk=4, allow_ellipsis=False):
        rs_calls.append((min_cjk, allow_ellipsis))
        return task._next_dialogue(min_cjk=min_cjk, allow_ellipsis=allow_ellipsis)

    stub_mod(
        "tasks.Delegation.reward_screen",
        result_buttons=lambda task: task._next_buttons(),
        dialogue_text=fake_dialogue_text,
        dialogue_choice=lambda task: task._next_choice() if hasattr(task, "_next_choice") else None,
        raw_dialogue_ocr=lambda task: "raw-text",
    )

    spec = importlib.util.spec_from_file_location("tasks.Delegation.script_task", DELEGATION_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tasks.Delegation.script_task"] = mod
    spec.loader.exec_module(mod)
    return mod, rs_calls, _FakeExc


class TestDelegationRewardRecovery(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("tasks", "module", "numpy", "cv2")):
                sys.modules.pop(k, None)
        self.mod, self.rs_calls, self.GameStuckError = _load_delegation_script()
        self.ScriptTask = self.mod.ScriptTask

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def _base_task(self):
        task = self.ScriptTask.__new__(self.ScriptTask)
        task.I_REWARDS_DONE = "rewards_done"
        task.I_REWARDS_GET = "rewards_get"
        task.I_REWARDS_FALSE = "rewards_false"
        task.I_CHECK_DELEGATION = "check_delegation"
        task.I_REWARDS_MIN = "rewards_min"
        task.I_CHAT_1 = "chat_1"
        task.I_CHAT_2 = "chat_2"
        task.I_UI_CONFIRM = "ui_confirm"
        task.I_UI_CANCEL = "ui_cancel"
        task.config = types.SimpleNamespace(config_name="r1")
        task.saved_paths = []
        task.device = types.SimpleNamespace(
            image="img",
            click=lambda x=0, y=0, control_name=None: task.clicks.append((control_name, x, y)),
            image_save=lambda p: task.saved_paths.append(str(p)),
        )
        task.clicks = []
        task.click = lambda target: task.clicks.append((str(target),))
        task.screenshot = lambda: None
        return task

    def test_short_dialogue_accepted_only_after_first_confirmed_dialogue_click(self):
        task = self._base_task()
        # Step phases:
        # 0: delegation list shows completed card -> clicks card
        # 1: active dialogue line 1 (>=4 chars): "弥助我是来接你回去的" -> clicks dialogue
        # 2: active dialogue line 2 (short 2 chars): "好的" -> rejected by strict (4), accepted by relaxed (1)
        # 3: result_buttons appears -> clicks 完成任务
        # 4+: back on list with no completed cards (after quiet >= 3s) -> returns claimed=1
        step = {"n": 0}
        now_t = {"v": 100.0}

        def fake_mono():
            now_t["v"] += 4.0
            return now_t["v"]

        task.screenshot = lambda: step.__setitem__("n", step["n"] + 1)
        task.completed_card = lambda: (1024, 186) if step["n"] == 1 else None

        def fake_appear(target):
            s = step["n"]
            if target == "check_delegation":
                return s == 1 or s >= 5
            return False

        task.appear = fake_appear
        task._next_buttons = lambda: ((1058, 332), (1003, 441)) if step["n"] == 4 else None

        def fake_dialogue(*, min_cjk=4, allow_ellipsis=False):
            if step["n"] == 2:
                return "弥助我是来接你回去的" if min_cjk == 4 else None
            if step["n"] == 3:
                return None if min_cjk >= 4 else "好的"
            return None

        task._next_dialogue = fake_dialogue

        orig_mono = self.mod.time.monotonic
        self.mod.time.monotonic = fake_mono
        try:
            claimed = task.check_reward()
        finally:
            self.mod.time.monotonic = orig_mono

        self.assertEqual(claimed, 1)
        # Step 2 called strict (4, False); Step 3 fell back to (1, True)
        self.assertIn((4, False), self.rs_calls)
        self.assertIn((1, True), self.rs_calls)
        self.assertEqual(task.clicks, [("打开已完成委派", 1024, 186), ("继续委派对白", 950, 650), ("继续委派对白", 950, 650), ("完成任务", 1058, 332)])

    def test_no_progress_90s_saves_screenshot_and_raises(self):
        task = self._base_task()
        step = {"n": 0}
        ticks = [0.0, 0.0, 1.0, 15.0, 92.0]  # start, last_progress, step1, step2 (no_progress <90), step3 (>=90)
        it = iter(ticks)

        task.screenshot = lambda: step.__setitem__("n", step["n"] + 1)
        task.appear = lambda target: (target == "check_delegation" and step["n"] == 1)
        task.completed_card = lambda: (1024, 186) if step["n"] == 1 else None
        task._next_buttons = lambda: None
        task._next_dialogue = lambda **k: None

        orig_mono = self.mod.time.monotonic
        self.mod.time.monotonic = lambda: next(it, 200.0)
        try:
            with self.assertRaises(self.GameStuckError):
                task.check_reward()
        finally:
            self.mod.time.monotonic = orig_mono

        self.assertEqual(len(task.saved_paths), 1)
        self.assertIn("delegation-stuck-no_progress-", task.saved_paths[0])

    def test_generic_dialogue_choice_clicks_bubble_before_dialogue_fallback(self):
        task = self._base_task()
        step = {"n": 0}
        now_t = {"v": 100.0}

        def fake_mono():
            now_t["v"] += 4.0
            return now_t["v"]

        task.screenshot = lambda: step.__setitem__("n", step["n"] + 1)
        task.completed_card = lambda: (1024, 186) if step["n"] == 1 else None
        task.appear = lambda target: (target == "check_delegation" and (step["n"] == 1 or step["n"] >= 6))
        task._next_buttons = lambda: ((1058, 332), (1003, 441)) if step["n"] == 5 else None

        def fake_choice():
            if step["n"] == 3:
                return ((864, 434), "为什么要这么说")
            return None

        def fake_dialogue(*, min_cjk=4, allow_ellipsis=False):
            if step["n"] in (2, 3):
                return "身为妖怪还想追寻家的温暖真是愚蠢" if min_cjk == 4 else None
            if step["n"] == 4:
                return "多谢你的回答" if min_cjk == 4 else None
            return None

        task._next_choice = fake_choice
        task._next_dialogue = fake_dialogue

        orig_mono = self.mod.time.monotonic
        self.mod.time.monotonic = fake_mono
        try:
            claimed = task.check_reward()
        finally:
            self.mod.time.monotonic = orig_mono

        self.assertEqual(claimed, 1)
        self.assertEqual(
            task.clicks,
            [
                ("打开已完成委派", 1024, 186),
                ("继续委派对白", 950, 650),
                ("委派剧情选项", 864, 434),
                ("继续委派对白", 950, 650),
                ("完成任务", 1058, 332),
            ],
        )

    def test_stuck_on_same_generic_choice_still_triggers_no_effect_guard(self):
        task = self._base_task()
        step = {"n": 0}
        now_t = {"v": 100.0}

        def fake_mono():
            now_t["v"] += 12.0
            return now_t["v"]

        task.screenshot = lambda: step.__setitem__("n", step["n"] + 1)
        task.completed_card = lambda: (1024, 186) if step["n"] == 1 else None
        task.appear = lambda target: (target == "check_delegation" and step["n"] == 1)
        task._next_buttons = lambda: None
        task._next_choice = lambda: ((864, 434), "为什么要这么说") if step["n"] >= 2 else None
        task._next_dialogue = lambda **k: "身为妖怪还想追寻家的温暖真是愚蠢"

        orig_mono = self.mod.time.monotonic
        self.mod.time.monotonic = fake_mono
        try:
            with self.assertRaises(self.GameStuckError):
                task.check_reward()
        finally:
            self.mod.time.monotonic = orig_mono

        self.assertEqual(task.clicks.count(("委派剧情选项", 864, 434)), 2)
        self.assertEqual(len(task.saved_paths), 1)
        self.assertIn("delegation-stuck-no_effect-", task.saved_paths[0])

    def test_reward_recheck_minutes_escalates_and_resets(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE workspace(id TEXT, account TEXT, zone TEXT)")
        con.execute("CREATE TABLE history(task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT)")
        con.execute("INSERT INTO workspace VALUES('r1', 'acc', 'z1')")
        sys.modules["module.role_store"] = types.SimpleNamespace(database=lambda: _SqliteCtx(con))

        task = self._base_task()
        self.assertEqual(task._reward_recheck_minutes(), 10)

        con.execute("INSERT INTO history VALUES('Delegation', 'd1', 'acc', 'z1', '待核对', '2026-12-08 10:00:00')")
        self.assertEqual(task._reward_recheck_minutes(), 10)

        con.execute("INSERT INTO history VALUES('Delegation', 'd0', 'acc', 'z1', '委派奖励待复查：超时', '2026-12-08 09:50:00')")
        self.assertEqual(task._reward_recheck_minutes(), 30)

        con.execute("INSERT INTO history VALUES('Delegation', 'd00', 'acc', 'z1', '委派奖励待复查：超时', '2026-12-08 09:40:00')")
        self.assertEqual(task._reward_recheck_minutes(), 60)

        con.execute("INSERT INTO history VALUES('Delegation', 'd000', 'acc', 'z1', '委派奖励待复查：超时', '2026-12-08 09:30:00')")
        self.assertEqual(task._reward_recheck_minutes(), 180)

        # Normal run resets escalation back to 10
        con.execute("INSERT INTO history VALUES('Delegation', 'd2', 'acc', 'z1', '式神委派检查结束；处理 0 项', '2026-12-08 11:00:00')")
        self.assertEqual(task._reward_recheck_minutes(), 10)


class _SqliteCtx:
    def __init__(self, con):
        self.con = con

    def __enter__(self):
        return self.con

    def __exit__(self, *a):
        return False


if __name__ == "__main__":
    unittest.main()
