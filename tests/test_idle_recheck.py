"""复查测试：退出过程中的 still_idle 与 candidate() 用同一条判定。

回归：2026-11-24 23:38，角色甲结界挂卡跑完后决策正确（下一单是别的
账号，退出），但复查用的旧全局 due_soon 看到 00:01 别的账号的寄养在
30 分钟窗口内，就取消了退出。复查只能因“下一单是当前账号、且 30 分钟
内到点”才取消退出。
"""
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "role_idle_recheck", Path(__file__).parents[1] / "candidate/module/role_idle.py"
)
idle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(idle)


def plan(due=None, **overrides):
    return dict(ready=[], waiting=[] if due is None else [{"due": due}],
                blocked=[], service=None, **overrides)


ACCOUNTS = {"role1": "account1", "role2": "account2"}


class StillIdleTests(unittest.TestCase):
    def setUp(self):
        profiles = types.ModuleType("module.role_profiles")
        profiles.get = lambda pid: {"id": pid, "account": ACCOUNTS[pid]}
        module = types.ModuleType("module")
        module.role_profiles = profiles
        self.modules = patch.dict(sys.modules, {
            "module": module, "module.role_profiles": profiles,
        })
        self.modules.start()

    def tearDown(self):
        self.modules.stop()

    def test_other_account_within_window_still_idle(self):
        # 23:38 回归：下一单是别的账号、23 分钟后到点，复查必须放行退出。
        p = plan()
        p["waiting"] = [{"pid": "role2", "due": 1100}]
        self.assertTrue(idle.still_idle(p, 1000, "account1"))

    def test_current_account_within_window_cancels(self):
        p = plan()
        p["waiting"] = [{"pid": "role1", "due": 1100}]
        self.assertFalse(idle.still_idle(p, 1000, "account1"))

    def test_current_account_beyond_window_still_idle(self):
        p = plan()
        p["waiting"] = [{"pid": "role1", "due": 5000}]
        self.assertTrue(idle.still_idle(p, 1000, "account1"))

    def test_no_tasks_still_idle(self):
        self.assertTrue(idle.still_idle(plan(), 1000, "account1"))

    def test_other_account_beyond_window_still_idle(self):
        p = plan()
        p["waiting"] = [{"pid": "role2", "due": 5000}]
        self.assertTrue(idle.still_idle(p, 1000, "account1"))

    def test_earliest_is_other_account_even_if_current_soon(self):
        p = plan()
        p["waiting"] = [{"pid": "role2", "due": 1100}, {"pid": "role1", "due": 1200}]
        self.assertTrue(idle.still_idle(p, 1000, "account1"))

    def test_unknown_pid_falls_back_to_current_account(self):
        # 查不到账号的项按当前账号处理（宁可留在游戏里等），复查取消退出。
        p = plan()
        p["waiting"] = [{"due": 1100}]
        self.assertFalse(idle.still_idle(p, 1000, "account1"))

    def test_blocked_other_account_within_window_still_idle(self):
        p = plan()
        p["blocked"] = [{"pid": "role2", "until": 1100}]
        self.assertTrue(idle.still_idle(p, 1000, "account1"))


if __name__ == "__main__":
    unittest.main()
