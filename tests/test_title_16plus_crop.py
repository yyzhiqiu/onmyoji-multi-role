"""标题页 16+ 适龄标紧裁切测试（纯 Python 桩，无需本地 cv2/numpy）。

覆盖：
1. 16+ 标志裁切框必须紧贴纯标志内部 (15, 565, 63, 633)，不含上方 y=542..561 背景墙纸；
2. 当实机 16+ 标志横向漂移（如 x=11 -> x=163）且登录背景变化时，kind() 仍识别为 'title'；
3. 背景匹配但右侧头像 marker 或 16+ 标志不匹配时，不会被误判为 'title'。
"""
import math
import os
import sys
import types
import unittest

SRC_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))


class _Array:
    """轻量二维/三维切片数组，满足 role_vision.kind() 的模板裁切需求。"""

    def __init__(self, data):
        self.data = data

    def __getitem__(self, key):
        if isinstance(key, tuple) and len(key) >= 2:
            ys, xs = key[0], key[1]
            rows = self.data[ys] if isinstance(ys, slice) else [self.data[ys]]
            if isinstance(xs, slice):
                return _Array([row[xs] for row in rows])
            return _Array([[row[xs]] for row in rows])
        return _Array(self.data[key])

    def copy(self):
        return self


def _flat_vals(arr):
    out = []
    for row in arr.data:
        for px in row:
            out.extend(px)
    return out


def _sqdiff_normed(region, tpl):
    t = _flat_vals(tpl)
    r = _flat_vals(region)
    t_norm = sum(x * x for x in t)
    r_norm = sum(x * x for x in r)
    denom = math.sqrt(t_norm * r_norm)
    if denom == 0:
        return 0.0 if t == r else 1.0
    diff2 = sum((a - b) ** 2 for a, b in zip(r, t))
    return diff2 / denom


def _ccoeff_normed(region, tpl):
    t = _flat_vals(tpl)
    r = _flat_vals(region)
    mt = sum(t) / len(t)
    mr = sum(r) / len(r)
    dt = [x - mt for x in t]
    dr = [x - mr for x in r]
    denom = math.sqrt(sum(x * x for x in dt) * sum(x * x for x in dr))
    if denom == 0:
        return 0.0
    return sum(a * b for a, b in zip(dr, dt)) / denom


class _MatchRes:
    def __init__(self, val):
        self._val = val

    def max(self):
        return self._val


def _blank_img(bg=(30, 20, 40)):
    return _Array([[list(bg) for _ in range(1280)] for _ in range(720)])


def _paint_rect(img, x1, y1, x2, y2, fn):
    for y in range(y1, y2):
        row = img.data[y]
        for x in range(x1, x2):
            row[x] = fn(x - x1, y - y1)


def _badge_pixel(dx, dy):
    if dx < 2 or dy < 2:
        return [248, 248, 248]
    return [25 + (dx * 3) % 180, 120 + (dy * 2) % 110, 235]


def _marker_pixel(dx, dy):
    return [80 + (dx * 7 + dy * 3) % 150, 90 + (dy * 5) % 140, 200]


