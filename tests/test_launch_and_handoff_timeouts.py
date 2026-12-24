"""Unit tests for cold-start/relaunch timeouts and handoff retry interval."""

import ast
import datetime
import importlib.util
import os
import sys
import types
import unittest
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT


def _load_displacement():
    from tests._helpers import isolated_modules

    mod_pkg = types.ModuleType("module")
    mod_pkg.__path__ = [os.path.join(SRC, "module")]

    store_mod = types.ModuleType("module.role_store")
    store_mod.database = lambda: None

    logger_mod = types.ModuleType("module.logger")
    logger_mod.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    with isolated_modules(
        {
            "module": mod_pkg,
            "module.role_store": store_mod,
            "module.logger": logger_mod,
        },
        clear_prefixes=("module",),
    ):
        spec = importlib.util.spec_from_file_location(
            "module.role_displacement",
            os.path.join(SRC, "module", "role_displacement.py"),
        )
        disp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(disp)
        return disp


class TestLaunchAndHandoffTimeouts(unittest.TestCase):
    def test_dispatcher_and_handoff_launch_timeouts_are_240(self):
        with open(os.path.join(SRC, "module", "role_dispatcher.py"), "r", encoding="utf-8") as f:
            disp_tree = ast.parse(f.read())
        launch_const = [
            node.value.value
            for node in disp_tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "LAUNCH_ENTRY_TIMEOUT" for t in node.targets)
        ]
        self.assertEqual(launch_const, [240])

        with open(os.path.join(SRC, "module", "role_handoff.py"), "r", encoding="utf-8") as f:
            handoff_tree = ast.parse(f.read())
        relaunch_const = [
            node.value.value
            for node in handoff_tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "RELAUNCH_ENTRY_TIMEOUT" for t in node.targets)
        ]
        self.assertEqual(relaunch_const, [240])

        prepare_fn = next(
            node for node in handoff_tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "prepare_switch_surface"
        )
        wait_calls = [
            node for node in ast.walk(prepare_fn)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "wait"
        ]
        self.assertEqual(len(wait_calls), 1)
        self.assertIsInstance(wait_calls[0].args[1], ast.Name)
        self.assertEqual(wait_calls[0].args[1].id, "RELAUNCH_ENTRY_TIMEOUT")

    def test_service_retry_at_handoff_vs_maintenance(self):
        disp = _load_displacement()
        self.assertEqual(disp.HANDOFF_RETRY_MINUTES, 2)

        tz = ZoneInfo("Asia/Shanghai")
        # Wednesday 07:30 -> maintenance defers to 09:00
        wed_morning = datetime.datetime(2026, 11, 25, 7, 30, 0, tzinfo=tz)
        expected_nine = int(datetime.datetime(2026, 11, 25, 9, 0, 0, tzinfo=tz).timestamp())
        self.assertEqual(disp.service_retry_at(wed_morning, "游戏提示服务器维护中"), expected_nine)

        # Thursday 07:30 maintenance -> +10 minutes (600s)
        thu_morning = datetime.datetime(2026, 11, 26, 7, 30, 0, tzinfo=tz)
        self.assertEqual(
            disp.service_retry_at(thu_morning, "游戏提示服务器维护中"),
            int(thu_morning.timestamp()) + 600,
        )

        # Client update -> +10 minutes (600s)
        self.assertEqual(
            disp.service_retry_at(wed_morning, "游戏提示客户端需要更新"),
            int(wed_morning.timestamp()) + 600,
        )

        # Handoff unavailable -> +2 minutes (120s)
        self.assertEqual(
            disp.service_retry_at(wed_morning, "模拟器交接等待：启动游戏后尚未回到登录入口，本轮任务尚未开始"),
            int(wed_morning.timestamp()) + 120,
        )


if __name__ == "__main__":
    unittest.main()
