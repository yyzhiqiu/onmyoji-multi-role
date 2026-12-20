"""多角色调度看板。队列由调度进程发布，网页仅查询。"""
import json
import re
import time
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from module import role_profiles as profiles
from module.role_store import database

TZ = ZoneInfo("Asia/Shanghai")
LIMIT = 2000


def reason(raw):
    raw = " ".join(str(raw).split())[:450]
    repeat=re.search(r"Too many click for a button: ([A-Za-z_0-9]+)",raw)
    if repeat:
        button=repeat[1]
        if button=="REWARDS_REWARDS_CHAT":return "委派奖励详情连续点击聊天，未能完成领奖"
        if button=="UI_UI_BACK_YELLOW":return "反复点击返回，游戏仍未离开当前页面，已触发连点保护"
        slot=re.fullmatch(r"shikigami_left_([1-7])",button)
        if slot:return f"反复点击第 {slot[1]} 个式神，已触发连点保护"
        return "同一按钮反复点击仍未完成，已触发连点保护，详见角色日志"
    if "Cannot goto page[page_main]" in raw:return "无法从当前游戏画面返回庭院"
    if "Cannot goto page[page_delegation]" in raw:return "无法进入式神委派列表"
    if "Cannot goto page[page_guild]" in raw:
        return "未能进入阴阳寮页面"
    if "RequestHumanTakeover" in raw and not re.search(r"[\u4e00-\u9fff]", raw):
        return "游戏页面未能恢复，需要人工核对"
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
    db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
               (int(time.time()) if at is None else at, pid, task, phase, level, detail))
    db.execute("DELETE FROM schedule_events WHERE id <= (SELECT MAX(id)-? FROM schedule_events)", (LIMIT,))


def record(pid, task, phase, level, detail):
    with database() as db:
        add(db,pid,task,phase,level,detail)


def recent_phase(db, pid):
    row=db.execute("SELECT phase FROM schedule_events WHERE pid=? ORDER BY id DESC LIMIT 1",(pid,)).fetchone()
    return row[0] if row else "准备"


def failure(pid, task, exc):
    with database() as db:
        phase=recent_phase(db,pid)
        add(db,pid,task,phase,"异常",reason(f"{type(exc).__name__}: {exc}"))


def import_recent(db):
    # 原始日志能区分进游戏前、执行中失败。没有明确阶段的历史记录不推测。
    events=[]
    rows=list(db.execute("SELECT id,account,zone FROM workspace"))
    today=datetime.now(TZ).date()
    for row in rows:
        pid=row["id"]
        if not profiles.PATTERN.fullmatch(pid):continue
        for day in (today-timedelta(days=1),today):
            path=Path("log")/f"{day}_{pid}.txt"
            if not path.is_file():continue
            task=None
            with path.open(encoding="utf8",errors="replace") as source:
                for line in source:
                    if "角色任务" not in line:continue
                    date=re.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)",line)
                    if not date:continue
                    start=re.search(r"角色任务 \| .*? \| (\w+) \| 核对角色",line)
                    if start:
                        task=start.group(1);phase="切号";item=("信息","开始切换并核对角色")
                    elif not task:continue
                    elif "身份核对成功，开始" in line:
                        phase="执行任务";item=("信息","身份核对通过，开始执行")
                    elif "角色任务停止 |" in line:
                        item=("异常",reason(line.split("角色任务停止 |",1)[1]))
                    elif " | 结束" in line:
                        phase="结束"
                        at=int(datetime.fromisoformat(date[1]).replace(tzinfo=TZ).timestamp())
                        # 只关联同角色、任务和结束时刻都吻合的历史结果。
                        previous=db.execute("""SELECT status FROM history WHERE a=? AND zone=? AND task=?
                            AND abs(CAST(strftime('%s',stamp) AS INTEGER)-?)<=2 ORDER BY stamp DESC LIMIT 1""",
                            (row["account"],row["zone"],task,at)).fetchone()
                        result=previous[0] if previous else "本轮执行结束，详见角色日志"
                        item=("提醒" if result.startswith("失败") else "信息",result)
                    else:continue
                    at=int(datetime.fromisoformat(date[1]).replace(tzinfo=TZ).timestamp())
                    events.append((at,pid,task,phase,*item))
                    if item[0]=="异常" or phase=="结束":task=None
    for at,pid,task,phase,level,detail in sorted(events,key=lambda x:x[0])[-LIMIT:]:
        add(db,pid,task,phase,level,detail,at)


last_publish=0.
def publish(plan):
    global last_publish
    if time.monotonic()-last_publish<5:return
    with database() as db:
        body=json.dumps({"at":int(time.time()),**plan},ensure_ascii=False,separators=(",",":"))
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('board_plan',?)",(body,))
    last_publish=time.monotonic()



