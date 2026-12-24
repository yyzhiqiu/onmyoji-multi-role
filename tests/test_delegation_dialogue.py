"""Unit tests for Delegation reward dialogue detection threshold and multi-line OCR."""

import importlib.util
import os
import sys
import types
import unittest

try:
    import numpy as np
    _FAKE_NP = None
except ModuleNotFoundError:  # pragma: no cover - lightweight stub for bare Python envs
    class _FakeArray:
        def __init__(self, fill=0, shape=(720, 1280, 3)):
            self._fill = fill
            self._shape = shape
            self.shape = shape
            self.ndim = len(shape)

        def __getitem__(self, item):
            return self

        def max(self, axis=None):
            return self

    class _FakeNp(types.ModuleType):
        def zeros(self, shape, dtype=None):
            return _FakeArray(0, shape)

        def full(self, shape, fill_value, dtype=None):
            return _FakeArray(fill_value, shape)

        def median(self, arr):
            return float(arr._fill)

        def ascontiguousarray(self, arr):
            return arr

    _FAKE_NP = _FakeNp("numpy")
    np = _FAKE_NP

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT
REWARD_SCREEN_PATH = os.path.join(SRC, "tasks", "Delegation", "reward_screen.py")


class _StubWord:
    def __init__(self, text, score, box=None):
        self.ocr_text = text
        self.score = score
        self.box = box


class _StubOcr:
    def __init__(self, text, conf, words=None, detect_results=None):
        self.text = text
        self.conf = conf
        self.words = list(words or [])
        self.detect_results = list(detect_results) if detect_results is not None else None

    def detect_and_ocr(self, crop):
        if self.detect_results is not None:
            return self.detect_results.pop(0) if self.detect_results else []
        return self.words

    def ocr_single_line(self, line):
        return self.text, self.conf


