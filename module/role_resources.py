"""Pure-Python daily resource snapshot parser, SQLite storage, and trend aggregator.

Tracks 4 core hoarding metrics per role per Asia/Shanghai calendar day:
- ``jade`` (勾玉, exact integer from top-bar tooltip)
- ``ap`` (体力, exact integer from top-bar tooltip)
- ``blue_tickets`` (蓝票 / 神秘的符咒, exact integer from bag detail panel)
- ``gold`` (金币, integer parsed from top-bar display such as ``5213万`` or ``1.25亿``)

Kept 100% free of ``cv2`` / ``numpy`` imports so pure-Python CI suites run directly.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any, Iterable, Sequence

from module.ocr.vision_ocr import OcrToken, normalize_ocr_text
from module.role_clock import now_naive_shanghai, now_shanghai, to_shanghai
from module.role_store import database

RESOURCE_METRICS = ("jade", "ap", "blue_tickets", "gold")
MAX_DAILY_ATTEMPTS = 2

_RESOURCE_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS resource_snapshots(
    date TEXT NOT NULL,
    pid TEXT NOT NULL,
    jade INTEGER,
    ap INTEGER,
    blue_tickets INTEGER,
    gold INTEGER,
    captured_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'bag',
    PRIMARY KEY(date, pid)
);
CREATE INDEX IF NOT EXISTS resource_snapshots_pid_date
    ON resource_snapshots(pid, date DESC);
"""

_AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([万亿])?")
_OWNED_RE = re.compile(r"(?:已拥有|拥有|持有)\s*[:：]?\s*([0-9oOlI.,，]+\s*[万亿]?)")
_HELD_RE = re.compile(r"(?:持有|拥有)\s*[:：]?\s*([0-9oOlI.,，]+\s*[万亿]?)")
_PURE_NUM_RE = re.compile(r"^[0-9oOlI.,，]+\s*[万亿]?[+＋]?$")


def _clean_ocr_digits(raw: str) -> str:
    s = normalize_ocr_text(raw)
    if not s:
        return ""
    s = s.replace(",", "").replace("，", "").replace("．", ".").replace("。", ".")
    s = s.rstrip("+＋")
    # Common OCR letter-to-digit slips inside numeric strings
    s = re.sub(r"(?<=\d)[oO]|[oO](?=\d)", "0", s)
    s = re.sub(r"(?<=\d)[lI]|[lI](?=\d)", "1", s)
    return s


def parse_resource_amount(text: object) -> int | None:
    """Parse exact integer or Chinese scaled amount (``5213万``, ``1.25亿``, ``20367``)."""
    cleaned = _clean_ocr_digits(str(text or ""))
    if not cleaned:
        return None
    m = _AMOUNT_RE.search(cleaned)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    if num < 0:
        return None
    unit = m.group(2)
    if unit == "亿":
        num *= 100_000_000.0
    elif unit == "万":
        num *= 10_000.0
    val = int(round(num))
    # Reject absurd OCR hallucinations (> 1000亿)
    if val > 100_000_000_000:
        return None
    return val


def _coerce_tokens(tokens: Iterable[Any] | None) -> list[OcrToken]:
    out: list[OcrToken] = []
    for item in tokens or ():
        if isinstance(item, OcrToken):
            out.append(item)
            continue
        if isinstance(item, dict):
            text = normalize_ocr_text(item.get("text", ""))
            if not text:
                continue
            cx = float(item.get("cx", 0.0))
            cy = float(item.get("cy", 0.0))
            left = float(item.get("left", cx))
            top = float(item.get("top", cy))
            right = float(item.get("right", cx))
            bottom = float(item.get("bottom", cy))
            score = float(item.get("score", 1.0))
            out.append(OcrToken(text=text, score=score, cx=cx, cy=cy, left=left, top=top, right=right, bottom=bottom))
    return out


_BAG_SIDEBAR_MARKERS = ("最近", "限时", "兑换", "资源", "综合", "搜索全部")


