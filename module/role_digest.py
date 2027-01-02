"""Dokan battle report & multi-role daily yield aggregation (pure Python 3.10+)."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from typing import Any

from module.role_clock import now_naive_shanghai, now_shanghai, to_shanghai
from module.role_store import D, database

_DOKAN_SHOT_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}_[A-Za-z0-9_-]+\.(jpg|png)$")
_DIAG_TASK_RE = re.compile(r"^[A-Za-z0-9_]+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_KEKKAI_JSONL_CACHE_MAX = 32
_KA_ENABLE_CACHE_MAX = 256
_KEKKAI_JSONL_CACHE: dict[
    tuple[str, str],
    tuple[tuple[int, int, int], tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]],
] = {}
_KA_ENABLE_CACHE: dict[str, tuple[tuple[int, int, int], bool | None]] = {}


def _cache_put(cache: dict, key: Any, value: Any, *, limit: int) -> None:
    if key in cache:
        cache.pop(key, None)
    elif len(cache) >= limit:
        try:
            cache.pop(next(iter(cache)), None)
        except StopIteration:
            pass
    cache[key] = value


def reset_digest_caches() -> None:
    """Clear in-memory digest file caches (mainly for tests)."""
    _KEKKAI_JSONL_CACHE.clear()
    _KA_ENABLE_CACHE.clear()

_STAGE_LABELS = {
    "EntryMap": "进图巡检",
    "PreStageEnd": "准点开刷",
    "WaveNoTarget": "本波未刷到",
    "Target": "选定目标寮",
    "CdNotice": "冷却提示",
    "OpenConfirm": "开馆确认",
    "Gather": "道馆集结",
    "BattleStart": "开始进攻",
    "ForceCloseM2Prep": "第2人准备",
    "ForceCloseTrigger": "触发大退",
    "ForceClose": "触发大退",
    "ForceCloseResumeModal": "续打弹窗",
    "ForceCloseResumed": "续打接回",
    "ForceCloseMaster": "大退后馆主",
    "ForceCloseYard": "重进庭院",
    "MemberEnd": "成员清空",
    "Master": "馆主阶段",
    "Abandon": "放弃突破",
    "AbandonModal": "放弃弹窗",
    "VoteBefore": "投票界面",
    "VoteClick1": "点击再战",
    "VoteClick2": "再次点击再战",
    "VoteConfirmModal": "投票确认弹窗",
    "VoteAfter": "投票生效",
    "VoteSettled": "投票返图",
    "LobbyExitBefore": "退厅前",
    "LobbyExitAfter": "退厅后",
    "Daruma": "达摩奖励",
    "Rank": "战绩排名",
    "Reward": "战利品结算",
}

_KEY_STAGES = frozenset({
    "Target",
    "ForceCloseTrigger",
    "ForceClose",
    "ForceCloseResumeModal",
    "ForceCloseYard",
    "Master",
    "VoteAfter",
    "Daruma",
    "Rank",
    "Reward",
})

_OUTCOME_LABELS = {
    "returned_map": "已放弃并投再战",
    "force_closed_final": "末场大退交后台",
    "won": "已攻破",
    "finished": "已结束",
    "timeout": "流程超时",
    "no_permission": "无放弃权限",
    "cooldown": "冷却跳过",
    "no_medals": "勋章不足",
    "not_found": "未刷到目标",
    "failed": "挑战失败",
    "fatal_today": "今日已终止",
    "master": "停在馆主",
    "force_close_ready": "大退就绪",
    "resumed_battle": "续打完成",
    "in_dokan": "仍在道馆内",
    "lobby": "停在道馆大厅",
    "yard": "已返庭院",
    "started": "已开战",
}

_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _translate_stage(stage: str) -> str:
    s = str(stage or "").strip()
    if not s:
        return "过程截图"
    if s in _STAGE_LABELS:
        return _STAGE_LABELS[s]
    if _HAS_CJK_RE.search(s):
        return s
    return "过程截图"


def _translate_outcome(outcome: str) -> str:
    o = str(outcome or "").strip()
    if not o:
        return ""
    if o in _OUTCOME_LABELS:
        return _OUTCOME_LABELS[o]
    if _HAS_CJK_RE.search(o):
        return o
    return ""

_MEDAL_PATTERNS = (
    re.compile(r"(?:寮)?勋章\s*[+＋:：]?\s*(\d+(?:\.\d+)?)\s*(万)?"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(万)?\s*(?:寮)?勋章"),
)
_GOLD_PATTERNS = (
    re.compile(r"金币\s*[+＋:：]?\s*(\d+(?:\.\d+)?)\s*(万)?"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(万)?\s*金币"),
)
_STAR_RE = re.compile(r"([1-6])\s*[★星]")
_RATE_RE = re.compile(r"(\d+)\s*(?:[勾体]?\s*/\s*(?:h|次)|[勾体])", re.IGNORECASE)


def _rotation_root(rotation_dir: Path | None = None) -> Path:
    return Path(rotation_dir) if rotation_dir is not None else Path(D)


def resolve_dokan_shot_path(filename: str, *, rotation_dir: Path | None = None) -> Path | None:
    """Safely resolve a Dokan archived screenshot under ``dokan_records/``."""
    name = str(filename or "").strip()
    if not _DOKAN_SHOT_RE.fullmatch(name):
        return None
    records_dir = (_rotation_root(rotation_dir) / "dokan_records").resolve()
    try:
        candidate = (records_dir / name).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(records_dir):
        return None
    try:
        if not candidate.is_file():
            return None
    except OSError:
        return None
    return candidate


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _parse_scaled_number(num_str: str, wan_unit: str | None) -> int:
    val = float(num_str)
    if wan_unit:
        val *= 10000.0
    return int(round(val))


def _extract_rewards_from_ocr(ocr_extracts: Any) -> tuple[int, int, list[str]]:
    medals = 0
    gold = 0
    highlights: list[str] = []
    seen_hl: set[str] = set()
    if not isinstance(ocr_extracts, dict):
        return medals, gold, highlights

    for stage_val in ocr_extracts.values():
        if not isinstance(stage_val, dict):
            continue
        direct_medals = _safe_int(stage_val.get("medals"))
        if direct_medals is not None and direct_medals > medals:
            medals = direct_medals
        direct_gold = _safe_int(stage_val.get("gold"))
        if direct_gold is not None and direct_gold > gold:
            gold = direct_gold

        raw_hls = stage_val.get("highlights")
        if not isinstance(raw_hls, list):
            continue
        for item in raw_hls:
            text = str(item or "").strip()
            if not text:
                continue
            if text not in seen_hl:
                seen_hl.add(text)
                highlights.append(text)
            for pat in _MEDAL_PATTERNS:
                m = pat.search(text)
                if m:
                    val = _parse_scaled_number(m.group(1), m.group(2))
                    if val > medals:
                        medals = val
            for pat in _GOLD_PATTERNS:
                m = pat.search(text)
                if m:
                    val = _parse_scaled_number(m.group(1), m.group(2))
                    if val > gold:
                        gold = val
    return medals, gold, highlights


def _classify_force_close(fc: Any) -> tuple[str, str]:
    if not isinstance(fc, dict) or not fc:
        return "none", ""
    finished = fc.get("finished_on_return")
    mode = str(fc.get("mode") or "")
    wait_min = _safe_int(fc.get("wait_minutes")) or 10
    extra_sec = _safe_int(fc.get("extra_finish_seconds")) or 0
    if finished is True:
        return "hit", f"等{wait_min}分大退命中（重进已打完）"
    if mode == "final_round_no_wait":
        return "handoff", "末场大退交后台收尾"
    if finished is False:
        if extra_sec > 0:
            return "missed", f"大退未打完（续打补清 {extra_sec}s）"
        return "missed", "大退未打完（已续打）"
    return "none", ""


def _build_timeline(shots: Any, pid: str, *, rotation_dir: Path | None = None) -> list[dict[str, Any]]:
    if not isinstance(shots, list):
        return []
    out: list[dict[str, Any]] = []
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        stage = str(shot.get("stage") or "").strip()
        archive_file = str(shot.get("archive_file") or "").strip()
        diag_task = str(shot.get("diag_task") or "").strip()
        mode = "none"
        url_hint = ""
        if archive_file and resolve_dokan_shot_path(archive_file, rotation_dir=rotation_dir) is not None:
            mode = "archive"
            url_hint = f"/role-catalog/dokan-shot/{archive_file}"
        elif diag_task and pid and _DIAG_TASK_RE.fullmatch(diag_task):
            mode = "diag"
            url_hint = f"/rp/{pid}/diagnostic/{diag_task}"
        out.append({
            "stage": stage,
            "label": _translate_stage(stage),
            "is_key": stage in _KEY_STAGES,
            "archive_file": archive_file,
            "diag_task": diag_task,
            "mode": mode,
            "url_hint": url_hint,
        })
    return out


def _enrich_dokan_record(raw: dict[str, Any], *, rotation_dir: Path | None = None) -> dict[str, Any]:
    rec_pid = str(raw.get("pid") or "").strip()
    date_str = str(raw.get("date") or "").strip()
    at_str = str(raw.get("at") or "").strip()
    if not date_str and len(at_str) >= 10 and _DATE_RE.fullmatch(at_str[:10]):
        date_str = at_str[:10]
    round_num = _safe_int(raw.get("round")) or 1
    bounty_wan = _safe_int(raw.get("bounty_wan"))
    defense_people = _safe_int(raw.get("defense_people"))
    challenge_cost_wan = _safe_int(raw.get("challenge_cost_wan"))
    outcome = str(raw.get("outcome") or "").strip()

    medals, gold, highlights = _extract_rewards_from_ocr(raw.get("ocr_extracts"))
    if raw.get("medals") is not None:
        m_val = _safe_int(raw.get("medals"))
        if m_val is not None:
            medals = m_val
    if raw.get("gold") is not None:
        g_val = _safe_int(raw.get("gold"))
        if g_val is not None:
            gold = g_val

    fc_raw = raw.get("force_close") if isinstance(raw.get("force_close"), dict) else None
    fc_status, fc_note = _classify_force_close(fc_raw)
    timeline = _build_timeline(raw.get("shots"), rec_pid, rotation_dir=rotation_dir)

    return {
        "date": date_str,
        "at": at_str,
        "pid": rec_pid,
        "round": round_num,
        "guild_name": str(raw.get("guild_name") or "").strip(),
        "bounty_wan": bounty_wan,
        "defense_people": defense_people,
        "challenge_cost_wan": challenge_cost_wan,
        "outcome": outcome,
        "outcome_label": _translate_outcome(outcome),
        "medals": medals,
        "gold": gold,
        "highlights": highlights,
        "force_close": dict(fc_raw) if fc_raw else None,
        "force_close_status": fc_status,
        "force_close_note": fc_note,
        "timeline": timeline,
        "shots": list(raw.get("shots") or []) if isinstance(raw.get("shots"), list) else [],
        "ocr_extracts": dict(raw.get("ocr_extracts") or {}) if isinstance(raw.get("ocr_extracts"), dict) else {},
    }


def load_dokan_records(
    *,
    days: int = 14,
    pid: str = "",
    date: str = "",
    rotation_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Stream and enrich ``dokan_records/records.jsonl`` safely."""
    jsonl_path = _rotation_root(rotation_dir) / "dokan_records" / "records.jsonl"
    if not jsonl_path.is_file():
        return []

    target_pid = str(pid or "").strip()
    target_date = str(date or "").strip()
    cutoff_date: str | None = None
    if days and int(days) > 0 and not target_date:
        today = now_naive_shanghai().date()
        cutoff_date = (today - timedelta(days=max(0, int(days) - 1))).strftime("%Y-%m-%d")

    records: list[dict[str, Any]] = []
    try:
        with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    raw = json.loads(s)
                except Exception:
                    continue
                if not isinstance(raw, dict):
                    continue
                raw_pid = str(raw.get("pid") or "").strip()
                if target_pid and raw_pid != target_pid:
                    continue
                raw_date = str(raw.get("date") or "").strip()
                if not raw_date:
                    at_str = str(raw.get("at") or "").strip()
                    if len(at_str) >= 10 and _DATE_RE.fullmatch(at_str[:10]):
                        raw_date = at_str[:10]
                if not raw_date:
                    continue
                if target_date and raw_date != target_date:
                    continue
                if cutoff_date and raw_date < cutoff_date:
                    continue
                rec = _enrich_dokan_record(raw, rotation_dir=rotation_dir)
                records.append(rec)
    except OSError:
        return []

    records.sort(key=lambda r: (r["date"], r["at"], r["pid"], r["round"]))
    return records