class Title16PlusCropTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = {
            k: sys.modules.get(k)
            for k in (
                "cv2", "numpy", "cached_property",
                "module", "module.ocr", "module.ocr.models",
                "module.sdk_accounts", "module.role_vision",
                "tasks", "tasks.Restart", "tasks.Restart.assets",
                "tasks.GameUi", "tasks.GameUi.courtyard_hud",
            )
        }

        cls._tpl = _blank_img(bg=(120, 30, 90))
        _paint_rect(cls._tpl, 15, 565, 63, 633, _badge_pixel)
        _paint_rect(cls._tpl, 1202, 291, 1248, 336, _marker_pixel)

        cv2_mod = types.ModuleType("cv2")
        cv2_mod.TM_SQDIFF_NORMED = 1
        cv2_mod.TM_CCOEFF_NORMED = 5
        cv2_mod.COLOR_BGR2RGB = 4

        def imread(path):
            if str(path).endswith("qq-title.png"):
                return cls._tpl
            return None

        def matchTemplate(haystack, needle, method):
            th = len(needle.data)
            tw = len(needle.data[0])
            hh = len(haystack.data)
            hw = len(haystack.data[0])
            best = 1.0 if method == cv2_mod.TM_SQDIFF_NORMED else -1.0
            step = 1
            for y in range(0, max(1, hh - th + 1), step):
                row_slice = haystack.data[y : y + th]
                for x in range(0, max(1, hw - tw + 1), step):
                    # Quick precheck on top-left corner pixel for fast scan
                    if method == cv2_mod.TM_SQDIFF_NORMED:
                        if abs(row_slice[0][x][0] - needle.data[0][0][0]) > 40:
                            continue
                        score = _sqdiff_normed(_Array([r[x : x + tw] for r in row_slice]), needle)
                        if score < best:
                            best = score
                    else:
                        score = _ccoeff_normed(_Array([r[x : x + tw] for r in row_slice]), needle)
                        if score > best:
                            best = score
            return _MatchRes(best)

        def minMaxLoc(res):
            return (res._val, res._val, (0, 0), (0, 0))

        cv2_mod.imread = imread
        cv2_mod.matchTemplate = matchTemplate
        cv2_mod.minMaxLoc = minMaxLoc
        cv2_mod.cvtColor = lambda im, code: im

        np_mod = types.ModuleType("numpy")
        mod_pkg = types.ModuleType("module")
        mod_pkg.__path__ = [os.path.join(SRC_ROOT, "module")]
        ocr_pkg = types.ModuleType("module.ocr")
        ocr_models = types.ModuleType("module.ocr.models")
        ocr_models.get_ocr_model = lambda: None
        sdk_acc = types.ModuleType("module.sdk_accounts")
        sdk_acc.is_saved_list = lambda im: False

        tasks_pkg = types.ModuleType("tasks")
        restart_pkg = types.ModuleType("tasks.Restart")
        restart_assets = types.ModuleType("tasks.Restart.assets")
        restart_assets.RestartAssets = types.SimpleNamespace(
            I_LOGIN_SPECIFIC_SERVE=types.SimpleNamespace(match=lambda im: False)
        )
        gameui_pkg = types.ModuleType("tasks.GameUi")
        hud_mod = types.ModuleType("tasks.GameUi.courtyard_hud")
        hud_mod.courtyard_controls = lambda view: False
        hud_mod.town_landmarks = lambda view: False

        sys.modules.update({
            "cv2": cv2_mod,
            "numpy": np_mod,
            "module": mod_pkg,
            "module.ocr": ocr_pkg,
            "module.ocr.models": ocr_models,
            "module.sdk_accounts": sdk_acc,
            "tasks": tasks_pkg,
            "tasks.Restart": restart_pkg,
            "tasks.Restart.assets": restart_assets,
            "tasks.GameUi": gameui_pkg,
            "tasks.GameUi.courtyard_hud": hud_mod,
        })
        sys.modules.pop("module.role_vision", None)
        if SRC_ROOT not in sys.path:
            sys.path.insert(0, SRC_ROOT)
        import module.role_vision as rv
        cls.rv = rv

        orig_find = rv.find

        def safe_find(im, n, box, area=None, tol=0.025):
            if n != "qq-title":
                return None
            return orig_find(im, n, box, area, tol)

        rv.find = safe_find

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    def test_shifted_16plus_with_new_background_is_title(self):
        # 模拟 11-29 实机：16+ 标志横移到 x=167，登录壁纸颜色完全不同于 qq-title.png
        im = _blank_img(bg=(20, 95, 160))
        _paint_rect(im, 167, 565, 167 + 48, 565 + 68, _badge_pixel)
        _paint_rect(im, 1202, 291, 1248, 336, _marker_pixel)
        self.assertEqual(self.rv.kind(im), "title")

    def test_without_16plus_badge_is_other(self):
        im = _blank_img(bg=(20, 95, 160))
        _paint_rect(im, 1202, 291, 1248, 336, _marker_pixel)
        self.assertEqual(self.rv.kind(im), "other")

    def test_without_right_marker_is_other(self):
        im = _blank_img(bg=(20, 95, 160))
        _paint_rect(im, 167, 565, 167 + 48, 565 + 68, _badge_pixel)
        self.assertEqual(self.rv.kind(im), "other")

    def test_bright_background_attenuated_right_marker_is_title(self):
        # 模拟 12-23 魔卡联动高亮壁纸：叠加高光遮罩使右侧图标 CCOEFF 落在 [0.70, 0.80)
        im = _blank_img(bg=(20, 95, 160))
        _paint_rect(im, 167, 565, 167 + 48, 565 + 68, _badge_pixel)

        def _bright_blend(dx, dy):
            base = _marker_pixel(dx, dy)
            # 交替引入明亮背景干扰，把相关系数压到 [0.70, 0.80) 区间（实测 0.7704）
            if (dx + dy) % 4 == 0:
                return [min(255, base[0] + 95), min(255, base[1] + 95), 255]
            return base

        _paint_rect(im, 1202, 291, 1248, 336, _bright_blend)
        marker = self.rv.ref("qq-title")[291:336, 1202:1248]
        score = sys.modules["cv2"].matchTemplate(im[286:341, 1197:1253], marker, sys.modules["cv2"].TM_CCOEFF_NORMED).max()
        self.assertGreaterEqual(score, 0.70)
        self.assertLess(score, 0.80)
        self.assertEqual(self.rv.kind(im), "title")

    def test_extreme_background_uses_ocr_fallback_to_recognize_title(self):
        im = _blank_img(bg=(20, 95, 160))
        _paint_rect(im, 167, 565, 167 + 48, 565 + 68, _badge_pixel)

        orig_get_ocr = self.rv.get_ocr_model
        orig_boxes = self.rv.boxes
        orig_mod_get_ocr = sys.modules["module.ocr.models"].get_ocr_model
        try:
            self.rv.get_ocr_model = lambda: object()
            sys.modules["module.ocr.models"].get_ocr_model = self.rv.get_ocr_model

            # 1) OCR 同时识别到底部「进入游戏」与右侧栏「账号」 -> 识别为 title
            def fake_boxes_ok(img, rect):
                if rect == (480, 540, 780, 645):
                    return [("进入游戏", 637, 595, 551, 0.99)]
                if rect == (1175, 100, 1278, 660):
                    return [("账号", 1224, 342, 1206, 0.99)]
                return []

            self.rv.boxes = fake_boxes_ok
            self.assertEqual(self.rv.kind(im), "title")

            # 2) OCR 将「进入游戏」拆成「进入」+「游戏」两词时同样兜底识别为 title
            def fake_boxes_split(img, rect):
                if rect == (480, 540, 780, 645):
                    return [("进入", 588, 594, 544, 0.99), ("游戏", 669, 594, 606, 0.98)]
                if rect == (1175, 100, 1278, 660):
                    return [("账号", 1224, 342, 1206, 0.99)]
                return []

            self.rv.boxes = fake_boxes_split
            self.assertEqual(self.rv.kind(im), "title")

            # 3) 缺少「进入游戏」时即使有右侧文字也必须判为 other
            def fake_boxes_no_entry(img, rect):
                if rect == (1175, 100, 1278, 660):
                    return [("账号", 1224, 342, 1206, 0.99)]
                return []

            self.rv.boxes = fake_boxes_no_entry
            self.assertEqual(self.rv.kind(im), "other")
        finally:
            self.rv.get_ocr_model = orig_get_ocr
            self.rv.boxes = orig_boxes
            sys.modules["module.ocr.models"].get_ocr_model = orig_mod_get_ocr


if __name__ == "__main__":
    unittest.main(verbosity=2)