def is_bag_page(tokens: Iterable[Any], *, frame_w: int = 1280, frame_h: int = 720) -> bool:
    """Return True when OCR identifies 纳物库 (top-left header OR crisp left-sidebar tabs)."""
    sidebar_hits: set[str] = set()
    for tok in _coerce_tokens(tokens):
        if tok.cx <= frame_w * 0.35 and tok.cy <= frame_h * 0.14:
            if "纳物库" in tok.text or "纳物" in tok.text or "物库" in tok.text:
                return True
        if tok.cx <= frame_w * 0.35 and tok.cy >= frame_h * 0.12:
            for kw in _BAG_SIDEBAR_MARKERS:
                if kw in tok.text:
                    sidebar_hits.add(kw)
    return len(sidebar_hits) >= 2


def find_bag_entry_point(
    tokens: Iterable[Any],
    *,
    frame_w: int = 1280,
    frame_h: int = 720,
) -> tuple[int, int] | None:
    """Locate ``纳物库`` button center from courtyard OCR tokens."""
    for tok in _coerce_tokens(tokens):
        if "纳物库" in tok.text or tok.text == "纳物":
            # Label text sits slightly below the icon; click slightly above label center.
            click_x = int(round(max(20, min(frame_w - 20, tok.cx))))
            click_y = int(round(max(20, min(frame_h - 20, tok.cy - 20))))
            return (click_x, click_y)
    return None


def parse_top_bar_currencies(
    tokens: Iterable[Any],
    *,
    frame_w: int = 1280,
    frame_h: int = 720,
) -> dict[str, dict[str, Any]]:
    """Extract top-bar currency values & click targets left-to-right: gold, ap, jade, sjade.

    Strictly filters to the upper bar (``cy <= 0.10 * H`` and ``cx >= 0.30 * W``) so
    world-chat announcements right below the top bar never pollute parsed values.
    """
    candidates: list[tuple[float, int, OcrToken]] = []
    for tok in _coerce_tokens(tokens):
        if tok.cy > frame_h * 0.102 or tok.cx < frame_w * 0.30:
            continue
        cleaned = _clean_ocr_digits(tok.text)
        if not cleaned or not _PURE_NUM_RE.fullmatch(cleaned):
            continue
        val = parse_resource_amount(cleaned)
        if val is None:
            continue
        candidates.append((tok.cx, val, tok))

    candidates.sort(key=lambda item: item[0])

    # Merge stray tiny split fragments? Top-bar numbers are well-separated (> 80px apart).
    deduped: list[tuple[float, int, OcrToken]] = []
    for cx, val, tok in candidates:
        if deduped and abs(cx - deduped[-1][0]) < frame_w * 0.045:
            # Prefer higher-magnitude/longer token in same slot
            if len(tok.text) > len(deduped[-1][2].text):
                deduped[-1] = (cx, val, tok)
            continue
        deduped.append((cx, val, tok))

    # Map detected slots into gold / ap / jade / sjade by relative X bands if != 4,
    # or exact left-to-right order when all 4 top-bar currencies are present.
    names = ("gold", "ap", "jade", "sjade")
    result: dict[str, dict[str, Any]] = {}
    if len(deduped) == 4:
        for slot_name, (_, val, tok) in zip(names, deduped):
            # Icon sits immediately left of the currency number; clicking the icon
            # (or left side of the slot) opens the resource tooltip reliably.
            icon_x = int(round(max(frame_w * 0.30, tok.left - frame_w * 0.028)))
            icon_y = int(round(tok.cy))
            result[slot_name] = {
                "value": val,
                "text": tok.text,
                "cx": int(round(tok.cx)),
                "cy": icon_y,
                "icon_x": icon_x,
                "icon_y": icon_y,
            }
        return result

    # Fallback: assign by approximate horizontal position bands of the 4 top-bar slots.
    # Calibrated against both 16:9 (1280x720) and wider ratios.
    bands = (
        ("gold", 0.34, 0.56),
        ("ap", 0.56, 0.71),
        ("jade", 0.71, 0.85),
        ("sjade", 0.85, 0.99),
    )
    for cx, val, tok in deduped:
        xr = cx / float(frame_w)
        for slot_name, lo, hi in bands:
            if lo <= xr < hi and slot_name not in result:
                icon_x = int(round(max(frame_w * 0.30, tok.left - frame_w * 0.028)))
                icon_y = int(round(tok.cy))
                result[slot_name] = {
                    "value": val,
                    "text": tok.text,
                    "cx": int(round(tok.cx)),
                    "cy": icon_y,
                    "icon_x": icon_x,
                    "icon_y": icon_y,
                }
                break
    return result