def next_upcoming(names, enabled=None, eff_windows=None):
    """下一单未到点的任务：扫各角色配置里已启用任务的 next_run，取最早的未来项。
    enabled 给出时只算其中调度已开启的角色（workspace enabled=1），
    面板上暂停的角色不再顶到顶栏；同时计入角色/任务级免打扰顺延。"""
    from module import role_quiet
    best = None
    now = datetime.now(TZ)
    for pid in names:
        if enabled is not None and pid not in enabled:
            continue
        try:
            data = json.loads((profiles.CONFIG / (pid + '.json')).read_text(encoding='utf-8'))
        except Exception:
            continue
        role_wins = (eff_windows or {}).get(pid, [])
        for task, value in data.items():
            if not isinstance(value, dict):
                continue
            sched = value.get('scheduler')
            if not isinstance(sched, dict) or not sched.get('enable'):
                continue
            nr = sched.get('next_run')
            if not nr:
                continue
            try:
                dt = datetime.fromisoformat(str(nr)).replace(tzinfo=TZ)
            except ValueError:
                continue
            command = ''.join(w.capitalize() for w in task.split('_'))
            eff_dt, _, _ = role_quiet.project_task_due(dt, now, role_wins, command)
            if eff_dt < now:
                continue
            if best is None or eff_dt < best[0]:
                best = (eff_dt, pid, command)
    if best is None:
        return None
    dt, pid, command = best
    return {'pid': pid, 'task': command, 'due': int(dt.timestamp())}


def overview(pid="", errors=False):
    from module import role_quiet
    dictionary=translations()
    with database() as db:
        row=db.execute("SELECT v FROM meta WHERE k='board_plan'").fetchone()
        plan=json.loads(row[0]) if row else {"at":0,"ready":[],"waiting":[],"blocked":[],"quiet":[],"idle":[]}
        plan.setdefault("quiet", [])
        rows=list(db.execute(profiles.LOOKUP+" ORDER BY w.rowid"))
        names={r["id"]:{"name":r["name"],"zone":r["zone"]} for r in rows}
        # 上次队列快照可能早于移入回收站的操作，返回前按当前可见角色再次过滤。
        for group in ('ready','waiting','blocked','quiet'):
            plan[group] = [item for item in plan.get(group, []) if item['pid'] in names]
        plan['idle'] = [key for key in plan['idle'] if key in names]
        live=None
        for r in rows:
            if not r["running"]:continue
            start=db.execute("SELECT id,at FROM schedule_events WHERE pid=? AND phase='准备' AND level='信息' ORDER BY id DESC LIMIT 1",(r["id"],)).fetchone()
            last=db.execute("SELECT phase,detail FROM schedule_events WHERE pid=? AND id>=? ORDER BY id DESC LIMIT 1",
                            (r["id"],start["id"] if start else 0)).fetchone()
            live={"pid":r["id"],"task":r["running"],"start":start["at"] if start else None,
                  "phase":last["phase"] if last else "准备","detail":last["detail"] if last else ""}
            if r["due"]:
                # 领取任务与下一次发布队列之间，先去掉刚开始执行的那一项。
                active_due=int(datetime.fromisoformat(r["due"]).replace(tzinfo=TZ).timestamp())
                plan["ready"]=[q for q in plan["ready"] if (q["pid"],q["task"],q["due"])!=(r["id"],r["running"],active_due)]
            break
        visible = list(names)
        where = ['pid IN (' + ','.join('?' for _ in visible) + ')'] if visible else ['0']
        args = visible.copy()
        if pid:where.append("pid=?");args.append(pid)
        if errors:where.append("level IN ('异常','提醒')")
        sql="SELECT at,pid,task,phase,level,detail FROM schedule_events"
        if where:sql+=" WHERE "+" AND ".join(where)
        logs=[dict(x) for x in db.execute(sql+" ORDER BY id DESC LIMIT 60",args)]
    enabled_pids = {r["id"] for r in rows if r["enabled"]}
    eff_windows = role_quiet.effective_windows_by_role([dict(r) for r in rows], role_quiet.load_windows_map())
    # 实时叠加最新免打扰规则，消除后台看板 5s 发布节流导致的短暂延迟。
    now_dt = datetime.now(TZ)
    live_quiet = []
    live_quiet_pids = set()
    for r in rows:
        if not r["enabled"] or r["running"] or r["problem"]:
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
        due_dt = datetime.fromtimestamp(item["due"], TZ)
        eff_dt, q_def, q_label = role_quiet.project_task_due(due_dt, now_dt, eff_windows.get(item["pid"], []), item["task"])
        if q_def:
            updated = {k: v for k, v in item.items() if k != "behind"}
            updated["due"] = int(eff_dt.timestamp())
            updated["quiet_until"] = int(eff_dt.timestamp())
            updated["quiet_label"] = q_label
            new_waiting.append(updated)
        else:
            new_ready.append(item)
    for item in plan.get("waiting", []):
        if item["pid"] in live_quiet_pids:
            continue
        due_dt = datetime.fromtimestamp(item["due"], TZ)
        eff_dt, q_def, q_label = role_quiet.project_task_due(due_dt, now_dt, eff_windows.get(item["pid"], []), item["task"])
        updated = dict(item)
        if q_def:
            updated["due"] = int(eff_dt.timestamp())
            updated["quiet_until"] = int(eff_dt.timestamp())
            updated["quiet_label"] = q_label
        else:
            updated.pop("quiet_until", None)
            updated.pop("quiet_label", None)
        new_waiting.append(updated)
    plan["ready"] = new_ready
    plan["waiting"] = sorted(new_waiting, key=lambda e: e["due"])
    nxt = next_upcoming(names, enabled_pids, eff_windows)
    for item in [*plan["ready"],*plan["waiting"],*logs]+([live] if live else [])+([nxt] if nxt else []):
        item["task_name"]=dictionary.get(item["task"],item["task"])
    return {**plan,"roles":names,"live":live,"logs":logs,"now":int(time.time()),"next":nxt}
