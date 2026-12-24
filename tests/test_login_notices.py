"""切号等待弹窗桩测试：在引擎容器内跑，cwd=/app/OnmyojiAutoScript。
测的是已部署的 module/login_notices.py（_notice 与 LoginNotices.handle）。

    docker exec -w /app/OnmyojiAutoScript onmyoji-oas-engine python tests/test_login_notices.py

用图（服务器 matchtest/shots/，不进仓库）：
- assist-invite.png：2026-11-25 23:41 用户截图裁出的 1280x720 模拟器画面，
  庭院里的“协助悬赏封印”弹窗，接受 0.957、拒绝 0.949（实测）。
- auto-bonus-off.png：2026-11-26 08:07 用户截图裁出的 1280x720 模拟器画面，
  庭院里的“是否打开大人之前被自动关闭的加成？”弹窗，取消在 (540,406)。
- title-clean.png：2026-11-25 23:50 实机标题页，无任何弹窗（反向用例）。
未完成战斗提示目前没有真实截图：正向逻辑用桩 OCR 的 canned 词测，
真实弹窗的识别待下次出现时用日志（“登录弹窗 | 未完成战斗”）核对。
服务器压力过大提示同样没有真实截图（2026-11-26 17:32 用户截图是手机拍的
运维台预览，不是 1280x720 实机帧）：正向逻辑用桩 OCR 测，真实弹窗的识别
待下次出现时用日志（“登录弹窗 | 服务器压力过大”）核对。
运签面板（每日一签）同样没有真实截图：2026-11-27 04:01 角色丙寄养签到后
弹出的“点击空白处关闭”版面板只留了 OCR 词表（第473签/半吉/解签/点击空白
处关闭），X 按钮模板在该帧上匹配 -0.097。正向逻辑用桩 OCR 测，真实弹窗
的识别待下次出现时用日志（“登录弹窗 | 运签面板”）核对。
"""
import os
from pathlib import Path
import sys, types, importlib.util, unittest
import cv2
import numpy as np

OAS = os.environ.get("OAS_ROOT", str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, OAS)

spec = importlib.util.spec_from_file_location(
    "login_notices_under_test", f"{OAS}/module/login_notices.py")
ln = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ln)


def load_shot(name):
    # login_notices 输入为 BGR 1280x720，cv2.imread 直接就是 BGR。
    return cv2.imread(f"{OAS}/matchtest/shots/{name}")


def fake_word(text, score, cx, cy):
    return types.SimpleNamespace(
        ocr_text=text, score=score,
        box=np.array([[cx - 20, cy - 10], [cx + 20, cy - 10],
                      [cx + 20, cy + 10], [cx - 20, cy + 10]], dtype=float))


class _FakeOCR:
    def __init__(self, words):
        self._words = words

    def detect_and_ocr(self, image):
        return self._words

    def ocr_single_line(self, image):
        return "", 0.0


def install_fake_ocr(words):
    """把 module.ocr.models 换成桩，只影响本次调用内的懒加载 import。返回待恢复的旧表。"""
    saved = {}
    for name in ("module", "module.ocr", "module.ocr.models"):
        if name in sys.modules:
            saved[name] = sys.modules[name]
    fake_models = types.ModuleType("module.ocr.models")
    fake_models.get_ocr_model = lambda: _FakeOCR(words)
    sys.modules["module"] = types.ModuleType("module")
    sys.modules["module"].__path__ = []
    sys.modules["module.ocr"] = types.ModuleType("module.ocr")
    sys.modules["module.ocr"].__path__ = []
    sys.modules["module.ocr.models"] = fake_models
    return saved


def restore_fake_ocr(saved):
    for name in ("module", "module.ocr", "module.ocr.models"):
        sys.modules.pop(name, None)
    sys.modules.update(saved)


class AssistInviteTests(unittest.TestCase):
    def test_assist_invite_accepted(self):
        notice = ln._notice(load_shot("assist-invite.png"))
        self.assertIsNotNone(notice)
        name, point = notice
        self.assertEqual(name, "协助悬赏封印")
        # 实测接受按钮中心约 (865,474)；模板匹配回算的 roi_front 中心允许 ±15。
        self.assertTrue(850 <= point[0] <= 880, point)
        self.assertTrue(459 <= point[1] <= 489, point)

    def test_handle_clicks_accept_once(self):
        notices = ln.LoginNotices()
        clicks = []
        handled = notices.handle(load_shot("assist-invite.png"),
                                 lambda x, y: clicks.append((x, y)))
        self.assertTrue(handled)
        self.assertEqual(len(clicks), 1)
        self.assertTrue(850 <= clicks[0][0] <= 880)
        self.assertTrue(459 <= clicks[0][1] <= 489)


