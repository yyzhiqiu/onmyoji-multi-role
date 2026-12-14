"""Unit tests for client restart update popup detection and handoff recovery."""

import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT


class _FakeBox:
    def __init__(self, x, y):
        self._x = x
        self._y = y

    def mean(self, axis=0):
        return (self._x, self._y)


class _FakeImg:
    shape = (720, 1280, 3)

    def __getitem__(self, key):
        return self


def _word(text: str, *, score: float = 0.99, x: int = 640, y: int = 421):
    return types.SimpleNamespace(ocr_text=text, score=score, box=_FakeBox(x, y))


def _load_modules():
    def stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    stub_mod("cv2", matchTemplate=lambda *a, **k: None)
    stub_mod("numpy", ascontiguousarray=lambda arr: arr)
    stub_mod("module", __path__=[os.path.join(SRC, "module")])
    stub_mod("module.logger", logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None))
    stub_mod(
        "module.exception",
        GamePageUnknownError=type("GamePageUnknownError", (Exception,), {}),
        GameStuckError=type("GameStuckError", (Exception,), {}),
        GameTooManyClickError=type("GameTooManyClickError", (Exception,), {}),
    )
    stub_mod("module.ocr", __path__=[])
    stub_mod("module.ocr.models", get_ocr_model=lambda: None)
    stub_mod("module.role_board", record=lambda *a, **k: None, reason=lambda e: str(e))
    stub_mod(
        "module.role_displacement",
        EntryUnavailable=type("EntryUnavailable", (RuntimeError,), {}),
        cooling=lambda: {},
    )
    stub_mod("module.role_store", database=lambda: None)
    stub_mod(
        "module.role_vision",
        RotationError=type("RotationError", (RuntimeError,), {}),
        adb=lambda *a, **k: b"",
        initial_page=lambda: "other",
        wait=lambda *a, **k: ("title", _FakeImg()),
        frame=lambda: _FakeImg(),
        tap=lambda *a, **k: None,
    )
    stub_mod("tasks", __path__=[])
    stub_mod("tasks.GameUi", __path__=[])
    stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None}))
    stub_mod("tasks.GameUi.page", page_main=object())

    notices_spec = importlib.util.spec_from_file_location(
        "module.login_notices", os.path.join(SRC, "module", "login_notices.py")
    )
    notices = importlib.util.module_from_spec(notices_spec)
    sys.modules["module.login_notices"] = notices
    notices_spec.loader.exec_module(notices)

    handoff_spec = importlib.util.spec_from_file_location(
        "module.role_handoff", os.path.join(SRC, "module", "role_handoff.py")
    )
    handoff = importlib.util.module_from_spec(handoff_spec)
    sys.modules["module.role_handoff"] = handoff
    handoff_spec.loader.exec_module(handoff)
    return notices, handoff


class TestHandoffClientRestartUpdate(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")) or k in ("cv2", "numpy"):
                sys.modules.pop(k, None)
        self.notices, self.handoff = _load_modules()

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_client_restart_update_prompt_matches_and_excludes_store(self):
        ocr_words = [
            _word("您的客户端需要更新，请重启游戏", x=642, y=289),
            _word("下载更新。", x=640, y=317),
            _word("确定", x=640, y=421),
        ]
        sys.modules["module.ocr.models"].get_ocr_model = lambda: types.SimpleNamespace(
            detect_and_ocr=lambda im: ocr_words
        )
        self.assertEqual(
            self.notices.client_restart_update_prompt(_FakeImg()),
            ("客户端需要重启更新（点确定）", (640, 421)),
        )

        # Store package prompts must NOT be treated as in-game hot-update restart prompts
        store_words = [
            _word("客户端需要更新，请前往应用商店下载安装包", x=640, y=300),
            _word("确定", x=640, y=421),
        ]
        sys.modules["module.ocr.models"].get_ocr_model = lambda: types.SimpleNamespace(
            detect_and_ocr=lambda im: store_words
        )
        self.assertIsNone(self.notices.client_restart_update_prompt(_FakeImg()))

    def test_prepare_switch_surface_confirms_and_restarts_game(self):
        events = []
        ocr_words = [
            _word("您的客户端需要更新，请重启游戏", x=642, y=289),
            _word("下载更新。", x=640, y=317),
            _word("确定", x=640, y=421),
        ]
        sys.modules["module.ocr.models"].get_ocr_model = lambda: types.SimpleNamespace(
            detect_and_ocr=lambda im: ocr_words
        )
        sys.modules["module.role_board"].record = lambda pid, cmd, phase, level, msg: events.append(
            (phase, level, msg)
        )

        actions = []
        sys.modules["module.role_vision"].tap = lambda x, y: actions.append(("tap", x, y))
        sys.modules["module.role_vision"].wait = lambda types_set, limit: (
            actions.append(("wait", limit)),
            ("title", _FakeImg()),
        )[1]
        self.handoff.wait = sys.modules["module.role_vision"].wait

        device = types.SimpleNamespace(
            app_stop=lambda: actions.append(("stop",)),
            app_start=lambda: actions.append(("start",)),
        )

        orig_sleep = self.handoff.time.sleep
        orig_updating = self.notices.is_resource_updating
        self.handoff.time.sleep = lambda *_: None
        self.notices.is_resource_updating = lambda im: False
        try:
            self.handoff.prepare_switch_surface("pid1", "AreaBoss", object(), device)
        finally:
            self.handoff.time.sleep = orig_sleep
            self.notices.is_resource_updating = orig_updating

        self.assertEqual(
            actions,
            [("tap", 640, 421), ("stop",), ("start",), ("wait", self.handoff.RELAUNCH_ENTRY_TIMEOUT)],
        )
        self.assertIn(("交接", "提醒", "检测到客户端需要重启下载更新，自动确认并重启游戏"), events)


if __name__ == "__main__":
    unittest.main()
