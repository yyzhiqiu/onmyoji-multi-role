"""Pure-Python regression tests for Phase 1 safety, navigation, web-control, and task hardening."""

import asyncio
import importlib.util
import os
import sqlite3
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path


def _stub_mod(name, **attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


def _logger_stub():
    return types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        hr=lambda *a, **k: None,
        attr=lambda *a, **k: None,
    )


class TestPhase1SafetyAndCoreHardening(unittest.TestCase):
    def test_fixed_window_precheck_phase_does_not_poison_idle_or_fast_relay(self):
        rd_src = (REPO_ROOT / "module" / "role_dispatcher.py").read_text(encoding="utf-8")
        self.assertIn("board.record(pid, command, '窗口预检', '信息', pre_reason)", rd_src)
        self.assertIn("phase <> '窗口预检'", rd_src)

        # Verify SQL semantics directly on an in-memory schedule_events DB
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE schedule_events(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, pid TEXT, task TEXT, phase TEXT, level TEXT, detail TEXT)")
        db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(1000,'pA','KekkaiUtilize','结束','信息','完成')")
        db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(1005,'pB','DemonEncounter','窗口预检','信息','未到逢魔窗口')")
        # role_idle.candidate() query still sees pA as the latest '结束'
        ev = db.execute("SELECT id,pid,phase,level FROM schedule_events WHERE phase IN ('准备','结束') ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(ev["pid"], "pA")
        # _can_fast_relay_in_yard intervening query ignores '窗口预检' from pB
        inter = db.execute(
            "SELECT 1 FROM schedule_events WHERE id > ? AND phase <> '窗口预检' AND (pid <> ? OR task = '空闲退出') LIMIT 1",
            (ev["id"], "pA"),
        ).fetchone()
        self.assertIsNone(inter)
        db.close()

    def test_kirin_post_win_recognizer_and_exit_back(self):
        dp_src = (REPO_ROOT / "tasks" / "GameUi" / "default_pages.py").read_text(encoding="utf-8")
        self.assertIn("any_of(GameUiAssets.I_CHECK_HUNT_KIRIN, HuntAssets.I_KIRIN_END, HuntAssets.I_KIRIN_GATHER)", dp_src)
        self.assertIn("any_of(GameUiAssets.I_CHECK_HUNT, HuntAssets.I_NW_DONE)", dp_src)
        hunt_src = (REPO_ROOT / "tasks" / "Hunt" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("self.ui_click_until_disappear(self.I_UI_BACK_YELLOW)", hunt_src)
        self.assertIn("backed_once = False", hunt_src)

    def test_multi_line_param_type_supported_in_router_and_routes(self):
        rr_src = (REPO_ROOT / "module" / "server" / "role_routes.py").read_text(encoding="utf-8")
        self.assertIn("'multi_line'", rr_src)
        sr_src = (REPO_ROOT / "module" / "server" / "script_router.py").read_text(encoding="utf-8")
        self.assertIn("case 'string' | 'enum' | 'multi_line':", sr_src)

    def test_role_notify_accepts_env_smtp_password_without_writing_it_to_disk(self):
        with tempfile.TemporaryDirectory() as td:
            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_store": _stub_mod("module.role_store", D=Path(td), database=lambda: None),
            }
            with isolated_modules(stubs), patch.dict(os.environ, {"OAS_NOTIFY_SMTP_PASSWORD": "env-secret-value"}):
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")
                saved = rn.save_notify_settings({
                    "enabled": True,
                    "smtp_host": "smtp.example.com",
                    "smtp_port": 465,
                    "use_ssl": True,
                    "username": "bot@example.com",
                    "password": "",
                    "recipients": ["ops@example.com"],
                })
                self.assertTrue(saved["enabled"])
                self.assertTrue(saved["password_set"])
                disk_text = (Path(td) / "notify.json").read_text(encoding="utf-8")
                self.assertNotIn("env-secret-value", disk_text)

    def test_web_control_stream_manager_revokes_on_logout_and_always_pkills_scrcpy(self):
        app_src = (REPO_ROOT / "web-control" / "app.py").read_text(encoding="utf-8")
        self.assertIn("await STREAM_MANAGER.preempt_token(token_hash)", app_src)
        self.assertIn("await STREAM_MANAGER.preempt_all()", app_src)
        self.assertIn("if now_ts - last_session_check >= 15.0:", app_src)
        self.assertIn("if scid_hex:", app_src)
        self.assertNotIn("if scid_hex and (abnormal_exit or cancel_ev.is_set()):", app_src)

        # Exercise StreamSessionManager.preempt_token & preempt_all directly
        spec = importlib.util.spec_from_file_location("_wc_app_phase1", REPO_ROOT / "web-control" / "app.py")
        class _FakeApp:
            def __init__(self, **kw):
                self.router = types.SimpleNamespace(add_get=lambda *a, **k: None, add_post=lambda *a, **k: None)
                self.on_startup = []
                self.on_cleanup = []

        wc_stubs = {
            "aiohttp": _stub_mod(
                "aiohttp",
                WSMsgType=types.SimpleNamespace(TEXT=1),
                web=types.SimpleNamespace(middleware=lambda fn: fn, Application=_FakeApp),
            ),
        }
        with isolated_modules(wc_stubs), patch.dict(os.environ, {"WEB_CONTROL_SKIP_INIT": "1"}):
            wc = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(wc)

            async def _exercise():
                mgr = wc.StreamSessionManager()
                closed = []

                class _FakeWS:
                    closed = False
                    async def send_json(self, d):
                        closed.append(("msg", d))
                    async def close(self):
                        self.closed = True
                        closed.append(("close", True))

                ws = _FakeWS()
                gen, cancel_ev, done_ev = await mgr.acquire(ws, token_hash="tok_a")
                # Non-matching token does NOT preempt
                await mgr.preempt_token("tok_other")
                self.assertFalse(cancel_ev.is_set())
                # Matching token preempts and waits for release
                async def _release_soon():
                    await cancel_ev.wait()
                    mgr.release(gen, done_ev)
                rel_task = asyncio.create_task(_release_soon())
                await mgr.preempt_token("tok_a")
                await rel_task
                self.assertTrue(cancel_ev.is_set())
                self.assertTrue(ws.closed)

                # preempt_all disconnects active stream unconditionally
                ws2 = _FakeWS()
                gen2, cancel_ev2, done_ev2 = await mgr.acquire(ws2, token_hash="tok_b")
                async def _release_soon2():
                    await cancel_ev2.wait()
                    mgr.release(gen2, done_ev2)
                rel_task2 = asyncio.create_task(_release_soon2())
                await mgr.preempt_all()
                await rel_task2
                self.assertTrue(cancel_ev2.is_set())
                self.assertTrue(ws2.closed)

            asyncio.run(_exercise())

    def test_daily_trifles_summon_recall_stops_after_one_ticket(self):
        dt_stubs = {
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod("module.exception", TaskEnd=Exception),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.DailyTrifles": _stub_mod("tasks.DailyTrifles", __path__=[]),
            "tasks.DailyTrifles.page": _stub_mod("tasks.DailyTrifles.page", page_store_gift_room=object()),
            "tasks.DailyTrifles.config": _stub_mod("tasks.DailyTrifles.config", DailyTriflesConfig=object, SummonType=object),
            "tasks.DailyTrifles.assets": _stub_mod("tasks.DailyTrifles.assets", DailyTriflesAssets=type("DTA", (), {})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_summon=object(), page_mall=object()),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.Summon": _stub_mod("tasks.Component.Summon", __path__=[]),
            "tasks.Component.Summon.summon": _stub_mod("tasks.Component.Summon.summon", Summon=type("S", (), {})),
        }
        with isolated_modules(dt_stubs):
            dt = load_module_from_path("tasks.DailyTrifles.script_task", REPO_ROOT / "tasks" / "DailyTrifles" / "script_task.py")
            task = dt.ScriptTask.__new__(dt.ScriptTask)
            task.I_RECALL_TICKET = "T"
            task.I_RECALL_ONE_TICKET = "ONE"
            task.I_RECALL_SM_CONFIRM = "CONF"
            task.I_SM_CONFIRM_2 = "CONF2"
            task.I_UI_CANCEL = "CAN"
            task.I_UI_BACK_RED = "BACK_R"
            task.I_RECALL_TITLE = "TITLE"
            task.I_RECALL_ENTER = "ENTER"
            task.O_SELECT_SM2 = types.SimpleNamespace(coord=lambda: (100, 100))
            task.O_SELECT_SM3 = types.SimpleNamespace(coord=lambda: (200, 100))
            task.O_SELECT_SM4 = types.SimpleNamespace(coord=lambda: (300, 100))
            task.goto_page = lambda *a, **k: True
            task.click = lambda *a, **k: True
            for i in range(1, 5):
                setattr(task, f"S_RANDOM_SWIPE_{i}", types.SimpleNamespace(name=""))
            task.device = types.SimpleNamespace(image="img", click=lambda *a, **k: None)
            ocr_calls = {"n": 0}
            task.O_RECALL_TICKET_AREA = types.SimpleNamespace(ocr=lambda img: (ocr_calls.update(n=ocr_calls["n"] + 1), "99")[1])
            task.screenshot = lambda: None
            task.wait_until_appear = lambda *a, **k: True
            task.appear = lambda target, **k: target in ("T", "TITLE", "ONE", "CONF")
            task.appear_then_click = lambda *a, **k: False
            confirmed = []
            task.ui_click_until_disappear = lambda target, **k: confirmed.append(target)
            with patch.object(dt, "sleep"):
                task.summon_recall()
            # Must stop after 1 summon even though OCR still reports 99 tickets!
            self.assertEqual(ocr_calls["n"], 1)
            self.assertEqual(confirmed, ["CONF"])

    def test_secret_wanted_realm_ryou_richman_and_mail_fixes(self):
        # Secret: layer_9=False breaks without fighting, if not buff:, no I_CHECK_MAIN hang
        sec_src = (REPO_ROOT / "tasks" / "Secret" / "script_task.py").read_text(encoding="utf-8")
        self.assertNotIn("if buff is []:", sec_src)
        self.assertIn("if not con.layer_9:", sec_src)
        self.assertIn("if not con.layer_10:", sec_src)
        self.assertNotIn("self.ui_click(self.I_UI_BACK_YELLOW, self.I_CHECK_MAIN)", sec_src)

        # WantedQuests: safe empty destination + endswith('番外') + if filtered:
        wq_src = (REPO_ROOT / "tasks" / "WantedQuests" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("if any(wq_destination.endswith(sfx) for sfx in layer_limit if sfx):", wq_src)
        self.assertNotIn("if not filtered and len(filtered) != 0:", wq_src)
        self.assertIn("if filtered:", wq_src)

        # RealmRaid: fire() returns False after >20 retries
        rr_src = (REPO_ROOT / "tasks" / "RealmRaid" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("if retry_clean > 20:", rr_src)
        self.assertIn("return False", rr_src)

        # RyouToppa: hour < 5 (not <= 5)
        rt_src = (REPO_ROOT / "tasks" / "RyouToppa" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("datetime.now().hour >= 21 or datetime.now().hour < 5", rt_src)
        self.assertNotIn("datetime.now().hour <= 5", rt_src)

        # RichMan: Consignment always calls back_mall() & Bondlings aborts if enter returns False
        con_stubs = {
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.Buy": _stub_mod("tasks.Component.Buy", __path__=[]),
            "tasks.Component.Buy.buy": _stub_mod("tasks.Component.Buy.buy", Buy=type("B", (), {})),
            "tasks.RichMan": _stub_mod("tasks.RichMan", __path__=[]),
            "tasks.RichMan.mall": _stub_mod("tasks.RichMan.mall", __path__=[]),
            "tasks.RichMan.mall.navbar": _stub_mod("tasks.RichMan.mall.navbar", MallNavbar=type("MN", (), {})),
            "tasks.RichMan.config": _stub_mod("tasks.RichMan.config", Consignment=object, Bondlings=object),
            "tasks.RichMan.assets": _stub_mod("tasks.RichMan.assets", RichManAssets=object),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_guild=object()),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=object),
        }
        with isolated_modules(con_stubs):
            con_mod = load_module_from_path("tasks.RichMan.mall.consignment", REPO_ROOT / "tasks" / "RichMan" / "mall" / "consignment.py")
            c_obj = con_mod.Consignment.__new__(con_mod.Consignment)
            backed = []
            c_obj._enter_consignment = lambda: True
            c_obj.screenshot = lambda: None
            c_obj.I_CON_ENTER = "E"
            c_obj.I_CON_ENTER_CHECK = "EC"
            c_obj.ui_click = lambda *a, **k: False
            c_obj.back_mall = lambda: backed.append(True)
            with patch.object(con_mod.time, "sleep"):
                c_obj.execute_consignment(types.SimpleNamespace(enable=True, buy_sale_ticket=True))
            self.assertEqual(backed, [True])

            bl_mod = load_module_from_path("tasks.RichMan.mall.bondlings", REPO_ROOT / "tasks" / "RichMan" / "mall" / "bondlings.py")
            b_obj = bl_mod.Bondlings.__new__(bl_mod.Bondlings)
            bought = []
            b_obj._enter_bondlings = lambda: False
            b_obj._bondlings_base = lambda **k: bought.append(k)
            b_obj.execute_bondlings(types.SimpleNamespace(enable=True, bondling_stone=1, random_soul=1, high_bondling_discs=1, medium_bondling_discs=1))
            self.assertEqual(bought, [])

        # KekkaiUtilize: hard settle deadline ceiling on mail claim
        ku_src = (REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("hard_settle_deadline = time.monotonic() + 35.0", ku_src)
        self.assertIn("min(hard_settle_deadline,", ku_src)

    def test_kekkai_utilize_ignored_cards_new_badge_and_checkin_retry(self):
        rules = load_module_from_path("tasks.KekkaiUtilize.rules", REPO_ROOT / "tasks" / "KekkaiUtilize" / "rules.py")
        self.assertTrue(rules.is_ignored_card_text("金币+73441"))
        self.assertTrue(rules.is_ignored_card_text("金币+56045"))
        self.assertTrue(rules.is_ignored_card_text("随机奖励+8"))
        self.assertTrue(rules.is_ignored_card_text("经验+36000"))
        self.assertFalse(rules.is_ignored_card_text("体力 +134"))
        self.assertFalse(rules.is_ignored_card_text("勾玉 +67"))
        self.assertFalse(rules.is_ignored_card_text(""))
        # Backwards compatibility: parse_card_num_text still returns ('unknown', 0) for non-target text
        self.assertEqual(rules.parse_card_num_text("金币+73441"), ("unknown", 0))

        ku_src = (REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("level_text.strip() == '新' and checked.strip() == '新'", ku_src)
        self.assertIn("if is_ignored_card_text(raw_text):", ku_src)
        self.assertIn("for row_attempt in range(2):", ku_src)

    def test_demon_encounter_same_day_boss_retry_and_overlay_closer(self):
        class _TaskEnd(Exception):
            pass

        class _FakeTimer:
            def __init__(self, *a, **k):
                pass
            def start(self):
                return self

        de_stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=property),
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod("module.exception", GameStuckError=RuntimeError, TaskEnd=_TaskEnd),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod("tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object),
            "tasks.DemonEncounter": _stub_mod("tasks.DemonEncounter", __path__=[]),
            "tasks.DemonEncounter.config": _stub_mod("tasks.DemonEncounter.config", BossType=object, DemonEncounter=object, convert_to_general_battle_config=lambda *a, **k: None),
            "tasks.DemonEncounter.assets": _stub_mod("tasks.DemonEncounter.assets", DemonEncounterAssets=type("DEA", (), {})),
            "tasks.DemonEncounter.data": _stub_mod("tasks.DemonEncounter.data", __path__=[]),
            "tasks.DemonEncounter.data.answer": _stub_mod("tasks.DemonEncounter.data.answer", Answer=object),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.courtyard_hud": _stub_mod("tasks.GameUi.courtyard_hud", town_landmarks=lambda *a, **k: False),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_town=object(), page_demon_encounter_realworld=object(), page_shikigami_records=object()),
        }
        with isolated_modules(de_stubs):
            de = load_module_from_path("tasks.DemonEncounter.script_task", REPO_ROOT / "tasks" / "DemonEncounter" / "script_task.py")

            class _FakeDT(datetime):
                _now = datetime(2026, 12, 28, 17, 39, 0)
                @classmethod
                def now(cls, tz=None):
                    return cls._now

            # 1. Within window: retry #1 schedules +15m with server=False
            t1 = de.ScriptTask.__new__(de.ScriptTask)
            t1.lantern_warnings = ["灯笼战斗未获胜"]
            calls = []
            t1.set_next_run = lambda **kw: calls.append(kw)
            with patch.object(de, "datetime", _FakeDT):
                with self.assertRaises(_TaskEnd):
                    t1._retry_unverified_boss_or_finish()
            self.assertEqual(len(calls), 1)
            self.assertFalse(calls[0]["server"])
            self.assertEqual(calls[0]["target"], datetime(2026, 12, 28, 17, 54, 0))
            self.assertIn("15 分钟后复查剩余首领（第 1/2 次）", t1.result_message)
            self.assertIn("灯笼战斗未获胜", t1.result_message)

            # 2. Resume parses retry count = 1 & keeps lantern warnings
            t2 = de.ScriptTask.__new__(de.ScriptTask)
            t2.resume_unstarted_boss(t1.result_message + "；收尾未完成：测试")
            self.assertTrue(t2.resume_remaining_boss)
            self.assertEqual(t2.unverified_boss_retries, 1)
            self.assertEqual(t2.saved_lantern_warnings, ["灯笼战斗未获胜"])

            # 3. After 2 retries, falls back to finish_daily(..., False)
            t3 = de.ScriptTask.__new__(de.ScriptTask)
            t3.lantern_warnings = []
            t3.unverified_boss_retries = 2
            finished = []
            t3.finish_daily = lambda msg, ok: (finished.append((msg, ok)), (_ for _ in ()).throw(_TaskEnd()))
            with patch.object(de, "datetime", _FakeDT):
                with self.assertRaises(_TaskEnd):
                    t3._retry_unverified_boss_or_finish()
            self.assertEqual(finished, [("现世探索剩余 0/4；首领结果未核实，按失败间隔复查", False)])

            # 4. Past 21:45 (next_target >= 21:55) also falls back to finish_daily
            _FakeDT._now = datetime(2026, 12, 28, 21, 45, 0)
            t4 = de.ScriptTask.__new__(de.ScriptTask)
            t4.lantern_warnings = []
            t4.unverified_boss_retries = 0
            finished4 = []
            t4.finish_daily = lambda msg, ok: (finished4.append((msg, ok)), (_ for _ in ()).throw(_TaskEnd()))
            with patch.object(de, "datetime", _FakeDT):
                with self.assertRaises(_TaskEnd):
                    t4._retry_unverified_boss_or_finish()
            self.assertEqual(len(finished4), 1)

            # 5. _register_unknown_closers inserts overlay closer at front
            t4.navigator = types.SimpleNamespace(local_unknown_closers=[])
            t4._register_unknown_closers()
            self.assertEqual(t4.navigator.local_unknown_closers, [t4._dismiss_blocking_overlay])

    def test_guild_store_clicks_before_ocr_and_weekly_trifles_timeout(self):
        gs_logic = load_module_from_path(
            "tasks.RichMan.guild_store_logic",
            REPO_ROOT / "tasks" / "RichMan" / "guild_store_logic.py",
        )
        g_stubs = {
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=lambda **kw: types.SimpleNamespace(**kw)),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.Buy": _stub_mod("tasks.Component.Buy", __path__=[]),
            "tasks.Component.Buy.buy": _stub_mod("tasks.Component.Buy.buy", Buy=type("B", (), {})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("G", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_guild=object(), page_main=object(), random_click=lambda: None),
            "tasks.RichMan": _stub_mod("tasks.RichMan", __path__=[]),
            "tasks.RichMan.assets": _stub_mod("tasks.RichMan.assets", RichManAssets=type("A", (), {})),
            "tasks.RichMan.config": _stub_mod("tasks.RichMan.config", GuildStore=object),
            "tasks.RichMan.guild_store_logic": gs_logic,
        }
        with isolated_modules(g_stubs):
            gm = load_module_from_path("tasks.RichMan.guild", REPO_ROOT / "tasks" / "RichMan" / "guild.py")
            g = gm.Guild.__new__(gm.Guild)
            events = []
            g.device = types.SimpleNamespace(click=lambda **kw: events.append(("click", kw["x"], kw["y"])))
            g.I_BUY_RMB = "RMB"
            g.I_BUY_PLUS = "PLUS"
            g.I_GUILD_CHECK_SCRAP = "SCRAP"
            g.I_UI_CONFIRM = "CONF"
            g.screenshot = lambda: events.append(("shot",))
            g.appear = lambda target: target == "PLUS" and any(e[0] == "click" for e in events)
            g._ocr_guild_tokens = lambda: (events.append(("ocr",)), [])[1]
            g.buy_more = lambda tap, num: (events.append(("buy_more", num)), True)[1]
            g._dismiss_purchase_modal_or_reward = lambda: events.append(("dismiss",))

            spec = gs_logic.GUILD_STORE_SPEC_BY_KEY["random_six_star_soul"]
            card = gs_logic.VisibleGuildCard(spec, 830, 438, 830, 500, "available", 2, None, 200)
            with patch.object(gm.time, "sleep"):
                ok = g._buy_guild_card(card, 2)
            self.assertTrue(ok)
            self.assertEqual(events[0], ("click", 830, 500))
            self.assertNotIn(("ocr",), events)
            self.assertIn(("buy_more", None), events)

        wt_src = (REPO_ROOT / "tasks" / "WeeklyTrifles" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("enter_timer = Timer(40).start()", wt_src)
        self.assertIn("def _dismiss_collection_popup(self, *, allow_ocr: bool = False)", wt_src)


if __name__ == "__main__":
    unittest.main()