def _resolve_role_directory(roles: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    rows = roles
    if rows is None:
        try:
            from module import role_profiles as profiles
            rows = profiles.available()
        except Exception:
            rows = []
    out: list[dict[str, str]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        rpid = str(row.get("id") or row.get("pid") or "").strip()
        if not rpid:
            continue
        rname = str(row.get("manual_name") or row.get("name") or rpid[:6]).strip()
        rzone = str(row.get("zone") or "").strip()
        out.append({"id": rpid, "name": rname, "zone": rzone})
    return out


def _compute_round_diff(r1: dict[str, Any], r2: dict[str, Any]) -> dict[str, Any]:
    def _delta(a: int | None, b: int | None) -> int | None:
        if a is None or b is None:
            return None
        return b - a

    return {
        "round_a": r1["round"],
        "round_b": r2["round"],
        "guild_a": r1["guild_name"],
        "guild_b": r2["guild_name"],
        "bounty_delta_wan": _delta(r1.get("bounty_wan"), r2.get("bounty_wan")),
        "defense_people_delta": _delta(r1.get("defense_people"), r2.get("defense_people")),
        "cost_delta_wan": _delta(r1.get("challenge_cost_wan"), r2.get("challenge_cost_wan")),
        "medals_delta": (r2.get("medals") or 0) - (r1.get("medals") or 0),
        "gold_delta": (r2.get("gold") or 0) - (r1.get("gold") or 0),
        "force_close_a": r1.get("force_close_status", "none"),
        "force_close_b": r2.get("force_close_status", "none"),
    }


def build_dokan_report(
    *,
    days: int = 14,
    pid: str = "",
    date: str = "",
    rotation_dir: Path | None = None,
    roles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build per-day / per-role 2-guild Dokan report, force-close hit rate & round comparisons."""
    role_dir = _resolve_role_directory(roles)
    role_map = {r["id"]: r for r in role_dir}

    all_window_records = load_dokan_records(days=days, pid=pid, date="", rotation_dir=rotation_dir)
    available_dates = sorted({r["date"] for r in all_window_records if r["date"]}, reverse=True)

    target_date = str(date or "").strip()
    records = (
        [r for r in all_window_records if r["date"] == target_date]
        if target_date
        else all_window_records
    )

    for rec in records:
        rpid = rec["pid"]
        if rpid and rpid not in role_map:
            entry = {"id": rpid, "name": rpid[:6], "zone": ""}
            role_map[rpid] = entry
            role_dir.append(entry)

    role_order = {r["id"]: idx for idx, r in enumerate(role_dir)}

    total_rounds = len(records)
    hit_count = sum(1 for r in records if r["force_close_status"] == "hit")
    miss_count = sum(1 for r in records if r["force_close_status"] == "missed")
    handoff_count = sum(1 for r in records if r["force_close_status"] == "handoff")
    fc_samples = hit_count + miss_count
    hit_rate = round(hit_count * 100.0 / fc_samples, 1) if fc_samples > 0 else None

    bounties = [r["bounty_wan"] for r in records if r.get("bounty_wan") is not None]
    total_bounty_wan = sum(bounties)
    avg_bounty = round(total_bounty_wan / len(bounties), 1) if bounties else 0.0
    def_people = [r["defense_people"] for r in records if r.get("defense_people") is not None]
    avg_defense_people = round(sum(def_people) / len(def_people), 1) if def_people else 0.0
    total_medals = sum(int(r.get("medals") or 0) for r in records)
    total_gold = sum(int(r.get("gold") or 0) for r in records)

    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for rec in records:
        grouped.setdefault(rec["date"], {}).setdefault(rec["pid"], []).append(rec)

    by_day: list[dict[str, Any]] = []
    for day_str in sorted(grouped.keys(), reverse=True):
        day_roles_map = grouped[day_str]
        ordered_pids = sorted(day_roles_map.keys(), key=lambda p: (role_order.get(p, 9999), p))
        day_roles: list[dict[str, Any]] = []
        for rpid in ordered_pids:
            rounds = sorted(day_roles_map[rpid], key=lambda x: (x["round"], x["at"]))
            r_meta = role_map.get(rpid, {"id": rpid, "name": rpid[:6], "zone": ""})
            r_hit = sum(1 for r in rounds if r["force_close_status"] == "hit")
            r_miss = sum(1 for r in rounds if r["force_close_status"] == "missed")
            r_handoff = sum(1 for r in rounds if r["force_close_status"] == "handoff")
            r_fc_total = r_hit + r_miss
            r_bounty = sum(int(r.get("bounty_wan") or 0) for r in rounds)
            r_medals = sum(int(r.get("medals") or 0) for r in rounds)
            r_gold = sum(int(r.get("gold") or 0) for r in rounds)
            round_diff = _compute_round_diff(rounds[0], rounds[1]) if len(rounds) >= 2 else None
            day_roles.append({
                "pid": rpid,
                "role_name": r_meta["name"],
                "zone": r_meta["zone"],
                "rounds": rounds,
                "day_totals": {
                    "round_count": len(rounds),
                    "bounty_wan": r_bounty,
                    "medals": r_medals,
                    "gold": r_gold,
                    "hit_count": r_hit,
                    "miss_count": r_miss,
                    "handoff_count": r_handoff,
                    "hit_rate": round(r_hit * 100.0 / r_fc_total, 1) if r_fc_total > 0 else None,
                },
                "round_diff": round_diff,
            })
        by_day.append({"date": day_str, "roles": day_roles})

    return {
        "dates": available_dates,
        "roles": role_dir,
        "summary": {
            "total_rounds": total_rounds,
            "total_days": len(by_day),
            "hit_count": hit_count,
            "miss_count": miss_count,
            "handoff_count": handoff_count,
            "force_close_samples": fc_samples,
            "force_close_hit_rate": hit_rate,
            "avg_bounty_wan": avg_bounty,
            "total_bounty_wan": total_bounty_wan,
            "avg_defense_people": avg_defense_people,
            "total_medals": total_medals,
            "total_gold": total_gold,
        },
        "by_day": by_day,
    }


def _normalize_card_type(raw_type: str) -> tuple[str, str]:
    txt = str(raw_type or "").strip().lower()
    if "taiko" in txt or "太鼓" in txt:
        return "taiko", "太鼓"
    if "fish" in txt or "斗鱼" in txt:
        return "fish", "斗鱼"
    if "moon" in txt or "太阴" in txt:
        return "moon", "太阴"
    if "umbrella" in txt or "伞" in txt:
        return "umbrella", "伞室内"
    if "drum" in txt or "天雷" in txt:
        return "drum", "天雷鼓"
    if txt:
        return txt, str(raw_type).strip()
    return "", ""


def _read_kekkai_jsonl(
    rotation_dir: Path | None = None,
    *,
    target_date: str = "",
) -> tuple[dict[str, dict], dict[str, dict]]:
    """Return ``(latest_inventory_by_pid, latest_utilize_by_pid)`` from ``kekkai_records.jsonl``."""
    path = _rotation_root(rotation_dir) / "kekkai_records.jsonl"
    inv_by_pid: dict[str, dict[str, Any]] = {}
    util_by_pid: dict[str, dict[str, Any]] = {}
    util_date_match: dict[str, dict[str, Any]] = {}
    cache_key = (str(path), str(target_date or ""))
    try:
        st = path.stat()
    except OSError:
        _KEKKAI_JSONL_CACHE.pop(cache_key, None)
        return inv_by_pid, util_by_pid
    stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    cached = _KEKKAI_JSONL_CACHE.get(cache_key)
    if cached is not None and cached[0] == stamp:
        c_inv, c_util = cached[1]
        return ({k: dict(v) for k, v in c_inv.items()}, {k: dict(v) for k, v in c_util.items()})
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                rpid = str(rec.get("pid") or "").strip()
                kind = str(rec.get("kind") or "").strip().lower()
                if not rpid:
                    continue
                if kind in ("inventory", "activation"):
                    inv_by_pid[rpid] = rec
                elif kind == "utilize":
                    util_by_pid[rpid] = rec
                    if target_date:
                        rdate = str(rec.get("date") or "").strip()[:10]
                        rat = str(rec.get("at") or "").strip()[:10]
                        if rdate == target_date or rat == target_date:
                            util_date_match[rpid] = rec
    except OSError:
        return inv_by_pid, util_by_pid
    for rpid, rec in util_date_match.items():
        util_by_pid[rpid] = rec
    _cache_put(
        _KEKKAI_JSONL_CACHE,
        cache_key,
        (stamp, ({k: dict(v) for k, v in inv_by_pid.items()}, {k: dict(v) for k, v in util_by_pid.items()})),
        limit=_KEKKAI_JSONL_CACHE_MAX,
    )
    return inv_by_pid, util_by_pid


def _classify_history_task_status(task: str, status: str) -> str:
    try:
        from module.role_board import _classify_digest_status
        return _classify_digest_status(task, status)
    except Exception:
        text = str(status or "").strip()
        if not text or text in ("待核对", "允许重试"):
            return "pending"
        for marker in (
            "已跳过", "失败", "已延后", "中断", "进度不可确认",
            "未完成", "未识别", "异常", "未到", "已过", "未胜利",
            "暂缓", "未核实", "未能核实", "未开启",
        ):
            if marker in text:
                return "warn"
        if task == "DemonEncounter" and "未开始首领" in text:
            return "pending"
        return "done"


def _read_sqlite_digest_context(
    pids: list[str],
    role_rows: list[dict[str, Any]],
    target_date: str,
) -> tuple[
    dict[str, dict],
    dict[str, dict],
    dict[str, list[dict]],
    dict[tuple[str, str], tuple[str, str]],
    dict[str, Any],
]:
    """Safely read ``meta`` (kekkai_*), ``role_notices`` (card_depleted), ``history``, and today's task summary."""
    meta_inv: dict[str, dict[str, Any]] = {}
    meta_yield: dict[str, dict[str, Any]] = {}
    depleted_notices: dict[str, list[dict[str, Any]]] = {}
    history_status: dict[tuple[str, str], tuple[str, str]] = {}
    task_summary: dict[str, Any] = {
        "total_runs": 0,
        "done_runs": 0,
        "warn_runs": 0,
        "pending_runs": 0,
        "anomalies": [],
    }

    if not pids:
        return meta_inv, meta_yield, depleted_notices, history_status, task_summary

    try:
        with database() as db:
            # 1. meta kekkai_inventory:* & kekkai_yield:*
            try:
                rows = db.execute(
                    "SELECT k, v FROM meta WHERE k LIKE 'kekkai_inventory:%' OR k LIKE 'kekkai_yield:%'"
                ).fetchall()
                for row in rows:
                    k = str(row[0] or "")
                    v = row[1]
                    if not v:
                        continue
                    try:
                        parsed = json.loads(v)
                    except Exception:
                        continue
                    if not isinstance(parsed, dict):
                        continue
                    if k.startswith("kekkai_inventory:"):
                        meta_inv[k.split(":", 1)[1]] = parsed
                    elif k.startswith("kekkai_yield:"):
                        meta_yield[k.split(":", 1)[1]] = parsed
            except Exception:
                pass

            # 2. role_notices active card_depleted alerts
            try:
                has_notices_tbl = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='role_notices'"
                ).fetchone()
                if has_notices_tbl:
                    marks = ",".join("?" for _ in pids)
                    nrows = db.execute(
                        f"SELECT pid, task, reason, at FROM role_notices "
                        f"WHERE acked=0 AND kind='card_depleted' AND pid IN ({marks}) ORDER BY id DESC",
                        pids,
                    ).fetchall()
                    for r in nrows:
                        depleted_notices.setdefault(str(r[0]), []).append({
                            "task": str(r[1] or ""),
                            "reason": str(r[2] or ""),
                            "at": _safe_int(r[3]) or 0,
                        })
            except Exception:
                pass

            # 3. history fallback for KekkaiUtilize / KekkaiActivation + daily task completion/anomaly summary
            try:
                acct_zone_to_pid: dict[tuple[str, str], str] = {}
                role_name_by_pid: dict[str, str] = {}
                for r in role_rows:
                    rpid = str(r.get("id") or r.get("pid") or "").strip()
                    acct = str(r.get("account") or r.get("a") or "").strip()
                    zone = str(r.get("zone") or "").strip()
                    if rpid:
                        role_name_by_pid[rpid] = str(r.get("manual_name") or r.get("name") or rpid[:6]).strip()
                    if rpid and acct and zone:
                        acct_zone_to_pid[(acct, zone)] = rpid
                if acct_zone_to_pid:
                    hrows = db.execute(
                        "SELECT task, a, zone, status, due, stamp FROM history "
                        "WHERE task IN ('KekkaiUtilize', 'KekkaiActivation') ORDER BY rowid DESC LIMIT 60"
                    ).fetchall()
                    for h in hrows:
                        rpid = acct_zone_to_pid.get((str(h[1] or ""), str(h[2] or "")))
                        htask = str(h[0] or "")
                        if not rpid or (rpid, htask) in history_status:
                            continue
                        history_status[(rpid, htask)] = (
                            str(h[3] or "").strip(),
                            str(h[4] or "").strip(),
                        )

                    if _DATE_RE.fullmatch(target_date):
                        day_start_sh = datetime.strptime(target_date, "%Y-%m-%d")
                        day_start_utc = (day_start_sh - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
                        day_end_utc = (day_start_sh + timedelta(days=1) - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
                        today_rows = db.execute(
                            "SELECT task, a, zone, status, due, stamp FROM history "
                            "WHERE stamp >= ? AND stamp < ? ORDER BY rowid DESC LIMIT 200",
                            (day_start_utc, day_end_utc),
                        ).fetchall()
                        seen_anomalies: set[tuple[str, str, str]] = set()
                        for tr in today_rows:
                            rpid = acct_zone_to_pid.get((str(tr[1] or ""), str(tr[2] or "")))
                            if not rpid:
                                continue
                            htask = str(tr[0] or "").strip()
                            hstatus = str(tr[3] or "").strip()
                            st_cls = _classify_history_task_status(htask, hstatus)
                            if st_cls == "pending":
                                task_summary["pending_runs"] += 1
                                continue
                            task_summary["total_runs"] += 1
                            if st_cls == "warn":
                                task_summary["warn_runs"] += 1
                                key = (rpid, htask, hstatus[:80])
                                if key not in seen_anomalies and len(task_summary["anomalies"]) < 12:
                                    seen_anomalies.add(key)
                                    task_summary["anomalies"].append({
                                        "pid": rpid,
                                        "role_name": role_name_by_pid.get(rpid, rpid[:6]),
                                        "task": htask,
                                        "status": hstatus[:120],
                                    })
                            else:
                                task_summary["done_runs"] += 1
            except Exception:
                pass
    except Exception:
        pass

    return meta_inv, meta_yield, depleted_notices, history_status, task_summary


def _read_kekkai_activation_enabled(
    pids: list[str],
    rotation_dir: Path | None = None,
) -> dict[str, bool]:
    """Read per-role KekkaiActivation scheduler.enable from config/{pid}.json with bounded (mtime_ns, size) cache."""
    cfg_root = _rotation_root(rotation_dir).parent
    out: dict[str, bool] = {}
    for rpid in pids:
        cfg_file = cfg_root / f"{rpid}.json"
        cache_key = str(cfg_file)
        try:
            st = cfg_file.stat()
        except OSError:
            _KA_ENABLE_CACHE.pop(cache_key, None)
            continue
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        cached = _KA_ENABLE_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            if cached[1] is not None:
                out[rpid] = cached[1]
            continue
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        sch = (data.get("kekkai_activation") or {}).get("scheduler")
        val: bool | None = bool(sch.get("enable")) if (isinstance(sch, dict) and "enable" in sch) else None
        _cache_put(_KA_ENABLE_CACHE, cache_key, (stamp, val), limit=_KA_ENABLE_CACHE_MAX)
        if val is not None:
            out[rpid] = val
    return out


def _is_unscanned_inventory_record(i_src: dict[str, Any], active_card: dict[str, Any], depleted: bool) -> bool:
    """Detect unscanned fast-path records (including legacy pre-fix fake-zero records)."""
    if depleted or not i_src:
        return False
    if i_src.get("inventory_scanned") is False:
        return True
    if i_src.get("inventory_scanned") is True:
        return False
    # Legacy pre-fix fast-path record: already-active check wrote cards=[] -> fake 0/0 low_stock
    if (
        str(i_src.get("kind") or "").lower() == "activation"
        and active_card.get("newly_activated") is False
        and isinstance(i_src.get("cards"), list)
        and len(i_src["cards"]) == 0
    ):
        return True
    return False


def _format_live_activation_status(
    i_src: dict[str, Any],
    active_card: dict[str, Any],
    history_text: str,
    now_sh: datetime,
) -> tuple[str, int | None]:
    """Return human-readable activation status and live remaining seconds (when active)."""
    raw_status = str(active_card.get("status") or "").strip()
    status_text = str(active_card.get("status_text") or "").strip()
    rem = _safe_int(active_card.get("remaining_seconds"))
    if rem is not None and rem > 0 and raw_status.lower() in ("active", ""):
        live_rem = rem
        at_str = str(i_src.get("at") or "").strip()
        if at_str:
            try:
                at_dt = datetime.strptime(at_str[:19], "%Y-%m-%d %H:%M:%S")
                now_naive = now_sh.replace(tzinfo=None)
                elapsed = max(0, int((now_naive - at_dt).total_seconds()))
                live_rem = max(0, rem - elapsed)
            except Exception:
                pass
        if live_rem > 0:
            hh, tail = divmod(live_rem, 3600)
            mm = tail // 60
            return f"已有结界卡生效，剩余 {hh}:{mm:02d}:00", live_rem
        return history_text or "待续卡", 0

    if status_text:
        return status_text, rem
    if raw_status and raw_status.lower() not in ("active", "depleted"):
        return raw_status, rem
    if history_text:
        return history_text, rem
    if raw_status.lower() == "active":
        return "已有结界卡生效", rem
    return "", rem


def _parse_utilize_fallback(status_text: str) -> dict[str, Any]:
    if not status_text:
        return {}
    ctype, ctype_cn = _normalize_card_type(status_text)
    m_star = _STAR_RE.search(status_text)
    star = int(m_star.group(1)) if m_star else None
    m_rate = _RATE_RE.search(status_text)
    rate = int(m_rate.group(1)) if m_rate else None
    return {
        "card_type": ctype,
        "card_type_cn": ctype_cn,
        "star": star,
        "hourly_rate": rate,
        "status": status_text,
        "source": "history",
    }


def build_daily_yield_digest(
    *,
    date: str = "",
    rotation_dir: Path | None = None,
    roles: list[dict[str, Any]] | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate 4-role Taiko/Fish yields, Kekkai card inventory alerts & Dokan battles."""
    sh_now = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    target_date = str(date or "").strip() or sh_now.strftime("%Y-%m-%d")

    raw_roles = roles
    if raw_roles is None:
        try:
            from module import role_profiles as profiles
            raw_roles = profiles.available()
        except Exception:
            raw_roles = []
    role_rows = [dict(r) for r in (raw_roles or []) if isinstance(r, dict) and (r.get("id") or r.get("pid"))]

    dokan_today_records = load_dokan_records(days=0, date=target_date, rotation_dir=rotation_dir)
    dokan_by_pid: dict[str, list[dict[str, Any]]] = {}
    for rec in dokan_today_records:
        if rec["pid"]:
            dokan_by_pid.setdefault(rec["pid"], []).append(rec)

    known_pids = {str(r.get("id") or r.get("pid")) for r in role_rows}
    for rpid in dokan_by_pid:
        if rpid not in known_pids:
            role_rows.append({"id": rpid, "name": rpid[:6], "zone": "", "enabled": True})
            known_pids.add(rpid)

    pids = [str(r.get("id") or r.get("pid")) for r in role_rows]
    inv_jsonl, util_jsonl = _read_kekkai_jsonl(rotation_dir=rotation_dir, target_date=target_date)
    meta_inv, meta_yield, depleted_notices, history_status, task_summary = _read_sqlite_digest_context(
        pids, role_rows, target_date
    )
    ka_enabled_by_pid = _read_kekkai_activation_enabled(pids, rotation_dir=rotation_dir)
    resources_by_pid: dict[str, dict[str, Any]] = {}
    try:
        from module.role_resources import latest_resources_by_pid
        resources_by_pid = latest_resources_by_pid(pids, target_date=target_date, now_dt=sh_now)
    except Exception:
        resources_by_pid = {}

    role_entries: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    taiko_roles = 0
    fish_roles = 0
    card_alert_count = 0
    dokan_rounds_today = 0
    dokan_hit_today = 0
    dokan_miss_today = 0
    dokan_handoff_today = 0
    total_medals_today = 0
    total_gold_today = 0
    total_bounty_wan_today = 0

    for row in role_rows:
        rpid = str(row.get("id") or row.get("pid"))
        role_name = str(row.get("manual_name") or row.get("name") or rpid[:6]).strip()
        zone = str(row.get("zone") or "").strip()
        enabled = bool(row.get("enabled", True))

        # --- Kekkai Utilize yield ---
        u_src = meta_yield.get(rpid) or util_jsonl.get(rpid) or {}
        if u_src:
            ctype, ctype_cn = _normalize_card_type(
                u_src.get("card_type") or u_src.get("card_type_cn") or ""
            )
            u_at_str = str(u_src.get("at") or "").strip()
            u_date_str = str(u_src.get("date") or "").strip()
            u_at_day = u_at_str[:10] if len(u_at_str) >= 10 and _DATE_RE.fullmatch(u_at_str[:10]) else ""
            u_rec_day = u_date_str[:10] if len(u_date_str) >= 10 and _DATE_RE.fullmatch(u_date_str[:10]) else ""
            if u_at_day or u_rec_day:
                u_is_today = (u_at_day == target_date) or (u_rec_day == target_date)
            else:
                u_is_today = bool(ctype)
            utilize_info = {
                "card_type": ctype,
                "card_type_cn": ctype_cn,
                "star": _safe_int(u_src.get("star")),
                "hourly_rate": _safe_int(u_src.get("hourly_rate")),
                "duration_hours": _safe_float(u_src.get("duration_hours")),
                "estimated_total": _safe_int(u_src.get("estimated_total")),
                "status": str(u_src.get("status") or ""),
                "at": u_at_str,
                "is_today": u_is_today,
                "source": "kekkai_yield" if rpid in meta_yield else "kekkai_records",
            }
        else:
            hist_u_status, hist_u_due = history_status.get((rpid, "KekkaiUtilize"), ("", ""))
            fb = _parse_utilize_fallback(hist_u_status)
            h_due_day = hist_u_due[:10] if len(hist_u_due) >= 10 and _DATE_RE.fullmatch(hist_u_due[:10]) else ""
            if fb.get("card_type"):
                u_is_today = (h_due_day == target_date) if h_due_day else True
            else:
                u_is_today = False
            utilize_info = {
                "card_type": fb.get("card_type", ""),
                "card_type_cn": fb.get("card_type_cn", ""),
                "star": fb.get("star"),
                "hourly_rate": fb.get("hourly_rate"),
                "duration_hours": None,
                "estimated_total": None,
                "status": fb.get("status", ""),
                "at": hist_u_due if h_due_day else "",
                "is_today": u_is_today,
                "source": fb.get("source", "none"),
            }

        if utilize_info["is_today"]:
            if utilize_info["card_type"] == "taiko":
                taiko_roles += 1
            elif utilize_info["card_type"] == "fish":
                fish_roles += 1

        # --- Kekkai Activation & Inventory Alerts ---
        i_src = meta_inv.get(rpid) or inv_jsonl.get(rpid) or {}
        active_card = i_src.get("active_card") if isinstance(i_src.get("active_card"), dict) else {}
        act_type, act_type_cn = _normalize_card_type(
            active_card.get("card_type") or i_src.get("card_type") or ""
        )

        role_depleted = depleted_notices.get(rpid, [])
        depleted = bool(role_depleted) or (
            str(active_card.get("status") or "").lower() == "depleted"
        )
        unscanned = _is_unscanned_inventory_record(i_src, active_card, depleted)
        if unscanned and not (isinstance(i_src.get("cards"), list) and len(i_src["cards"]) > 0):
            hs_taiko = None
            hs_fish = None
            hs_total = None
            low_stock = False
            alert_msg = ""
        else:
            hs_taiko = _safe_int(i_src.get("high_star_taiko"))
            hs_fish = _safe_int(i_src.get("high_star_fish"))
            hs_total = _safe_int(i_src.get("high_star_total"))
            if hs_total is None and hs_taiko is not None and hs_fish is not None:
                hs_total = hs_taiko + hs_fish
            if "low_stock" in i_src:
                low_stock = bool(i_src.get("low_stock"))
            else:
                low_stock = hs_total is not None and hs_total < 2
            alert_msg = str(i_src.get("alert_message") or "").strip()

        if not alert_msg and role_depleted:
            alert_msg = str(role_depleted[0].get("reason") or "结界卡已耗尽").strip()
        if not alert_msg and low_stock:
            alert_msg = f"高星结界卡库存偏低（剩余 {hs_total if hs_total is not None else 0} 张）"

        has_card_alert = depleted or low_stock
        if has_card_alert:
            card_alert_count += 1
            alerts.append({
                "pid": rpid,
                "role_name": role_name,
                "kind": "card_depleted" if depleted else "low_stock",
                "message": alert_msg,
            })

        hist_ka_status = history_status.get((rpid, "KekkaiActivation"), ("", ""))[0]
        act_status_text, live_rem_sec = _format_live_activation_status(
            i_src,
            active_card,
            hist_ka_status,
            sh_now,
        )
        activation_info = {
            "enabled": ka_enabled_by_pid.get(rpid),
            "card_type": act_type,
            "card_type_cn": act_type_cn,
            "star": _safe_int(active_card.get("star")),
            "hourly_rate": _safe_int(active_card.get("hourly_rate")),
            "status": act_status_text,
            "remaining_seconds": live_rem_sec,
            "inventory_scanned": not unscanned and bool(i_src),
            "high_star_taiko": hs_taiko,
            "high_star_fish": hs_fish,
            "high_star_total": hs_total,
            "low_stock": low_stock,
            "depleted": depleted,
            "has_alert": has_card_alert,
            "alert_message": alert_msg,
            "synthesis_recommendations": list(i_src.get("synthesis_recommendations") or [])[:3],
        }

        # --- Dokan Today Rounds ---
        r_dokan = sorted(dokan_by_pid.get(rpid, []), key=lambda x: (x["round"], x["at"]))
        r_hit = sum(1 for r in r_dokan if r["force_close_status"] == "hit")
        r_miss = sum(1 for r in r_dokan if r["force_close_status"] == "missed")
        r_handoff = sum(1 for r in r_dokan if r["force_close_status"] == "handoff")
        r_fc = r_hit + r_miss
        r_bounty = sum(int(r.get("bounty_wan") or 0) for r in r_dokan)
        r_medals = sum(int(r.get("medals") or 0) for r in r_dokan)
        r_gold = sum(int(r.get("gold") or 0) for r in r_dokan)

        dokan_rounds_today += len(r_dokan)
        dokan_hit_today += r_hit
        dokan_miss_today += r_miss
        dokan_handoff_today += r_handoff
        total_bounty_wan_today += r_bounty
        total_medals_today += r_medals
        total_gold_today += r_gold

        role_entries.append({
            "pid": rpid,
            "role_name": role_name,
            "zone": zone,
            "enabled": enabled,
            "utilize": utilize_info,
            "activation": activation_info,
            "resources": resources_by_pid.get(rpid),
            "dokan_today": {
                "rounds": r_dokan,
                "round_count": len(r_dokan),
                "hit_count": r_hit,
                "miss_count": r_miss,
                "handoff_count": r_handoff,
                "hit_rate": round(r_hit * 100.0 / r_fc, 1) if r_fc > 0 else None,
                "total_bounty_wan": r_bounty,
                "total_medals": r_medals,
                "total_gold": r_gold,
            },
        })

    fc_today = dokan_hit_today + dokan_miss_today
    return {
        "date": target_date,
        "generated_at": sh_now.strftime("%Y-%m-%d %H:%M:%S"),
        "roles": role_entries,
        "alerts": alerts,
        "task_summary": task_summary,
        "totals": {
            "role_count": len(role_entries),
            "taiko_roles": taiko_roles,
            "fish_roles": fish_roles,
            "card_alert_count": card_alert_count,
            "dokan_rounds_today": dokan_rounds_today,
            "dokan_hit_count_today": dokan_hit_today,
            "dokan_miss_count_today": dokan_miss_today,
            "dokan_handoff_count_today": dokan_handoff_today,
            "force_close_hit_rate_today": (
                round(dokan_hit_today * 100.0 / fc_today, 1) if fc_today > 0 else None
            ),
            "total_bounty_wan_today": total_bounty_wan_today,
            "total_medals_today": total_medals_today,
            "total_gold_today": total_gold_today,
        },
    }