class TitleCleanTests(unittest.TestCase):
    def test_title_page_no_notice(self):
        self.assertIsNone(ln._notice(load_shot("title-clean.png")))

    def test_title_page_handle_returns_false(self):
        notices = ln.LoginNotices()
        self.assertFalse(notices.handle(load_shot("title-clean.png"),
                                        lambda x, y: None))


class AutoBonusTests(unittest.TestCase):
    def test_auto_bonus_off_clicks_cancel(self):
        notices = ln.LoginNotices()
        got = notices._auto_bonus_off(load_shot("auto-bonus-off.png"))
        self.assertIsNotNone(got)
        name, point = got
        self.assertEqual(name, "自动关闭的加成（点取消）")
        # 实测取消按钮中心约 (540,406)，允许 ±15。
        self.assertTrue(525 <= point[0] <= 555, point)
        self.assertTrue(391 <= point[1] <= 421, point)

    def test_auto_bonus_off_throttled(self):
        notices = ln.LoginNotices()
        img = load_shot("auto-bonus-off.png")
        first = notices._auto_bonus_off(img)
        second = notices._auto_bonus_off(img)
        self.assertIsNotNone(first)
        self.assertIsNone(second)

    def test_handle_clicks_cancel_once(self):
        notices = ln.LoginNotices()
        clicks = []
        handled = notices.handle(load_shot("auto-bonus-off.png"),
                                 lambda x, y: clicks.append((x, y)))
        self.assertTrue(handled)
        self.assertEqual(len(clicks), 1)
        self.assertTrue(525 <= clicks[0][0] <= 555)
        self.assertTrue(391 <= clicks[0][1] <= 421)


class UnfinishedBattleTests(unittest.TestCase):
    def _run(self, words):
        saved = install_fake_ocr(words)
        try:
            return ln.LoginNotices()._unfinished_battle(
                np.zeros((720, 1280, 3), dtype=np.uint8))
        finally:
            restore_fake_ocr(saved)

    def test_clicks_no(self):
        got = self._run([
            fake_word("是否继续未完成的战斗？", 0.95, 640, 300),
            fake_word("否", 0.95, 500, 520),
            fake_word("是", 0.95, 780, 520),
        ])
        self.assertEqual(got, ("未完成战斗（点否）", (500, 520)))

    def test_clicks_cancel_when_no_no_button(self):
        got = self._run([
            fake_word("检测到未完成的战斗，是否继续？", 0.93, 640, 300),
            fake_word("继续", 0.95, 780, 520),
            fake_word("取消", 0.94, 500, 520),
        ])
        self.assertEqual(got, ("未完成战斗（点否）", (500, 520)))

    def test_no_button_found_clicks_nothing(self):
        got = self._run([
            fake_word("是否继续未完成的战斗？", 0.95, 640, 300),
            fake_word("是", 0.95, 780, 520),
        ])
        self.assertIsNone(got)

    def test_no_dialog_text_clicks_nothing(self):
        got = self._run([
            fake_word("进入游戏", 0.95, 640, 590),
            fake_word("否", 0.95, 500, 520),
        ])
        self.assertIsNone(got)

    def test_scan_throttled_to_5s(self):
        notices = ln.LoginNotices()
        words = [fake_word("是否继续未完成的战斗？", 0.95, 640, 300),
                 fake_word("否", 0.95, 500, 520)]
        saved = install_fake_ocr(words)
        try:
            img = np.zeros((720, 1280, 3), dtype=np.uint8)
            first = notices._unfinished_battle(img)
            second = notices._unfinished_battle(img)
        finally:
            restore_fake_ocr(saved)
        self.assertIsNotNone(first)
        self.assertIsNone(second)