def parse_owned_popup(
    tokens: Iterable[Any],
    expected_kind: str,
    *,
    frame_w: int = 1280,
    frame_h: int = 720,
) -> int | None:
    """Parse exact owned quantity from the 体力 or 勾玉 top-bar tooltip popup.

    Verifies the popup title matches ``expected_kind`` (``'ap'`` -> ``体力``,
    ``'jade'`` -> ``勾玉``) so we never accept an unrelated panel or stale popup.
    """
    title_kw = "体力" if expected_kind == "ap" else "勾玉" if expected_kind == "jade" else ""
    if not title_kw:
        return None

    toks = _coerce_tokens(tokens)
    # Popup sits in the upper-middle/right region (y between 10% and 55% of frame)
    popup_toks = [
        t for t in toks
        if frame_h * 0.10 <= t.cy <= frame_h * 0.58 and frame_w * 0.28 <= t.cx <= frame_w * 0.92
    ]
    if not popup_toks:
        return None

    # Locate the popup title token (exact or short title like "体力" / "勾玉")
    title_tok = None
    for t in sorted(popup_toks, key=lambda x: x.cy):
        if t.text == title_kw or (title_kw in t.text and len(t.text) <= 4 and "获取" not in t.text and "消耗" not in t.text and "兑换" not in t.text):
            title_tok = t
            break
    if title_tok is None:
        return None

    # Narrow to tokens inside the same popup header card below the title
    near_toks = [
        t for t in popup_toks
        if (title_tok.left - frame_w * 0.06) <= t.cx <= (title_tok.left + frame_w * 0.24)
        and (title_tok.top - frame_h * 0.02) <= t.cy <= (title_tok.bottom + frame_h * 0.14)
    ]

    # 1. Direct "已拥有:20367" token
    for t in sorted(near_toks, key=lambda x: (x.cy, x.cx)):
        m = _OWNED_RE.search(t.text)
        if m:
            val = parse_resource_amount(m.group(1))
            if val is not None:
                return val

    # 2. Split tokens: "已拥有:" on the left and "20367" on the right on the same row
    label_tok = next((t for t in near_toks if "已拥有" in t.text or "拥有" in t.text), None)
    if label_tok is not None:
        same_row_nums = [
            t for t in near_toks
            if t is not label_tok
            and t.cx >= label_tok.left
            and abs(t.cy - label_tok.cy) <= frame_h * 0.045
        ]
        for t in sorted(same_row_nums, key=lambda x: x.cx):
            val = parse_resource_amount(t.text)
            if val is not None:
                return val

    return None


def parse_amulet_panel(
    tokens: Iterable[Any],
    *,
    frame_w: int = 1280,
    frame_h: int = 720,
) -> int | None:
    """Parse exact 蓝票 (神秘的符咒) count from the right-hand detail pane of 纳物库."""
    toks = _coerce_tokens(tokens)
    right_toks = [
        t for t in toks
        if t.cx >= frame_w * 0.58 and frame_h * 0.10 <= t.cy <= frame_h * 0.55
    ]
    if not right_toks:
        return None

    title_tok = None
    for t in sorted(right_toks, key=lambda x: x.cy):
        if "神秘" in t.text and "符" in t.text and "现世" not in t.text and "破碎" not in t.text:
            title_tok = t
            break
    if title_tok is None:
        return None

    near_toks = [
        t for t in right_toks
        if (title_tok.top - frame_h * 0.02) <= t.cy <= (title_tok.bottom + frame_h * 0.14)
    ]

    for t in sorted(near_toks, key=lambda x: (x.cy, x.cx)):
        m = _HELD_RE.search(t.text)
        if m:
            val = parse_resource_amount(m.group(1))
            if val is not None:
                return val

    label_tok = next((t for t in near_toks if "持有" in t.text or "拥有" in t.text), None)
    if label_tok is not None:
        for t in sorted(near_toks, key=lambda x: x.cx):
            if t is label_tok:
                continue
            if t.cx >= label_tok.left and abs(t.cy - label_tok.cy) <= frame_h * 0.045:
                val = parse_resource_amount(t.text)
                if val is not None:
                    return val

    return None


def ensure_resource_schema(db) -> None:
    """Idempotently create ``resource_snapshots`` table and index on an existing connection."""
    db.executescript(_RESOURCE_SCHEMA_DDL)


