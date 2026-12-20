import importlib.util
import sys
import types
import unittest
from pathlib import Path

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


def _base_stubs():
    cv2_mod = types.ModuleType("cv2")
    np_mod = types.ModuleType("numpy")
    np_mod.array = object

    cp_mod = types.ModuleType("cached_property")
    cp_mod.cached_property = property

    logger_mod = types.ModuleType("module.logger")
    logger_mod.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )

    exc_mod = types.ModuleType("module.exception")
    exc_mod.TaskEnd = type("TaskEnd", (Exception,), {})

    ocr_mod = types.ModuleType("module.atom.ocr")
    ocr_mod.RuleOcr = object

    img_mod = types.ModuleType("module.atom.image")
    img_mod.RuleImage = object

    base_task_mod = types.ModuleType("tasks.base_task")
    base_task_mod.BaseTask = type("BaseTask", (), {})

    game_ui_mod = types.ModuleType("tasks.GameUi.game_ui")
    game_ui_mod.GameUi = type("GameUi", (), {})

    page_mod = types.ModuleType("tasks.GameUi.page")
    for attr in ("page_main", "page_team", "page_shikigami_records", "page_hunt", "page_hunt_kirin"):
        setattr(page_mod, attr, attr)

    gr_assets_mod = types.ModuleType("tasks.Component.GeneralRoom.assets")
    gr_assets_mod.GeneralRoomAssets = type("GeneralRoomAssets", (), {})

    gb_mod = types.ModuleType("tasks.Component.GeneralBattle.general_battle")
    gb_mod.GeneralBattle = type("GeneralBattle", (), {})

    gb_cfg_mod = types.ModuleType("tasks.Component.GeneralBattle.config_general_battle")
    gb_cfg_mod.GeneralBattleConfig = object

    gi_mod = types.ModuleType("tasks.Component.GeneralInvite.general_invite")
    gi_mod.GeneralInvite = type("GeneralInvite", (), {})

    ss_mod = types.ModuleType("tasks.Component.SwitchSoul.switch_soul")
    ss_mod.SwitchSoul = type("SwitchSoul", (), {})

    hunt_assets_mod = types.ModuleType("tasks.Hunt.assets")
    hunt_assets_mod.HuntAssets = type("HuntAssets", (), {})

    hunt_cfg_mod = types.ModuleType("tasks.Hunt.config")
    hunt_cfg_mod.Hunt = object
    hunt_cfg_mod.HuntConfig = object

    gr_mod = types.ModuleType("tasks.Component.GeneralRoom.general_room")
    gr_mod.GeneralRoom = type("GeneralRoom", (), {})

    return {
        "cv2": cv2_mod,
        "numpy": np_mod,
        "cached_property": cp_mod,
        "module.logger": logger_mod,
        "module.exception": exc_mod,
        "module.atom.ocr": ocr_mod,
        "module.atom.image": img_mod,
        "tasks.base_task": base_task_mod,
        "tasks.GameUi.game_ui": game_ui_mod,
        "tasks.GameUi.page": page_mod,
        "tasks.Component.GeneralRoom.assets": gr_assets_mod,
        "tasks.Component.GeneralBattle.general_battle": gb_mod,
        "tasks.Component.GeneralBattle.config_general_battle": gb_cfg_mod,
        "tasks.Component.GeneralInvite.general_invite": gi_mod,
        "tasks.Component.SwitchSoul.switch_soul": ss_mod,
        "tasks.Component.GeneralRoom.general_room": gr_mod,
        "tasks.Hunt.assets": hunt_assets_mod,
        "tasks.Hunt.config": hunt_cfg_mod,
    }


class _FakeTimer:
    def __init__(self, limit, count=0):
        self.limit = limit
        self.count = count
        self._started = False
        self._checks = 0
        self._reached_after = 0

    def start(self):
        self._started = True
        self._checks = 0
        return self

    def started(self):
        return self._started

    def reset(self):
        self._started = True
        self._checks = 0
        return self

    def reached(self):
        self._checks += 1
        return self._checks > self._reached_after