class ServerBusyTests(unittest.TestCase):
    """服务器压力过大：2026-11-26 17:32 切号时弹出“服务器压力过大，请稍后重试”，
    用户定点“确认”自动处理。确认和取消同时在场也要只点确认。"""

    def _run(self, words):
        saved = install_fake_ocr(words)
        try:
            return ln.LoginNotices()._server_busy(
                np.zeros((720, 1280, 3), dtype=np.uint8))
        finally:
            restore_fake_ocr(saved)

    def test_clicks_confirm_not_cancel(self):
        got = self._run([
            fake_word("服务器压力过大，请稍后重试", 0.95, 640, 300),
            fake_word("取消", 0.95, 500, 520),
            fake_word("确认", 0.95, 780, 520),
        ])
        self.assertEqual(got, ("服务器压力过大（点确认）", (780, 520)))

    def test_no_confirm_button_clicks_nothing(self):
        got = self._run([
            fake_word("服务器压力过大，请稍后重试", 0.95, 640, 300),
            fake_word("取消", 0.95, 500, 520),
        ])
        self.assertIsNone(got)

    def test_no_dialog_text_clicks_nothing(self):
        got = self._run([
            fake_word("进入游戏", 0.95, 640, 590),
            fake_word("确认", 0.95, 780, 520),
        ])
        self.assertIsNone(got)

    def test_scan_throttled_to_5s(self):
        notices = ln.LoginNotices()
        words = [fake_word("服务器压力过大，请稍后重试", 0.95, 640, 300),
                 fake_word("确认", 0.95, 780, 520)]
        saved = install_fake_ocr(words)
        try:
            img = np.zeros((720, 1280, 3), dtype=np.uint8)
            first = notices._server_busy(img)
            second = notices._server_busy(img)
        finally:
            restore_fake_ocr(saved)
        self.assertIsNotNone(first)
        self.assertIsNone(second)

    def test_handle_clicks_confirm_once(self):
        words = [fake_word("服务器压力过大，请稍后重试", 0.95, 640, 300),
                 fake_word("取消", 0.95, 500, 520),
                 fake_word("确认", 0.95, 780, 520)]
        saved = install_fake_ocr(words)
        try:
            notices = ln.LoginNotices()
            clicks = []
            handled = notices.handle(
                np.zeros((720, 1280, 3), dtype=np.uint8),
                lambda x, y: clicks.append((x, y)))
        finally:
            restore_fake_ocr(saved)
        self.assertTrue(handled)
        self.assertEqual(clicks, [(780, 520)])


class FortuneSlipTests(unittest.TestCase):
    """运签面板：2026-11-27 04:01 角色丙寄养签到后弹出“点击空白处关闭”版面板，
    X 按钮模板匹配 -0.097、认不出，关不掉把寄养导航卡死（Page detect miss
    循环、任务异常）。切号/登录等待时出现就点面板外空白处 (80, 360) 关掉。
    真实 1280x720 实机帧的识别待下次出现时用日志（“登录弹窗 | 运签面板”）核对。"""

    def _run(self, words):
        saved = install_fake_ocr(words)
        try:
            return ln.LoginNotices()._fortune_slip(
                np.zeros((720, 1280, 3), dtype=np.uint8))
        finally:
            restore_fake_ocr(saved)

    def test_clicks_blank_area(self):
        got = self._run([
            fake_word("第473签", 0.99, 542, 135),
            fake_word("半吉", 0.99, 741, 137),
            fake_word("解签", 1.00, 899, 470),
            fake_word("点击空白处关闭", 1.00, 641, 693),
        ])
        self.assertEqual(got, ("运签面板（点空白处关闭）", (80, 360)))

    def test_no_dialog_text_clicks_nothing(self):
        got = self._run([
            fake_word("进入游戏", 0.95, 640, 590),
            fake_word("解签", 1.00, 899, 470),
        ])
        self.assertIsNone(got)

    def test_scan_throttled_to_5s(self):
        notices = ln.LoginNotices()
        words = [fake_word("点击空白处关闭", 1.00, 641, 693)]
        saved = install_fake_ocr(words)
        try:
            img = np.zeros((720, 1280, 3), dtype=np.uint8)
            first = notices._fortune_slip(img)
            second = notices._fortune_slip(img)
        finally:
            restore_fake_ocr(saved)
        self.assertIsNotNone(first)
        self.assertIsNone(second)

    def test_handle_clicks_blank_area_once(self):
        words = [fake_word("第473签", 0.99, 542, 135),
                 fake_word("点击空白处关闭", 1.00, 641, 693)]
        saved = install_fake_ocr(words)
        try:
            notices = ln.LoginNotices()
            clicks = []
            handled = notices.handle(
                np.zeros((720, 1280, 3), dtype=np.uint8),
                lambda x, y: clicks.append((x, y)))
        finally:
            restore_fake_ocr(saved)
        self.assertTrue(handled)
        self.assertEqual(clicks, [(80, 360)])