def _today_str(now_dt: datetime | None = None) -> str:
    sh = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    return sh.strftime("%Y-%m-%d")


def has_captured_today(pid: str, *, date_str: str = "", now_dt: datetime | None = None) -> bool:
    clean_pid = str(pid or "").strip()
    if not clean_pid:
        return False
    day = str(date_str or "").strip() or _today_str(now_dt)
    with database() as db:
        ensure_resource_schema(db)
        row = db.execute(
            "SELECT 1 FROM resource_snapshots WHERE date=? AND pid=?",
            (day, clean_pid),
        ).fetchone()
        return row is not None


def can_attempt_capture_today(
    pid: str,
    *,
    date_str: str = "",
    max_attempts: int = MAX_DAILY_ATTEMPTS,
    now_dt: datetime | None = None,
) -> bool:
    """Return True if ``pid`` has neither captured today nor exceeded daily retry cap."""
    clean_pid = str(pid or "").strip()
    if not clean_pid:
        return False
    day = str(date_str or "").strip() or _today_str(now_dt)
    meta_key = f"resource_attempt:{day}:{clean_pid}"
    with database() as db:
        ensure_resource_schema(db)
        done = db.execute(
            "SELECT 1 FROM resource_snapshots WHERE date=? AND pid=?",
            (day, clean_pid),
        ).fetchone()
        if done is not None:
            return False
        att = db.execute("SELECT v FROM meta WHERE k=?", (meta_key,)).fetchone()
        try:
            used = int(att[0]) if att and att[0] is not None else 0
        except (TypeError, ValueError):
            used = 0
        return used < max(1, int(max_attempts))


def record_capture_attempt(pid: str, *, date_str: str = "", now_dt: datetime | None = None) -> int:
    clean_pid = str(pid or "").strip()
    if not clean_pid:
        return 0
    day = str(date_str or "").strip() or _today_str(now_dt)
    meta_key = f"resource_attempt:{day}:{clean_pid}"
    with database() as db:
        ensure_resource_schema(db)
        att = db.execute("SELECT v FROM meta WHERE k=?", (meta_key,)).fetchone()
        try:
            used = int(att[0]) if att and att[0] is not None else 0
        except (TypeError, ValueError):
            used = 0
        nxt = used + 1
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (meta_key, str(nxt)))
        return nxt


def _coerce_nonneg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return None
    return iv if iv >= 0 else None


def save_resource_snapshot(
    pid: str,
    *,
    jade: int | None = None,
    ap: int | None = None,
    blue_tickets: int | None = None,
    gold: int | None = None,
    date_str: str = "",
    captured_at: str = "",
    source: str = "bag",
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Persist a daily resource snapshot for ``pid`` (upserts same-day record)."""
    clean_pid = str(pid or "").strip()
    if not clean_pid:
        raise ValueError("pid is required")
    sh = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    day = str(date_str or "").strip() or sh.strftime("%Y-%m-%d")
    ts_str = str(captured_at or "").strip() or sh.strftime("%Y-%m-%d %H:%M:%S")
    vals = {
        "jade": _coerce_nonneg_int(jade),
        "ap": _coerce_nonneg_int(ap),
        "blue_tickets": _coerce_nonneg_int(blue_tickets),
        "gold": _coerce_nonneg_int(gold),
    }
    if all(v is None for v in vals.values()):
        raise ValueError("at least one resource value must be provided")

    with database() as db:
        ensure_resource_schema(db)
        # Preserve already-captured non-null values from earlier same-day run if a partial retry occurs
        prev = db.execute(
            "SELECT jade, ap, blue_tickets, gold FROM resource_snapshots WHERE date=? AND pid=?",
            (day, clean_pid),
        ).fetchone()
        if prev is not None:
            for idx, m in enumerate(RESOURCE_METRICS):
                if vals[m] is None and prev[idx] is not None:
                    vals[m] = int(prev[idx])
        db.execute(
            """
            INSERT OR REPLACE INTO resource_snapshots(
                date, pid, jade, ap, blue_tickets, gold, captured_at, source
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                day,
                clean_pid,
                vals["jade"],
                vals["ap"],
                vals["blue_tickets"],
                vals["gold"],
                ts_str,
                str(source or "bag"),
            ),
        )
    return {
        "date": day,
        "pid": clean_pid,
        "captured_at": ts_str,
        "source": str(source or "bag"),
        **vals,
    }


