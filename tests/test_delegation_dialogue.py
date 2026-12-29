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


class _FakeParchmentCanvas:
    """Pure-Python 720x1280 RGB canvas for testing choice bubble detection without numpy."""

    def __init__(self, rects=(), panel_fill=5):
        self.shape = (720, 1280, 3)
        self.ndim = 3
        self._rects = list(rects)
        self._panel_fill = panel_fill

    def rgb_at(self, x, y):
        for x1, y1, x2, y2, rgb in self._rects:
            if x1 <= x < x2 and y1 <= y < y2:
                return rgb
        return (40, 38, 30)

    def __getitem__(self, item):
        # Support image[600:690, 300:960] -> bright/dark panel stub, and crop slice
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[0], slice):
            if item[0].start == 600 and item[0].stop == 690:
                return _PanelStub(self._panel_fill)
        return self


class _PanelStub:
    def __init__(self, fill):
        self._fill = fill
        self.size = 100

    def max(self, axis=None):
        if _FAKE_NP is not None:
            return self
        return np.full((90, 660), self._fill, dtype="uint8")


class TestDelegationChoiceBubble(unittest.TestCase):
    PARCHMENT = (223, 204, 168)

    def setUp(self):
        self._saved_modules = dict(sys.modules)

    def tearDown(self):
        for name in list(sys.modules):
            if name not in self._saved_modules:
                sys.modules.pop(name, None)
        for name, mod in self._saved_modules.items():
            if sys.modules.get(name) is not mod:
                sys.modules[name] = mod

    def _make_canvas(self, rects=(), panel_fill=5):
        if _FAKE_NP is None:
            img = np.full((720, 1280, 3), 40, dtype="uint8")
            img[600:690, 300:960] = panel_fill
            for x1, y1, x2, y2, rgb in rects:
                img[y1:y2, x1:x2] = rgb
            return img
        return _FakeParchmentCanvas(rects=rects, panel_fill=panel_fill)

    def _make_task(self, image, assets_cls, *, chat=True, done=False, back=False):
        def appear(target):
            if target is assets_cls.I_REWARDS_CHAT:
                return chat
            if target is assets_cls.I_REWARDS_DONE:
                return done
            if target is assets_cls.I_D_BACK:
                return back
            return False

        return types.SimpleNamespace(
            device=types.SimpleNamespace(image=image),
            appear=appear,
        )

    def test_detects_horizontal_choice_bubble_before_tilted_bubble(self):
        # Bubble 1 (top, taller/tilted aspect) and Bubble 2 (bottom, flatter horizontal aspect)
        rects = [
            (804, 190, 1216, 350, self.PARCHMENT),
            (660, 374, 1076, 510, self.PARCHMENT),
        ]
        words_b2 = [_StubWord("……为什么要这么说？", 0.934, [(110, 55), (300, 55), (300, 88), (110, 88)])]
        words_b1 = [_StubWord("你也曾经追寻过「家」的温暖吗？", 0.99, [(60, 60), (350, 60), (350, 110), (60, 110)])]
        rs, assets_cls = _load_reward_screen(detect_results=[words_b2, words_b1])
        img = self._make_canvas(rects=rects)

        found = rs.find_choice_bubble_rects(img)
        self.assertEqual(len(found), 2)
        # Bubble 2 (horizontal) is ordered first
        self.assertLess(found[0][0], found[1][0])

        choice = rs.dialogue_choice(self._make_task(img, assets_cls))
        self.assertIsNotNone(choice)
        (cx, cy), label = choice
        self.assertEqual(label, "为什么要这么说")
        self.assertTrue(660 <= cx <= 1076 and 374 <= cy <= 510)

    def test_falls_back_to_second_bubble_when_first_fails_ocr(self):
        rects = [
            (804, 190, 1216, 350, self.PARCHMENT),
            (660, 374, 1076, 510, self.PARCHMENT),
        ]
        words_b2 = [_StubWord("低置信噪声", 0.45)]
        words_b1 = [_StubWord("你也曾经追寻过家的温暖吗", 0.98, [(70, 65), (330, 65), (330, 105), (70, 105)])]
        rs, assets_cls = _load_reward_screen(detect_results=[words_b2, words_b1])
        img = self._make_canvas(rects=rects)

        choice = rs.dialogue_choice(self._make_task(img, assets_cls))
        self.assertIsNotNone(choice)
        (cx, cy), label = choice
        self.assertEqual(label, "你也曾经追寻过家的温暖吗")
        self.assertTrue(804 <= cx <= 1216 and 190 <= cy <= 350)

    def test_rejects_forbidden_fee_and_action_keywords(self):
        rects = [(660, 370, 1076, 510, self.PARCHMENT)]
        for forbidden in ("完成任务", "30勾玉完成", "返回", "召回式神", "取消"):
            rs, assets_cls = _load_reward_screen(detect_results=[[_StubWord(forbidden, 0.99)]])
            img = self._make_canvas(rects=rects)
            self.assertIsNone(rs.dialogue_choice(self._make_task(img, assets_cls)), forbidden)

    def test_safety_gates_and_small_button_rejection(self):
        rects = [(660, 370, 1076, 510, self.PARCHMENT)]
        words = [_StubWord("为什么要这么说", 0.95)]
        rs, assets_cls = _load_reward_screen(detect_results=[words, words, words, words, words])
        img = self._make_canvas(rects=rects)

        self.assertIsNone(rs.dialogue_choice(self._make_task(img, assets_cls, chat=False)))
        self.assertIsNone(rs.dialogue_choice(self._make_task(img, assets_cls, done=True)))
        self.assertIsNone(rs.dialogue_choice(self._make_task(img, assets_cls, back=True)))
        bright_img = self._make_canvas(rects=rects, panel_fill=120)
        self.assertIsNone(rs.dialogue_choice(self._make_task(bright_img, assets_cls)))

        # Small parchment button (138x51 like I_D_BACK) must be filtered out before OCR
        small_btn_img = self._make_canvas(rects=[(940, 415, 1078, 466, self.PARCHMENT)])
        self.assertEqual(rs.find_choice_bubble_rects(small_btn_img), [])
        self.assertIsNone(rs.dialogue_choice(self._make_task(small_btn_img, assets_cls)))


if __name__ == "__main__":
    unittest.main()
