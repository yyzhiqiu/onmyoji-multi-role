"""多角色调度看板。队列由调度进程发布，网页仅查询。"""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
import time

from module import role_profiles as profiles
from module.role_clock import TZ, to_shanghai
from module.role_store import database

LIMIT = 2000
_CONFIG_CACHE_MAX = 256
_HEALTH_CACHE_MAX = 16
_LIVE_TAIL_BYTES = 6144
_LOG_DIR = Path("log")
_ROLE_CONFIG_SNAPSHOT_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}
_NEXT_RUN_CACHE: dict[str, tuple[tuple[int, int], list[tuple[str, str]]]] = {}
_TASK_FLAGS_CACHE: dict[str, tuple[tuple[int, int], dict[str, bool]]] = {}
_MATRIX_ROLE_CACHE: dict[str, tuple[tuple[int, int], dict[str, dict]]] = {}
_HEALTH_7D_CACHE: dict[str, tuple[int, dict]] = {}
_LIVE_STEP_CACHE: dict[str, tuple[tuple[str, int, int, int], dict | None]] = {}


def _stat_stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_mtime_ns, st.st_size)


def _cache_put(cache: dict, key, value, *, limit: int = _CONFIG_CACHE_MAX) -> None:
    if key in cache:
        cache.pop(key, None)
    elif len(cache) >= limit:
        try:
            cache.pop(next(iter(cache)), None)
        except StopIteration:
            pass
    cache[key] = value


def _evict_role_caches(pid: str) -> None:
    _ROLE_CONFIG_SNAPSHOT_CACHE.pop(pid, None)
    _NEXT_RUN_CACHE.pop(pid, None)
    _TASK_FLAGS_CACHE.pop(pid, None)
    _MATRIX_ROLE_CACHE.pop(pid, None)

CORE_MATRIX_TASKS = (
    ("KekkaiUtilize", "kekkai_utilize"),
    ("KekkaiActivation", "kekkai_activation"),
    ("AreaBoss", "area_boss"),
    ("DemonEncounter", "demon_encounter"),
    ("Delegation", "delegation"),
    ("Hunt", "hunt"),
    ("RichMan", "rich_man"),
    ("WeeklyTrifles", "weekly_trifles"),
)

DIGEST_COLUMNS = (
    {"key": "checkin", "label": "签到", "period": "day", "task": "KekkaiUtilize"},
    {"key": "mail", "label": "邮箱", "period": "day", "task": "KekkaiUtilize"},
    {"key": "gift", "label": "礼包", "period": "day", "task": "KekkaiUtilize"},
    {"key": "area_boss", "label": "地鬼", "period": "day", "task": "AreaBoss"},
    {"key": "demon", "label": "逢魔", "period": "day", "task": "DemonEncounter"},
    {"key": "hunt", "label": "狩猎", "period": "day", "task": "Hunt"},
    {"key": "rich_man", "label": "商店", "period": "week", "task": "RichMan"},
    {"key": "weekly", "label": "摸鱼", "period": "week", "task": "WeeklyTrifles"},
)
_DIGEST_HISTORY_TASKS = ("AreaBoss", "DemonEncounter", "Hunt", "RichMan", "WeeklyTrifles")
_DIGEST_WARN_MARKERS = (
    "已跳过",
    "失败",
    "已延后",
    "中断",
    "进度不可确认",
    "未完成",
    "未识别",
    "异常",
    "未到",
    "已过",
    "未胜利",
    "暂缓",
    "未核实",
    "未能核实",
    "未开启",
)

_PAGE_NAMES_ZH = {
    "page_main": "庭院",
    "page_delegation": "式神委派",
    "page_guild": "阴阳寮",
    "page_kekkai_toppa": "寮突破",
    "page_dokan": "道馆",
    "page_area_boss": "地域鬼王",
    "page_hunt": "狩猎战",
    "page_demon_encounter": "逢魔之时",
    "page_realm_raid": "结界突破",
    "page_secret": "秘闻副本",
    "page_secret_zones": "秘闻副本",
    "page_kekkai": "结界",
    "page_own_realm": "我的结界",
    "page_own_growth": "式神育成",
    "page_mall": "商店",
    "page_shikigami_records": "式神录",
    "page_exploration": "探索",
    "page_town": "町中",
    "page_summon": "召唤屋",
    "page_friends": "好友",
    "page_daily": "花合战",
}

_ADB_ERR_RE = re.compile(
    r"\b(?:adb|adberror|adbtimeout|devicenotfound|connection refused|broken pipe|connection reset|device offline|no devices)\b",
    re.IGNORECASE,
)
_TIMEOUT_ERR_RE = re.compile(r"\b(?:timeouterror|timed?\s*out|timeout)\b", re.IGNORECASE)


def _row_val(row, key, default=None):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def reason(raw):
    raw = " ".join(str(raw).split())[:450]
    repeat = re.search(r"Too many click for a button: ([A-Za-z_0-9]+)", raw)
    if repeat:
        button = repeat[1]
        if button == "REWARDS_REWARDS_CHAT":
            return "委派奖励详情连续点击聊天，未能完成领奖"
        if button == "UI_UI_BACK_YELLOW":
            return "反复点击返回，游戏仍未离开当前页面，已触发连点保护"
        if button == "sp_down":
            return "杂货铺反复下滑仍未找到目标商品，已触发连点保护"
        if button == "TT_TT_BORROW":
            return "唤妖借处无法进入（可能未满 15 个 6 星式神），已触发连点保护"
        slot = re.fullmatch(r"shikigami_left_([1-7])", button)
        if slot:
            return f"反复点击第 {slot[1]} 个式神，已触发连点保护"
        return "同一按钮反复点击仍未完成，已触发连点保护，详见角色日志"
    pair = re.search(r"Too many click between 2 buttons: ([A-Za-z_0-9,\s]+)", raw)
    if pair:
        buttons = pair[1]
        if "GB_REWARD" in buttons:
            return "战斗结算反复点击领奖未退出，已触发连点保护"
        return "两个按钮交替反复点击仍未完成，已触发连点保护，详见角色日志"
    goto_m = re.search(r"Cannot goto page\[([A-Za-z0-9_]+)\]", raw)
    if goto_m:
        slug = goto_m.group(1).lower()
        if slug == "page_main":
            return "无法从当前游戏画面返回庭院"
        if slug == "page_delegation":
            return "无法进入式神委派列表"
        if slug == "page_guild":
            return "未能进入阴阳寮页面"
        label = _PAGE_NAMES_ZH.get(slug)
        if label:
            return f"无法进入{label}页面"
        return "无法跳转到目标游戏页面，详见角色日志"
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", raw))
    if not has_cjk:
        if "RequestHumanTakeover" in raw:
            return "游戏页面未能恢复，需要人工核对"
        if "GameStuckError" in raw or "Wait too long" in raw:
            return "游戏画面长时间无响应（等待超时）"
        if "GamePageUnknownError" in raw or "Unknown ui page" in raw:
            return "无法识别当前游戏画面（未知页面）"
        if "GameNotRunningError" in raw:
            return "游戏进程未运行或已闪退"
        if "EmulatorNotRunningError" in raw:
            return "模拟器未运行或连接已中断"
        if _ADB_ERR_RE.search(raw):
            return "模拟器 ADB 连接异常或超时，请检查模拟器状态"
        if _TIMEOUT_ERR_RE.search(raw):
            return "操作等待超时，游戏画面未按预期响应"
    raw = re.sub(r"^[A-Za-z_.]+(?:Error|Exception|Takeover):\s*", "", raw)
    if not re.search(r"[\u4e00-\u9fff]", raw):
        return "步骤未完成，详见角色日志"
    raw = re.sub(r"\S+@\S+|(?<!\d)1\d{10}(?!\d)|https?://\S+", "（已隐藏）", raw)
    return raw[:200]


