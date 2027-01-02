#!/usr/bin/env python3
"""Self-contained stdlib mock HTTP server for workbench real-browser E2E testing (Python 3.10+)."""
from __future__ import annotations

import argparse
import base64
import copy
import json
import mimetypes
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKBENCH_DIR = REPO_ROOT / "workbench"
ZH_I18N_PATH = REPO_ROOT / "module" / "config" / "i18n" / "zh-CN.json"

SHANGHAI_TZ = timezone(timedelta(hours=8))

# Synthetic 1x1 transparent PNG and 1x1 RGB JPEG (no external deps)
SYNTHETIC_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
SYNTHETIC_JPG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////"
    "wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="
)

PID_A = "r000000000000000000000001"
PID_B = "r000000000000000000000002"
PID_C = "r000000000000000000000003"
PID_D = "r000000000000000000000004"
PID_BIN = "r000000000000000000000099"

CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "frame-src 'self'; frame-ancestors 'self'; object-src 'none'; base-uri 'self'"
)


def _now_sh() -> datetime:
    return datetime.now(SHANGHAI_TZ).replace(tzinfo=None)


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _load_zh_i18n() -> dict[str, str]:
    try:
        raw = json.loads(ZH_I18N_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}
    except Exception:
        pass
    return {
        "KekkaiUtilize": "结界蹭卡",
        "KekkaiActivation": "结界挂卡",
        "Dokan": "道馆突破",
        "RichMan": "富豪礼遇",
        "Delegation": "式神委派",
        "WantedQuests": "悬赏封印",
        "Exploration": "探索副本",
        "Hunt": "狩猎战",
        "GuildBanquet": "寮宴会",
    }


