"""Unit tests for P0 layered recovery helpers in module/role_dispatcher.py."""
import importlib.util
import sqlite3
import types
import unittest
from pathlib import Path

from tests._helpers import isolated_modules

SRC_ROOT = Path(__file__).resolve().parents[1]


def _load_role_dispatcher():
    stubs = {}
    for mod_name in (
        'filelock',
        'module.logger',
        'module.role_board',
        'module.role_profiles',
        'module.role_store',
        'module.config',
        'module.config.config',
        'module.config.anti_ban',
    ):
        stubs[mod_name] = types.ModuleType(mod_name)

    mod_pkg = types.ModuleType('module')
    mod_pkg.__path__ = [str(SRC_ROOT / 'module')]
    stubs['module'] = mod_pkg
    stubs['filelock'].FileLock = object
    stubs['filelock'].Timeout = Exception
    stubs['module.logger'].logger = types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None)
    stubs['module.role_store'].database = None
    stubs['module.role_store'].device_lock = None
    stubs['module.config.config'].Config = object
    stubs['module.config.anti_ban'].AntiBanGuard = object

    with isolated_modules(stubs, clear_prefixes=('module', 'filelock')):
        spec = importlib.util.spec_from_file_location(
            'module.role_dispatcher', str(SRC_ROOT / 'module' / 'role_dispatcher.py')
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


rd = _load_role_dispatcher()


class TestP0Recovery(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)')
        self.db.execute('CREATE TABLE history (task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT)')

    def tearDown(self):
        self.db.close()

    def test_recoverable_vs_hard_stop_rotation_errors(self):
        self.assertTrue(rd.is_recoverable_rotation_error(RuntimeError('标题页未打开已有角色列表')))
        self.assertTrue(rd.is_recoverable_rotation_error(RuntimeError('130 秒内未到达庭院，当前为未识别的页面')))
        self.assertTrue(rd.is_recoverable_rotation_error(RuntimeError('角色列表连续 6 次读取仍未稳定')))
        self.assertFalse(rd.is_recoverable_rotation_error(RuntimeError('角色身份二次核对不一致，未执行日常')))
        self.assertFalse(rd.is_recoverable_rotation_error(RuntimeError('登录确认页显示的账号与所选账号不一致，已停止')))
        self.assertFalse(rd.is_recoverable_rotation_error(RuntimeError('「渡世之风」出现重复角色卡片')))

    def test_rotation_retry_limit_and_reset(self):
        pid, cmd, due = 'r1', 'KekkaiActivation', '2026-11-22 18:10:00'
        self.assertEqual(rd.consume_rotation_retry(self.db, pid, cmd, due), 1)
        self.assertEqual(rd.consume_rotation_retry(self.db, pid, cmd, due), 2)
        self.assertIsNone(rd.consume_rotation_retry(self.db, pid, cmd, due))

        # New due time resets counter automatically
        self.assertEqual(rd.consume_rotation_retry(self.db, pid, cmd, '2026-11-22 19:00:00'), 1)
        rd.clear_rotation_retry(self.db, pid)
        self.assertEqual(rd.consume_rotation_retry(self.db, pid, cmd, '2026-11-22 19:00:00'), 1)

    def test_task_soft_fail_limit_and_reset(self):
        pid, cmd = 'r1', 'KekkaiUtilize'
        self.assertEqual(rd.consume_task_soft_fail(self.db, pid, cmd), 1)
        self.assertEqual(rd.consume_task_soft_fail(self.db, pid, cmd), 2)
        self.assertIsNone(rd.consume_task_soft_fail(self.db, pid, cmd))

        # Different task on same role has independent counter
        self.assertEqual(rd.consume_task_soft_fail(self.db, pid, 'AreaBoss'), 1)

        # Reset on success
        rd.reset_task_soft_fail(self.db, pid, cmd)
        self.assertEqual(rd.consume_task_soft_fail(self.db, pid, cmd), 1)

    def test_relaunch_to_entry_and_demon_history_filter(self):
        import sys
        from unittest.mock import patch

        events = []
        dev = types.SimpleNamespace(
            app_stop=lambda: events.append('stop'),
            app_start=lambda: events.append('start'),
        )
        fake_logger = types.ModuleType('module.logger')
        fake_logger.logger = types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None)
        orig_sleep = rd.time.sleep
        rd.time.sleep = lambda s: events.append(('sleep', s))
        try:
            with patch.dict(sys.modules, {'module.logger': fake_logger}):
                ok = rd.relaunch_to_entry(dev, lambda pages, lim: events.append(('wait', lim)))
            self.assertTrue(ok)
            self.assertEqual(events, ['stop', ('sleep', 2), 'start', ('wait', rd.LAUNCH_ENTRY_TIMEOUT)])
        finally:
            rd.time.sleep = orig_sleep

        # Verify DemonEncounter SQL skips soft-deferred rows
        self.db.execute("INSERT INTO history VALUES ('DemonEncounter','2026-11-22 17:00:00','a1','z1','现世探索剩余 0/4；未开始首领挑战')")
        self.db.execute("INSERT INTO history VALUES ('DemonEncounter','2026-11-22 17:30:00','a1','z1','未能进入现世逢魔，已延后 30 分钟重试（第 1/2 次）')")
        prior = self.db.execute(
            "SELECT status FROM history WHERE task=? AND a=? AND zone=? AND due>=? AND due<? AND status NOT LIKE '%已延后%分钟重试%' ORDER BY due DESC LIMIT 1",
            ('DemonEncounter', 'a1', 'z1', '2026-11-22 00:00:00', '2026-11-22 18:00:00')
        ).fetchone()
        self.assertEqual(prior[0], '现世探索剩余 0/4；未开始首领挑战')


if __name__ == '__main__':
    unittest.main()
