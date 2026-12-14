"""切号超时放宽断言：只读源码做 AST 检查，不 import 业务模块（无 cv2 也能跑）。

背景：模拟器 CPU 跑满，页面识别经常要 40-100 秒，但切号链路上几个
超时窗口只有 90 秒上下，频繁超时失败。2026-11-28 把它们放宽到 150 秒，
与 2026-11-27 修空闲退出时 open_profile() 的放宽同款。

断言范围（module/role_vision.py）：
- enter_list() 内 4 处 follow_login_link 调用，limit 均为 150：
  profile→打开网易用户中心、title→从标题页打开用户中心、
  center→打开切换账号页、login→展开已保存账号列表。
- open_profile() 仍为 limit=150（2026-11-27 已验证的修法，防回归）。
- wait_profile_identity() 默认 limit 为 150；三个调用点
  （activate、role_dispatcher、role_idle）均不传显式 limit，走默认值。
- 未动项：wait() 默认 limit=55；activate() 里两个 wait(..., 130) 不变；
  follow_login_link() 自身默认值仍为 90（只放宽调用点，不动默认值）。

跑法（本地或引擎容器均可）：
    python3 tests/test_role_vision_timeouts.py
    python3 -m pytest tests/test_role_vision_timeouts.py
"""
import ast
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CANDIDATES = [
    os.path.join(HERE, "..", "module", "role_vision.py"),
    "/app/OnmyojiAutoScript/module/role_vision.py",
    os.path.join(HERE, "..", "module", "role_vision.py"),
]


def find_role_vision():
    for path in CANDIDATES:
        path = os.path.normpath(path)
        if os.path.isfile(path):
            return path
    raise FileNotFoundError("找不到 role_vision.py，试过：%s" % ", ".join(CANDIDATES))


PATH = find_role_vision()
with open(PATH, encoding="utf-8") as f:
    TREE = ast.parse(f.read())
FUNCS = {n.name: n for n in TREE.body if isinstance(n, ast.FunctionDef)}


def limit_of(call):
    for kw in call.keywords:
        if kw.arg == "limit" and isinstance(kw.value, ast.Constant):
            return kw.value.value
    return None


def calls_to(func_node, name):
    return [n for n in ast.walk(func_node)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == name]


class TestRoleVisionTimeouts(unittest.TestCase):
    def test_enter_list_all_follow_login_link_150(self):
        enter_list = FUNCS["enter_list"]
        calls = calls_to(enter_list, "follow_login_link")
        self.assertEqual(len(calls), 4, "enter_list 内应恰好有 4 处 follow_login_link 调用")
        labels = []
        for call in calls:
            args = call.args
            # 第 4 个位置参数是 label（source, targets, locate, label）
            label = args[3].value if len(args) >= 4 and isinstance(args[3], ast.Constant) else "?"
            labels.append(label)
            self.assertEqual(limit_of(call), 150, "follow_login_link(%r) 的 limit 应为 150" % label)
        self.assertEqual(sorted(labels), sorted([
            "打开网易用户中心", "从标题页打开用户中心",
            "打开切换账号页", "展开已保存账号列表",
        ]))

    def test_open_profile_still_150(self):
        calls = calls_to(FUNCS["open_profile"], "follow_login_link")
        self.assertEqual(len(calls), 1)
        self.assertEqual(limit_of(calls[0]), 150)

    def test_wait_profile_identity_default_150(self):
        func = FUNCS["wait_profile_identity"]
        defaults = dict(zip(
            [a.arg for a in func.args.args[-len(func.args.defaults):]],
            [d.value for d in func.args.defaults if isinstance(d, ast.Constant)],
        ))
        self.assertEqual(defaults.get("limit"), 150)

    def test_untouched_timeouts(self):
        # wait() 默认 55 不动；activate() 两个 130 不动；
        # follow_login_link() 自身默认值仍为 90。
        wait_defaults = FUNCS["wait"].args.defaults
        self.assertEqual(wait_defaults[0].value, 55)
        activate_waits = [n for n in ast.walk(FUNCS["activate"])
                          if isinstance(n, ast.Call)
                          and isinstance(n.func, ast.Name) and n.func.id == "wait"]
        limits = sorted(c.value for c in
                        [a for n in activate_waits for a in n.args
                         if isinstance(a, ast.Constant) and isinstance(a.value, int)])
        self.assertEqual(limits, [130, 130])
        follow_defaults = FUNCS["follow_login_link"].args.defaults
        self.assertEqual(follow_defaults[0].value, 90)


if __name__ == "__main__":
    unittest.main()