def _build_initial_state() -> dict[str, Any]:
    now_ts = int(time.time())
    now_dt = _now_sh()
    today_str = now_dt.strftime("%Y-%m-%d")
    yesterday_str = (now_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    future_1 = _fmt_dt(now_dt + timedelta(minutes=25))
    future_2 = _fmt_dt(now_dt + timedelta(minutes=55))
    future_3 = _fmt_dt(now_dt + timedelta(hours=2))

    roles = [
        {
            "id": PID_A,
            "name": "role_A",
            "recognized_name": "role_A",
            "manual_name": None,
            "zone": "区服一",
            "account": "acct_1",
            "label": "主力号",
            "enabled": True,
            "running": "KekkaiUtilize",
            "due": future_1,
            "problem": "",
            "auth_expired": False,
            "cooldown": "",
            "quiet_until_hm": "",
            "quiet_windows": [],
            "inherited_quiet": [],
            "rule_tags": ["太鼓6★", "道馆主攻"],
            "notices": [],
            "notice_count": 0,
        },
        {
            "id": PID_B,
            "name": "role_B",
            "recognized_name": "role_B",
            "manual_name": None,
            "zone": "区服一",
            "account": "acct_1",
            "label": "副号一",
            "enabled": True,
            "running": "",
            "due": future_2,
            "problem": "寄养界面识别异常需核对",
            "auth_expired": False,
            "cooldown": "",
            "quiet_until_hm": "",
            "quiet_windows": [],
            "inherited_quiet": [],
            "rule_tags": ["斗鱼5★"],
            "notices": [
                {
                    "id": 101,
                    "task": "KekkaiUtilize",
                    "task_name": "结界蹭卡",
                    "at": now_ts - 320,
                    "kind": "hard_stop",
                    "reason": "寄养界面识别异常需核对",
                    "next_run": future_2,
                    "has_screenshot": True,
                }
            ],
            "notice_count": 1,
        },
        {
            "id": PID_C,
            "name": "role_C",
            "recognized_name": "role_C",
            "manual_name": None,
            "zone": "区服二",
            "account": "acct_2",
            "label": "副号二",
            "enabled": False,
            "running": "",
            "due": "",
            "problem": "",
            "auth_expired": True,
            "cooldown": "",
            "quiet_until_hm": "",
            "quiet_windows": [],
            "inherited_quiet": [],
            "rule_tags": ["自动补卡"],
            "notices": [
                {
                    "id": 102,
                    "task": "Restart",
                    "task_name": "登录授权",
                    "at": now_ts - 640,
                    "kind": "auth_expired",
                    "reason": "账号登录授权已过期",
                    "next_run": "",
                    "has_screenshot": False,
                }
            ],
            "notice_count": 1,
        },
        {
            "id": PID_D,
            "name": "role_D",
            "recognized_name": "role_D",
            "manual_name": None,
            "zone": "区服二",
            "account": "acct_3",
            "label": "小号四",
            "enabled": True,
            "running": "",
            "due": future_3,
            "problem": "",
            "auth_expired": False,
            "cooldown": "",
            "quiet_until_hm": "07:00",
            "quiet_windows": [
                {
                    "scope": "role",
                    "task": "",
                    "start": "01:00",
                    "end": "07:00",
                    "same_account": False,
                    "label": "夜间静默",
                    "enabled": True,
                }
            ],
            "inherited_quiet": [],
            "rule_tags": ["太阴保卡"],
            "notices": [
                {
                    "id": 103,
                    "task": "KekkaiActivation",
                    "task_name": "结界挂卡",
                    "at": now_ts - 180,
                    "kind": "card_depleted",
                    "reason": "高星结界卡不足，已顺延 24 小时",
                    "next_run": future_3,
                    "has_screenshot": True,
                }
            ],
            "notice_count": 1,
        },
    ]

    recycled = [
        {
            "id": PID_BIN,
            "name": "role_archived",
            "recognized_name": "role_archived",
            "manual_name": None,
            "zone": "区服三",
            "account": "acct_9",
            "label": "已归档",
            "enabled": False,
            "running": "",
            "due": "",
            "problem": "",
            "auth_expired": False,
            "quiet_windows": [],
            "inherited_quiet": [],
            "notices": [],
            "notice_count": 0,
        }
    ]

    task_list = [
        "KekkaiUtilize",
        "KekkaiActivation",
        "Dokan",
        "RichMan",
        "Delegation",
        "WantedQuests",
        "Hunt",
        "GuildBanquet",
    ]
    menu = {
        "Daily": ["KekkaiUtilize", "KekkaiActivation", "Delegation", "WantedQuests"],
        "Guild": ["Dokan", "Hunt", "GuildBanquet"],
        "Shop": ["RichMan"],
    }

    task_args_by_role: dict[str, dict[str, Any]] = {}
    task_summaries_by_role: dict[str, dict[str, Any]] = {}
    for r in roles:
        pid = r["id"]
        en_base = bool(r["enabled"])
        task_summaries_by_role[pid] = {
            "KekkaiUtilize": {"has_scheduler": True, "enable": True, "next_run": future_1, "priority": 1, "summary": "优先太鼓6★"},
            "KekkaiActivation": {"has_scheduler": True, "enable": True, "next_run": future_2, "priority": 2, "summary": "5-6★保护开启"},
            "Dokan": {"has_scheduler": True, "enable": en_base, "next_run": future_3, "priority": 1, "summary": "周常巡逻"},
            "RichMan": {"has_scheduler": True, "enable": True, "next_run": future_3, "priority": 5, "summary": "黑蛋/蓝票"},
            "Delegation": {"has_scheduler": True, "enable": False, "next_run": future_3, "priority": 6, "summary": ""},
            "WantedQuests": {"has_scheduler": True, "enable": True, "next_run": future_2, "priority": 3, "summary": ""},
            "Hunt": {"has_scheduler": True, "enable": en_base, "next_run": future_3, "priority": 4, "summary": "麒麟+阴界"},
            "GuildBanquet": {"has_scheduler": True, "enable": False, "next_run": future_3, "priority": 5, "summary": ""},
        }
        task_args_by_role[pid] = {
            "KekkaiUtilize": {
                "scheduler": [
                    {"name": "enable", "title": "Enable", "type": "boolean", "value": True},
                    {"name": "next_run", "title": "NextRun", "type": "date_time", "value": future_1},
                    {"name": "priority", "title": "Priority", "type": "integer", "value": 1},
                ],
                "utilize_config": [
                    {"name": "utilize_rule", "title": "UtilizeRule", "type": "enum", "value": "taiko_first", "enumEnum": ["taiko_first", "fish_first", "highest"]},
                    {"name": "min_taiko_rate", "title": "MinTaikoRate", "type": "integer", "value": 60},
                ],
            },
            "KekkaiActivation": {
                "scheduler": [
                    {"name": "enable", "title": "Enable", "type": "boolean", "value": True},
                    {"name": "next_run", "title": "NextRun", "type": "date_time", "value": future_2},
                ],
                "activation_config": [
                    {"name": "card_type", "title": "CardType", "type": "enum", "value": "taiko", "enumEnum": ["taiko", "fish", "taiko_or_fish", "all"]},
                    {"name": "taiko_min_level", "title": "TaikoMinLevel", "type": "integer", "value": 5},
                    {"name": "fish_min_level", "title": "FishMinLevel", "type": "integer", "value": 5},
                ],
            },
            "Dokan": {
                "scheduler": [
                    {"name": "enable", "title": "Enable", "type": "boolean", "value": en_base},
                    {"name": "next_run", "title": "NextRun", "type": "date_time", "value": future_3},
                ],
                "welfare_dokan_config": [
                    {"name": "enable", "title": "Enable", "type": "boolean", "value": True},
                    {"name": "patrol_weekdays", "title": "PatrolWeekdays", "type": "string", "value": "1,2,3,4,5,6,7"},
                    {"name": "patrol_start_time", "title": "PatrolStartTime", "type": "time", "value": "20:25:00"},
                ],
            },
            "RichMan": {
                "scheduler": [
                    {"name": "enable", "title": "Enable", "type": "boolean", "value": True},
                    {"name": "next_run", "title": "NextRun", "type": "date_time", "value": future_3},
                ],
                "guild_store": [
                    {"name": "enable", "title": "Enable", "type": "boolean", "value": True},
                    {"name": "black_daruma_fragment", "title": "BlackDarumaFragment", "type": "integer", "value": 2},
                ],
            },
        }
        for tname in task_list:
            if tname not in task_args_by_role[pid]:
                task_args_by_role[pid][tname] = {
                    "scheduler": [
                        {"name": "enable", "title": "Enable", "type": "boolean", "value": task_summaries_by_role[pid][tname]["enable"]},
                        {"name": "next_run", "title": "NextRun", "type": "date_time", "value": future_3},
                    ],
                    "general": [
                        {"name": "note", "title": "Note", "type": "string", "value": "默认参数"},
                    ],
                }

    notify_cfg = {
        "enabled": True,
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "use_ssl": True,
        "username": "notifier@example.com",
        "password_set": True,
        "sender_name": "",
        "body_prefix": "[OAS 运维通知]",
        "cooldown_seconds": 1800,
        "daily_digest_enabled": True,
        "daily_digest_time": "21:30",
        "recipients": ["ops-alerts@example.com"],
        "events": {
            "auth_expired": True,
            "hard_stop": True,
            "card_depleted": True,
            "daily_digest": True,
        },
        "event_catalog": [
            {"key": "auth_expired", "label": "授权过期"},
            {"key": "hard_stop", "label": "熔断暂停"},
            {"key": "card_depleted", "label": "结界卡耗尽"},
            {"key": "daily_digest", "label": "每日收益日报"},
        ],
        "role_overrides": {
            PID_A: {"mode": "inherit", "recipients": []},
            PID_B: {"mode": "append", "recipients": ["roleb@example.com"]},
        },
    }

    shot_file_1 = f"{today_str}_203100_{PID_A}_R1_rank.jpg"
    shot_file_2 = f"{today_str}_204200_{PID_A}_R2_rank.jpg"
    shot_file_3 = f"{yesterday_str}_203100_{PID_A}_R1_rank.jpg"

    dokan_report = {
        "dates": [today_str, yesterday_str],
        "roles": [
            {"id": PID_A, "name": "role_A", "zone": "区服一"},
            {"id": PID_B, "name": "role_B", "zone": "区服一"},
        ],
        "summary": {
            "total_rounds": 3,
            "total_days": 2,
            "hit_count": 2,
            "miss_count": 1,
            "force_close_samples": 3,
            "force_close_hit_rate": 66.7,
            "avg_bounty_wan": 318.0,
            "total_medals": 248,
            "total_gold": 365000,
        },
        "by_day": [
            {
                "date": today_str,
                "roles": [
                    {
                        "pid": PID_A,
                        "role_name": "role_A",
                        "zone": "区服一",
                        "day_totals": {
                            "round_count": 2,
                            "bounty_wan": 652,
                            "medals": 168,
                            "gold": 245000,
                            "hit_count": 1,
                            "miss_count": 1,
                            "hit_rate": 50.0,
                        },
                        "rounds": [
                            {
                                "round": 1,
                                "at": f"{today_str} 20:31:00",
                                "guild_name": "示例寮甲",
                                "bounty_wan": 342,
                                "defense_people": 135,
                                "challenge_cost_wan": 42,
                                "outcome": "won",
                                "outcome_label": "已攻破",
                                "medals": 88,
                                "gold": 130000,
                                "highlights": ["鸿运当头!世界公告测试", "502万", "勋章+88", "金币+130000"],
                                "force_close_status": "hit",
                                "force_close_note": "10分钟大退重进已打完",
                                "timeline": [
                                    {
                                        "stage": "EntryMap",
                                        "label": "EntryMap",
                                        "archive_file": "",
                                        "diag_task": "Dokan_R1_Target",
                                        "mode": "diag",
                                        "url_hint": f"/rp/{PID_A}/diagnostic/Dokan_R1_Target",
                                    },
                                    {
                                        "stage": "Target",
                                        "label": "选定目标寮",
                                        "archive_file": "",
                                        "diag_task": "Dokan_R1_Target",
                                        "mode": "diag",
                                        "url_hint": f"/rp/{PID_A}/diagnostic/Dokan_R1_Target",
                                    },
                                    {
                                        "stage": "ForceCloseTrigger",
                                        "label": "ForceCloseTrigger",
                                        "archive_file": shot_file_1,
                                        "diag_task": "Dokan_R1_Rank",
                                        "mode": "archive",
                                        "url_hint": f"/role-catalog/dokan-shot/{shot_file_1}",
                                    },
                                    {
                                        "stage": "AbandonModal",
                                        "label": "AbandonModal",
                                        "archive_file": "",
                                        "diag_task": "Dokan_R1_Target",
                                        "mode": "diag",
                                        "url_hint": f"/rp/{PID_A}/diagnostic/Dokan_R1_Target",
                                    },
                                    {
                                        "stage": "VoteSettled",
                                        "label": "VoteSettled",
                                        "archive_file": "",
                                        "diag_task": "Dokan_R1_Target",
                                        "mode": "diag",
                                        "url_hint": f"/rp/{PID_A}/diagnostic/Dokan_R1_Target",
                                    },
                                    {
                                        "stage": "Rank",
                                        "label": "战绩排名",
                                        "archive_file": shot_file_1,
                                        "diag_task": "Dokan_R1_Rank",
                                        "mode": "archive",
                                        "url_hint": f"/role-catalog/dokan-shot/{shot_file_1}",
                                    },
                                ],
                            },
                            {
                                "round": 2,
                                "at": f"{today_str} 20:42:00",
                                "guild_name": "示例寮乙",
                                "bounty_wan": 310,
                                "defense_people": 152,
                                "challenge_cost_wan": 38,
                                "outcome": "returned_map",
                                "medals": 80,
                                "gold": 115000,
                                "highlights": ["勋章+80", "金币+115000"],
                                "force_close_status": "missed",
                                "force_close_note": "10分钟大退未打完，续打48秒",
                                "timeline": [
                                    {
                                        "stage": "Rank",
                                        "label": "结算排行",
                                        "archive_file": shot_file_2,
                                        "diag_task": "Dokan_R2_Rank",
                                        "mode": "archive",
                                        "url_hint": f"/role-catalog/dokan-shot/{shot_file_2}",
                                    },
                                ],
                            },
                        ],
                        "round_diff": {
                            "guild_a": "示例寮甲",
                            "guild_b": "示例寮乙",
                            "bounty_delta_wan": -32,
                            "defense_people_delta": 17,
                            "medals_delta": -8,
                            "gold_delta": -15000,
                        },
                    }
                ],
            },
            {
                "date": yesterday_str,
                "roles": [
                    {
                        "pid": PID_A,
                        "role_name": "role_A",
                        "zone": "区服一",
                        "day_totals": {
                            "round_count": 1,
                            "bounty_wan": 302,
                            "medals": 80,
                            "gold": 120000,
                            "hit_count": 1,
                            "miss_count": 0,
                            "hit_rate": 100.0,
                        },
                        "rounds": [
                            {
                                "round": 1,
                                "at": f"{yesterday_str} 20:31:00",
                                "guild_name": "示例寮丙",
                                "bounty_wan": 302,
                                "defense_people": 128,
                                "challenge_cost_wan": 36,
                                "outcome": "won",
                                "medals": 80,
                                "gold": 120000,
                                "highlights": ["勋章+80", "金币+120000"],
                                "force_close_status": "hit",
                                "force_close_note": "末轮直打结束",
                                "timeline": [
                                    {
                                        "stage": "Rank",
                                        "label": "结算排行",
                                        "archive_file": shot_file_3,
                                        "diag_task": "Dokan_R1_Rank",
                                        "mode": "archive",
                                        "url_hint": f"/role-catalog/dokan-shot/{shot_file_3}",
                                    },
                                ],
                            }
                        ],
                        "round_diff": None,
                    }
                ],
            },
        ],
    }

    daily_digest = {
        "date": today_str,
        "generated_at": _fmt_dt(now_dt),
        "roles": [
            {
                "pid": PID_A,
                "role_name": "role_A",
                "zone": "区服一",
                "enabled": True,
                "utilize": {"card_type": "taiko", "card_type_cn": "太鼓", "star": 6, "hourly_rate": 80, "status": "已寄养"},
                "activation": {"high_star_taiko": 4, "high_star_fish": 2, "high_star_total": 6, "low_stock": False, "depleted": False, "alert_message": ""},
                "resources": {
                    "date": today_str,
                    "is_today": True,
                    "jade": 10251,
                    "ap": 20367,
                    "blue_tickets": 43,
                    "gold": 52_130_000,
                    "delta_1d": {"jade": 141, "ap": 217, "blue_tickets": 1, "gold": 530_000},
                },
                "dokan_today": {
                    "rounds": dokan_report["by_day"][0]["roles"][0]["rounds"],
                    "hit_rate": 50.0,
                    "total_bounty_wan": 652,
                    "total_medals": 168,
                    "total_gold": 245000,
                },
            },
            {
                "pid": PID_B,
                "role_name": "role_B",
                "zone": "区服一",
                "enabled": True,
                "utilize": {"card_type": "fish", "card_type_cn": "斗鱼", "star": 5, "hourly_rate": 135, "status": "已寄养"},
                "activation": {"high_star_taiko": None, "high_star_fish": None, "high_star_total": None, "low_stock": False, "depleted": False, "status": "上卡成功，游戏已确认激活，剩余 17:00:00", "alert_message": ""},
                "resources": {
                    "date": today_str,
                    "is_today": True,
                    "jade": 4510,
                    "ap": 12180,
                    "blue_tickets": 22,
                    "gold": 125_000_000,
                    "delta_1d": {"jade": 130, "ap": 290, "blue_tickets": 2, "gold": 1_500_000},
                },
                "dokan_today": {"rounds": [], "hit_rate": None, "total_bounty_wan": 0, "total_medals": 0, "total_gold": 0},
            },
            {
                "pid": PID_C,
                "role_name": "role_C",
                "zone": "区服二",
                "enabled": False,
                "utilize": {"card_type": "taiko", "card_type_cn": "太鼓", "star": 5, "hourly_rate": 68, "status": "已寄养"},
                "activation": {"high_star_taiko": 2, "high_star_fish": 0, "high_star_total": 2, "low_stock": False, "depleted": False, "alert_message": ""},
                "dokan_today": {"rounds": [], "hit_rate": None, "total_bounty_wan": 0, "total_medals": 0, "total_gold": 0},
            },
            {
                "pid": PID_D,
                "role_name": "role_D",
                "zone": "区服二",
                "enabled": True,
                "utilize": {"card_type": "fish", "card_type_cn": "斗鱼", "star": 4, "hourly_rate": 110, "status": "已寄养"},
                "activation": {"high_star_taiko": 0, "high_star_fish": 1, "high_star_total": 1, "low_stock": True, "depleted": False, "alert_message": "高星太古/斗鱼不足2张"},
                "dokan_today": {"rounds": [], "hit_rate": None, "total_bounty_wan": 0, "total_medals": 0, "total_gold": 0},
            },
        ],
        "alerts": [
            {"pid": PID_D, "role_name": "role_D", "kind": "low_stock", "message": "高星结界卡库存不足 2 张"},
        ],
        "totals": {
            "role_count": 4,
            "taiko_roles": 2,
            "fish_roles": 2,
            "card_alert_count": 1,
            "dokan_rounds_today": 2,
            "dokan_hit_count_today": 1,
            "dokan_miss_count_today": 1,
            "force_close_hit_rate_today": 50.0,
            "total_bounty_wan_today": 652,
            "total_medals_today": 168,
            "total_gold_today": 245000,
        },
    }

    reauth_by_pid = {
        pid: {"status": "idle", "now": now_ts}
        for pid in (PID_A, PID_B, PID_C, PID_D)
    }

    trend_dates = [
        (now_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in (6, 5, 4, 3, 2, 1, 0)
    ]
    series_a = [
        {"date": trend_dates[0], "jade": 9520, "ap": 18900, "blue_tickets": 36, "gold": 48_200_000},
        {"date": trend_dates[1], "jade": 9680, "ap": 19180, "blue_tickets": 37, "gold": 49_100_000},
        {"date": trend_dates[2], "jade": 9790, "ap": 19450, "blue_tickets": 39, "gold": 49_950_000},
        {"date": trend_dates[3], "jade": 9910, "ap": 19720, "blue_tickets": 40, "gold": 50_400_000},
        {"date": trend_dates[4], "jade": 10020, "ap": 19980, "blue_tickets": 41, "gold": 51_050_000},
        {"date": trend_dates[5], "jade": 10110, "ap": 20150, "blue_tickets": 42, "gold": 51_600_000},
        {"date": trend_dates[6], "jade": 10251, "ap": 20367, "blue_tickets": 43, "gold": 52_130_000},
    ]
    series_b = [
        {"date": trend_dates[0], "jade": 4100, "ap": 11200, "blue_tickets": 18, "gold": 120_000_000},
        {"date": trend_dates[2], "jade": 4260, "ap": 11540, "blue_tickets": 19, "gold": 122_000_000},
        {"date": trend_dates[4], "jade": 4380, "ap": 11890, "blue_tickets": 20, "gold": 123_500_000},
        {"date": trend_dates[6], "jade": 4510, "ap": 12180, "blue_tickets": 22, "gold": 125_000_000},
    ]
    agg_series = []
    last_b = series_b[0]
    b_by_d = {r["date"]: r for r in series_b}
    for row_a in series_a:
        d = row_a["date"]
        if d in b_by_d:
            last_b = b_by_d[d]
        agg_series.append({
            "date": d,
            "jade": row_a["jade"] + last_b["jade"],
            "ap": row_a["ap"] + last_b["ap"],
            "blue_tickets": row_a["blue_tickets"] + last_b["blue_tickets"],
            "gold": row_a["gold"] + last_b["gold"],
            "role_count": 2,
            "captured_roles": 2 if d in b_by_d else 1,
        })
    resource_trends = {
        "days": 30,
        "dates": trend_dates,
        "roles": [
            {"id": PID_A, "name": "role_A", "zone": "区服一"},
            {"id": PID_B, "name": "role_B", "zone": "区服一"},
        ],
        "by_role": {
            PID_A: {"pid": PID_A, "role_name": "role_A", "zone": "区服一", "latest": series_a[-1], "series": series_a},
            PID_B: {"pid": PID_B, "role_name": "role_B", "zone": "区服一", "latest": series_b[-1], "series": series_b},
        },
        "aggregate": {"latest": agg_series[-1], "series": agg_series},
    }

    return {
        "roles": roles,
        "recycled": recycled,
        "menu": menu,
        "task_list": task_list,
        "task_summaries_by_role": task_summaries_by_role,
        "task_args_by_role": task_args_by_role,
        "notify": notify_cfg,
        "dokan_report": dokan_report,
        "daily_digest": daily_digest,
        "resource_trends": resource_trends,
        "reauth": reauth_by_pid,
        "fault": "none",
        "scan": "",
        "zh_i18n": _load_zh_i18n(),
    }


class MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data = _build_initial_state()

    def reset(self) -> None:
        with self.lock:
            self.data = _build_initial_state()

    def set_fault(self, fault: str) -> None:
        if fault == "reset":
            self.reset()
            return
        with self.lock:
            self.data["fault"] = fault or "none"

    def find_role(self, pid: str) -> dict[str, Any] | None:
        for r in self.data["roles"]:
            if r["id"] == pid:
                return r
        return None

    def build_board(self, filter_pid: str = "", only_errors: bool = False) -> dict[str, Any]:
        now_ts = int(time.time())
        roles_dict = {}
        ready = []
        waiting = []
        quiet = []
        blocked = []
        matrix_roles = []
        for idx, r in enumerate(self.data["roles"]):
            pid = r["id"]
            roles_dict[pid] = {
                "id": pid,
                "name": r["name"],
                "zone": r["zone"],
                "enabled": r["enabled"],
                "problem": r["problem"],
                "auth_expired": r["auth_expired"],
            }
            if r["problem"] or r["auth_expired"]:
                blocked.append({"pid": pid, "reason": r["problem"] or "授权过期", "until": now_ts + 3600})
            elif r["quiet_until_hm"]:
                quiet.append({"pid": pid, "until": now_ts + 1800})
            elif idx == 1:
                ready.append({"pid": pid, "task": "WantedQuests", "task_name": "悬赏封印", "due": now_ts - 45})
            else:
                waiting.append({"pid": pid, "task": "Dokan", "task_name": "道馆突破", "due": now_ts + 900 + idx * 300})

            sums = self.data["task_summaries_by_role"].get(pid, {})
            matrix_roles.append(
                {
                    "pid": pid,
                    "name": r["name"],
                    "enabled": r["enabled"],
                    "tasks": {
                        t: {
                            "enable": bool(sums.get(t, {}).get("enable", False)),
                            "next_run": sums.get(t, {}).get("next_run", ""),
                            "summary": sums.get(t, {}).get("summary", ""),
                        }
                        for t in ["KekkaiUtilize", "KekkaiActivation", "Dokan", "RichMan", "WantedQuests"]
                    },
                }
            )

        logs = [
            {
                "pid": PID_A,
                "task": "KekkaiUtilize",
                "task_name": "结界蹭卡",
                "level": "正常",
                "phase": "完成",
                "detail": "成功蹭到 6★ 太鼓",
                "at": now_ts - 120,
            },
            {
                "pid": PID_B,
                "task": "KekkaiUtilize",
                "task_name": "结界蹭卡",
                "level": "异常",
                "phase": "核对",
                "detail": "寄养识别异常需核对",
                "at": now_ts - 320,
            },
            {
                "pid": PID_D,
                "task": "KekkaiActivation",
                "task_name": "结界挂卡",
                "level": "提醒",
                "phase": "提示",
                "detail": "高星结界卡库存不足",
                "at": now_ts - 480,
            },
        ]
        if filter_pid:
            logs = [x for x in logs if x["pid"] == filter_pid]
        if only_errors:
            logs = [x for x in logs if x["level"] in ("异常", "提醒")]

        return {
            "now": now_ts,
            "at": now_ts,
            "live": {
                "pid": PID_A,
                "task": "KekkaiUtilize",
                "task_name": "结界蹭卡",
                "phase": "执行任务",
                "detail": "正在筛选好友结界卡",
                "started": now_ts - 35,
            },
            "service": None,
            "roles": roles_dict,
            "ready": ready,
            "waiting": waiting,
            "quiet": quiet,
            "blocked": blocked,
            "logs": logs,
            "digest": {
                "tasks": ["KekkaiUtilize", "KekkaiActivation", "Dokan", "WantedQuests"],
                "rows": [
                    {
                        "pid": PID_A,
                        "cells": {
                            "KekkaiUtilize": {"state": "running", "done": 2, "total": 4},
                            "KekkaiActivation": {"state": "done", "done": 1, "total": 1},
                            "Dokan": {"state": "done", "done": 2, "total": 2},
                            "WantedQuests": {"state": "todo", "done": 0, "total": 1},
                        },
                    },
                    {
                        "pid": PID_B,
                        "cells": {
                            "KekkaiUtilize": {"state": "warn", "done": 1, "total": 4},
                            "KekkaiActivation": {"state": "done", "done": 1, "total": 1},
                            "Dokan": {"state": "todo", "done": 0, "total": 2},
                            "WantedQuests": {"state": "done", "done": 1, "total": 1},
                        },
                    },
                ],
                "warns": [{"pid": PID_B, "task": "KekkaiUtilize", "reason": "待核对"}],
            },
            "matrix": {
                "tasks": ["KekkaiUtilize", "KekkaiActivation", "Dokan", "RichMan", "WantedQuests"],
                "rows": matrix_roles,
            },
            "health_7d": {
                "total_runs": 124,
                "success_runs": 119,
                "success_rate": 96.0,
                "diag_count": 3,
                "diag_bytes": 428000,
                "days": [
                    {"date": _now_sh().strftime("%Y-%m-%d"), "total": 22, "ok": 21, "fail": 1},
                ],
            },
            "diagnostics": {
                PID_A: [
                    {"task": "Dokan_R1_Target", "at": now_ts - 900},
                    {"task": "Dokan_R1_Rank", "at": now_ts - 840},
                ],
                PID_B: [
                    {"task": "KekkaiUtilize", "at": now_ts - 320},
                ],
                PID_D: [
                    {"task": "KekkaiActivation", "at": now_ts - 180},
                ],
            },
        }


def make_handler(state: MockState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                status,
                raw,
                "application/json; charset=utf-8",
                extra_headers={"Cache-Control": "private, no-store"},
            )

        def _send_text(self, status: int, text: str) -> None:
            raw = text.encode("utf-8")
            self._send_bytes(
                status,
                raw,
                "text/plain; charset=utf-8",
                extra_headers={"Cache-Control": "private, no-store"},
            )

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

        def _check_fault(self, path: str, qs: dict[str, list[str]]) -> bool:
            q_fault = (qs.get("fault") or [""])[0]
            with state.lock:
                fault = q_fault or state.data["fault"]
            if fault == "auth_expired":
                self._send_json(HTTPStatus.UNAUTHORIZED, {"detail": "登录会话已过期，请重新登录"})
                return True
            if fault == "api_500":
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"detail": "模拟服务端异常 (HTTP 500)"})
                return True
            if fault == "missing_shot" and (
                path.startswith("/role-catalog/dokan-shot/") or re.match(r"^/rp/[^/]+/diagnostic/", path)
            ):
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "截图不存在"})
                return True
            return False

        def _serve_workbench_file(self, rel_path: str) -> None:
            clean = unquote(rel_path).lstrip("/")
            if not clean:
                clean = "index.html"
            target = (WORKBENCH_DIR / clean).resolve()
            if not target.is_relative_to(WORKBENCH_DIR.resolve()) or not target.is_file():
                self._send_text(HTTPStatus.NOT_FOUND, "Not Found")
                return
            mime, _ = mimetypes.guess_type(str(target))
            if target.suffix in (".js", ".mjs"):
                mime = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                mime = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                mime = "text/html; charset=utf-8"
            elif not mime:
                mime = "application/octet-stream"
            data = target.read_bytes()
            headers = {
                "Content-Security-Policy": CSP_HEADER,
                "X-Frame-Options": "SAMEORIGIN",
                "Cache-Control": "private, no-cache",
            }
            self._send_bytes(HTTPStatus.OK, data, mime, extra_headers=headers)

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/" or path == "/workbench":
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/workbench/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path.startswith("/workbench/"):
                self._serve_workbench_file(path[len("/workbench/"):])
                return

            if path == "/android/preview":
                html = (
                    "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                    "<title>Preview Stub</title></head>"
                    "<body style='margin:0;background:#111;color:#eee;font:13px sans-serif;"
                    "display:flex;align-items:center;justify-content:center;height:180px'>"
                    "<div>模拟器预览桩页面（E2E 测试）</div></body></html>"
                ).encode("utf-8")
                self._send_bytes(HTTPStatus.OK, html, "text/html; charset=utf-8")
                return

            if path == "/mock/fault":
                new_fault = (qs.get("set") or [""])[0]
                if new_fault:
                    state.set_fault(new_fault)
                with state.lock:
                    cur = state.data["fault"]
                self._send_json(HTTPStatus.OK, {"ok": True, "fault": cur})
                return

            if self._check_fault(path, qs):
                return

            if path == "/role-catalog":
                with state.lock:
                    payload = {
                        "roles": copy.deepcopy(state.data["roles"]),
                        "scan": state.data["scan"],
                    }
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/role-catalog/recycle":
                with state.lock:
                    payload = {"roles": copy.deepcopy(state.data["recycled"])}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/role-catalog/board":
                f_pid = (qs.get("pid") or [""])[0]
                f_err = (qs.get("errors") or ["false"])[0].lower() == "true"
                with state.lock:
                    payload = state.build_board(filter_pid=f_pid, only_errors=f_err)
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/role-catalog/dokan-report":
                with state.lock:
                    fault = (qs.get("fault") or [state.data["fault"]])[0]
                    if fault == "empty_dokan":
                        payload = {
                            "dates": [],
                            "roles": copy.deepcopy(state.data["dokan_report"]["roles"]),
                            "summary": {
                                "total_rounds": 0,
                                "total_days": 0,
                                "hit_count": 0,
                                "miss_count": 0,
                                "force_close_hit_rate": None,
                                "avg_bounty_wan": 0,
                                "total_medals": 0,
                                "total_gold": 0,
                            },
                            "by_day": [],
                        }
                    else:
                        payload = copy.deepcopy(state.data["dokan_report"])
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/role-catalog/daily-digest":
                with state.lock:
                    fault = (qs.get("fault") or [state.data["fault"]])[0]
                    if fault == "empty_dokan":
                        payload = {
                            "date": _now_sh().strftime("%Y-%m-%d"),
                            "roles": [],
                            "alerts": [],
                            "totals": {
                                "role_count": 0,
                                "taiko_roles": 0,
                                "fish_roles": 0,
                                "card_alert_count": 0,
                                "dokan_rounds_today": 0,
                                "force_close_hit_rate_today": None,
                            },
                        }
                    else:
                        payload = copy.deepcopy(state.data["daily_digest"])
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/role-catalog/resource-trends":
                with state.lock:
                    fault = (qs.get("fault") or [state.data["fault"]])[0]
                    if fault == "empty_dokan":
                        payload = {
                            "days": 30,
                            "dates": [],
                            "roles": [],
                            "by_role": {},
                            "aggregate": {"latest": None, "series": []},
                        }
                    else:
                        payload = copy.deepcopy(state.data["resource_trends"])
                self._send_json(HTTPStatus.OK, payload)
                return

            m_shot = re.fullmatch(
                r"/role-catalog/dokan-shot/([0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}_[A-Za-z0-9_-]+\.(jpg|png))",
                path,
            )
            if m_shot:
                ext = m_shot.group(2).lower()
                raw = SYNTHETIC_PNG if ext == "png" else SYNTHETIC_JPG
                mime = "image/png" if ext == "png" else "image/jpeg"
                self._send_bytes(HTTPStatus.OK, raw, mime, extra_headers={"Cache-Control": "private, no-store"})
                return

            if path == "/role-catalog/notify":
                with state.lock:
                    payload = copy.deepcopy(state.data["notify"])
                self._send_json(HTTPStatus.OK, payload)
                return

            m_rp = re.match(r"^/rp/(r[0-9a-f]{24})(/.*)$", path)
            if m_rp:
                pid, sub = m_rp.group(1), m_rp.group(2)
                with state.lock:
                    role = state.find_role(pid)
                    if not role:
                        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "角色不存在"})
                        return

                    if sub == "/info":
                        self._send_json(HTTPStatus.OK, copy.deepcopy(role))
                        return
                    if sub == "/i18n":
                        self._send_json(HTTPStatus.OK, state.data["zh_i18n"])
                        return
                    if sub == "/tasks_summary":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "server_now": _fmt_dt(_now_sh()),
                                "menu": copy.deepcopy(state.data["menu"]),
                                "tasks": copy.deepcopy(state.data["task_summaries_by_role"].get(pid, {})),
                            },
                        )
                        return
                    if sub == "/reauth/status":
                        st = copy.deepcopy(state.data["reauth"].get(pid, {"status": "idle"}))
                        st["now"] = int(time.time())
                        self._send_json(HTTPStatus.OK, st)
                        return
                    if sub == "/reauth/qr":
                        self._send_bytes(HTTPStatus.OK, SYNTHETIC_PNG, "image/png", extra_headers={"Cache-Control": "private, no-store"})
                        return
                    if re.fullmatch(r"/diagnostic/[A-Za-z0-9_]+", sub):
                        self._send_bytes(HTTPStatus.OK, SYNTHETIC_PNG, "image/png", extra_headers={"Cache-Control": "private, no-store"})
                        return
                    if sub == "/oas1/recent-log":
                        now_str = _fmt_dt(_now_sh())
                        log_txt = (
                            f"{role['zone']} · {role['name']}\n"
                            f"{now_str}  KekkaiUtilize  完成\n"
                            f"{now_str}  Dokan  成功\n\n"
                            f"{now_str} | INFO | 调度准备完成\n"
                            f"{now_str} | WARNING | 结界界面轻微延迟，自动重试\n"
                            f"{now_str} | ERROR | 模拟异常记录用于筛选验证\n"
                        )
                        self._send_text(HTTPStatus.OK, log_txt)
                        return
                    m_args = re.fullmatch(r"/oas1/([A-Za-z0-9_]+)/args", sub)
                    if m_args:
                        task = m_args.group(1)
                        args = state.data["task_args_by_role"].get(pid, {}).get(task)
                        if not args:
                            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "未知任务"})
                            return
                        self._send_json(HTTPStatus.OK, copy.deepcopy(args))
                        return

            self._send_json(HTTPStatus.NOT_FOUND, {"detail": f"Unhandled GET {path}"})

        def do_PUT(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            body = self._read_json_body()

            if self._check_fault(path, qs):
                return

            if path == "/role-catalog/notify":
                with state.lock:
                    cur = state.data["notify"]
                    for k in (
                        "enabled",
                        "smtp_host",
                        "smtp_port",
                        "use_ssl",
                        "username",
                        "sender_name",
                        "body_prefix",
                        "cooldown_seconds",
                        "daily_digest_enabled",
                        "daily_digest_time",
                        "recipients",
                        "events",
                        "role_overrides",
                    ):
                        if k in body:
                            cur[k] = body[k]
                    if body.get("password"):
                        cur["password_set"] = True
                    elif body.get("clear_password"):
                        cur["password_set"] = False
                    payload = copy.deepcopy(cur)
                self._send_json(HTTPStatus.OK, payload)
                return

            m_val = re.fullmatch(r"/rp/(r[0-9a-f]{24})/oas1/([A-Za-z0-9_]+)/([A-Za-z0-9_]+)/([A-Za-z0-9_]+)/value", path)
            if m_val:
                pid, task, grp, arg = m_val.groups()
                eff_type = body.get("types") or (qs.get("types") or [""])[0]
                eff_val: Any = body.get("value") if "value" in body else (qs.get("value") or [None])[0]
                if eff_type == "boolean":
                    eff_val = str(eff_val).lower() in ("true", "1", "yes")
                elif eff_type == "integer":
                    try:
                        eff_val = int(eff_val)
                    except Exception:
                        pass
                with state.lock:
                    args = state.data["task_args_by_role"].get(pid, {}).get(task, {})
                    for f in args.get(grp, []):
                        if f["name"] == arg:
                            f["value"] = eff_val
                    if grp == "scheduler" and arg == "enable":
                        if task in state.data["task_summaries_by_role"].get(pid, {}):
                            state.data["task_summaries_by_role"][pid][task]["enable"] = bool(eff_val)
                    if grp == "scheduler" and arg == "next_run":
                        if task in state.data["task_summaries_by_role"].get(pid, {}):
                            state.data["task_summaries_by_role"][pid][task]["next_run"] = str(eff_val)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            m_sync = re.fullmatch(r"/rp/(r[0-9a-f]{24})/oas1/([A-Za-z0-9_]+)/sync_next_run", path)
            if m_sync:
                self._send_json(HTTPStatus.OK, True)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"detail": f"Unhandled PUT {path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            body = self._read_json_body()

            if path == "/mock/fault":
                new_fault = str(body.get("fault") or (qs.get("set") or [""])[0] or "none")
                state.set_fault(new_fault)
                with state.lock:
                    cur = state.data["fault"]
                self._send_json(HTTPStatus.OK, {"ok": True, "fault": cur})
                return

            if self._check_fault(path, qs):
                return

            if path == "/role-catalog/scan":
                with state.lock:
                    state.data["scan"] = "扫描完成"
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/role-catalog/notify/test":
                with state.lock:
                    recips = list(state.data["notify"].get("recipients") or ["ops-alerts@example.com"])
                self._send_json(HTTPStatus.OK, {"ok": True, "recipients": recips})
                return

            if path == "/role-catalog/notify/daily-digest":
                with state.lock:
                    recips = list(state.data["notify"].get("recipients") or ["ops-alerts@example.com"])
                self._send_json(HTTPStatus.OK, {"ok": True, "recipients": recips})
                return

            m_mgr = re.fullmatch(r"/role-catalog/(r[0-9a-f]{24})/manage", path)
            if m_mgr:
                pid = m_mgr.group(1)
                action = body.get("action")
                with state.lock:
                    role = state.find_role(pid)
                    if action == "restore":
                        rec = next((x for x in state.data["recycled"] if x["id"] == pid), None)
                        if not rec:
                            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "角色不存在"})
                            return
                        state.data["recycled"].remove(rec)
                        state.data["roles"].append(rec)
                        self._send_json(HTTPStatus.OK, {"ok": True})
                        return
                    if not role:
                        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "角色不存在"})
                        return
                    if action == "rename":
                        nm = (body.get("name") or "").strip()
                        role["manual_name"] = nm or None
                        role["name"] = nm or role["recognized_name"]
                    elif action == "archive":
                        state.data["roles"].remove(role)
                        state.data["recycled"].append(role)
                    elif action == "set_quiet":
                        role["quiet_windows"] = list(body.get("quiet_windows") or [])
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            m_rp = re.match(r"^/rp/(r[0-9a-f]{24})(/.*)$", path)
            if m_rp:
                pid, sub = m_rp.group(1), m_rp.group(2)
                with state.lock:
                    role = state.find_role(pid)
                    if not role:
                        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "角色不存在"})
                        return
                    if sub == "/schedule":
                        role["enabled"] = bool(body.get("enabled"))
                        self._send_json(HTTPStatus.OK, {"ok": True})
                        return
                    if sub == "/acknowledge":
                        role["problem"] = ""
                        role["notices"] = []
                        role["notice_count"] = 0
                        if body.get("resume"):
                            role["enabled"] = True
                        self._send_json(HTTPStatus.OK, {"ok": True})
                        return
                    if sub == "/reauth/start":
                        now_ts = int(time.time())
                        st = {
                            "status": "qr_ready",
                            "session_id": f"sess_{pid[-4:]}",
                            "qr_seq": 1,
                            "qr_updated_at": now_ts,
                            "provider": "模拟客户端",
                            "expires_at": now_ts + 180,
                            "now": now_ts,
                            "scanned": False,
                            "stage_text": "请使用手机扫码确认授权",
                        }
                        state.data["reauth"][pid] = st
                        self._send_json(HTTPStatus.OK, copy.deepcopy(st))
                        return
                    if sub == "/reauth/refresh":
                        st = state.data["reauth"].setdefault(pid, {"status": "qr_ready", "qr_seq": 1})
                        st["qr_seq"] = int(st.get("qr_seq", 1)) + 1
                        st["qr_updated_at"] = int(time.time())
                        self._send_json(HTTPStatus.OK, {"ok": True})
                        return
                    if sub == "/reauth/cancel":
                        state.data["reauth"][pid] = {"status": "cancelled", "stage_text": "已取消重新授权"}
                        self._send_json(HTTPStatus.OK, {"ok": True})
                        return
                    if sub == "/reauth/clear":
                        role["auth_expired"] = False
                        role["notices"] = []
                        role["notice_count"] = 0
                        role["enabled"] = True
                        state.data["reauth"][pid] = {"status": "idle"}
                        self._send_json(HTTPStatus.OK, {"ok": True})
                        return
                    m_copy = re.fullmatch(r"/oas1/([A-Za-z0-9_]+)/copy_to", sub)
                    if m_copy:
                        targets = list(body.get("targets") or [])
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "task": m_copy.group(1), "copied": targets, "skipped": [], "groups": ["utilize_config"]},
                        )
                        return

            self._send_json(HTTPStatus.NOT_FOUND, {"detail": f"Unhandled POST {path}"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock HTTP server for Workbench E2E tests.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()

    state = MockState()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    actual_port = server.server_address[1]
    print(f"MOCK_SERVER_READY http://{args.host}:{actual_port}/workbench/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