@lru_cache(maxsize=1)
def translations():
    from module.server.i18n import I18n
    return I18n.load_zh_cn()


def initialize():
    with database() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS schedule_events(
                    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL,
                    task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS schedule_events_role ON schedule_events(pid,id)")
        if not db.execute("SELECT 1 FROM meta WHERE k='board_import_v1'").fetchone():
            import_recent(db)
            db.execute("INSERT INTO meta(k,v) VALUES('board_import_v1','1')")


def add(db, pid, task, phase, level, detail, at=None):
    ts = int(time.time()) if at is None else int(at)
    if phase in ("收尾", "结束"):
        prev = db.execute(
            "SELECT id, at, task, phase, detail FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1",
            (pid,),
        ).fetchone()
        if (
            prev is not None
            and prev[2] == task
            and prev[4] == detail
            and prev[3] in ("收尾", "结束", "等待复查")
            and abs(ts - int(prev[1])) <= 600
        ):
            if phase == "结束" and prev[3] != "结束":
                db.execute(
                    "UPDATE schedule_events SET at=?, phase='结束', level=? WHERE id=?",
                    (ts, level, prev[0]),
                )
            return
    db.execute(
        "INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
        (ts, pid, task, phase, level, detail),
    )
    db.execute("DELETE FROM schedule_events WHERE id <= (SELECT MAX(id)-? FROM schedule_events)", (LIMIT,))


def record(pid, task, phase, level, detail):
    with database() as db:
        add(db, pid, task, phase, level, detail)


def recent_phase(db, pid):
    row = db.execute("SELECT phase FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    return row[0] if row else "准备"


def failure(pid, task, exc):
    with database() as db:
        phase = recent_phase(db, pid)
        add(db, pid, task, phase, "异常", reason(f"{type(exc).__name__}: {exc}"))


def import_recent(db):
    # 原始日志能区分进游戏前、执行中失败。没有明确阶段的历史记录不推测。
    events = []
    rows = list(db.execute("SELECT id,account,zone FROM workspace"))
    today = datetime.now(TZ).date()
    for row in rows:
        pid = row["id"]
        if not profiles.PATTERN.fullmatch(pid):
            continue
        for day in (today - timedelta(days=1), today):
            path = Path("log") / f"{day}_{pid}.txt"
            if not path.is_file():
                continue
            task = None
            with path.open(encoding="utf8", errors="replace") as source:
                for line in source:
                    if "角色任务" not in line:
                        continue
                    date = re.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", line)
                    if not date:
                        continue
                    start = re.search(r"角色任务 \| .*? \| (\w+) \| 核对角色", line)
                    if start:
                        task = start.group(1)
                        phase = "切号"
                        item = ("信息", "开始切换并核对角色")
                    elif not task:
                        continue
                    elif "身份核对成功，开始" in line:
                        phase = "执行任务"
                        item = ("信息", "身份核对通过，开始执行")
                    elif "角色任务停止 |" in line:
                        item = ("异常", reason(line.split("角色任务停止 |", 1)[1]))
                    elif " | 结束" in line:
                        phase = "结束"
                        at = int(to_shanghai(datetime.fromisoformat(date[1])).timestamp())
                        # 只关联同角色、任务和结束时刻都吻合的历史结果。
                        previous = db.execute(
                            """SELECT status FROM history WHERE a=? AND zone=? AND task=?
                            AND abs(CAST(strftime('%s',stamp) AS INTEGER)-?)<=2 ORDER BY stamp DESC LIMIT 1""",
                            (row["account"], row["zone"], task, at),
                        ).fetchone()
                        result = previous[0] if previous else "本轮执行结束，详见角色日志"
                        item = ("提醒" if result.startswith("失败") else "信息", result)
                    else:
                        continue
                    at = int(to_shanghai(datetime.fromisoformat(date[1])).timestamp())
                    events.append((at, pid, task, phase, *item))
                    if item[0] == "异常" or phase == "结束":
                        task = None
    for at, pid, task, phase, level, detail in sorted(events, key=lambda x: x[0])[-LIMIT:]:
        add(db, pid, task, phase, level, detail, at)


last_publish = -999.0


def publish(plan, force: bool = False):
    global last_publish
    now_mono = time.monotonic()
    if not force and now_mono - last_publish < 5:
        return
    with database() as db:
        body = json.dumps({"at": int(time.time()), **plan}, ensure_ascii=False, separators=(",", ":"))
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('board_plan',?)", (body,))
    last_publish = now_mono


def _read_role_config_snapshot(pid: str, *, stamp: tuple[int, int] | None = None, force_refresh: bool = False) -> dict:
    """按文件 (mtime_ns, size) 统一读取并缓存单角色的调度、收菜开关与矩阵摘要，消除 3 次重复读盘与 JSON 解析。"""
    path = profiles.CONFIG / (pid + '.json')
    if stamp is None:
        try:
            stamp = _stat_stamp(path)
        except OSError:
            _evict_role_caches(pid)
            return {'runs': [], 'flags': {}, 'matrix': {}}
    if not force_refresh:
        cached = _ROLE_CONFIG_SNAPSHOT_CACHE.get(pid)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {'runs': [], 'flags': {}, 'matrix': {}}
    if not isinstance(data, dict):
        return {'runs': [], 'flags': {}, 'matrix': {}}

    runs: list[tuple[str, str]] = []
    for task, value in data.items():
        if not isinstance(value, dict):
            continue
        sched = value.get('scheduler')
        if not isinstance(sched, dict) or not sched.get('enable'):
            continue
        nr = sched.get('next_run')
        if not nr:
            continue
        command = ''.join(w.capitalize() for w in task.split('_'))
        runs.append((command, str(nr)))

    def _task_on(key: str) -> bool:
        block = data.get(key)
        sched = block.get('scheduler') if isinstance(block, dict) else None
        return bool(isinstance(sched, dict) and sched.get('enable'))

    ku = data.get('kekkai_utilize')
    ku_cfg = ku.get('utilize_config') if isinstance(ku, dict) else None
    ku_on = _task_on('kekkai_utilize')
    gift_on = ku_on and bool(
        ku_cfg.get('gift_room_daily_free', True) if isinstance(ku_cfg, dict) else True
    )
    mail_on = ku_on and bool(
        ku_cfg.get('daily_mail_claim', True) if isinstance(ku_cfg, dict) else True
    )
    flags = {
        'KekkaiUtilize': ku_on,
        'gift_room_daily_free': gift_on,
        'daily_mail_claim': mail_on,
        'AreaBoss': _task_on('area_boss'),
        'DemonEncounter': _task_on('demon_encounter'),
        'Hunt': _task_on('hunt'),
        'RichMan': _task_on('rich_man'),
        'WeeklyTrifles': _task_on('weekly_trifles'),
    }

    summaries = profiles.task_rule_summaries(data) if hasattr(profiles, 'task_rule_summaries') else {}
    matrix: dict[str, dict] = {}
    for cmd, key in CORE_MATRIX_TASKS:
        block = data.get(key)
        sched = block.get('scheduler') if isinstance(block, dict) else None
        en = bool(isinstance(sched, dict) and sched.get('enable'))
        nr = str(sched.get('next_run') or '') if isinstance(sched, dict) else ''
        summary = ''
        if cmd in summaries and isinstance(summaries[cmd], tuple) and len(summaries[cmd]) >= 2:
            summary = str(summaries[cmd][1] or '')
        matrix[cmd] = {'enable': en, 'next_run': nr, 'summary': summary}

    snapshot = {'runs': runs, 'flags': flags, 'matrix': matrix}
    _cache_put(_ROLE_CONFIG_SNAPSHOT_CACHE, pid, (stamp, snapshot))
    _cache_put(_NEXT_RUN_CACHE, pid, (stamp, runs))
    _cache_put(_TASK_FLAGS_CACHE, pid, (stamp, flags))
    _cache_put(_MATRIX_ROLE_CACHE, pid, (stamp, matrix))
    return snapshot


def _read_enabled_task_runs(pid: str) -> list[tuple[str, str]]:
    """按文件 (mtime_ns, size) 轻量缓存角色启用任务的 (command, next_run_str) 列表。"""
    path = profiles.CONFIG / (pid + '.json')
    try:
        stamp = _stat_stamp(path)
    except OSError:
        _evict_role_caches(pid)
        return []
    cached = _NEXT_RUN_CACHE.get(pid)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    return _read_role_config_snapshot(pid, stamp=stamp, force_refresh=True)['runs']


def _resolve_excluded_pids(names) -> set[str]:
    cooled = {}
    expired = {}
    try:
        from module.role_displacement import cooling
        cooled = cooling() or {}
    except Exception:
        cooled = {}
    try:
        from module.role_reauth import expired_accounts
        expired = expired_accounts() or {}
    except Exception:
        expired = {}
    blocked_accts = set(cooled.keys()) | set(expired.keys())
    if not blocked_accts:
        return set()
    excluded: set[str] = set()
    missing_acct_pids: list[str] = []
    for pid, meta in (names.items() if isinstance(names, dict) else []):
        acct = meta.get('account') if isinstance(meta, dict) else None
        if acct is not None:
            if acct in blocked_accts:
                excluded.add(pid)
        else:
            missing_acct_pids.append(pid)
    if missing_acct_pids:
        try:
            with database() as db:
                marks = ','.join('?' for _ in missing_acct_pids)
                for row in db.execute(
                    f"SELECT id, account FROM workspace WHERE id IN ({marks})",
                    missing_acct_pids,
                ).fetchall():
                    if row['account'] in blocked_accts:
                        excluded.add(row['id'])
        except Exception:
            pass
    return excluded


def next_upcoming(names, enabled=None, eff_windows=None, *, excluded_pids=None):
    """下一单未到点的任务：扫各角色配置里已启用任务的 next_run，取最早的未来项。
    enabled 给出时只算其中调度已开启的角色（workspace enabled=1），
    并排除冷却中或授权过期的角色；同时计入角色/任务级免打扰顺延。"""
    from module import role_quiet

    if excluded_pids is None:
        excluded_pids = _resolve_excluded_pids(names)
    best = None
    now = datetime.now(TZ)
    for pid in names:
        if enabled is not None and pid not in enabled:
            continue
        if excluded_pids and pid in excluded_pids:
            continue
        runs = _read_enabled_task_runs(pid)
        if not runs:
            continue
        role_wins = (eff_windows or {}).get(pid, [])
        for command, nr in runs:
            try:
                dt = to_shanghai(datetime.fromisoformat(nr))
            except ValueError:
                continue
            eff_dt, _, _ = role_quiet.project_task_due(dt, now, role_wins, command)
            if eff_dt < now:
                continue
            if best is None or eff_dt < best[0]:
                best = (eff_dt, pid, command)
    if best is None:
        return None
    dt, pid, command = best
    return {'pid': pid, 'task': command, 'due': int(dt.timestamp())}


def _read_task_flags(pid: str) -> dict[str, bool]:
    """按文件 (mtime_ns, size) 轻量读取收菜总览所需的任务启用状态与每日礼包开关。"""
    path = profiles.CONFIG / (pid + '.json')
    try:
        stamp = _stat_stamp(path)
    except OSError:
        _evict_role_caches(pid)
        return {}
    cached = _TASK_FLAGS_CACHE.get(pid)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    return _read_role_config_snapshot(pid, stamp=stamp, force_refresh=True)['flags']


def _classify_digest_status(task: str, status: str | None) -> str:
    """将 history.status 归类为 done / pending / warn。"""
    text = str(status or '').strip()
    if not text or text in ('待核对', '允许重试'):
        return 'pending'
    if any(marker in text for marker in _DIGEST_WARN_MARKERS):
        return 'warn'
    if task == 'DemonEncounter' and '未开始首领' in text:
        return 'pending'
    return 'done'


def compute_harvest_digest(db, rows, now_dt=None) -> dict:
    """汇总各角色今日（签到/礼包/地鬼/逢魔）与本周（商店/摸鱼）收菜完成度。"""
    now_sh = to_shanghai(now_dt) if now_dt is not None else datetime.now(TZ)
    today_str = now_sh.strftime('%Y-%m-%d')
    day_start_sh = now_sh.replace(hour=0, minute=0, second=0, microsecond=0)
    monday_sh = day_start_sh - timedelta(days=day_start_sh.weekday())
    # SQLite history.stamp 为 UTC (CURRENT_TIMESTAMP)，换算为上海 00:00 对应的 UTC 边界。
    day_start_utc = (day_start_sh - timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
    week_start_utc = (monday_sh - timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')

    meta_map: dict[str, str] = {}
    try:
        for m in db.execute(
            """SELECT k, v FROM meta
            WHERE k LIKE 'daily_checkin_done:%'
               OR k LIKE 'gift_room_free_done:%'
               OR k LIKE 'mail_claim_done:%'"""
        ).fetchall():
            meta_map[m[0]] = str(m[1] or '')
    except Exception:
        meta_map = {}

    day_hist: dict[tuple[str, str, str], str] = {}
    week_hist: dict[tuple[str, str, str], str] = {}
    try:
        marks = ','.join('?' for _ in _DIGEST_HISTORY_TASKS)
        hist_rows = db.execute(
            f"""SELECT task, a, zone, status, stamp FROM history
            WHERE stamp >= ? AND task IN ({marks})
            ORDER BY stamp DESC, rowid DESC""",
            (week_start_utc, *_DIGEST_HISTORY_TASKS),
        ).fetchall()
        for h in hist_rows:
            h_key = (h[1], h[2], h[0])
            h_status = str(h[3] or '')
            h_stamp = str(h[4] or '')
            if h_key not in week_hist:
                week_hist[h_key] = h_status
            if h_stamp >= day_start_utc and h_key not in day_hist:
                day_hist[h_key] = h_status
    except Exception:
        day_hist = {}
        week_hist = {}

    digest_rows = []
    for r in rows:
        pid = r['id']
        acct = r['account']
        zone = r['zone']
        role_enabled = bool(r['enabled'])
        flags = _read_task_flags(pid)

        def _meta_item(meta_key: str, task_cmd: str, flag_enabled: bool, done_label: str) -> dict:
            if meta_map.get(meta_key) == today_str:
                return {'state': 'done', 'task': task_cmd, 'detail': done_label}
            if not role_enabled or not flag_enabled:
                return {'state': 'off', 'task': task_cmd, 'detail': '未启用'}
            return {'state': 'pending', 'task': task_cmd, 'detail': '待执行'}

        def _hist_item(hist_map: dict, task_cmd: str, flag_enabled: bool) -> dict:
            raw = hist_map.get((acct, zone, task_cmd))
            if raw is not None:
                st = _classify_digest_status(task_cmd, raw)
                if st == 'pending' and (not role_enabled or not flag_enabled):
                    return {'state': 'off', 'task': task_cmd, 'detail': raw or '未启用'}
                return {'state': st, 'task': task_cmd, 'detail': raw}
            if not role_enabled or not flag_enabled:
                return {'state': 'off', 'task': task_cmd, 'detail': '未启用'}
            return {'state': 'pending', 'task': task_cmd, 'detail': '待执行'}

        items = {
            'checkin': _meta_item(f'daily_checkin_done:{pid}', 'KekkaiUtilize', flags.get('KekkaiUtilize', False), '今日已签到'),
            'mail': _meta_item(f'mail_claim_done:{pid}', 'KekkaiUtilize', flags.get('daily_mail_claim', False), '今日已巡检邮箱'),
            'gift': _meta_item(f'gift_room_free_done:{pid}', 'KekkaiUtilize', flags.get('gift_room_daily_free', False), '今日已领免费礼包'),
            'area_boss': _hist_item(day_hist, 'AreaBoss', flags.get('AreaBoss', False)),
            'demon': _hist_item(day_hist, 'DemonEncounter', flags.get('DemonEncounter', False)),
            'hunt': _hist_item(day_hist, 'Hunt', flags.get('Hunt', False)),
            'rich_man': _hist_item(week_hist, 'RichMan', flags.get('RichMan', False)),
            'weekly': _hist_item(week_hist, 'WeeklyTrifles', flags.get('WeeklyTrifles', False)),
        }
        digest_rows.append({'pid': pid, 'enabled': role_enabled, 'items': items})

    return {
        'date': today_str,
        'week_start': monday_sh.strftime('%Y-%m-%d'),
        'columns': [dict(c) for c in DIGEST_COLUMNS],
        'rows': digest_rows,
    }


def _read_role_matrix_tasks(pid: str) -> dict[str, dict]:
    """按文件 (mtime_ns, size) 轻量读取单角色 8 项核心任务的开关、下次时间与规则摘要。"""
    path = profiles.CONFIG / (pid + '.json')
    try:
        stamp = _stat_stamp(path)
    except OSError:
        _evict_role_caches(pid)
        return {}
    cached = _MATRIX_ROLE_CACHE.get(pid)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    return _read_role_config_snapshot(pid, stamp=stamp, force_refresh=True)['matrix']


def compute_task_matrix(rows, dictionary=None) -> dict:
    """构建跨角色核心任务矩阵，供工作台批量开关与一键立即执行。"""
    tr = dictionary if isinstance(dictionary, dict) else translations()
    tasks = [{'task': cmd, 'label': tr.get(cmd, cmd)} for cmd, _ in CORE_MATRIX_TASKS]
    matrix_rows = []
    for r in rows:
        pid = r['id']
        matrix_rows.append({
            'pid': pid,
            'enabled': bool(r['enabled']),
            'tasks': _read_role_matrix_tasks(pid),
        })
    return {'tasks': tasks, 'rows': matrix_rows}


def _health_db_cache_id(db) -> str:
    try:
        rows = db.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row[1] == 'main' and row[2]:
                return str(row[2])
    except Exception:
        pass
    return f"mem:{id(db)}"


def compute_health_7d(db, rows, *, now_ts: int | None = None, diagnostics=None, dictionary=None) -> dict:
    """聚合近 7 天运行体检指标（成功率、切号均耗时、任务耗时分布、异常热点与诊断图体积）。"""
    cur_ts = int(time.time() if now_ts is None else now_ts)
    bucket = cur_ts // 60
    visible_pids = {_row_val(r, 'id') for r in (rows or []) if _row_val(r, 'id')}
    active_acct_zones = {
        (str(_row_val(r, 'account') or ''), str(_row_val(r, 'zone') or ''))
        for r in (rows or [])
        if _row_val(r, 'account') and _row_val(r, 'zone')
    }
    if visible_pids and not active_acct_zones:
        try:
            marks = ','.join('?' for _ in visible_pids)
            for wr in db.execute(
                f"SELECT account, zone FROM workspace WHERE id IN ({marks})",
                tuple(visible_pids),
            ).fetchall():
                if wr[0] and wr[1]:
                    active_acct_zones.add((str(wr[0]), str(wr[1])))
        except Exception:
            pass
    cache_key = f"{_health_db_cache_id(db)}:{','.join(sorted(visible_pids))}"
    if now_ts is None:
        cached = _HEALTH_7D_CACHE.get(cache_key)
        if cached is not None and cached[0] == bucket:
            return cached[1]

    tr = dictionary if isinstance(dictionary, dict) else translations()
    cutoff_epoch = cur_ts - 7 * 86400
    cutoff_utc = datetime.fromtimestamp(cutoff_epoch, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    total_runs = 0
    ok_runs = 0
    warn_runs = 0
    task_counts: dict[str, dict] = {}
    hotspot_counts: dict[tuple[str, str], int] = {}

    if visible_pids:
        try:
            hist_rows = db.execute(
                "SELECT task, status, a, zone FROM history WHERE stamp >= ?",
                (cutoff_utc,),
            ).fetchall()
            for h_task, h_status, h_acct, h_zone in hist_rows:
                if active_acct_zones and (str(h_acct or ''), str(h_zone or '')) not in active_acct_zones:
                    continue
                st = _classify_digest_status(h_task, h_status)
                if st == 'pending':
                    continue
                total_runs += 1
                entry = task_counts.setdefault(h_task, {'runs': 0, 'ok': 0, 'warn': 0, 'durs': []})
                entry['runs'] += 1
                if st == 'warn':
                    warn_runs += 1
                    entry['warn'] += 1
                    short_reason = str(h_status or '').strip()[:80]
                    if short_reason:
                        hotspot_counts[(h_task, short_reason)] = hotspot_counts.get((h_task, short_reason), 0) + 1
                else:
                    ok_runs += 1
                    entry['ok'] += 1
        except Exception:
            pass

    switch_durs: list[int] = []
    if visible_pids:
        try:
            ev_rows = db.execute(
                """SELECT at, pid, task, phase FROM schedule_events
                WHERE at >= ? AND phase IN ('准备', '执行任务', '结束')
                ORDER BY id ASC""",
                (cutoff_epoch,),
            ).fetchall()
            starts: dict[tuple[str, str], int] = {}
            for ev_at, ev_pid, ev_task, ev_phase in ev_rows:
                if ev_pid not in visible_pids:
                    continue
                if ev_task == '空闲退出':
                    continue
                key = (ev_pid, ev_task)
                if ev_phase == '准备':
                    starts[key] = int(ev_at)
                elif ev_phase == '执行任务' and key in starts:
                    sw = int(ev_at) - starts[key]
                    if 0 <= sw <= 600:
                        switch_durs.append(sw)
                elif ev_phase == '结束' and key in starts:
                    dur = int(ev_at) - starts.pop(key)
                    if 0 <= dur <= 3600:
                        entry = task_counts.setdefault(ev_task, {'runs': 0, 'ok': 0, 'warn': 0, 'durs': []})
                        entry['durs'].append(dur)
        except Exception:
            pass

    task_stats = []
    for t_cmd, info in task_counts.items():
        durs = info['durs']
        avg_sec = int(round(sum(durs) / len(durs))) if durs else 0
        max_sec = max(durs) if durs else 0
        total_min = round(sum(durs) / 60.0, 1) if durs else 0.0
        task_stats.append({
            'task': t_cmd,
            'task_name': tr.get(t_cmd, t_cmd),
            'runs': info['runs'] or len(durs),
            'ok': info['ok'],
            'warn': info['warn'],
            'avg_sec': avg_sec,
            'max_sec': max_sec,
            'total_min': total_min,
        })
    task_stats.sort(key=lambda x: (-x['total_min'], -x['runs'], x['task']))

    hotspots = [
        {
            'task': t_cmd,
            'task_name': tr.get(t_cmd, t_cmd),
            'count': cnt,
            'detail': detail,
        }
        for (t_cmd, detail), cnt in sorted(hotspot_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    ]

    diag_map = diagnostics if isinstance(diagnostics, dict) else {}
    diag_count = sum(len(items) for items in diag_map.values())
    diag_bytes = sum(int(it.get('size') or 0) for items in diag_map.values() for it in items)

    result = {
        'window_days': 7,
        'total_runs': total_runs,
        'ok_runs': ok_runs,
        'warn_runs': warn_runs,
        'success_rate': round((ok_runs * 100.0) / total_runs, 1) if total_runs > 0 else 100.0,
        'avg_switch_sec': int(round(sum(switch_durs) / len(switch_durs))) if switch_durs else 0,
        'switch_samples': len(switch_durs),
        'tasks': task_stats[:8],
        'hotspots': hotspots,
        'diag_count': diag_count,
        'diag_kb': int(round(diag_bytes / 1024.0)),
    }
    if now_ts is None:
        _cache_put(_HEALTH_7D_CACHE, cache_key, (bucket, result), limit=_HEALTH_CACHE_MAX)
    return result


_LIVE_LOG_LINE_RE = re.compile(
    r"^(?:(\d{4}-\d{2}-\d{2})\s+)?(\d{2}:\d{2}:\d{2})(?:\.\d+)?"
    r"(?:\s*\|\s*[^|]+\|\s*|\s*\|\s*|\s{2,})"
    r"(信息|警告|提醒|错误|异常|严重错误|严重|调试|INFO|WARNING|WARN|ERROR|CRITICAL|DEBUG)"
    r"(?:\s*\|\s*|\s+)(.*)$",
    re.IGNORECASE,
)
_LIVE_ERR_RE = re.compile(r"待核对|异常|失败|停止|熔断|授权已过期|ERROR|CRITICAL|Traceback|Exception", re.IGNORECASE)
_LIVE_WARN_RE = re.compile(r"已跳过|延后|待复查|未完成|冷却|中断|超时|无进攻|WARNING|\bWARN\b|提醒", re.IGNORECASE)
_LIVE_OK_RE = re.compile(
    r"战斗胜利|已领取战斗奖励|100%\s*攻破|身份核对通过|上卡成功|寄养成功|已激活|已攻破|Win battle|Get all reward",
    re.IGNORECASE,
)
_LIVE_NOISE_RES = (
    re.compile(r"^[═─=\-*•]{4,}$"),
    re.compile(r"^─+\s*[\w\s\u4e00-\u9fff]+\s*─+$"),
    re.compile(r"^(?:START|DEVICE|GENERAL BATTLE START|Start battle process|Battle completion process|Preset is disable|开始战斗|进入战斗流程|战斗结算完成)$", re.IGNORECASE),
    re.compile(r"^<<<\s*(?:DETECT DEVICE|UI GOTO\s+[A-Z0-9_]+)\s*>>>$", re.IGNORECASE),
    re.compile(r"^\[(?:AdbBinary|AdbClient|AdbDevice|安卓设备|Screen_size|画面大小|Package_name|PackageName|游戏包名|Device Orientation|屏幕方向|UI)\]", re.IGNORECASE),
    re.compile(r"^(?:Here are the available devices|Alas\.Emulator\.Serial|already connected to|已发现可用安卓设备|已连接模拟器|Screenshot interval set to|截图间隔为)", re.IGNORECASE),
    re.compile(r"^(?:Current page:|当前页面：|Page switch:|切换页面：|page_[a-z_]+\s*->\s*page_|前往\s*page_)", re.IGNORECASE),
    re.compile(r"^(?:Page arrived\s+page_|已到达\s*page_|已到达(?:庭院|探索|阴阳寮|结界突破|寮突破|式神录|我的结界|式神育成|式神委派))", re.IGNORECASE),
    re.compile(r"^(?:ryou_toppa_start_flag|ryou_toppa_success_penetration)\b", re.IGNORECASE),
    re.compile(r"^(?:libpng warning:|.*onnxruntime:|.*pthread_setaffinity_np)", re.IGNORECASE),
)
_LIVE_NOISE_CLICKS = frozenset({
    "reward_exclude_click_1",
    "reward_exclude_click_2",
    "GB_REWARD",
    "UI_UI_REWARD",
    "C_UI_REWARD",
    "safe_area",
})
_LIVE_CLICK_TARGETS = {
    "GB_WIN": "战斗胜利，点击结算",
    "GB_FALSE": "战斗失败，确认退出",
    "GB_LOSE": "战斗失败，确认退出",
    "GB_PREPARE_HIGHLIGHT": "点击准备开战",
    "GB_PREPARE": "点击准备开战",
    "RES_FIRE": "点击进攻",
    "GI_FIRE": "点击进攻",
    "RES_RYOU_TOPPA": "切换到阴阳寮突破",
    "DEV_TOPPA_UNLOCK_TEAM": "锁定突破阵容",
    "DEV_TOPPA_LOCK_TEAM": "解锁突破阵容",
    "PAGE_MAIN_GOTO_EXPLORATION": "从庭院进入探索",
    "PAGE_EXPLORATION_GOTO_REALM_RAID": "从探索进入结界突破",
    "PAGE_MAIN_GOTO_GUILD": "进入阴阳寮",
    "KU_GUILD_REALM": "进入寮结界",
    "REALM_SHI_GROWN": "进入式神育成",
    "UI_UI_BACK_RED": "点击返回",
    "UI_UI_BACK_YELLOW": "点击返回",
    "UI_UI_BACK_BLUE": "点击返回",
    "UI_UI_CONFIRM": "点击确定",
    "UI_UI_CANCEL": "点击取消",
    "UTILIZE_UTILIZE_ZONES_GROUP": "切换跨区好友",
    "UTILIZE_UTILIZE_FRIEND_GROUP": "切换同区好友",
    "UTILIZE_UTILIZE_ADD": "打开好友寄养列表",
    "UTILIZE_U_ENTER_REALM": "进入好友结界",
    "select_card": "查看好友结界卡",
    "shikigami_switch_1": "切换式神筛选",
    "A_A_ACTIVATE_YELLOW": "激活结界卡",
    "A_A_CARD_KAIKO": "筛选太鼓卡",
    "A_A_CARD_FISH": "筛选斗鱼卡",
    "tmpclick": "选中目标卡片",
}
_LIVE_CLICK_LINE_RE = re.compile(r"^(?:Click\s*\(\s*\d+\s*,\s*\d+\s*\)\s*@\s*|点击\s*\(\s*\d+\s*,\s*\d+\s*\)\s*·\s*)(.+)$", re.IGNORECASE)
_LIVE_SWIPE_RE = re.compile(r"^(?:Swipe\s+\(|滑动\s*\()", re.IGNORECASE)
_LIVE_ROUND_RE = re.compile(r"^(?:Current count:\s*(\d+)|开始第\s*(\d+)\s*场战斗|当前第\s*(\d+)\s*场战斗)$", re.IGNORECASE)
_LIVE_AREA_RE = re.compile(r"^Start atta(?:ch|ck) area \[(\d+)\]$", re.IGNORECASE)
_LIVE_ARRIVED_RE = re.compile(r"^\[([\d.]+)s\]\s*(?:Page arrived|已到达)\s*([A-Za-z0-9_\u4e00-\u9fff]+)$", re.IGNORECASE)
_LIVE_FIRE_RE = re.compile(r"^Try click fire,\s*remain times\[(\d+)\]$", re.IGNORECASE)
_LIVE_BATTLE_SUBSTEP_RE = re.compile(
    r"^(?:已进入战斗|战斗胜利|战斗胜利，点击结算|已领取战斗奖励|点击准备开战|战斗失败|战斗失败，确认退出|点击进攻|尝试点击进攻.*)$"
)
_LIVE_PAGE_SLUG_RE = re.compile(r"\bpage_[a-z_]+\b", re.IGNORECASE)


def _humanize_live_step(raw_body: str, *, keep_for_problem: bool = False) -> str:
    msg = " ".join(str(raw_body or "").split()).strip()
    if not msg:
        return ""
    if not keep_for_problem and any(p.search(msg) for p in _LIVE_NOISE_RES):
        return ""

    m = _LIVE_CLICK_LINE_RE.match(msg)
    if m:
        target = m.group(1).strip()
        if target in _LIVE_NOISE_CLICKS:
            return ""
        if target in _LIVE_CLICK_TARGETS:
            return _LIVE_CLICK_TARGETS[target]
        am = re.fullmatch(r"area_(\d+)", target, re.IGNORECASE)
        if am:
            return f"选择第 {am.group(1)} 号结界"
        if re.search(r"[\u4e00-\u9fff]", target):
            return f"点击「{target}」"
        if re.fullmatch(r"[A-Z0-9_]+", target):
            return ""
        return f"点击 {target}"

    if _LIVE_SWIPE_RE.match(msg):
        return "滑动列表翻页"

    m = _LIVE_ROUND_RE.match(msg)
    if m:
        num = m.group(1) or m.group(2) or m.group(3)
        return f"开始第 {num} 场战斗"

    m = _LIVE_AREA_RE.match(msg)
    if m:
        return f"进攻第 {m.group(1)} 号结界"

    m = _LIVE_FIRE_RE.match(msg)
    if m:
        return f"尝试点击进攻（剩余 {m.group(1)} 次）"

    m = _LIVE_ARRIVED_RE.match(msg)
    if m:
        pg = _PAGE_NAMES_ZH.get(m.group(2).lower(), m.group(2))
        return f"进入「{pg}」（耗时 {m.group(1)} 秒）"

    low = msg.lower()
    if low == "prepare stage finish":
        return "已进入战斗"
    if low in ("win battle", "battle win", "battle result is win"):
        return "战斗胜利"
    if low in ("false battle", "lose battle", "battle failed", "battle result is false"):
        return "战斗失败"
    if low == "get all reward":
        return "已领取战斗奖励"
    if low.startswith("ryoutoppa is 100%") or low.startswith("ryoutoppa reached 100%"):
        return "今日寮突破已 100% 攻破"
    if low.startswith("all areas are not available"):
        return "本屏无可用结界，下滑刷新列表"
    if low.startswith("we have no chance to attack"):
        return "当前无进攻次数，1 小时后重试"
    if low.startswith("battle success reward dismiss timeout"):
        return "战斗胜利奖励关闭超时"

    try:
        from module.server.role_logs import readable
        msg = readable(msg)
    except Exception:
        pass
    msg = _LIVE_PAGE_SLUG_RE.sub(lambda mm: _PAGE_NAMES_ZH.get(mm.group(0).lower(), mm.group(0)), msg)
    return msg


def _parse_live_tail_lines(text: str, *, since_ts: int = 0) -> dict | None:
    entries: list[tuple[str, int, str, str]] = []
    cutoff = int(since_ts) - 15 if since_ts and int(since_ts) > 0 else 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _LIVE_LOG_LINE_RE.match(line)
        if not m:
            continue
        date_str, time_str, lvl_raw, body = m.group(1), m.group(2), m.group(3).upper(), m.group(4).strip()
        ts_sec = 0
        if date_str:
            try:
                ts_sec = int(to_shanghai(datetime.fromisoformat(f"{date_str} {time_str}")).timestamp())
            except ValueError:
                ts_sec = 0
        if cutoff and ts_sec and ts_sec < cutoff:
            continue
        if lvl_raw in ("ERROR", "CRITICAL", "错误", "异常", "严重", "严重错误"):
            base_tone = "err"
        elif lvl_raw in ("WARNING", "WARN", "警告", "提醒"):
            base_tone = "warn"
        elif _LIVE_ERR_RE.search(body):
            base_tone = "err"
        elif _LIVE_WARN_RE.search(body):
            base_tone = "warn"
        else:
            base_tone = "info"

        keep_problem = base_tone in ("err", "warn")
        human = _humanize_live_step(body, keep_for_problem=keep_problem)
        if not human:
            continue
        tone = base_tone
        if tone == "info" and _LIVE_OK_RE.search(human):
            tone = "ok"
        if entries and entries[-1][2] == human and entries[-1][3] == tone:
            entries[-1] = (time_str, ts_sec, human, tone)
            continue
        entries.append((time_str, ts_sec, human, tone))

    if not entries:
        return None
    last_time, _, text_out, tone_out = entries[-1]
    battle_round = None
    m_self = re.search(r"开始第\s*(\d+)\s*场战斗", text_out)
    if m_self:
        battle_round = int(m_self.group(1))
    else:
        for i in range(len(entries) - 2, max(-1, len(entries) - 9), -1):
            cm = re.search(r"开始第\s*(\d+)\s*场战斗", entries[i][2])
            if cm:
                battle_round = int(cm.group(1))
                if _LIVE_BATTLE_SUBSTEP_RE.match(text_out):
                    text_out = f"第 {battle_round} 场 · {text_out}"
                break

    return {
        "time": last_time,
        "text": text_out[:160],
        "tone": tone_out,
        "battle_round": battle_round,
    }


def read_live_step(pid: str, *, since_ts: int = 0, now_dt=None, log_dir: Path | None = None) -> dict | None:
    """按 (mtime_ns, size) 轻量缓存读取运行中角色当日日志最后 ~6KB，提取当前实时进度步骤。"""
    if not pid:
        return None
    base_dir = Path(log_dir) if log_dir is not None else _LOG_DIR
    sh_now = to_shanghai(now_dt) if now_dt is not None else datetime.now(TZ)
    log_path = base_dir / f"{sh_now.strftime('%Y-%m-%d')}_{pid}.txt"
    try:
        st = log_path.stat()
    except OSError:
        _LIVE_STEP_CACHE.pop(pid, None)
        return None

    cache_stamp = (str(log_path), st.st_mtime_ns, st.st_size, int(since_ts or 0))
    cached = _LIVE_STEP_CACHE.get(pid)
    if cached is not None and cached[0] == cache_stamp:
        return dict(cached[1]) if cached[1] is not None else None

    try:
        with log_path.open("rb") as fh:
            start_off = max(0, st.st_size - _LIVE_TAIL_BYTES)
            fh.seek(start_off)
            raw = fh.read()
        if start_off > 0:
            nl = raw.find(b"\n")
            if nl != -1:
                raw = raw[nl + 1:]
        step = _parse_live_tail_lines(raw.decode("utf-8", errors="replace"), since_ts=int(since_ts or 0))
    except OSError:
        step = None

    _cache_put(_LIVE_STEP_CACHE, pid, (cache_stamp, step))
    return dict(step) if step is not None else None


def overview(pid="", errors=False, lite: bool = False):
    from module import role_quiet
    dictionary = translations()
    now_dt = datetime.now(TZ)
    with database() as db:
        row = db.execute("SELECT v FROM meta WHERE k='board_plan'").fetchone()
        plan = json.loads(row[0]) if row else {"at": 0, "ready": [], "waiting": [], "blocked": [], "quiet": [], "idle": []}
        plan.setdefault("quiet", [])
        rows = list(db.execute(profiles.LOOKUP + " ORDER BY w.rowid"))
        names = {r["id"]: {"name": r["name"], "zone": r["zone"]} for r in rows}
        # 上次队列快照可能早于移入回收站的操作，返回前按当前可见角色再次过滤。
        for group in ('ready', 'waiting', 'blocked', 'quiet'):
            plan[group] = [item for item in plan.get(group, []) if item['pid'] in names]
        plan['idle'] = [key for key in plan['idle'] if key in names]
        live = None
        for r in rows:
            if not r["running"]:
                continue
            start = db.execute(
                "SELECT id,at FROM schedule_events WHERE pid=? AND phase='准备' AND level='信息' ORDER BY id DESC LIMIT 1",
                (r["id"],),
            ).fetchone()
            last = db.execute(
                "SELECT phase,detail FROM schedule_events WHERE pid=? AND id>=? ORDER BY id DESC LIMIT 1",
                (r["id"], start["id"] if start else 0),
            ).fetchone()
            start_at = start["at"] if start else None
            live = {
                "pid": r["id"],
                "task": r["running"],
                "start": start_at,
                "phase": last["phase"] if last else "准备",
                "detail": last["detail"] if last else "",
                "step": read_live_step(r["id"], since_ts=start_at or 0, now_dt=now_dt),
            }
            if r["due"]:
                # 领取任务与下一次发布队列之间，先去掉刚开始执行的那一项。
                active_due = int(to_shanghai(datetime.fromisoformat(r["due"])).timestamp())
                plan["ready"] = [
                    q for q in plan["ready"]
                    if (q["pid"], q["task"], q.get("raw_due", q["due"])) != (r["id"], r["running"], active_due)
                    and (q["pid"], q["task"], q["due"]) != (r["id"], r["running"], active_due)
                ]
            break
        visible = list(names)
        logs = []
        if not lite:
            where = ['pid IN (' + ','.join('?' for _ in visible) + ')'] if visible else ['0']
            args = visible.copy()
            if pid:
                where.append("pid=?")
                args.append(pid)
            if errors:
                where.append("level IN ('异常','提醒')")
            sql = "SELECT at,pid,task,phase,level,detail FROM schedule_events"
            if where:
                sql += " WHERE " + " AND ".join(where)
            raw_logs = [dict(x) for x in db.execute(sql + " ORDER BY id DESC LIMIT 120", args)]
            for entry in raw_logs:
                if logs:
                    prev_log = logs[-1]
                    if (
                        prev_log.get("pid") == entry.get("pid")
                        and prev_log.get("task") == entry.get("task")
                        and prev_log.get("detail") == entry.get("detail")
                    ):
                        continue
                logs.append(entry)
                if len(logs) >= 60:
                    break
        stored_quiet = role_quiet.load_windows_map(db=db)
        cooled = {}
        try:
            from module.role_displacement import cooling
            cooled = cooling(db=db) or {}
        except TypeError:
            try:
                from module.role_displacement import cooling
                cooled = cooling() or {}
            except Exception:
                cooled = {}
        except Exception:
            cooled = {}
        expired = {}
        try:
            from module.role_reauth import expired_accounts
            expired = expired_accounts(db=db) or {}
        except Exception:
            expired = {}
        notice_counts: dict[str, int] = {}
        if visible:
            try:
                has_notices_tbl = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='role_notices'"
                ).fetchone()
                if has_notices_tbl:
                    marks = ','.join('?' for _ in visible)
                    for nr in db.execute(
                        f"SELECT pid, COUNT(*) FROM role_notices WHERE acked=0 AND pid IN ({marks}) GROUP BY pid",
                        visible,
                    ).fetchall():
                        notice_counts[str(nr[0])] = int(nr[1] or 0)
            except Exception:
                notice_counts = {}
        for r in rows:
            entry = names[r["id"]]
            entry["auth_expired"] = bool(r["account"] in expired)
            entry["problem"] = str(_row_val(r, "problem", "") or "")
            entry["notice_count"] = int(notice_counts.get(r["id"], 0))
        digest = compute_harvest_digest(db, rows, now_dt=now_dt)
        diagnostics = {}
        health_7d = None
        matrix = None
        if not lite:
            diagnostics = (
                profiles.list_role_diagnostics(visible)
                if hasattr(profiles, 'list_role_diagnostics')
                else {}
            )
            health_7d = compute_health_7d(db, rows, diagnostics=diagnostics, dictionary=dictionary)
            matrix = compute_task_matrix(rows, dictionary=dictionary)

    enabled_pids = {r["id"] for r in rows if r["enabled"] and not r["problem"]}
    excluded_pids = {
        r["id"] for r in rows
        if r["problem"] or r["account"] in cooled or r["account"] in expired
    }
    eff_windows = role_quiet.effective_windows_by_role([dict(r) for r in rows], stored_quiet)
    # 实时叠加最新免打扰规则，消除后台看板 5s 发布节流导致的短暂延迟；
    # 基于 raw_due 投影，删除免打扰窗口时可立刻恢复原始到期时间与就绪状态。
    live_quiet = []
    live_quiet_pids = set()
    for r in rows:
        if not r["enabled"] or r["running"] or r["problem"]:
            continue
        if r["account"] in cooled or r["account"] in expired:
            continue
        q_until, q_label = role_quiet.active_quiet_until(now_dt, eff_windows.get(r["id"], []), task=None)
        if q_until:
            live_quiet_pids.add(r["id"])
            live_quiet.append({"pid": r["id"], "reason": q_label or "免打扰时段", "until": int(q_until.timestamp())})
    plan["quiet"] = live_quiet

    new_ready = []
    new_waiting = []
    for item in plan.get("ready", []):
        if item["pid"] in live_quiet_pids:
            continue
        base_ts = item.get("raw_due", item["due"])
        due_dt = datetime.fromtimestamp(base_ts, TZ)
        eff_dt, q_def, q_label = role_quiet.project_task_due(due_dt, now_dt, eff_windows.get(item["pid"], []), item["task"])
        if q_def:
            updated = {
                k: v for k, v in item.items()
                if k not in ("behind", "relay_next", "after_force_quit")
            }
            updated["raw_due"] = base_ts
            updated["due"] = int(eff_dt.timestamp())
            updated["quiet_until"] = int(eff_dt.timestamp())
            updated["quiet_label"] = q_label
            new_waiting.append(updated)
        else:
            updated = dict(item)
            updated["due"] = base_ts
            updated.pop("quiet_until", None)
            updated.pop("quiet_label", None)
            new_ready.append(updated)

    for item in plan.get("waiting", []):
        if item["pid"] in live_quiet_pids:
            continue
        base_ts = item.get("raw_due", item["due"])
        due_dt = datetime.fromtimestamp(base_ts, TZ)
        eff_dt, q_def, q_label = role_quiet.project_task_due(due_dt, now_dt, eff_windows.get(item["pid"], []), item["task"])
        updated = dict(item)
        if q_def:
            updated["raw_due"] = base_ts
            updated["due"] = int(eff_dt.timestamp())
            updated["quiet_until"] = int(eff_dt.timestamp())
            updated["quiet_label"] = q_label
            new_waiting.append(updated)
        else:
            updated["due"] = base_ts
            updated.pop("quiet_until", None)
            updated.pop("quiet_label", None)
            if "raw_due" in item and due_dt <= now_dt:
                new_ready.append(updated)
            else:
                new_waiting.append(updated)

    plan["ready"] = new_ready
    plan["waiting"] = sorted(new_waiting, key=lambda e: e["due"])
    nxt = next_upcoming(names, enabled_pids, eff_windows, excluded_pids=excluded_pids)
    for item in [*plan["ready"], *plan["waiting"], *logs] + ([live] if live else []) + ([nxt] if nxt else []):
        item["task_name"] = dictionary.get(item["task"], item["task"])
    now_epoch = int(time.time())
    if lite:
        return {
            "at": plan.get("at", 0),
            "now": now_epoch,
            "roles": names,
            "live": live,
            "service": plan.get("service"),
            "ready": plan["ready"],
            "next": nxt,
            "blocked": plan.get("blocked", []),
            "quiet": plan["quiet"],
            "digest": digest,
        }
    return {
        **plan,
        "roles": names,
        "live": live,
        "logs": logs,
        "now": now_epoch,
        "next": nxt,
        "digest": digest,
        "matrix": matrix,
        "health_7d": health_7d,
        "diagnostics": diagnostics,
    }
