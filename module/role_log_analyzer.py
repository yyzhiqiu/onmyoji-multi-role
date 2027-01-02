"""多日全量日志、调度事件与诊断截图隐私脱敏审计分析器（R2 / R6）。

支持分析最近 N 天（默认 7 天）的：
- ``log/YYYY-MM-DD_<pid>.txt`` 运行日志
- SQLite ``schedule_events`` 与 ``history`` 表
- ``diagnostics/`` 排障截图体积与分布

所有输出均严格执行 R6 隐私脱敏：自动擦除邮箱、手机号、IPv4/IPv6、凭据 Token，
并将真实角色 PID 与名称映射为匿名标签（``role_A``, ``role_B``, ...）。
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
import ipaddress
import json
import math
from pathlib import Path
import re
import time
from typing import Any

from module.role_clock import TZ, now_shanghai, to_shanghai

_PID_RE = re.compile(r"\br[0-9a-f]{24}\b")
_LOG_FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_([A-Za-z0-9_-]+)\.txt$")
_LOG_LINE_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_DIAG_FILE_RE = re.compile(r"^([A-Za-z0-9_-]+)-([A-Za-z0-9_]+)\.(jpg|png)$")

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b")
_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Fa-f:.])(?:"
    r"\[([0-9A-Fa-f:.]{2,45}(?:%[A-Za-z0-9_.-]+)?)\](?::\d{1,5})?"
    r"|([0-9A-Fa-f:]{2,39}(?:\.\d{1,3}){0,3}(?:%[A-Za-z0-9_.-]+)?)"
    r")(?![0-9A-Fa-f:.])"
)
_TOKEN_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"(?:\"?authorization\"?\s*[:=]\s*\"?)?\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}\"?"
    r"|"
    r"(?:['\"])?\b(?:token|secret|password|passwd|pwd|smtp_pass|api_key|apikey|access_key|secret_key|auth_code|authorization)\b(?:['\"])?"
    r"\s*[:=]\s*"
    r"(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;}\"']+)"
    r")"
)


def _replace_ipv6(match: re.Match[str]) -> str:
    raw = match.group(1) or match.group(2) or ""
    if ":" not in raw:
        return match.group(0)
    host = raw.split("%", 1)[0]
    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return match.group(0)
    return "<IPv6>"
_ROLE_TASK_LINE_RE = re.compile(
    r"角色任务\s*\|\s*([^|]+?)\s*\|\s*([A-Za-z0-9_]+)\s*\|\s*(.+)$"
)
_ROLE_LINE_2_RE = re.compile(
    r"角色任务\s*\|\s*(.+?)\s*\|\s*(核对角色|结束)\s*$"
)
_START_TASK_RE = re.compile(r"身份核对成功，开始\s+([A-Za-z0-9_]+)")
_RSS_RE = re.compile(r"(?i)\brss(?:_mb)?\s*[:=]\s*(\d+(?:\.\d+)?)\s*(?:mb|m)?")
_DEFER_RE = re.compile(r"已延后\s*\d+\s*分钟重试")

_OCR_DRIFT_MARKERS = (
    "未稳定",
    "未读清",
    "预览不符",
    "身份核对未通过",
    "身份二次核对不一致",
    "核对身份异常",
    "身份核验失败",
    "OCR failed",
    "OCR error",
    "未能识别",
    "未识别到",
    "二次选角页未唯一找到",
)

_RETRY_MARKERS = (
    ("RotationRetryPending", "切号重试"),
    ("切号核验异常", "切号重试"),
    ("DialogInWay", "弹窗阻塞重试"),
    ("Too many click", "连点保护"),
    ("GameTooManyClickError", "连点保护"),
    ("已延后", "导航软延后"),
    ("已跳过", "任务跳过"),
    ("角色任务停止", "任务停止"),
    ("等待游戏画面变化超时", "等待超时"),
)


def _index_to_alpha_label(idx: int) -> str:
    """0 -> role_A, 25 -> role_Z, 26 -> role_AA."""
    letters: list[str] = []
    n = idx
    while True:
        letters.append(chr(ord("A") + (n % 26)))
        n = n // 26 - 1
        if n < 0:
            break
    return "role_" + "".join(reversed(letters))


class RoleAnonymizer:
    """将真实角色 PID、账号标识与名称稳定映射为匿名标签 role_A/role_B/..."""

    def __init__(self) -> None:
        self._pid_map: dict[str, str] = {}
        self._sensitive_literals: dict[str, str] = {}

    def register_pid(self, pid: str) -> str:
        raw = str(pid or "").strip()
        if not raw:
            return "role_unknown"
        if raw.startswith("role_") and len(raw) <= 12:
            return raw
        if raw not in self._pid_map:
            self._pid_map[raw] = _index_to_alpha_label(len(self._pid_map))
        return self._pid_map[raw]

    def register_literal(self, literal: str, alias: str = "<ROLE>") -> None:
        val = str(literal or "").strip()
        if len(val) >= 2:
            self._sensitive_literals[val] = alias

    @property
    def labels(self) -> list[str]:
        return list(self._pid_map.values())

    def sanitize(self, text: str | None) -> str:
        if not text:
            return ""
        out = str(text)
        out = _TOKEN_RE.sub("<SECRET>", out)
        out = _EMAIL_RE.sub("<EMAIL>", out)
        out = _PHONE_RE.sub("<PHONE>", out)
        out = _IPV6_CANDIDATE_RE.sub(_replace_ipv6, out)
        out = _IPV4_RE.sub("<IP>", out)
        out = _PID_RE.sub(lambda m: self.register_pid(m.group(0)), out)
        for pid, label in sorted(self._pid_map.items(), key=lambda kv: -len(kv[0])):
            if pid in out:
                out = out.replace(pid, label)
        for lit, alias in sorted(self._sensitive_literals.items(), key=lambda kv: -len(kv[0])):
            if lit in out:
                out = out.replace(lit, alias)
        # 脱敏日志中的 "区服 · 角色名" 片段
        out = re.sub(
            r"(角色任务\s*\|\s*)([^|\n]+?)(\s*\|\s*[A-Za-z0-9_]+\s*\|)",
            lambda m: f"{m.group(1)}<ROLE>{m.group(3)}",
            out,
        )
        return out


def sanitize_text(text: str | None, *, anonymizer: RoleAnonymizer | None = None) -> str:
    anon = anonymizer or RoleAnonymizer()
    return anon.sanitize(text)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(float(sorted_vals[0]), 2)
    pos = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(float(sorted_vals[lo]), 2)
    frac = pos - lo
    val = sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac
    return round(float(val), 2)


def _summarize_latencies(samples: list[float]) -> dict[str, Any]:
    if not samples:
        return {"count": 0, "avg_sec": 0.0, "p50_sec": 0.0, "p95_sec": 0.0, "max_sec": 0.0}
    ordered = sorted(float(v) for v in samples)
    return {
        "count": len(ordered),
        "avg_sec": round(sum(ordered) / len(ordered), 2),
        "p50_sec": _percentile(ordered, 50),
        "p95_sec": _percentile(ordered, 95),
        "max_sec": round(ordered[-1], 2),
    }


def _parse_log_ts(line: str) -> int | None:
    m = _LOG_LINE_TS_RE.match(line)
    if not m:
        return None
    try:
        dt = to_shanghai(datetime.fromisoformat(m.group(1)))
        return int(dt.timestamp())
    except ValueError:
        return None


def analyze_logs(
    *,
    log_dir: str | Path | None = None,
    rotation_dir: str | Path | None = None,
    db: Any = None,
    days: int = 7,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """扫描最近 ``days`` 天的运行日志、数据库事件与诊断截图，产出全脱敏体检报告。"""
    window_days = max(1, int(days))
    cur_dt = (
        datetime.fromtimestamp(float(now_ts), TZ)
        if now_ts is not None
        else now_shanghai()
    )
    cur_epoch = int(cur_dt.timestamp())
    cutoff_epoch = cur_epoch - window_days * 86400
    cutoff_date = (cur_dt - timedelta(days=window_days)).date()

    anon = RoleAnonymizer()
    log_base = Path(log_dir) if log_dir is not None else Path("log")

    rot_base: Path | None = None
    if rotation_dir is not None:
        rot_base = Path(rotation_dir)
    else:
        try:
            from module.role_store import D as store_dir
            rot_base = Path(store_dir)
        except Exception:
            rot_base = Path("config") / "rotation"

    # 若提供 db，先注册已知角色名以便在日志行中自动掩码
    if db is not None:
        try:
            for row in db.execute("SELECT id, account, zone FROM workspace").fetchall():
                pid_val = row[0] if isinstance(row, (tuple, list)) else row["id"]
                acct_val = row[1] if isinstance(row, (tuple, list)) else row["account"]
                zone_val = row[2] if isinstance(row, (tuple, list)) else row["zone"]
                label = anon.register_pid(str(pid_val))
                anon.register_literal(str(acct_val), "<ACCOUNT>")
                anon.register_literal(str(zone_val), "<ZONE>")
                anon.register_literal(f"{zone_val} · ", f"{label} · ")
        except Exception:
            pass
        try:
            for row in db.execute("SELECT name FROM role WHERE name IS NOT NULL").fetchall():
                name_val = row[0] if isinstance(row, (tuple, list)) else row["name"]
                anon.register_literal(str(name_val), "<ROLE>")
        except Exception:
            pass

    all_switches: list[dict[str, Any]] = []
    retry_counter: Counter[tuple[str, str, str]] = Counter()
    ocr_counter: Counter[str] = Counter()
    ocr_samples: list[dict[str, str]] = []
    idle_counts = Counter()
    rss_values: list[float] = []
    oom_events: list[dict[str, Any]] = []

    scanned_log_files = 0
    scanned_log_lines = 0

    if log_base.is_dir():
        for entry in sorted(log_base.glob("*.txt")):
            m = _LOG_FILENAME_RE.match(entry.name)
            if not m:
                continue
            try:
                file_date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            except ValueError:
                continue
            if file_date < cutoff_date:
                continue
            raw_pid = m.group(2)
            role_label = anon.register_pid(raw_pid)
            scanned_log_files += 1

            active_switch_start: dict[str, Any] | None = None
            try:
                text = entry.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                scanned_log_lines += 1
                ts = _parse_log_ts(line)
                if ts is not None and ts < cutoff_epoch:
                    continue

                # 1. 切号阶段跟踪
                if "角色任务" in line:
                    m_task = _ROLE_TASK_LINE_RE.search(line)
                    if m_task:
                        raw_role_disp, cmd, tail = m_task.groups()
                        anon.register_literal(raw_role_disp.strip(), role_label)
                        if "核对角色" in tail and ts is not None:
                            active_switch_start = {
                                "ts": ts,
                                "task": cmd,
                                "fast_relay": False,
                            }
                        elif "直接复用已核实身份" in tail or "同角色 10 分钟内连续任务且已在庭院" in tail:
                            if active_switch_start is not None:
                                active_switch_start["fast_relay"] = True
                        elif "角色任务停止" in line:
                            reason_part = line.split("角色任务停止", 1)[-1].lstrip(" |")
                            retry_counter[(cmd, "任务停止", anon.sanitize(reason_part)[:100])] += 1
                            active_switch_start = None
                    elif "同角色 10 分钟内连续任务且已在庭院" in line or "直接复用已核实身份" in line:
                        if active_switch_start is not None:
                            active_switch_start["fast_relay"] = True

                m_start = _START_TASK_RE.search(line)
                if m_start and ts is not None:
                    cmd = m_start.group(1)
                    if active_switch_start is not None:
                        dur = ts - int(active_switch_start["ts"])
                        if 0 <= dur <= 900:
                            is_fast = bool(active_switch_start["fast_relay"] or dur <= 15)
                            all_switches.append({
                                "role": role_label,
                                "task": cmd,
                                "ts": int(active_switch_start["ts"]),
                                "sec": float(dur),
                                "fast_relay": is_fast,
                            })
                        active_switch_start = None

                # 2. 重试热点提取
                matched_retry = False
                for marker, phase_lbl in _RETRY_MARKERS:
                    if marker in line:
                        task_guess = active_switch_start["task"] if active_switch_start else "Unknown"
                        if " | " in line:
                            m_cmd = re.search(r"\b(KekkaiUtilize|KekkaiActivation|AreaBoss|DemonEncounter|Delegation|Hunt|Dokan|RichMan|WeeklyTrifles|Secret|TrueOrochi|GuildBanquet)\b", line)
                            if m_cmd:
                                task_guess = m_cmd.group(1)
                        reason_clean = anon.sanitize(line.split("|")[-1].strip())[:100]
                        retry_counter[(task_guess, phase_lbl, reason_clean)] += 1
                        matched_retry = True
                        break
                if not matched_retry and _DEFER_RE.search(line):
                    retry_counter[("Unknown", "导航软延后", anon.sanitize(line.split("|")[-1].strip())[:100])] += 1

                # 3. OCR 漂移/未读清检测（跳过正常「身份核对成功」日志）
                if "身份核对成功" not in line:
                    for marker in _OCR_DRIFT_MARKERS:
                        if marker in line:
                            ocr_counter[marker] += 1
                            if len(ocr_samples) < 20:
                                ocr_samples.append({
                                    "role": role_label,
                                    "marker": marker,
                                    "detail": anon.sanitize(line)[:140],
                                })
                            break

                # 4. 空闲与等待开销
                if "空闲退出" in line:
                    idle_counts["idle_exit"] += 1
                if "窗口预检" in line:
                    idle_counts["window_precheck"] += 1
                if "同号顺带等待" in line:
                    idle_counts["same_role_wait"] += 1
                if "福利寮道馆优先让路" in line:
                    idle_counts["dokan_hold"] += 1
                if "模拟器交接等待" in line or "等待游戏服务" in line:
                    idle_counts["handoff_wait"] += 1

                # 5. 内存 / OOM 信号
                m_rss = _RSS_RE.search(line)
                if m_rss:
                    try:
                        rss_values.append(float(m_rss.group(1)))
                    except ValueError:
                        pass
                if "oom_kill" in line.lower() or "内存不足" in line:
                    oom_events.append({
                        "role": role_label,
                        "source": "log",
                        "detail": anon.sanitize(line)[:140],
                    })

    # 6. 结合 SQLite schedule_events 与 history 补充分析（避免重复计数同一次切号）
    db_event_count = 0
    if db is not None:
        try:
            ev_rows = db.execute(
                """SELECT at, pid, task, phase, level, detail
                   FROM schedule_events
                   WHERE at >= ?
                   ORDER BY id ASC""",
                (cutoff_epoch,),
            ).fetchall()
            db_event_count = len(ev_rows)
            seen_switch_keys = {
                (item["role"], item["task"], item["ts"] // 10) for item in all_switches
            }
            pending_prep: dict[tuple[str, str], int] = {}
            for row in ev_rows:
                ev_at = int(row[0] if isinstance(row, (tuple, list)) else row["at"])
                ev_pid = str(row[1] if isinstance(row, (tuple, list)) else row["pid"])
                ev_task = str(row[2] if isinstance(row, (tuple, list)) else row["task"])
                ev_phase = str(row[3] if isinstance(row, (tuple, list)) else row["phase"])
                ev_level = str(row[4] if isinstance(row, (tuple, list)) else row["level"])
                ev_detail = str(row[5] if isinstance(row, (tuple, list)) else row["detail"])

                role_label = anon.register_pid(ev_pid)
                if ev_task == "空闲退出" or ev_phase == "空闲退出":
                    idle_counts["idle_exit"] += 1
                    continue
                if ev_phase == "窗口预检":
                    idle_counts["window_precheck"] += 1
                    continue

                if ev_phase in ("准备", "切号"):
                    pending_prep[(role_label, ev_task)] = ev_at
                elif ev_phase == "执行任务":
                    start_at = pending_prep.pop((role_label, ev_task), None)
                    if start_at is not None:
                        dur = ev_at - start_at
                        dedup_key = (role_label, ev_task, start_at // 10)
                        if 0 <= dur <= 900 and dedup_key not in seen_switch_keys:
                            seen_switch_keys.add(dedup_key)
                            all_switches.append({
                                "role": role_label,
                                "task": ev_task,
                                "ts": start_at,
                                "sec": float(dur),
                                "fast_relay": dur <= 15,
                            })

                if ev_phase in ("切号重试", "等待重试", "排队重试", "等待模拟器", "等待游戏服务") or ev_level == "异常":
                    if ev_phase in ("等待模拟器", "等待游戏服务"):
                        idle_counts["handoff_wait"] += 1
                    retry_counter[(ev_task, ev_phase, anon.sanitize(ev_detail)[:100])] += 1

                for marker in _OCR_DRIFT_MARKERS:
                    if marker in ev_detail:
                        ocr_counter[marker] += 1
                        if len(ocr_samples) < 20:
                            ocr_samples.append({
                                "role": role_label,
                                "marker": marker,
                                "detail": anon.sanitize(ev_detail)[:140],
                            })
                        break

                if "oom_kill" in ev_detail.lower() or "内存不足" in ev_detail:
                    oom_events.append({
                        "role": role_label,
                        "source": "db",
                        "detail": anon.sanitize(ev_detail)[:140],
                    })
        except Exception:
            pass

    # 7. 扫描 diagnostics/ 截图体积
    diag_count = 0
    diag_bytes = 0
    diag_by_role: Counter[str] = Counter()
    if rot_base is not None:
        diag_dir = rot_base / "diagnostics"
        if diag_dir.is_dir():
            for pat in ("*.jpg", "*.png"):
                for entry in sorted(diag_dir.glob(pat)):
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    if not entry.is_file():
                        continue
                    diag_count += 1
                    diag_bytes += int(st.st_size)
                    m_diag = _DIAG_FILE_RE.match(entry.name)
                    if m_diag:
                        r_lbl = anon.register_pid(m_diag.group(1))
                        diag_by_role[r_lbl] += 1

    # 汇总切号耗时统计
    all_secs = [s["sec"] for s in all_switches]
    fast_secs = [s["sec"] for s in all_switches if s["fast_relay"]]
    full_secs = [s["sec"] for s in all_switches if not s["fast_relay"]]

    hotspots = [
        {"task": task, "phase": phase, "reason": rsn, "count": cnt}
        for (task, phase, rsn), cnt in retry_counter.most_common(12)
    ]

    recommendations: list[str] = []
    if full_secs and max(full_secs) > 90:
        recommendations.append("切号耗时峰值超过 90s，建议减少手写固定 sleep 并缩短交接二次截屏/OCR 重试间隔")
    if idle_counts["handoff_wait"] > 0:
        recommendations.append("存在交接等待事件，建议复用 initial_page_with_frame() 首帧避免重复截屏与 OCR")
    if sum(ocr_counter.values()) > 0:
        recommendations.append("存在 OCR 漂移/未读清记录，建议维持双帧稳定性校验同时对已知干净页面跳过全图 OCR")
    if diag_bytes > 5 * 1024 * 1024 or oom_events:
        recommendations.append("关注容器 RSS 内存与诊断图累积，建议在任务结束与空闲等待前触发 gc.collect() 并保持 30 天清理")
    if not recommendations:
        recommendations.append("当前样本窗口运行平稳，保持 mtime 配置缓存与单次 SQLite 状态查询即可")

    return {
        "window_days": window_days,
        "generated_at": cur_dt.strftime("%Y-%m-%d %H:%M:%S %z"),
        "privacy_masked": True,
        "sources": {
            "log_files": scanned_log_files,
            "log_lines": scanned_log_lines,
            "db_events": db_event_count,
            "diag_files": diag_count,
        },
        "roles": anon.labels,
        "switching": {
            "overall": _summarize_latencies(all_secs),
            "fast_relay": _summarize_latencies(fast_secs),
            "full_switch": _summarize_latencies(full_secs),
        },
        "retry_hotspots": hotspots,
        "ocr_drift": {
            "total": sum(ocr_counter.values()),
            "by_marker": dict(ocr_counter.most_common()),
            "samples": ocr_samples[:10],
        },
        "idle_wait_overhead": {
            "idle_exit_count": idle_counts["idle_exit"],
            "window_precheck_count": idle_counts["window_precheck"],
            "same_role_wait_count": idle_counts["same_role_wait"],
            "dokan_hold_count": idle_counts["dokan_hold"],
            "handoff_wait_count": idle_counts["handoff_wait"],
        },
        "memory_oom": {
            "oom_count": len(oom_events),
            "oom_events": oom_events[:10],
            "rss_samples": len(rss_values),
            "peak_rss_mb": round(max(rss_values), 1) if rss_values else 0.0,
            "avg_rss_mb": round(sum(rss_values) / len(rss_values), 1) if rss_values else 0.0,
            "diag_count": diag_count,
            "diag_kb": int(round(diag_bytes / 1024.0)),
            "diag_by_role": dict(diag_by_role),
        },
        "recommendations": recommendations,
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    """将脱敏审计报告字典渲染为 Markdown 摘要。"""
    sw = report.get("switching", {})
    ov = sw.get("overall", {})
    fast = sw.get("fast_relay", {})
    full = sw.get("full_switch", {})
    idle = report.get("idle_wait_overhead", {})
    mem = report.get("memory_oom", {})
    ocr = report.get("ocr_drift", {})
    src = report.get("sources", {})

    lines = [
        f"# 近 {report.get('window_days', 7)} 天调度日志与诊断体检摘要（已脱敏）",
        "",
        f"- 生成时间：`{report.get('generated_at', '')}`",
        f"- 覆盖角色数：`{len(report.get('roles', []))}`（{', '.join(report.get('roles', [])) or '无'}）",
        f"- 数据源：日志文件 `{src.get('log_files', 0)}` 个（`{src.get('log_lines', 0)}` 行）、调度事件 `{src.get('db_events', 0)}` 条、诊断截图 `{src.get('diag_files', 0)}` 张",
        "",
        "## 1. 切号耗时分布",
        f"- 总体（{ov.get('count', 0)} 次）：avg `{ov.get('avg_sec', 0)}s`，p50 `{ov.get('p50_sec', 0)}s`，p95 `{ov.get('p95_sec', 0)}s`，max `{ov.get('max_sec', 0)}s`",
        f"- 庭院快速接力（{fast.get('count', 0)} 次）：avg `{fast.get('avg_sec', 0)}s`，p95 `{fast.get('p95_sec', 0)}s`",
        f"- 完整切号登录（{full.get('count', 0)} 次）：avg `{full.get('avg_sec', 0)}s`，p50 `{full.get('p50_sec', 0)}s`，p95 `{full.get('p95_sec', 0)}s`，max `{full.get('max_sec', 0)}s`",
        "",
        "## 2. 重试与异常热点（Top）",
    ]
    hotspots = report.get("retry_hotspots") or []
    if hotspots:
        for h in hotspots[:8]:
            lines.append(f"- `{h['task']}` / `{h['phase']}` × `{h['count']}`：{h['reason']}")
    else:
        lines.append("- 无显著重试热点")

    lines.extend([
        "",
        "## 3. OCR 漂移与识别重试",
        f"- 总命中次数：`{ocr.get('total', 0)}`",
    ])
    for marker, cnt in (ocr.get("by_marker") or {}).items():
        lines.append(f"- `{marker}`：`{cnt}` 次")

    lines.extend([
        "",
        "## 4. 空闲与等待开销",
        f"- 空闲退出：`{idle.get('idle_exit_count', 0)}` 次，窗口预检免切号：`{idle.get('window_precheck_count', 0)}` 次",
        f"- 同号顺带等待：`{idle.get('same_role_wait_count', 0)}` 次，道馆让路：`{idle.get('dokan_hold_count', 0)}` 次，交接等待：`{idle.get('handoff_wait_count', 0)}` 次",
        "",
        "## 5. 内存与诊断图占用",
        f"- OOM 事件：`{mem.get('oom_count', 0)}` 次，RSS 峰值 `{mem.get('peak_rss_mb', 0)} MB`（均值 `{mem.get('avg_rss_mb', 0)} MB`）",
        f"- 诊断截图：`{mem.get('diag_count', 0)}` 张，占用 `{mem.get('diag_kb', 0)} KB`",
        "",
        "## 6. 优化建议",
    ])
    for rec in report.get("recommendations") or []:
        lines.append(f"- {rec}")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze multi-role scheduler logs & diagnostics safely.")
    parser.add_argument("--log-dir", default="log", help="Path to log directory")
    parser.add_argument("--rotation-dir", default=None, help="Path to rotation directory")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7)")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)

    db_ctx = None
    try:
        from module.role_store import database
        db_ctx = database()
    except Exception:
        db_ctx = None

    if db_ctx is not None:
        with db_ctx as conn:
            report = analyze_logs(
                log_dir=args.log_dir,
                rotation_dir=args.rotation_dir,
                db=conn,
                days=args.days,
            )
    else:
        report = analyze_logs(
            log_dir=args.log_dir,
            rotation_dir=args.rotation_dir,
            db=None,
            days=args.days,
        )

    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_markdown_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
