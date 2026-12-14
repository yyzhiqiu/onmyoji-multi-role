"""Unit tests for P0 layered recovery helpers in module/role_dispatcher.py."""
import sqlite3
import sys
import types
import unittest
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC_ROOT))

# Stub heavy OAS dependencies so unit tests run locally without full container deps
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
    if mod_name not in sys.modules:
        m = types.ModuleType(mod_name)
        sys.modules[mod_name] = m

sys.modules['filelock'].FileLock = object
sys.modules['filelock'].Timeout = Exception
sys.modules['module.logger'].logger = types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None)
sys.modules['module.role_store'].database = None
sys.modules['module.role_store'].device_lock = None
sys.modules['module.config.config'].Config = object
sys.modules['module.config.anti_ban'].AntiBanGuard = object

from module import role_dispatcher as rd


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
        events = []
        dev = types.SimpleNamespace(
            app_stop=lambda: events.append('stop'),
            app_start=lambda: events.append('start'),
        )
        orig_sleep = rd.time.sleep
        rd.time.sleep = lambda s: events.append(('sleep', s))
        try:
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
