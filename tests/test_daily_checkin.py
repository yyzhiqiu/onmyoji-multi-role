"""签到逻辑桩测试：在引擎容器内跑，cwd=/app/OnmyojiAutoScript。
测的是已部署的 tasks/KekkaiUtilize/script_task.py。

    docker exec -w /app/OnmyojiAutoScript onmyoji-oas-engine python tests/test_daily_checkin.py
"""
import os
from pathlib import Path
import sys, types, importlib.util, unittest
import cv2

OAS = os.environ.get("OAS_ROOT", str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, OAS)

# 只桩掉重依赖，保留真实 RuleImage / logger / exception / cv2。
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


class FakeReplace:
    pass

stub_mod("tasks", __path__=[])
stub_mod("tasks.GameUi", __path__=[])
stub_mod("tasks.GameUi.game_ui", GameUi=FakeGameUi)
stub_mod("tasks.KekkaiUtilize", __path__=[])
stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=FakeAssets)
class _ShikigamiClass:
    N = "N"


class _SelectFriendList:
    SAME_SERVER = "SAME_SERVER"


stub_mod("tasks.KekkaiUtilize.config",
         UtilizeRule=object, SelectFriendList=_SelectFriendList)
stub_mod("tasks.KekkaiUtilize.utils",
         CardClass=object, target_to_card_class=lambda *a, **k: None)
stub_mod("tasks.Component", __path__=[])
stub_mod("tasks.Component.ReplaceShikigami", __path__=[])
stub_mod("tasks.Component.ReplaceShikigami.replace_shikigami",
         ReplaceShikigami=FakeReplace)
stub_mod("tasks.GameUi.default_pages", friend_foster_list=object)
stub_mod("tasks.GameUi.page", page_main=object(), page_guild=object(),
         page_own_growth=object(), page_own_realm=object(),
         page_friend_realm=object(), page_friend_growth=object())
stub_mod("tasks.Utils", __path__=[])
stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass)