class ResourceUpdateTests(unittest.TestCase):
    """热更新资源下载确认弹窗与下载/解压进度画面识别。"""

    def _run(self, words):
        saved = install_fake_ocr(words)
        try:
            return ln.LoginNotices()._resource_update(
                np.zeros((720, 1280, 3), dtype=np.uint8))
        finally:
            restore_fake_ocr(saved)

    def test_download_prompt_clicks_confirm_not_cancel(self):
        got = self._run([
            fake_word("客户端版本已更新，需要下载额外资源", 0.99, 644, 294),
            fake_word("资源大小：128.7MB", 0.99, 649, 336),
            fake_word("建议在wifi环境下下载", 0.98, 640, 372),
            fake_word("取消", 0.99, 532, 427),
            fake_word("确定", 0.99, 760, 425),
        ])
        self.assertEqual(got, ("热更新资源下载（点确定）", (760, 425)))

    def test_update_complete_restart_prompt_clicks_confirm(self):
        got = self._run([
            fake_word("资源更新完成，请重启客户端重新进入游戏", 0.98, 640, 310),
            fake_word("确定", 0.99, 640, 430),
        ])
        self.assertEqual(got, ("热更新完成（点确定）", (640, 430)))

    def test_store_apk_update_ignored(self):
        got = self._run([
            fake_word("客户端版本已更新，请前往应用商店重新安装最新版本", 0.99, 640, 300),
            fake_word("确定", 0.99, 760, 425),
        ])
        self.assertIsNone(got)

    def test_no_confirm_button_clicks_nothing(self):
        got = self._run([
            fake_word("客户端版本已更新，需要下载额外资源", 0.99, 644, 294),
            fake_word("取消", 0.99, 532, 427),
        ])
        self.assertIsNone(got)

    def test_scan_throttled_to_5s(self):
        notices = ln.LoginNotices()
        words = [
            fake_word("客户端版本已更新，需要下载额外资源", 0.99, 644, 294),
            fake_word("确定", 0.99, 760, 425),
        ]
        saved = install_fake_ocr(words)
        try:
            img = np.zeros((720, 1280, 3), dtype=np.uint8)
            first = notices._resource_update(img)
            second = notices._resource_update(img)
        finally:
            restore_fake_ocr(saved)
        self.assertIsNotNone(first)
        self.assertIsNone(second)

    def test_handle_clicks_confirm_once_and_caches_ocr_within_frame(self):
        calls = []

        class _CountingOCR(_FakeOCR):
            def detect_and_ocr(self, image):
                calls.append(image.shape)
                return self._words

        saved = {}
        for name in ("module", "module.ocr", "module.ocr.models"):
            if name in sys.modules:
                saved[name] = sys.modules[name]
        fake_models = types.ModuleType("module.ocr.models")
        words = [
            fake_word("进入游戏", 0.95, 640, 590),
        ]
        fake_models.get_ocr_model = lambda: _CountingOCR(words)
        sys.modules["module"] = types.ModuleType("module")
        sys.modules["module"].__path__ = []
        sys.modules["module.ocr"] = types.ModuleType("module.ocr")
        sys.modules["module.ocr"].__path__ = []
        sys.modules["module.ocr.models"] = fake_models
        try:
            notices = ln.LoginNotices()
            clicks = []
            handled = notices.handle(
                np.zeros((720, 1280, 3), dtype=np.uint8),
                lambda x, y: clicks.append((x, y)))
            self.assertFalse(handled)
            self.assertEqual(len(calls), 1)
            words[:] = [
                fake_word("客户端版本已更新，需要下载额外资源", 0.99, 644, 294),
                fake_word("确定", 0.99, 760, 425),
            ]
            # Wait-free reset of update scan throttle for immediate follow-up verification
            notices.next_update_scan = 0.
            handled2 = notices.handle(
                np.zeros((720, 1280, 3), dtype=np.uint8),
                lambda x, y: clicks.append((x, y)))
            self.assertTrue(handled2)
            self.assertEqual(clicks, [(760, 425)])
        finally:
            restore_fake_ocr(saved)

    def test_is_resource_updating_detection(self):
        saved = install_fake_ocr([fake_word("正在下载资源文件 45.2MB/128.7MB", 0.95, 640, 650)])
        try:
            self.assertTrue(ln.is_resource_updating(np.zeros((720, 1280, 3), dtype=np.uint8)))
        finally:
            restore_fake_ocr(saved)
        saved = install_fake_ocr([fake_word("进入游戏", 0.97, 640, 590)])
        try:
            self.assertFalse(ln.is_resource_updating(np.zeros((720, 1280, 3), dtype=np.uint8)))
        finally:
            restore_fake_ocr(saved)


if __name__ == "__main__":
    unittest.main(verbosity=2)