def _resolve_roles(roles: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    rows = roles
    if rows is None:
        try:
            from module import role_profiles as profiles
            rows = profiles.available()
        except Exception:
            rows = []
    out: list[dict[str, str]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        rpid = str(r.get("id") or r.get("pid") or "").strip()
        if not rpid:
            continue
        out.append({
            "id": rpid,
            "name": str(r.get("manual_name") or r.get("name") or rpid[:6]).strip(),
            "zone": str(r.get("zone") or "").strip(),
        })
    return out


def _compute_deltas(series: Sequence[dict[str, Any]]) -> tuple[dict[str, int | None], dict[str, int | None]]:
    """Compute 1-step (latest vs previous point) and full-period (latest vs first point) deltas."""
    delta_1d: dict[str, int | None] = {m: None for m in RESOURCE_METRICS}
    delta_period: dict[str, int | None] = {m: None for m in RESOURCE_METRICS}
    if not series:
        return delta_1d, delta_period

    for m in RESOURCE_METRICS:
        valid = [row[m] for row in series if row.get(m) is not None]
        if len(valid) >= 2:
            delta_1d[m] = int(valid[-1]) - int(valid[-2])
            delta_period[m] = int(valid[-1]) - int(valid[0])
    return delta_1d, delta_period


def load_resource_snapshots(
    *,
    days: int = 30,
    pid: str = "",
    now_dt: datetime | None = None,
) -> list[dict[str, Any]]:
    """Load persisted daily resource snapshots ordered chronologically."""
    clean_pid = str(pid or "").strip()
    cutoff_date: str | None = None
    if days and int(days) > 0:
        sh_date = (to_shanghai(now_dt) if now_dt is not None else now_shanghai()).date()
        cutoff_date = (sh_date - timedelta(days=max(0, int(days) - 1))).strftime("%Y-%m-%d")

    sql = "SELECT date, pid, jade, ap, blue_tickets, gold, captured_at, source FROM resource_snapshots"
    clauses: list[str] = []
    params: list[Any] = []
    if clean_pid:
        clauses.append("pid=?")
        params.append(clean_pid)
    if cutoff_date:
        clauses.append("date>=?")
        params.append(cutoff_date)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY date ASC, pid ASC"

    try:
        with database() as db:
            ensure_resource_schema(db)
            rows = db.execute(sql, params).fetchall()
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    for r in rows:
        out.append({
            "date": str(r[0]),
            "pid": str(r[1]),
            "jade": int(r[2]) if r[2] is not None else None,
            "ap": int(r[3]) if r[3] is not None else None,
            "blue_tickets": int(r[4]) if r[4] is not None else None,
            "gold": int(r[5]) if r[5] is not None else None,
            "captured_at": str(r[6] or ""),
            "source": str(r[7] or "bag"),
        })
    return out


def build_resource_trends(
    *,
    days: int = 30,
    pid: str = "",
    roles: list[dict[str, Any]] | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Build per-role exact series and carry-forward multi-role aggregate series."""
    eff_days = max(1, min(90, int(days or 30)))
    role_dir = _resolve_roles(roles)
    role_map = {r["id"]: r for r in role_dir}

    # Fetch slightly wider history (days + 14) so aggregate carry-forward has baseline
    # values for roles whose previous capture fell just before the window start.
    raw_all = load_resource_snapshots(days=eff_days + 14, pid=pid, now_dt=now_dt)
    sh_date = (to_shanghai(now_dt) if now_dt is not None else now_shanghai()).date()
    cutoff_date = (sh_date - timedelta(days=eff_days - 1)).strftime("%Y-%m-%d")

    for rec in raw_all:
        rpid = rec["pid"]
        if rpid and rpid not in role_map:
            entry = {"id": rpid, "name": rpid[:6], "zone": ""}
            role_map[rpid] = entry
            role_dir.append(entry)

    # Split into window records and baseline records prior to window
    window_recs = [r for r in raw_all if r["date"] >= cutoff_date]
    baseline_by_pid: dict[str, dict[str, Any]] = {}
    for rec in raw_all:
        if rec["date"] < cutoff_date:
            baseline_by_pid[rec["pid"]] = rec

    dates = sorted({r["date"] for r in window_recs})
    recs_by_pid: dict[str, list[dict[str, Any]]] = {}
    recs_by_date_pid: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in window_recs:
        recs_by_pid.setdefault(rec["pid"], []).append(rec)
        recs_by_date_pid[(rec["date"], rec["pid"])] = rec

    by_role: dict[str, dict[str, Any]] = {}
    active_pids = [r["id"] for r in role_dir if (not pid or r["id"] == pid)]
    for rpid in active_pids:
        meta = role_map[rpid]
        series = recs_by_pid.get(rpid, [])
        latest = series[-1] if series else baseline_by_pid.get(rpid)
        delta_1d, delta_period = _compute_deltas(series)
        by_role[rpid] = {
            "pid": rpid,
            "role_name": meta["name"],
            "zone": meta["zone"],
            "latest": latest,
            "delta_1d": delta_1d,
            "delta_period": delta_period,
            "series": series,
        }

    # Build carry-forward aggregate series across all roles in role_dir (or filtered pid)
    agg_series: list[dict[str, Any]] = []
    last_known: dict[str, dict[str, int | None]] = {}
    for rpid in active_pids:
        base = baseline_by_pid.get(rpid)
        if base:
            last_known[rpid] = {m: base.get(m) for m in RESOURCE_METRICS}

    for day in dates:
        captured_today = 0
        for rpid in active_pids:
            hit = recs_by_date_pid.get((day, rpid))
            if hit is not None:
                captured_today += 1
                prev = last_known.get(rpid) or {m: None for m in RESOURCE_METRICS}
                last_known[rpid] = {
                    m: (hit[m] if hit.get(m) is not None else prev.get(m))
                    for m in RESOURCE_METRICS
                }
        row_sums: dict[str, int | None] = {}
        for m in RESOURCE_METRICS:
            vals = [lk[m] for lk in last_known.values() if lk.get(m) is not None]
            row_sums[m] = sum(vals) if vals else None
        agg_series.append({
            "date": day,
            "role_count": len(last_known),
            "captured_roles": captured_today,
            **row_sums,
        })

    agg_latest = agg_series[-1] if agg_series else None
    agg_d1, agg_dp = _compute_deltas(agg_series)

    return {
        "days": eff_days,
        "dates": dates,
        "roles": role_dir,
        "by_role": by_role,
        "aggregate": {
            "latest": agg_latest,
            "delta_1d": agg_d1,
            "delta_period": agg_dp,
            "series": agg_series,
        },
    }


def latest_resources_by_pid(
    pids: Sequence[str],
    *,
    target_date: str = "",
    now_dt: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Return latest snapshot + 1-day delta per pid (for daily digest & emails)."""
    clean_pids = [str(p or "").strip() for p in pids if str(p or "").strip()]
    if not clean_pids:
        return {}
    cutoff = str(target_date or "").strip() or _today_str(now_dt)
    marks = ",".join("?" for _ in clean_pids)
    try:
        with database() as db:
            ensure_resource_schema(db)
            rows = db.execute(
                f"SELECT date, pid, jade, ap, blue_tickets, gold, captured_at "
                f"FROM resource_snapshots WHERE pid IN ({marks}) AND date<=? "
                f"ORDER BY pid ASC, date DESC",
                (*clean_pids, cutoff),
            ).fetchall()
    except Exception:
        return {}

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        rpid = str(r[1])
        bucket = grouped.setdefault(rpid, [])
        if len(bucket) < 2:
            bucket.append({
                "date": str(r[0]),
                "jade": int(r[2]) if r[2] is not None else None,
                "ap": int(r[3]) if r[3] is not None else None,
                "blue_tickets": int(r[4]) if r[4] is not None else None,
                "gold": int(r[5]) if r[5] is not None else None,
                "captured_at": str(r[6] or ""),
            })

    out: dict[str, dict[str, Any]] = {}
    for rpid, pair in grouped.items():
        latest = pair[0]
        prev = pair[1] if len(pair) > 1 else None
        delta_1d: dict[str, int | None] = {}
        for m in RESOURCE_METRICS:
            if prev is not None and latest.get(m) is not None and prev.get(m) is not None:
                delta_1d[m] = int(latest[m]) - int(prev[m])
            else:
                delta_1d[m] = None
        out[rpid] = {
            **latest,
            "is_today": latest["date"] == cutoff,
            "delta_1d": delta_1d,
        }
    return out
