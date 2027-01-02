"""Pure-Python tests for R1: Dokan battle report, 4-role daily yield digest & daily email."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path

PID_A = "r000000000000000000000001"
PID_B = "r000000000000000000000002"
PID_C = "r000000000000000000000003"
PID_D = "r000000000000000000000004"


def _stub_mod(name: str, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _logger_stub():
    return types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        exception=lambda *a, **k: None,
    )


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _create_sqlite_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS role_notices(
            id INTEGER PRIMARY KEY,
            pid TEXT NOT NULL,
            task TEXT NOT NULL,
            at INTEGER NOT NULL,
            kind TEXT NOT NULL DEFAULT 'skipped',
            reason TEXT NOT NULL,
            next_run TEXT NOT NULL DEFAULT '',
            has_screenshot INTEGER NOT NULL DEFAULT 0,
            acked INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS history(
            task TEXT,
            due TEXT,
            a TEXT,
            zone TEXT,
            status TEXT,
            stamp TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.commit()
    conn.close()


def _db_ctx_factory(db_path: Path):
    @contextmanager
    def _db():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    return _db


def _roles_fixture():
    return [
        {"id": PID_A, "name": "role_A", "zone": "一区", "account": "acct_1", "enabled": True},
        {"id": PID_B, "name": "role_B", "zone": "一区", "account": "acct_2", "enabled": True},
        {"id": PID_C, "name": "role_C", "zone": "二区", "account": "acct_3", "enabled": True},
        {"id": PID_D, "name": "role_D", "zone": "二区", "account": "acct_4", "enabled": True},
    ]


class TestDokanDigestAndReport(unittest.TestCase):
    def test_resolve_dokan_shot_path_security(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            valid_name = f"2026-12-28_203512_{PID_A}_R1_rank.jpg"
            valid_file = rec_dir / valid_name
            valid_file.write_bytes(b"\xff\xd8\xff\xe0")

            outside = rot_dir / "2026-12-28_203512_escape.jpg"
            outside.write_bytes(b"secret")
            esc_link = rec_dir / "2026-12-28_203512_symlink_escape.jpg"
            esc_link.symlink_to(outside)

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=_db_ctx_factory(rot_dir / "x.sqlite")),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                self.assertEqual(
                    rd.resolve_dokan_shot_path(valid_name, rotation_dir=rot_dir),
                    valid_file.resolve(),
                )
                for bad in (
                    "",
                    "../secret.jpg",
                    "sub/2026-12-28_203512_a.jpg",
                    "2026-12-28_203512_a.txt",
                    "not_a_shot.jpg",
                    "2026-12-28_203512_missing.jpg",
                    "2026-12-28_203512_symlink_escape.jpg",
                ):
                    self.assertIsNone(rd.resolve_dokan_shot_path(bad, rotation_dir=rot_dir), f"Must reject {bad}")

    def test_build_dokan_report_two_guilds_force_close_and_timeline(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            db_path = rot_dir / "accounts.sqlite"
            _create_sqlite_db(db_path)

            shot_r1 = f"2026-12-28_203501_{PID_A}_R1_rank.jpg"
            shot_r2 = f"2026-12-28_205001_{PID_A}_R2_reward.png"
            (rec_dir / shot_r1).write_bytes(b"\xff\xd8\xff\xe0")
            (rec_dir / shot_r2).write_bytes(b"\x89PNG\r\n\x1a\n")

            lines = [
                json.dumps({
                    "date": "2026-12-28",
                    "at": "2026-12-28 20:35:01",
                    "pid": PID_A,
                    "round": 1,
                    "guild_name": "星火福利寮",
                    "bounty_wan": 320,
                    "defense_people": 148,
                    "challenge_cost_wan": 40,
                    "outcome": "won",
                    "shots": [
                        {"stage": "Target", "archive_file": "", "diag_task": "Dokan_R1_Target"},
                        {"stage": "Rank", "archive_file": shot_r1, "diag_task": "Dokan_R1_Rank"},
                    ],
                    "ocr_extracts": {"Rank": {"bounty_wan": [320], "highlights": ["勋章+85", "金币+120000"]}},
                    "force_close": {
                        "round": 1,
                        "wait_minutes": 10,
                        "finished_on_return": True,
                        "extra_finish_seconds": 0,
                    },
                }, ensure_ascii=False),
                "{malformed json line",
                json.dumps({
                    "date": "2026-12-28",
                    "at": "2026-12-28 20:50:01",
                    "pid": PID_A,
                    "round": 2,
                    "guild_name": "月影福利寮",
                    "bounty_wan": 360,
                    "defense_people": 160,
                    "challenge_cost_wan": 45,
                    "outcome": "won",
                    "shots": [
                        {"stage": "Reward", "archive_file": shot_r2, "diag_task": "Dokan_R2_Reward"},
                    ],
                    "ocr_extracts": {"Reward": {"highlights": ["勋章+95", "金币+15万"]}},
                    "force_close": {
                        "round": 2,
                        "wait_minutes": 10,
                        "finished_on_return": False,
                        "extra_finish_seconds": 42,
                    },
                }, ensure_ascii=False),
                json.dumps({
                    "date": "2026-12-27",
                    "at": "2026-12-27 20:40:00",
                    "pid": PID_B,
                    "round": 1,
                    "guild_name": "青竹小寮",
                    "bounty_wan": 280,
                    "defense_people": 120,
                    "challenge_cost_wan": 30,
                    "outcome": "force_closed_final",
                    "shots": [],
                    "ocr_extracts": {"Rank": {"highlights": ["勋章+70"]}},
                    "force_close": {"round": 1, "mode": "final_round_no_wait"},
                }, ensure_ascii=False),
            ]
            (rec_dir / "records.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=_db_ctx_factory(db_path)),
                "module.role_profiles": _stub_mod("module.role_profiles", available=_roles_fixture),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                report = rd.build_dokan_report(days=0, rotation_dir=rot_dir, roles=_roles_fixture())

            self.assertEqual(report["dates"], ["2026-12-28", "2026-12-27"])
            sm = report["summary"]
            self.assertEqual(sm["total_rounds"], 3)
            self.assertEqual(sm["total_days"], 2)
            self.assertEqual(sm["hit_count"], 1)
            self.assertEqual(sm["miss_count"], 1)
            self.assertEqual(sm["handoff_count"], 1)
            self.assertEqual(sm["force_close_samples"], 2)
            self.assertEqual(sm["force_close_hit_rate"], 50.0)
            self.assertEqual(sm["total_bounty_wan"], 960)
            self.assertEqual(sm["avg_defense_people"], 142.7)
            self.assertEqual(sm["total_medals"], 250)
            self.assertEqual(sm["total_gold"], 270000)

            day_28 = report["by_day"][0]
            self.assertEqual(day_28["date"], "2026-12-28")
            role_a = day_28["roles"][0]
            self.assertEqual(role_a["role_name"], "role_A")
            self.assertEqual(len(role_a["rounds"]), 2)
            self.assertEqual(role_a["rounds"][0]["timeline"][0]["mode"], "diag")
            self.assertEqual(role_a["rounds"][0]["timeline"][1]["mode"], "archive")
            self.assertEqual(role_a["round_diff"]["bounty_delta_wan"], 40)
            self.assertEqual(role_a["round_diff"]["medals_delta"], 10)
            self.assertEqual(role_a["round_diff"]["gold_delta"], 30000)

    def test_dokan_stage_and_outcome_labels_are_pure_chinese(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            db_path = rot_dir / "accounts.sqlite"
            _create_sqlite_db(db_path)

            all_stages = [
                "EntryMap", "PreStageEnd", "WaveNoTarget", "Target", "CdNotice",
                "OpenConfirm", "Gather", "BattleStart", "ForceCloseM2Prep",
                "ForceCloseTrigger", "ForceCloseResumeModal", "ForceCloseResumed",
                "ForceCloseMaster", "ForceCloseYard", "MemberEnd", "Master",
                "Abandon", "AbandonModal", "VoteBefore", "VoteClick1", "VoteClick2",
                "VoteConfirmModal", "VoteAfter", "VoteSettled", "LobbyExitBefore",
                "LobbyExitAfter", "Daruma", "Rank", "Reward", "UnknownFutureStage",
            ]
            (rec_dir / "records.jsonl").write_text(
                json.dumps({
                    "date": "2026-12-28",
                    "at": "2026-12-28 20:40:00",
                    "pid": PID_A,
                    "round": 1,
                    "guild_name": "测试福利寮",
                    "bounty_wan": 420,
                    "defense_people": 130,
                    "challenge_cost_wan": 50,
                    "outcome": "returned_map",
                    "shots": [
                        {"stage": st, "archive_file": "", "diag_task": f"Dokan_R1_{st}"}
                        for st in all_stages
                    ],
                    "force_close": {"round": 1, "wait_minutes": 10, "finished_on_return": True},
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=_db_ctx_factory(db_path)),
                "module.role_profiles": _stub_mod("module.role_profiles", available=_roles_fixture),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                report = rd.build_dokan_report(days=0, rotation_dir=rot_dir, roles=_roles_fixture())

            round_rec = report["by_day"][0]["roles"][0]["rounds"][0]
            self.assertEqual(round_rec["outcome_label"], "已放弃并投再战")
            timeline = round_rec["timeline"]
            self.assertEqual(len(timeline), len(all_stages))
            for item in timeline:
                self.assertRegex(item["label"], r"[\u4e00-\u9fff]", f"Stage {item['stage']} leaked English: {item['label']}")
                self.assertNotEqual(item["label"], item["stage"])
            by_stage = {item["stage"]: item for item in timeline}
            self.assertEqual(by_stage["EntryMap"]["label"], "进图巡检")
            self.assertFalse(by_stage["EntryMap"]["is_key"])
            self.assertEqual(by_stage["ForceCloseTrigger"]["label"], "触发大退")
            self.assertTrue(by_stage["ForceCloseTrigger"]["is_key"])
            self.assertEqual(by_stage["UnknownFutureStage"]["label"], "过程截图")

    def test_build_daily_yield_digest_four_roles_and_alerts(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            db_path = rot_dir / "accounts.sqlite"
            _create_sqlite_db(db_path)

            (rec_dir / "records.jsonl").write_text(
                "\n".join([
                    json.dumps({
                        "date": "2026-12-28",
                        "at": "2026-12-28 20:35:00",
                        "pid": PID_A,
                        "round": 1,
                        "guild_name": "测试一寮",
                        "bounty_wan": 310,
                        "defense_people": 130,
                        "outcome": "won",
                        "ocr_extracts": {"Rank": {"highlights": ["勋章+80", "金币+100000"]}},
                        "force_close": {"round": 1, "wait_minutes": 10, "finished_on_return": True},
                    }, ensure_ascii=False),
                    json.dumps({
                        "date": "2026-12-28",
                        "at": "2026-12-28 20:50:00",
                        "pid": PID_A,
                        "round": 2,
                        "guild_name": "测试二寮",
                        "bounty_wan": 330,
                        "defense_people": 140,
                        "outcome": "won",
                        "ocr_extracts": {"Rank": {"highlights": ["勋章+90"]}},
                        "force_close": {"round": 2, "wait_minutes": 10, "finished_on_return": True},
                    }, ensure_ascii=False),
                ]) + "\n",
                encoding="utf-8",
            )

            # Write kekkai_records.jsonl for role_A and role_B
            (rot_dir / "kekkai_records.jsonl").write_text(
                "\n".join([
                    json.dumps({
                        "kind": "utilize",
                        "pid": PID_A,
                        "date": "2026-12-28",
                        "at": "2026-12-28 10:00:00",
                        "card_type": "taiko",
                        "card_type_cn": "太鼓",
                        "star": 6,
                        "hourly_rate": 84,
                        "status": "active",
                    }, ensure_ascii=False),
                    json.dumps({
                        "kind": "inventory",
                        "pid": PID_B,
                        "date": "2026-12-28",
                        "at": "2026-12-28 10:05:00",
                        "high_star_taiko": 1,
                        "high_star_fish": 0,
                        "high_star_total": 1,
                        "low_stock": True,
                        "alert_message": "高星结界卡仅剩 1 张",
                    }, ensure_ascii=False),
                ]) + "\n",
                encoding="utf-8",
            )

            db_ctx = _db_ctx_factory(db_path)
            with db_ctx() as db:
                db.execute(
                    "INSERT INTO meta VALUES(?, ?)",
                    (
                        f"kekkai_yield:{PID_B}",
                        json.dumps({"card_type": "fish", "card_type_cn": "斗鱼", "star": 5, "hourly_rate": 135}),
                    ),
                )
                db.execute(
                    "INSERT INTO meta VALUES(?, ?)",
                    (
                        f"kekkai_inventory:{PID_A}",
                        json.dumps({"high_star_taiko": 3, "high_star_fish": 2, "high_star_total": 5, "low_stock": False}),
                    ),
                )
                db.execute(
                    "INSERT INTO role_notices(pid, task, at, kind, reason, acked) VALUES(?, 'KekkaiActivation', 1000, 'card_depleted', '未找到可用6星太鼓', 0)",
                    (PID_C,),
                )
                db.execute(
                    "INSERT INTO history(task, due, a, zone, status) VALUES('KekkaiUtilize', 'd1', 'acct_4', '二区', '6★太鼓 76/h')"
                )

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx),
                "module.role_profiles": _stub_mod("module.role_profiles", available=_roles_fixture),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                digest = rd.build_daily_yield_digest(date="2026-12-28", rotation_dir=rot_dir, roles=_roles_fixture())

            totals = digest["totals"]
            self.assertEqual(totals["role_count"], 4)
            self.assertEqual(totals["taiko_roles"], 2)  # role_A (jsonl) + role_D (history fallback)
            self.assertEqual(totals["fish_roles"], 1)   # role_B (meta)
            self.assertEqual(totals["card_alert_count"], 2)  # role_B (low_stock) + role_C (card_depleted)
            self.assertEqual(totals["dokan_rounds_today"], 2)
            self.assertEqual(totals["force_close_hit_rate_today"], 100.0)
            self.assertEqual(totals["total_medals_today"], 170)
            self.assertEqual(totals["total_gold_today"], 100000)

    def test_daily_yield_digest_neutralizes_unscanned_fast_path_and_computes_live_remaining(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir(parents=True, exist_ok=True)
            db_path = rot_dir / "accounts.sqlite"
            _create_sqlite_db(db_path)

            # Role D has KekkaiActivation disabled in config
            (cfg_dir / f"{PID_D}.json").write_text(
                json.dumps({"kekkai_activation": {"scheduler": {"enable": False}}}),
                encoding="utf-8",
            )
            (cfg_dir / f"{PID_A}.json").write_text(
                json.dumps({"kekkai_activation": {"scheduler": {"enable": True}}}),
                encoding="utf-8",
            )

            db_ctx = _db_ctx_factory(db_path)
            with db_ctx() as db:
                # Legacy corrupted fast-path record (already active, cards=[], fake 0/0 low_stock=True)
                db.execute(
                    "INSERT INTO meta VALUES(?, ?)",
                    (
                        f"kekkai_inventory:{PID_A}",
                        json.dumps({
                            "kind": "activation",
                            "pid": PID_A,
                            "date": "2027-01-02",
                            "at": "2027-01-02 21:00:00",
                            "card_type": "太鼓",
                            "active_card": {
                                "card_type": "未知",
                                "star": 0,
                                "hourly_rate": 0,
                                "status": "active",
                                "newly_activated": False,
                                "remaining_seconds": 9420,
                            },
                            "high_star_taiko": 0,
                            "high_star_fish": 0,
                            "high_star_total": 0,
                            "low_stock": True,
                            "alert_message": "高星结界卡库存不足（5★+ 太鼓 0 张，斗鱼 0 张，低于预警阈值 2 张）",
                            "cards": [],
                        }, ensure_ascii=False),
                    ),
                )

            stubs = {
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=db_ctx),
                "module.role_profiles": _stub_mod("module.role_profiles", available=_roles_fixture),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                digest = rd.build_daily_yield_digest(
                    date="2027-01-02",
                    rotation_dir=rot_dir,
                    roles=_roles_fixture(),
                    now_dt=datetime(2027, 1, 2, 21, 30, 0),
                )

            by_pid = {r["pid"]: r for r in digest["roles"]}
            act_a = by_pid[PID_A]["activation"]
            self.assertFalse(act_a["low_stock"])
            self.assertFalse(act_a["has_alert"])
            self.assertIsNone(act_a["high_star_taiko"])
            self.assertIsNone(act_a["high_star_fish"])
            self.assertEqual(act_a["remaining_seconds"], 9420 - 1800)
            self.assertIn("剩余 2:07:00", act_a["status"])
            self.assertTrue(act_a["enabled"])
            self.assertFalse(by_pid[PID_D]["activation"]["enabled"])
            self.assertEqual(digest["totals"]["card_alert_count"], 0)
            self.assertEqual(digest["alerts"], [])


class TestDailyDigestEmailAndScheduler(unittest.TestCase):
    def test_daily_digest_settings_message_atomic_dedup_and_cooldown(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            db_path = rot_dir / "accounts.sqlite"
            _create_sqlite_db(db_path)
            db_ctx = _db_ctx_factory(db_path)

            sent_messages = []

            class _FakeSMTP:
                fail_next = False

                def __init__(self, host, port, timeout=None):
                    self.host = host
                    self.port = port

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def login(self, user, pwd):
                    pass

                def send_message(self, msg, from_addr=None, to_addrs=None):
                    if _FakeSMTP.fail_next:
                        raise OSError("transient smtp failure")
                    sent_messages.append((msg, from_addr, list(to_addrs or [])))

            clock_mod = load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py")
            store_stub = _stub_mod("module.role_store", D=rot_dir, database=db_ctx)
            profiles_stub = _stub_mod("module.role_profiles", available=_roles_fixture)

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_clock": clock_mod,
                "module.role_store": store_stub,
                "module.role_profiles": profiles_stub,
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                sys.modules["module.role_digest"] = rd
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")

                # Invalid HH:MM rejected
                with self.assertRaises(ValueError):
                    rn.save_notify_settings({
                        "enabled": True,
                        "smtp_host": "smtp.example.com",
                        "smtp_port": 465,
                        "username": "sender@example.com",
                        "password": "dummy-password",
                        "recipients": ["ops@example.com"],
                        "daily_digest_enabled": True,
                        "daily_digest_time": "25:99",
                    })

                saved = rn.save_notify_settings({
                    "enabled": True,
                    "smtp_host": "smtp.example.com",
                    "smtp_port": 465,
                    "use_ssl": True,
                    "username": "sender@example.com",
                    "password": "dummy-password",
                    "recipients": ["ops@example.com"],
                    "daily_digest_enabled": True,
                    "daily_digest_time": "21:30",
                })
                self.assertTrue(saved["daily_digest_enabled"])
                self.assertEqual(saved["daily_digest_time"], "21:30")
                self.assertIn("daily_digest", saved["events"])

                # Asia/Shanghai check: 13:31 UTC == 21:31 Asia/Shanghai -> due!
                dt_due_utc = datetime(2026, 12, 28, 13, 31, 0, tzinfo=timezone.utc)
                dt_before_utc = datetime(2026, 12, 28, 13, 29, 0, tzinfo=timezone.utc)
                self.assertFalse(rn.get_daily_digest_schedule_state(now_dt=dt_before_utc, now_ts=1000.0)["due"])
                self.assertTrue(rn.get_daily_digest_schedule_state(now_dt=dt_due_utc, now_ts=1000.0)["due"])

                # Transient SMTP failure rolls back daily_digest_sent:<date> and sets 20-min cooldown
                with patch.object(rn.smtplib, "SMTP_SSL", _FakeSMTP):
                    _FakeSMTP.fail_next = True
                    res_fail = rn.send_daily_digest(date="2026-12-28", now_dt=dt_due_utc, now_ts=1000.0)
                    self.assertFalse(res_fail["sent"])
                    self.assertEqual(res_fail["reason"], "smtp_error")
                    with db_ctx() as db:
                        self.assertIsNone(db.execute("SELECT v FROM meta WHERE k='daily_digest_sent:2026-12-28'").fetchone())
                        cd_row = db.execute("SELECT v FROM meta WHERE k='daily_digest_retry_after'").fetchone()
                        self.assertIsNotNone(cd_row)
                        self.assertEqual(int(cd_row[0]), 2200)

                    # Still in cooldown 60s later -> suppressed
                    _FakeSMTP.fail_next = False
                    res_cd = rn.send_daily_digest(date="2026-12-28", now_dt=dt_due_utc, now_ts=1060.0)
                    self.assertFalse(res_cd["sent"])
                    self.assertEqual(len(sent_messages), 0)

                    # After cooldown expires -> sends once
                    res_ok = rn.send_daily_digest(date="2026-12-28", now_dt=dt_due_utc, now_ts=2300.0)
                    self.assertTrue(res_ok["sent"])
                    self.assertEqual(len(sent_messages), 1)
                    body_txt = sent_messages[0][0].get_body(preferencelist=("plain",)).get_content()
                    self.assertIn("role_A", body_txt)
                    self.assertIn("role_D", body_txt)
                    self.assertIn("10分钟大退命中率", body_txt)

                    # Duplicate automatic trigger same day -> skipped via daily_digest_sent:2026-12-28
                    res_dup = rn.send_daily_digest(date="2026-12-28", now_dt=dt_due_utc, now_ts=2400.0)
                    self.assertFalse(res_dup["sent"])
                    self.assertEqual(len(sent_messages), 1)

                    # Manual force=True still works
                    res_force = rn.send_daily_digest(date="2026-12-28", force=True, sync=True, now_dt=dt_due_utc, now_ts=2500.0)
                    self.assertTrue(res_force["sent"])
                    self.assertEqual(len(sent_messages), 2)


class TestRoutesAndCaddyContractsR1(unittest.TestCase):
    def test_caddy_allows_r1_routes_and_blocks_traversal(self):
        caddy = (REPO_ROOT / "deploy" / "Caddyfile.example").read_text(encoding="utf-8")
        m = re.search(r"@oasroute\s+path_regexp\s+allowedoas\s+(\S+)", caddy)
        self.assertIsNotNone(m)
        pat = re.compile(m.group(1))

        for ok_path in (
            "/role-catalog/dokan-report",
            "/role-catalog/daily-digest",
            "/role-catalog/notify/daily-digest",
            f"/role-catalog/dokan-shot/2026-12-28_203501_{PID_A}_R1_rank.jpg",
            "/role-catalog/dokan-shot/2026-12-28_203501_role_A_R2_reward.png",
        ):
            self.assertIsNotNone(pat.fullmatch(ok_path), f"@oasroute must allow {ok_path}")

        for bad_path in (
            "/role-catalog/dokan-shot/../notify.json",
            "/role-catalog/dokan-shot/2026-12-28_203501_bad/slash.jpg",
            "/role-catalog/dokan-shot/arbitrary.txt",
            "/role-catalog/dokan-shot/2026-12-28_203501_x.jpeg",
        ):
            self.assertIsNone(pat.fullmatch(bad_path), f"@oasroute must reject {bad_path}")

    def test_role_routes_r1_endpoints_and_app_supervisor(self):
        class _HTTPException(Exception):
            def __init__(self, status_code: int, detail: object = ""):
                super().__init__(f"{status_code}: {detail}")
                self.status_code = status_code
                self.detail = detail

        class _DummyRouter:
            def __init__(self, *a, **kw):
                pass

            def _dec(self, *a, **kw):
                return lambda fn: fn

            get = post = put = delete = websocket = _dec

            def add_api_route(self, *a, **kw):
                pass

            def include_router(self, *a, **kw):
                pass

        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            rec_dir = rot_dir / "dokan_records"
            rec_dir.mkdir(parents=True)
            shot_name = f"2026-12-28_203501_{PID_A}_R1_rank.jpg"
            shot_file = rec_dir / shot_name
            shot_file.write_bytes(b"\xff\xd8\xff\xe0")

            stubs = {
                "fastapi": _stub_mod(
                    "fastapi",
                    APIRouter=_DummyRouter,
                    Body=lambda **k: None,
                    Depends=lambda fn: fn,
                    HTTPException=_HTTPException,
                    WebSocket=object,
                    WebSocketDisconnect=Exception,
                ),
                "fastapi.responses": _stub_mod(
                    "fastapi.responses",
                    FileResponse=lambda path, **kw: {"path": path, **kw},
                    PlainTextResponse=object,
                ),
                "pydantic": _stub_mod("pydantic", BaseModel=object, StrictStr=str),
                "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
                "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    PATTERN=re.compile(r"^r[0-9a-f]{24}$"),
                    available=_roles_fixture,
                ),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=lambda: None),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=object),
                "module.config.utils": _stub_mod("module.config.utils", convert_to_underscore=lambda s: s.lower()),
                "module.server": _stub_mod("module.server", __path__=[]),
                "module.server.script_router": _stub_mod("module.server.script_router", script_test=lambda: None, script_menu=lambda: None),
                "module.server.role_logs": _stub_mod("module.server.role_logs", readable=lambda s: s, local_stamp=lambda s: s),
                "module.server.home_router": _stub_mod("module.server.home_router", home_menu=lambda: None, home_test=lambda: None, additional_translate=lambda: {}),
            }
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_digest", REPO_ROOT / "module" / "role_digest.py")
                sys.modules["module.role_digest"] = rd
                rr = load_module_from_path("module.server.role_routes", REPO_ROOT / "module" / "server" / "role_routes.py")

                with self.assertRaises(_HTTPException) as ctx400:
                    rr.get_dokan_report(pid="bad_pid")
                self.assertEqual(ctx400.exception.status_code, 400)

                with self.assertRaises(_HTTPException) as ctx_shot400:
                    rr.get_dokan_shot("../bad.jpg")
                self.assertEqual(ctx_shot400.exception.status_code, 400)

                with self.assertRaises(_HTTPException) as ctx_shot404:
                    rr.get_dokan_shot("2026-12-28_203501_missing.jpg")
                self.assertEqual(ctx_shot404.exception.status_code, 404)

                resp = rr.get_dokan_shot(shot_name)
                self.assertEqual(resp["path"], shot_file.resolve())
                self.assertEqual(resp["media_type"], "image/jpeg")
                self.assertEqual(resp["headers"]["Cache-Control"], "private, no-store")

                rep = rr.get_dokan_report(days=14)
                self.assertIn("summary", rep)
                dig = rr.get_daily_digest()
                self.assertIn("totals", dig)

                with patch.dict(sys.modules, {"module.role_notify": _stub_mod("module.role_notify", send_daily_digest=lambda **kw: {"ok": True, "sent": True, "date": kw.get("date")})}):
                    out = asyncio.run(rr.trigger_daily_digest_email(types.SimpleNamespace(date="2026-12-28")))
                    self.assertTrue(out["sent"])

        app_src = (REPO_ROOT / "module" / "server" / "app.py").read_text(encoding="utf-8")
        self.assertIn("_supervise_daily_digest", app_src)
        self.assertIn("daily_digest_supervisor", app_src)


if __name__ == "__main__":
    unittest.main()