def _load_reward_screen(ocr_text="…全京都的猫比我想象中多呢·。，", ocr_conf=0.826, words=None, detect_results=None):
    for mod in list(sys.modules):
        if mod in ("tasks", "tasks.Delegation", "tasks.Delegation.assets", "tasks.Delegation.reward_screen",
                   "module.ocr", "module.ocr.models"):
            sys.modules.pop(mod, None)

    assets_cls = type("DelegationAssets", (), {
        "I_REWARDS_CHAT": object(),
        "I_REWARDS_DONE": object(),
        "I_D_BACK": object(),
    })

    stub_ocr = _StubOcr(ocr_text, ocr_conf, words, detect_results)
    if _FAKE_NP is not None:
        sys.modules["numpy"] = _FAKE_NP
    for name, attrs in (
        ("tasks", {}),
        ("tasks.Delegation", {}),
        ("tasks.Delegation.assets", {"DelegationAssets": assets_cls}),
        ("module", {"__path__": [os.path.join(SRC, "module")]}),
        ("module.ocr", {"__path__": [os.path.join(SRC, "module", "ocr")]}),
        ("module.ocr.models", {"get_ocr_model": lambda: stub_ocr}),
    ):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m

    spec = importlib.util.spec_from_file_location("tasks.Delegation.reward_screen", REWARD_SCREEN_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, assets_cls


class TestDelegationDialogue(unittest.TestCase):
    def setUp(self):
        self._saved_modules = dict(sys.modules)

    def tearDown(self):
        for name in list(sys.modules):
            if name not in self._saved_modules:
                sys.modules.pop(name, None)
        for name, mod in self._saved_modules.items():
            if sys.modules.get(name) is not mod:
                sys.modules[name] = mod
    def _make_task(self, appear_chat=True, panel_fill=3):
        image = np.full((720, 1280, 3), panel_fill, dtype="uint8")
        return types.SimpleNamespace(
            device=types.SimpleNamespace(image=image),
            appear=lambda target: appear_chat,
        )

    def test_ellipsis_dialogue_with_0826_conf_passes_via_fallback(self):
        rs, _ = _load_reward_screen("…全京都的猫比我想象中多呢·。，", 0.826)
        self.assertAlmostEqual(rs.DIALOGUE_OCR_CONFIDENCE, 0.72)
        self.assertEqual(rs.DIALOGUE_DETECT_BOX, (290, 605, 980, 695))
        self.assertEqual(rs.dialogue_text(self._make_task()), "全京都的猫比我想象中多呢")

    def test_two_line_ibuki_dialogue_via_detect_and_ocr(self):
        words = [
            _StubWord("以后我就是你们的猫老大", 0.998, [(360, 20), (650, 20), (650, 42), (360, 42)]),
            _StubWord("了~！", 0.760, [(10, 52), (60, 52), (60, 74), (10, 74)]),
            _StubWord("听好了，", 0.938, [(10, 20), (90, 20), (90, 42), (10, 42)]),
            _StubWord("你们这些蠢猫，", 0.939, [(100, 20), (260, 20), (260, 42), (100, 42)]),
        ]
        rs, _ = _load_reward_screen(ocr_text="fallback", ocr_conf=0.50, words=words)
        self.assertEqual(
            rs.dialogue_text(self._make_task()),
            "听好了你们这些蠢猫以后我就是你们的猫老大了",
        )

    def test_low_confidence_detect_words_fall_back_to_single_line(self):
        words = [
            _StubWord("噪声片段", 0.40),
            _StubWord("短", 0.95),
        ]
        rs, _ = _load_reward_screen("这是单行兜底对白", 0.80, words=words)
        self.assertEqual(rs.dialogue_text(self._make_task()), "这是单行兜底对白")

    def test_low_confidence_rejected(self):
        rs, _ = _load_reward_screen("全京都的猫比我想象中多呢", 0.71)
        self.assertIsNone(rs.dialogue_text(self._make_task()))

    def test_missing_chat_anchor_rejected(self):
        rs, _ = _load_reward_screen("全京都的猫比我想象中多呢", 0.95)
        self.assertIsNone(rs.dialogue_text(self._make_task(appear_chat=False)))

    def test_bright_panel_rejected(self):
        rs, _ = _load_reward_screen("全京都的猫比我想象中多呢", 0.95)
        self.assertIsNone(rs.dialogue_text(self._make_task(panel_fill=120)))

    def test_fewer_than_four_cjk_chars_rejected(self):
        rs, _ = _load_reward_screen("abc猫猫猫123", 0.95)
        self.assertIsNone(rs.dialogue_text(self._make_task()))

    def test_short_active_dialogue_relaxed_mode_and_gates(self):
        # Short Chinese text like "好的！" and ellipsis "……" pass ONLY when min_cjk=1, allow_ellipsis=True
        rs, _ = _load_reward_screen("好的！", 0.95)
        self.assertIsNone(rs.dialogue_text(self._make_task()))
        self.assertEqual(rs.dialogue_text(self._make_task(), min_cjk=1, allow_ellipsis=True), "好的")
        self.assertIsNone(rs.dialogue_text(self._make_task(appear_chat=False), min_cjk=1, allow_ellipsis=True))
        self.assertIsNone(rs.dialogue_text(self._make_task(panel_fill=120), min_cjk=1, allow_ellipsis=True))

        rs2, _ = _load_reward_screen("……", 0.92)
        self.assertIsNone(rs2.dialogue_text(self._make_task()))
        self.assertEqual(rs2.dialogue_text(self._make_task(), min_cjk=1, allow_ellipsis=True), "……")

        rs3, _ = _load_reward_screen("好的！", 0.65)
        self.assertIsNone(rs3.dialogue_text(self._make_task(), min_cjk=1, allow_ellipsis=True))


class TestDelegationButtons(unittest.TestCase):
    def test_back_button_ignores_background_map_pin_outside_inner_rect(self):
        words = [
            _StubWord("返回", 0.9951, [[62.0, 46.0], [116.0, 48.0], [115.0, 74.0], [61.0, 72.0]]),
            _StubWord("完成", 0.6006, [[74.0, 89.0], [131.0, 88.0], [131.0, 108.0], [74.0, 109.0]]),
        ]
        rs, _ = _load_reward_screen(words=words)
        image = np.zeros((720, 1280, 3), dtype="uint8")
        self.assertEqual(
            rs.exact_button(image, rs.BACK_RECT, "返回", inner_rect=rs.BACK_INNER_RECT),
            (1003, 441),
        )

    def test_done_button_rejects_extra_price_inside_inner_rect(self):
        # Both words fall inside DONE_INNER_RECT = (970, 295, 1150, 368) relative to DONE_RECT (933, 265, ...)
        words = [
            _StubWord("完成任务", 0.99, [[62.0, 35.0], [160.0, 35.0], [160.0, 65.0], [62.0, 65.0]]),
            _StubWord("30", 0.95, [[165.0, 40.0], [195.0, 40.0], [195.0, 70.0], [165.0, 70.0]]),
        ]
        rs, _ = _load_reward_screen(words=words)
        image = np.zeros((720, 1280, 3), dtype="uint8")
        self.assertIsNone(
            rs.exact_button(image, rs.DONE_RECT, "完成任务", inner_rect=rs.DONE_INNER_RECT),
        )

    def test_done_button_ignores_background_text_outside_inner_rect(self):
        # '碎片' center is abs (1058, 375), outside DONE_INNER_RECT y2=368
        words = [
            _StubWord("完成任务", 0.9967, [[62.0, 35.0], [196.0, 58.0], [188.0, 99.0], [55.0, 76.0]]),
            _StubWord("碎片", 0.80, [[110.0, 102.0], [140.0, 102.0], [140.0, 118.0], [110.0, 118.0]]),
        ]
        rs, _ = _load_reward_screen(words=words)
        image = np.zeros((720, 1280, 3), dtype="uint8")
        self.assertEqual(
            rs.exact_button(image, rs.DONE_RECT, "完成任务", inner_rect=rs.DONE_INNER_RECT),
            (1058, 332),
        )

    def test_result_buttons_and_detail_back_with_background_pin(self):
        done_words = [
            _StubWord("完成任务", 0.9967, [[62.0, 35.0], [196.0, 58.0], [188.0, 99.0], [55.0, 76.0]]),
        ]
        back_words = [
            _StubWord("返回", 0.9951, [[62.0, 46.0], [116.0, 48.0], [115.0, 74.0], [61.0, 72.0]]),
            _StubWord("完成", 0.6006, [[74.0, 89.0], [131.0, 88.0], [131.0, 108.0], [74.0, 109.0]]),
        ]
        rs, assets_cls = _load_reward_screen(detect_results=[done_words, back_words, done_words, back_words])
        image = np.zeros((720, 1280, 3), dtype="uint8")
        task = types.SimpleNamespace(
            device=types.SimpleNamespace(image=image),
            appear=lambda target: target is assets_cls.I_REWARDS_DONE,
        )
        self.assertEqual(rs.result_buttons(task), ((1058, 332), (1003, 441)))
        self.assertEqual(rs.detail_back(task), (1003, 441))


if __name__ == "__main__":
    unittest.main()