spec = importlib.util.spec_from_file_location(
    "kekkai_under_test", f"{OAS}/tasks/KekkaiUtilize/script_task.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
ScriptTask = mod.ScriptTask


class FakeDevice:
    def __init__(self, image=None):
        self.image = image
        self.clicks = []

    def click(self, x, y, control_name=None):
        self.clicks.append((x, y, control_name))


def make_task(image=None):
    obj = ScriptTask.__new__(ScriptTask)
    obj.device = FakeDevice(image)
    obj._checkin_note = None
    obj.result_message = None
    obj._screenshots = 0
    obj.goto_calls = []
    obj.goto_page = lambda page: obj.goto_calls.append(page)
    obj.screenshot = lambda: setattr(obj, "_screenshots", obj._screenshots + 1)
    obj._dismiss_affairs_guide = lambda: None
    return obj


def load_shot(name):
    # 真机 device.image 是 RGB（adb.py 里 BGR2RGB），测试用图同样转 RGB。
    path = f"{OAS}/matchtest/shots/{name}"
    if not os.path.isfile(path):
        raise unittest.SkipTest(f"fixture shot not present: {path}")
    return cv2.cvtColor(cv2.imread(path), cv2.COLOR_BGR2RGB)


class MatchButtonTests(unittest.TestCase):
    def test_row_button_pick(self):
        obj = make_task(load_shot("emu-signin2.png"))
        self.assertEqual(obj._match_complete_button(545), (1033, 545))
        self.assertEqual(obj._match_complete_button(164), (1033, 164))
        self.assertEqual(obj._match_complete_button(291), (1033, 291))

    def test_never_picks_one_click_complete(self):
        obj = make_task(load_shot("emu-signin2.png"))
        for row_y in (164, 291, 545):
            got = obj._match_complete_button(row_y)
            self.assertIsNotNone(got)
            self.assertLess(got[0], 1120, "不应点到右下角“一键完成”")


class FlowTests(unittest.TestCase):
    def _scripted(self, obj, appear_map, wait_map=None):
        """appear 按规则名查表；wait_map 缺省时与 appear_map 一致。"""
        wait_map = wait_map if wait_map is not None else appear_map

        def appear(target):
            return appear_map.get(target.name, False)

        def appear_then_click(target, *a, **k):
            if appear_map.get(target.name, False):
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        obj.appear = appear
        obj.appear_then_click = appear_then_click
        obj._wait_appear = lambda target, timeout=10: wait_map.get(target.name, False)

    def test_no_icon_no_button_skips_without_click(self):
        # 发光图标和事务按钮都找不到（不在庭院/进不了面板），跳过且不点任何东西
        obj = make_task(load_shot("emu-yard4.png"))
        obj.appear = lambda target: False
        self.assertIsNone(obj.maybe_daily_checkin())
        self.assertEqual(obj.device.clicks, [])
        self.assertTrue(obj.goto_calls)

    def test_no_glow_but_row_present_claims(self):
        # 2026-11-25 00:02 回归：签到已刷新但发光图标不亮，只认图标会漏领。
        # 没图标时改用事务按钮进面板，日常页里“每日一签”行在就要领。
        # 本用例测旧的逐行领取路径，把一键完成桩掉（否则真机截图上的 OCR 会走新路径）。
        obj = make_task(load_shot("emu-signin2.png"))
        obj._click_onekey_complete = lambda: False
        appear_map = {"DC_ICON": False, "DC_AFFAIRS_BTN": True,
                      "DC_AFFAIRS_TITLE": True, "DC_FORTUNE_CLOSE": True}
        # DC_SIGN_ROW：新流程在点一键完成前先记一次行在不在（row_before），回退时
        # 再查一次，所以前两次调用都要返回 True，第 3 次（领完复查）返回 False。
        row_calls = {"n": 0}

        def appear(target):
            if target.name == "DC_SIGN_ROW":
                row_calls["n"] += 1
                return row_calls["n"] <= 2
            return appear_map.get(target.name, False)

        def appear_then_click(target, *a, **k):
            if target.name in ("DC_AFFAIRS_BTN", "DC_FORTUNE_CLOSE"):
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        obj.appear = appear
        obj.appear_then_click = appear_then_click
        obj._wait_appear = lambda target, timeout=10: target.name in (
            "DC_AFFAIRS_TITLE", "DC_FORTUNE_CLOSE")
        mod.DC_SIGN_ROW.roi_front = [455, 545, 214, 74]
        self.assertEqual(obj.maybe_daily_checkin(), "每日签到已完成")
        # coord() 在 roi_front 内随机取点，只断言落在事务按钮框内
        btn_clicks = [c for c in obj.device.clicks if c[2] == "DC_AFFAIRS_BTN"]
        self.assertEqual(len(btn_clicks), 1)
        self.assertTrue(798 <= btn_clicks[0][0] <= 860)
        self.assertTrue(397 <= btn_clicks[0][1] <= 459)
        self.assertIn((1155, 180, "庭院事务日常页签"), obj.device.clicks)
        self.assertIn((1033, 545, "每日一签完成"), obj.device.clicks)

    def test_full_claim_path(self):
        # 本用例测旧的逐行领取路径，把一键完成桩掉（否则真机截图上的 OCR 会走新路径）。
        obj = make_task(load_shot("emu-signin2.png"))
        obj._click_onekey_complete = lambda: False
        appear_map = {"DC_ICON": True, "DC_AFFAIRS_TITLE": True,
                      "DC_FORTUNE_CLOSE": True}
        # DC_SIGN_ROW：新流程在点一键完成前先记一次行在不在（row_before），回退时
        # 再查一次，所以前两次调用都要返回 True，第 3 次（领完复查）返回 False。
        row_calls = {"n": 0}

        def appear(target):
            if target.name == "DC_SIGN_ROW":
                row_calls["n"] += 1
                return row_calls["n"] <= 2
            return appear_map.get(target.name, False)

        def appear_then_click(target, *a, **k):
            if target.name in ("DC_ICON", "DC_FORTUNE_CLOSE"):
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        obj.appear = appear
        obj.appear_then_click = appear_then_click
        obj._wait_appear = lambda target, timeout=10: target.name in (
            "DC_AFFAIRS_TITLE", "DC_FORTUNE_CLOSE")
        # 让 DC_SIGN_ROW.coord() 返回实测行中心
        mod.DC_SIGN_ROW.roi_front = [455, 545, 214, 74]
        self.assertEqual(obj.maybe_daily_checkin(), "每日签到已完成")
        self.assertIn((1155, 180, "庭院事务日常页签"), obj.device.clicks)
        self.assertIn((1033, 545, "每日一签完成"), obj.device.clicks)

    def test_exception_isolated(self):
        obj = make_task()
        obj.appear = lambda target: (_ for _ in ()).throw(RuntimeError("boom"))
        self.assertIsNone(obj.maybe_daily_checkin())

    def test_append_note(self):
        obj = make_task()
        obj._checkin_note = "每日签到已完成"
        obj._append_checkin_note()
        self.assertEqual(obj.result_message, "每日签到已完成")
        obj.result_message = "已有寄养，已复查寄养位"
        obj._append_checkin_note()
        self.assertEqual(obj.result_message, "已有寄养，已复查寄养位；每日签到已完成")
        obj._checkin_note = None
        obj._append_checkin_note()
        self.assertEqual(obj.result_message, "已有寄养，已复查寄养位；每日签到已完成")


class OneKeyTests(unittest.TestCase):
    """一键完成优先：2026-11-25 用户确认改版后庭院事务日常页右下角“一键完成”
    会顺带领掉每日一签，不用再逐行找签到行；找不到、或点完行还在时回退旧路径。
    """

    def _scripted_onekey(self, obj, row_calls_true):
        obj._click_onekey_complete = lambda: (
            obj.device.click(1162, 635, "庭院事务一键完成"), True)[1]
        appear_map = {"DC_ICON": True, "DC_AFFAIRS_TITLE": True,
                      "DC_FORTUNE_CLOSE": True}
        row_calls = {"n": 0}

        def appear(target):
            if target.name == "DC_SIGN_ROW":
                row_calls["n"] += 1
                return row_calls["n"] <= row_calls_true
            return appear_map.get(target.name, False)

        def appear_then_click(target, *a, **k):
            if target.name in ("DC_ICON", "DC_FORTUNE_CLOSE"):
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        obj.appear = appear
        obj.appear_then_click = appear_then_click
        obj._wait_appear = lambda target, timeout=10: target.name in (
            "DC_AFFAIRS_TITLE", "DC_FORTUNE_CLOSE")
        mod.DC_SIGN_ROW.roi_front = [455, 545, 214, 74]

    def test_onekey_claims_signin(self):
        # 点一键完成领掉签到：行在 → 点一键 → 行消失，不再逐行点“每日一签”完成按钮
        obj = make_task(load_shot("emu-signin2.png"))
        self._scripted_onekey(obj, row_calls_true=1)
        self.assertEqual(obj.maybe_daily_checkin(), "每日签到已完成")
        self.assertIn((1162, 635, "庭院事务一键完成"), obj.device.clicks)
        self.assertNotIn((1033, 545, "每日一签完成"), obj.device.clicks)
        self.assertIn((1155, 180, "庭院事务日常页签"), obj.device.clicks)

    def test_onekey_fallback_when_row_remains(self):
        # 点完一键完成签到行还在，回退到旧的逐行点“每日一签”完成按钮
        obj = make_task(load_shot("emu-signin2.png"))
        self._scripted_onekey(obj, row_calls_true=3)
        self.assertEqual(obj.maybe_daily_checkin(), "每日签到已完成")
        self.assertIn((1162, 635, "庭院事务一键完成"), obj.device.clicks)
        self.assertIn((1033, 545, "每日一签完成"), obj.device.clicks)

    def test_onekey_button_found_by_ocr(self):
        # 真机截图 emu-signin2.png：右下角圆形“一键完成”按钮，“一键/完成”两行字，
        # OCR 应找到并点到圆心附近（约 1162,635）；行按钮的“完成”在 x≈1041，不应误命中
        obj = make_task(load_shot("emu-signin2.png"))
        self.assertTrue(obj._click_onekey_complete())
        clicks = [c for c in obj.device.clicks if c[2] == "庭院事务一键完成"]
        self.assertEqual(len(clicks), 1)
        self.assertTrue(1100 <= clicks[0][0] <= 1230)
        self.assertTrue(580 <= clicks[0][1] <= 700)


class MaskedButtonTests(unittest.TestCase):
    """事务按钮掩码匹配：2026-11-25 01:21/03:38/04:41 三个角色漏签，
    都是 62x62 裁切里大半是庭院背景、到别的庭院认不出。掩码只留徽章圆盘。
    """

    def _button(self):
        btn = mod.DC_AFFAIRS_BTN
        btn.file = f"{OAS}/tasks/KekkaiUtilize/daily_checkin/dc_affairs_btn.png"
        btn.refresh()
        return btn

    def test_masked_button_ignores_background(self):
        import numpy as np
        from module.atom.image import RuleImage
        btn = self._button()
        self.assertEqual(btn.method, "Masked template matching")
        self.assertIsNotNone(btn.mask, "掩码文件缺失（dc_affairs_btn_mask.png）")
        tpl = btn.image
        mask = btn.mask
        rng = np.random.default_rng(7)
        bg = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
        comp = bg.copy()
        comp[200:262, 300:362][mask > 0] = tpl[mask > 0]
        orig_roi = list(btn.roi_front)
        try:
            self.assertTrue(btn.match(comp), "掩码匹配应在换背景后仍命中")
            self.assertEqual(btn.front_center(), (331, 231))
        finally:
            btn.roi_front = orig_roi
        # 对照：同一张合成图，普通匹配（旧方法）必须低于阈值——这就是别的庭院失效的原因
        plain = RuleImage(roi_front=(798, 397, 62, 62), roi_back=(0, 0, 1280, 720),
                          method="Template matching", threshold=0.8, file=btn.file)
        self.assertFalse(plain.match(comp))

    def test_masked_button_negative(self):
        import numpy as np
        btn = self._button()
        rng = np.random.default_rng(7)
        bg = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
        self.assertFalse(btn.match(bg), "无按钮的画面不应命中")


class FortuneSlipTests(unittest.TestCase):
    """运签面板关闭：2026-11-26 08:22 角色丁一键完成领签后，运签面板 5 秒等不到
    X 就跳过，面板留在屏上把寄养导航卡死（Page detect miss 循环、最后触发连点
    保护延后 15 分钟）。改成等 15 秒、点 X 后复查、关不掉不认领。
    """

    def test_fortune_close_matches_real_slip(self):
        # 真机帧 fortune-slip.png：2026-11-26 08:28 运签面板（第235签 半吉），
        # 右上角 X 模板应命中，点的位置落在 X 图标内（842-902, 78-142）。
        obj = make_task(load_shot("fortune-slip.png"))
        obj.appear = lambda target: target.match(obj.device.image)
        self.assertTrue(obj.appear(mod.DC_FORTUNE_CLOSE))
        x, y = mod.DC_FORTUNE_CLOSE.coord()
        self.assertTrue(842 <= x <= 902, (x, y))
        self.assertTrue(78 <= y <= 142, (x, y))
        mod.DC_FORTUNE_CLOSE.roi_front = [872, 110, 60, 64]

    def _scripted_slip(self, obj, title_calls_true):
        """_wait_appear：运签 X 一直在；标题在第 title_calls_true 次调用时出现。"""
        title_calls = {"n": 0}

        def wait(target, timeout=10):
            if target.name == "DC_FORTUNE_CLOSE":
                return True
            if target.name == "DC_AFFAIRS_TITLE":
                title_calls["n"] += 1
                return title_calls["n"] >= title_calls_true
            return False

        obj._wait_appear = wait
        obj.appear = lambda target: target.name == "DC_FORTUNE_CLOSE"

        def appear_then_click(target, *a, **k):
            x, y = target.coord()
            obj.device.click(x, y, control_name=target.name)
            return True

        obj.appear_then_click = appear_then_click

    def test_close_retries_until_title(self):
        # 前 2 次点 X 标题还没回，第 3 次兜底点左侧空白处 (80, 360) 回到标题：返回 True。
        obj = make_task()
        self._scripted_slip(obj, title_calls_true=3)
        self.assertTrue(obj._close_fortune_slip(timeout=15))
        fortune_clicks = [c for c in obj.device.clicks
                          if c[2] == "DC_FORTUNE_CLOSE"]
        blank_clicks = [c for c in obj.device.clicks
                        if (c[0], c[1]) == (80, 360)]
        self.assertEqual(len(fortune_clicks), 2)
        self.assertEqual(len(blank_clicks), 1)

    def test_close_returns_false_when_no_slip(self):
        # 运签面板始终没出现：返回 False，不点任何东西。
        obj = make_task()
        obj._wait_appear = lambda target, timeout=10: False
        obj.appear = lambda target: False
        self.assertFalse(obj._close_fortune_slip(timeout=15))
        self.assertEqual(obj.device.clicks, [])

    def test_onekey_does_not_claim_when_slip_stuck(self):
        # 一键完成点了、运签面板关不掉：不认领、不回退逐行点，留给下次重试。
        obj = make_task(load_shot("emu-signin2.png"))
        obj._click_onekey_complete = lambda: (
            obj.device.click(1162, 635, "庭院事务一键完成"), True)[1]
        obj._close_fortune_slip = lambda timeout=15: False
        appear_map = {"DC_ICON": True, "DC_AFFAIRS_TITLE": True,
                      "DC_FORTUNE_CLOSE": True, "DC_SIGN_ROW": True}

        def appear(target):
            return appear_map.get(target.name, False)

        def appear_then_click(target, *a, **k):
            if target.name in ("DC_ICON", "DC_FORTUNE_CLOSE"):
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        obj.appear = appear
        obj.appear_then_click = appear_then_click
        obj._wait_appear = lambda target, timeout=10: target.name in (
            "DC_AFFAIRS_TITLE", "DC_FORTUNE_CLOSE")
        mod.DC_SIGN_ROW.roi_front = [455, 545, 214, 74]
        self.assertIsNone(obj.maybe_daily_checkin())
        self.assertIn((1162, 635, "庭院事务一键完成"), obj.device.clicks)
        self.assertNotIn((1033, 545, "每日一签完成"), obj.device.clicks)


class BlankAreaSlipTests(unittest.TestCase):
    """“点击空白处关闭”版运签面板：2026-11-27 04:01 角色丙寄养签到后弹出，
    X 按钮模板匹配 -0.097、认不出，面板底部写“点击空白处关闭”。X 等不到时
    改走 OCR 认面板、点面板外空白处 (80, 360) 关掉。"""

    def _install_fake_ocr(self, words_fn):
        """把 module.ocr.models 换成桩；words_fn() 每次调用返回当前 OCR 词表。"""
        import types as _types
        saved = {}
        for name in ("module", "module.ocr", "module.ocr.models"):
            if name in sys.modules:
                saved[name] = sys.modules[name]
        fake_models = _types.ModuleType("module.ocr.models")
        fake_models.get_ocr_model = lambda: _FakeOCRWords(words_fn)
        sys.modules["module"] = _types.ModuleType("module")
        sys.modules["module"].__path__ = []
        sys.modules["module.ocr"] = _types.ModuleType("module.ocr")
        sys.modules["module.ocr"].__path__ = []
        sys.modules["module.ocr.models"] = fake_models
        return saved

    def _restore_fake_ocr(self, saved):
        for name in ("module", "module.ocr", "module.ocr.models"):
            sys.modules.pop(name, None)
        sys.modules.update(saved)

    def test_close_falls_back_to_blank_area(self):
        # X 始终不出现，但 OCR 认到“点击空白处关闭”：点 (80, 360) 一次，
        # 面板消失、庭院事务标题回来，返回 True。
        import numpy as _np
        state = {"closed": False}

        def words_fn():
            if state["closed"]:
                return []
            return [fake_word("第473签", 0.99, 542, 135),
                    fake_word("解签", 1.00, 899, 470),
                    fake_word("点击空白处关闭", 1.00, 641, 693)]

        obj = make_task(_np.zeros((720, 1280, 3), dtype=_np.uint8))
        obj._wait_appear = lambda target, timeout=10: (
            False if target.name == "DC_FORTUNE_CLOSE" else True)
        obj.appear = lambda target: False
        saved = self._install_fake_ocr(words_fn)
        try:
            orig_click = obj.device.click

            def click(x, y, control_name=None):
                orig_click(x, y, control_name)
                if (x, y) == (80, 360):
                    state["closed"] = True

            obj.device.click = click
            self.assertTrue(obj._close_fortune_slip(timeout=15))
        finally:
            self._restore_fake_ocr(saved)
        self.assertIn((80, 360, "关闭运签面板（点空白处）"), obj.device.clicks)

    def test_close_blank_area_returns_false_when_panel_stays(self):
        # X 不出现，OCR 一直认到“点击空白处关闭”：点 3 次空白处仍在，返回 False。
        import numpy as _np

        def words_fn():
            return [fake_word("点击空白处关闭", 1.00, 641, 693)]

        obj = make_task(_np.zeros((720, 1280, 3), dtype=_np.uint8))
        obj._wait_appear = lambda target, timeout=10: False
        obj.appear = lambda target: False
        saved = self._install_fake_ocr(words_fn)
        try:
            self.assertFalse(obj._close_fortune_slip(timeout=15))
        finally:
            self._restore_fake_ocr(saved)
        blank_clicks = [c for c in obj.device.clicks if (c[0], c[1]) == (80, 360)]
        self.assertEqual(len(blank_clicks), 3)

    def test_close_returns_false_when_no_slip_no_text(self):
        # X 不出现，OCR 也认不到面板文字：返回 False，不点任何东西。
        obj = make_task()
        obj._wait_appear = lambda target, timeout=10: False
        obj.appear = lambda target: False
        saved = self._install_fake_ocr(lambda: [])
        try:
            self.assertFalse(obj._close_fortune_slip(timeout=15))
        finally:
            self._restore_fake_ocr(saved)
        self.assertEqual(obj.device.clicks, [])


class MaxLevelExtractPromptTests(unittest.TestCase):
    """结界满级式神提取确认框（“您在结界中放置的式神已满级，请确认是否提取？”）：
    2026-12-03 在雅乐之邦·角色丙实测，“一键完成”会立刻弹出该弹窗并遮挡
    每日一签行与返回按钮；自动点「取消」即可继续跑完一键完成和后续运签。"""

    def test_real_frame_finds_cancel_not_confirm(self):
        obj = make_task(load_shot("affairs-maxlv-confirm.png"))
        point = obj._find_max_level_extract_cancel()
        self.assertIsNotNone(point)
        cx, cy = point
        # 实测「取消」中心 (535, 424)，「确认」在 (743, 423)，绝不能误点确认。
        self.assertTrue(500 <= cx <= 570, point)
        self.assertTrue(400 <= cy <= 450, point)

    def test_negative_real_frame_returns_none(self):
        obj = make_task(load_shot("emu-signin2.png"))
        self.assertIsNone(obj._find_max_level_extract_cancel())

    def test_onekey_dismisses_popup_and_completes_checkin(self):
        state = {"popup": False, "sign_gone": False}
        confirm_words = [
            fake_word("您在结界中放置的式神已满", 0.94, 637, 299),
            fake_word("级，请确认是否提取？", 0.93, 638, 334),
            fake_word("取消", 0.99, 535, 424),
            fake_word("确认", 0.98, 743, 423),
        ]

        obj = make_task(load_shot("emu-signin2.png"))
        obj._click_onekey_complete = lambda: (
            obj.device.click(1162, 634, "庭院事务一键完成"),
            state.update({"popup": True}),
            True,
        )[-1]
        appear_map = {"DC_ICON": True, "DC_AFFAIRS_TITLE": True}

        def appear(target):
            if target.name == "DC_SIGN_ROW":
                return not state["popup"] and not state["sign_gone"]
            if target.name == "DC_FORTUNE_CLOSE":
                return state["sign_gone"]
            return appear_map.get(target.name, False)

        def appear_then_click(target, *a, **k):
            if target.name in ("DC_ICON", "DC_FORTUNE_CLOSE"):
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        obj.appear = appear
        obj.appear_then_click = appear_then_click
        obj._wait_appear = lambda target, timeout=10: (
            state["sign_gone"] if target.name == "DC_FORTUNE_CLOSE" else True
        )

        orig_click = obj.device.click

        def click(x, y, control_name=None):
            orig_click(x, y, control_name)
            if (x, y) == (535, 424):
                state["popup"] = False
                state["sign_gone"] = True

        obj.device.click = click
        ocr_helper = BlankAreaSlipTests()
        saved = ocr_helper._install_fake_ocr(
            lambda: confirm_words if state["popup"] else []
        )
        try:
            mod.DC_SIGN_ROW.roi_front = [455, 545, 214, 74]
            self.assertEqual(obj.maybe_daily_checkin(), "每日签到已完成")
        finally:
            ocr_helper._restore_fake_ocr(saved)
        self.assertIn((535, 424, "取消提取结界满级式神"), obj.device.clicks)
        self.assertNotIn((1033, 545, "每日一签完成"), obj.device.clicks)

    def test_delayed_popup_in_close_fortune_slip_retried_once(self):
        state = {"popup": True, "fortune": False, "wait_calls": 0}
        confirm_words = [
            fake_word("您在结界中放置的式神已满级，请确认是否提取？", 0.95, 640, 315),
            fake_word("取消", 0.99, 535, 424),
        ]
        obj = make_task(load_shot("emu-signin2.png"))

        def wait_appear(target, timeout=10):
            if target.name == "DC_FORTUNE_CLOSE":
                state["wait_calls"] += 1
                return state["fortune"]
            return True

        def appear(target):
            return target.name == "DC_FORTUNE_CLOSE" and state["fortune"]

        def appear_then_click(target, *a, **k):
            if target.name == "DC_FORTUNE_CLOSE" and state["fortune"]:
                x, y = target.coord()
                obj.device.click(x, y, control_name=target.name)
                return True
            return False

        orig_click = obj.device.click

        def click(x, y, control_name=None):
            orig_click(x, y, control_name)
            if (x, y) == (535, 424):
                state["popup"] = False
                state["fortune"] = True

        obj.device.click = click
        obj._wait_appear = wait_appear
        obj.appear = appear
        obj.appear_then_click = appear_then_click
        ocr_helper = BlankAreaSlipTests()
        saved = ocr_helper._install_fake_ocr(
            lambda: confirm_words if state["popup"] else []
        )
        try:
            self.assertTrue(obj._close_fortune_slip(timeout=15))
        finally:
            ocr_helper._restore_fake_ocr(saved)
        self.assertEqual(state["wait_calls"], 2)
        self.assertIn((535, 424, "取消提取结界满级式神"), obj.device.clicks)


def fake_word(text, score, cx, cy):
    import types as _types
    import numpy as _np
    return _types.SimpleNamespace(
        ocr_text=text, score=score,
        box=_np.array([[cx - 20, cy - 10], [cx + 20, cy - 10],
                       [cx + 20, cy + 10], [cx - 20, cy + 10]], dtype=float))


class _FakeOCRWords:
    def __init__(self, words_fn):
        self._words_fn = words_fn

    def detect_and_ocr(self, image):
        return self._words_fn()

    def ocr_single_line(self, image):
        return "", 0.0


if __name__ == "__main__":
    unittest.main(verbosity=2)
