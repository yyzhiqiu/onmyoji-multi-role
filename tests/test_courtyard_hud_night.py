"""夜庭院识别断言：只读源码做 AST 检查，不 import 业务模块（无 cv2 也能跑）。

背景：默认皮肤的庭院夜里是深蓝底、大月亮、灯笼亮着的样子
（2026-11-27 13:33 角色乙实锤，2026-11-28 用户确认就是默认皮肤），
role_vision.kind() 认不出，判成 other。白天模板用平方差比对，
夜里亮度一变就超阈值。

修法：给三个顶部按钮各加一张夜版模板（chat-night.png 等，
与白天模板同尺寸、同坐标裁出），白天或夜版命中其一即算庭院。

刻意不用的方案：改成 TM_CCOEFF_NORMED（亮度不敏感）虽然夜里能认，
但弹窗遮罩变暗的画面也会命中——实测夜庭院比半暗的昼庭院还暗，
亮度底线分不开两者；原代码用平方差正是为了让“弹窗遮罩后的背景
不应命中”。所以两边都保持平方差 + 0.045 阈值，只多一套夜版模板。

断言范围（tasks/GameUi/courtyard_hud.py）：
- _matches() 用 cv2.TM_SQDIFF_NORMED，阈值 SQDIFF_LIMIT = 0.045；
  全文件不出现 TM_CCOEFF_NORMED（守住弹窗防护）。
- NIGHT_SUFFIX = "-night"；references() 对每个按钮同时加载
  白天模板与夜版模板（夜版缺失时为 None）。
- courtyard_controls() 里白天与夜版是 or 关系，命中其一即过。
- 未动项：town_landmarks()、courtyard_actions() 仍在，仍用平方差。

夜版模板文件本身（page/courtyard_hud/*-night.png）需从模拟器
1280x720 的干净夜庭院实拍裁出，部署时与本文件一起上；
本测试只锁代码结构，不校验模板文件是否存在。

跑法（本地或引擎容器均可）：
    python3 tests/test_courtyard_hud_night.py
    python3 -m pytest tests/test_courtyard_hud_night.py
"""
import ast
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CANDIDATES = [
    os.path.join(HERE, "..", "tasks", "GameUi", "courtyard_hud.py"),
    "/app/OnmyojiAutoScript/tasks/GameUi/courtyard_hud.py",
    os.path.join(HERE, "..", "tasks", "GameUi", "courtyard_hud.py"),
]


def _load():
    for path in CANDIDATES:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return path, ast.parse(f.read())
    raise FileNotFoundError("courtyard_hud.py not found in %s" % (CANDIDATES,))


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError("missing function %s" % name)


def _calls(func, name):
    return [n for n in ast.walk(func)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == name]


def _attrs(func, attr):
    return [n for n in ast.walk(func)
            if isinstance(n, ast.Attribute) and n.attr == attr]


class TestCourtyardHudNight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path, cls.tree = _load()
        with open(cls.path, encoding="utf-8") as fh:
            cls.src = fh.read()

    def test_no_ccoeff_anywhere(self):
        self.assertNotIn("TM_CCOEFF_NORMED", self.src,
                         "夜庭院不许改用 CCOEFF：弹窗遮罩变暗也会命中")

    def test_sqdiff_threshold(self):
        self.assertIn("SQDIFF_LIMIT = 0.045", self.src)
        matches = _func(self.tree, "_matches")
        self.assertTrue(_attrs(matches, "TM_SQDIFF_NORMED"),
                        "_matches must use TM_SQDIFF_NORMED")
        self.assertIn("SQDIFF_LIMIT", ast.dump(matches))

    def test_night_suffix_and_loading(self):
        self.assertIn('NIGHT_SUFFIX = "-night"', self.src)
        refs = _func(self.tree, "references")
        loads = _calls(refs, "_load_template")
        self.assertEqual(len(loads), 2,
                         "references() must load day and night templates")
        dump = ast.dump(refs)
        self.assertIn("NIGHT_SUFFIX", dump)

    def test_day_or_night_in_courtyard_controls(self):
        ctrl = _func(self.tree, "courtyard_controls")
        ors = [n for n in ast.walk(ctrl) if isinstance(n, ast.BoolOp)
               and isinstance(n.op, ast.Or)]
        self.assertTrue(ors, "courtyard_controls must OR day and night matches")
        calls = _calls(ctrl, "_matches")
        self.assertEqual(len(calls), 2,
                         "courtyard_controls must try _matches twice (day, night)")

    def test_untouched_helpers(self):
        for name in ("town_landmarks", "courtyard_actions"):
            _func(self.tree, name)

    def test_markers_avoid_volatile_flower_and_files_exist(self):
        markers = None
        for node in self.tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "MARKERS":
                        markers = ast.literal_eval(node.value)
        self.assertIsInstance(markers, dict, "MARKERS dict must be defined")
        self.assertNotIn("flower", markers, "MARKERS must not depend on seasonal flower icon")
        for required in ("chat", "activity", "buff"):
            self.assertIn(required, markers, f"MARKERS must include {required}")
        tpl_dir = os.path.join(os.path.dirname(self.path), "page", "courtyard_hud")
        for name in markers:
            for suffix in ("", "-night"):
                tpl_path = os.path.join(tpl_dir, f"{name}{suffix}.png")
                self.assertTrue(os.path.isfile(tpl_path), f"missing template {tpl_path}")

    def test_courtyard_actions_dismiss_uses_safe_click_not_scroll_icon(self):
        dp_path = os.path.join(os.path.dirname(self.path), "default_pages.py")
        with open(dp_path, encoding="utf-8") as fh:
            dp_src = fh.read()
        self.assertIn("def dismiss_courtyard_actions(task)", dp_src)
        self.assertIn("page_courtyard_actions.connect(page_main, dismiss_courtyard_actions", dp_src)
        self.assertNotIn("page_courtyard_actions.connect(page_main, GameUiAssets.I_MAIN_SCROLL_CLOSE", dp_src)
        ln_path = os.path.join(os.path.dirname(self.path), "..", "..", "module", "login_notices.py")
        with open(ln_path, encoding="utf-8") as fh:
            ln_src = fh.read()
        self.assertIn("def _courtyard_actions_menu(im)", ln_src)
        self.assertIn("_courtyard_actions_menu(im)", ln_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