class TestRoomAndHuntFixes(unittest.TestCase):
    def setUp(self):
        stubs = _base_stubs()
        self.gr_mod = _load_module_with_stubs(
            "_test_general_room",
            "tasks/Component/GeneralRoom/general_room.py",
            stubs,
        )
        stubs_with_real_gr = dict(stubs)
        stubs_with_real_gr["tasks.Component.GeneralRoom.general_room"] = self.gr_mod
        self.tako_mod = _load_module_with_stubs(
            "_test_tako_script",
            "tasks/Tako/script_task.py",
            stubs_with_real_gr,
        )
        self.hunt_mod = _load_module_with_stubs(
            "_test_hunt_script",
            "tasks/Hunt/script_task.py",
            stubs_with_real_gr,
        )

    def test_create_room_returns_true_without_reclicking_dimmed_button(self):
        room = self.gr_mod.GeneralRoom.__new__(self.gr_mod.GeneralRoom)
        room.I_CREATE_ROOM = "create_room"
        room.I_CREATE_ENSURE = "create_ensure"
        room.I_CREATE_ENSURE_2 = "create_ensure_2"

        modal_open = {"v": False}
        clicks = []
        intervals = []

        room.screenshot = lambda: None
        # Dimmed I_CREATE_ROOM still matches even after modal opens
        room.appear = lambda t: (
            True if t == "create_room"
            else (modal_open["v"] if t == "create_ensure" else False)
        )

        def fake_appear_then_click(t, interval=1, **kw):
            clicks.append(t)
            intervals.append(interval)
            if t == "create_room":
                # Clicking while modal open would close it (reproducing original bug)
                modal_open["v"] = not modal_open["v"]
                return True
            return False

        room.appear_then_click = fake_appear_then_click

        self.assertTrue(room.create_room())
        self.assertEqual(clicks, ["create_room"])
        self.assertEqual(intervals, [4])
        self.assertTrue(modal_open["v"])

    def test_ensure_public_returns_false_on_timeout(self):
        orig_timer = self.gr_mod.Timer
        timers_created = []

        def make_timer(limit, count=0):
            t = _FakeTimer(limit, count)
            t._reached_after = 3
            timers_created.append(t)
            return t

        self.gr_mod.Timer = make_timer
        try:
            room = self.gr_mod.GeneralRoom.__new__(self.gr_mod.GeneralRoom)
            room.I_ENSURE_PUBLIC = "pub1"
            room.I_ENSURE_PUBLIC_2 = "pub2"
            room.I_ENSURE_PUBLIC_FALSE = "pub_f1"
            room.I_ENSURE_PUBLIC_FALSE_2 = "pub_f2"
            room.screenshot = lambda: None
            room.appear = lambda t: False
            room.appear_then_click = lambda t, **kw: False

            self.assertFalse(room.ensure_public())
            self.assertEqual(len(timers_created), 1)
            self.assertEqual(timers_created[0].limit, 20)
        finally:
            self.gr_mod.Timer = orig_timer

    def test_tako_try_click_fire_caps_clicks_and_returns_false_if_still_in_room(self):
        orig_timer = self.tako_mod.Timer

        def make_timer(limit, count=0):
            t = _FakeTimer(limit, count)
            t._reached_after = 10
            return t

        self.tako_mod.Timer = make_timer
        try:
            tako = self.tako_mod.ScriptTask.__new__(self.tako_mod.ScriptTask)
            tako.I_FIRE = "fire"
            clicks = []
            tako.screenshot = lambda: None
            tako.is_in_room = lambda *a, **k: True

            def fake_atc(target, interval=1, threshold=0.7):
                clicks.append(target)
                return True

            tako.appear_then_click = fake_atc

            result = tako._try_click_fire(max_clicks=2)
            self.assertFalse(result)
            self.assertEqual(clicks, ["fire", "fire"])
        finally:
            self.tako_mod.Timer = orig_timer

    def test_hunt_battle_wait_extends_stuck_record_up_to_three_times(self):
        orig_timer = self.hunt_mod.Timer

        def make_timer(limit, count=0):
            t = _FakeTimer(limit, count)
            t._reached_after = 0  # immediately triggers on each check
            return t

        self.hunt_mod.Timer = make_timer
        try:
            hunt = self.hunt_mod.ScriptTask.__new__(self.hunt_mod.ScriptTask)
            hunt.I_WIN = "win"
            hunt.I_FALSE = "false"
            hunt.I_PREPARE_HIGHLIGHT = "prepare"
            frames = {"n": 0}
            events = []

            hunt.device = types.SimpleNamespace(
                stuck_record_add=lambda tag: events.append(("add", tag)),
                stuck_record_clear=lambda: events.append(("clear", None)),
                click_record_clear=lambda: events.append(("click_clear", None)),
            )

            def fake_screenshot():
                frames["n"] += 1

            hunt.screenshot = fake_screenshot
            hunt.appear = lambda t, **kw: (t == "win" and frames["n"] >= 6)
            hunt.ui_click_until_disappear = lambda t: events.append(("win_click", t))

            self.assertTrue(hunt.battle_wait(False))
            clears = [e for e in events if e == ("clear", None)]
            self.assertEqual(len(clears), 3)
            self.assertIn(("win_click", "win"), events)
        finally:
            self.hunt_mod.Timer = orig_timer


if __name__ == "__main__":
    unittest.main()
