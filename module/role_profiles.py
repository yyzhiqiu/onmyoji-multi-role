"""角色配置与运行状态。角色目录来自游戏「已有角色」，每个角色独立持久化。"""
import hashlib
import json
import os
import time
import unicodedata
import re
from datetime import datetime
from pathlib import Path
from filelock import FileLock
from module.role_store import database, D
from module.config.utils import read_file, write_file

CONFIG = D.parent
PATTERN = re.compile(r'r[0-9a-f]{24}\Z')

def profile_id(account, zone):
    return 'r' + hashlib.sha256((account + '\0' + zone).encode()).hexdigest()[:24]

def ensure_notices_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS role_notices (
      id INTEGER PRIMARY KEY,
      pid TEXT NOT NULL,
      task TEXT NOT NULL,
      at INTEGER NOT NULL,
      kind TEXT NOT NULL DEFAULT 'skipped',
      reason TEXT NOT NULL,
      next_run TEXT NOT NULL DEFAULT '',
      has_screenshot INTEGER NOT NULL DEFAULT 0,
      acked INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS role_notices_pid_acked ON role_notices(pid, acked, id)")


def diagnostic_frame_path(pid, task):
    return D / 'diagnostics' / f'{pid}-{task}.png'


def _task_translations():
    try:
        from module.role_board import translations
        return translations()
    except Exception:
        return {}


def add_notice(pid, task, reason, kind='skipped', next_run='', has_screenshot=None, db=None):
    if has_screenshot is None:
        try:
            has_screenshot = diagnostic_frame_path(pid, task).is_file()
        except OSError:
            has_screenshot = False
    now = int(time.time())

    def _write(conn):
        ensure_notices_table(conn)
        conn.execute(
            """INSERT INTO role_notices(pid, task, at, kind, reason, next_run, has_screenshot, acked)
               VALUES(?, ?, ?, ?, ?, ?, ?, 0)""",
            (pid, task, now, kind, str(reason)[:240], str(next_run or '')[:64], int(bool(has_screenshot))),
        )
        conn.execute(
            """DELETE FROM role_notices WHERE pid=? AND id NOT IN (
                   SELECT id FROM role_notices WHERE pid=? ORDER BY id DESC LIMIT 30
               )""",
            (pid, pid),
        )

    if db is not None:
        _write(db)
    else:
        with database() as conn:
            _write(conn)


def active_notices(pid, db=None):
    def _read(conn):
        ensure_notices_table(conn)
        rows = conn.execute(
            """SELECT id, task, at, kind, reason, next_run, has_screenshot
               FROM role_notices WHERE pid=? AND acked=0 ORDER BY id DESC LIMIT 10""",
            (pid,),
        ).fetchall()
        names = _task_translations()
        items = []
        for r in rows:
            task = r['task']
            try:
                shot = bool(r['has_screenshot']) or diagnostic_frame_path(pid, task).is_file()
            except OSError:
                shot = bool(r['has_screenshot'])
            items.append({
                'id': r['id'],
                'task': task,
                'task_name': names.get(task, task),
                'at': r['at'],
                'kind': r['kind'],
                'reason': r['reason'],
                'next_run': r['next_run'],
                'has_screenshot': shot,
            })
        return items

    if db is not None:
        return _read(db)
    with database() as conn:
        return _read(conn)


def initialize():
    with database() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS workspace (
          id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL,
          enabled INTEGER NOT NULL, problem TEXT NOT NULL DEFAULT '',
          running TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '',
          UNIQUE(account,zone))""")
        ensure_notices_table(db)
        try:
            from module.role_reauth import ensure_auth_table
            ensure_auth_table(db)
        except Exception:
            pass
    from module.role_board import initialize as init_board
    init_board()
    refresh()

def refresh():
    # 禁止扫描未完成时生成半套角色。一次性迁移仅继承两个原有参与者。
    with FileLock(str(D/'profiles.init.lock')), database() as db:
        migrated = db.execute("SELECT 1 FROM meta WHERE k='profiles_initialized'").fetchone()
        rows = list(db.execute("""SELECT a.id,a.selected,a.active,r.zone FROM acct a
          JOIN role r ON r.a=a.id WHERE a.present AND r.present"""))
        for row in rows:
            pid = profile_id(row['id'],row['zone'])
            if db.execute('SELECT 1 FROM workspace WHERE id=?',(pid,)).fetchone():
                continue
            inherit = not migrated and row['active'] and row['selected']==row['zone']
            data = read_file(CONFIG/'oas1.json')
            data.update(config_name=pid,running_task='')
            data['restart']['login_character_config']['character']=''
            for value in data.values():
                if isinstance(value,dict) and 'scheduler' in value:
                    if not inherit:
                        value['scheduler']['enable']=False
            write_file(CONFIG/(pid+'.json'),data)
            db.execute('INSERT INTO workspace(id,account,zone,enabled) VALUES(?,?,?,?)',
                       (pid,row['id'],row['zone'],int(bool(inherit))))
        if rows: db.execute("INSERT OR IGNORE INTO meta VALUES('profiles_initialized','1')")

ROLE_ROWS = """SELECT w.*,a.label,a.login,r.uid,r.name AS recognized_name,
    p.manual_name,p.ocr_at_edit,COALESCE(p.manual_name,r.name) AS name,COALESCE(p.archived_at,0) AS archived_at
    FROM workspace w JOIN acct a ON a.id=w.account JOIN role r ON r.a=a.id AND r.zone=w.zone
    LEFT JOIN role_preferences p ON p.a=w.account AND p.zone=w.zone"""
LOOKUP = ROLE_ROWS + " WHERE a.present AND r.present AND COALESCE(p.archived_at,0)=0"

def recycled():
    with database() as db:
        return [dict(row) for row in db.execute(ROLE_ROWS + " WHERE p.archived_at>0 ORDER BY p.archived_at DESC,w.rowid")]

def manage(pid, action, name=None, quiet_windows=None, copy_to_pids=None):
    if not PATTERN.fullmatch(pid):
        raise KeyError('未知角色')
    if action not in {'rename', 'archive', 'restore', 'set_quiet'}:
        raise ValueError('未知角色操作')
    if action == 'rename':
        if not isinstance(name, str) or len(name.strip()) > 32 or any(unicodedata.category(ch) == 'Cc' for ch in name):
            raise ValueError('角色名称最多 32 个字符，不能含换行或控制字符')
        name = name.strip() or None
    normalized_quiet = None
    target_pids = []
    if action == 'set_quiet':
        from module import role_quiet
        normalized_quiet = role_quiet.normalize_windows(quiet_windows)
        if copy_to_pids:
            if not isinstance(copy_to_pids, list):
                raise ValueError('同步目标角色格式无效')
            for tp in copy_to_pids:
                if not isinstance(tp, str) or not PATTERN.fullmatch(tp):
                    raise ValueError('同步目标包含无效角色')
                if tp != pid and tp not in target_pids:
                    target_pids.append(tp)
    with database() as db:
        # 和任务领取竞争时，只允许先获得写锁的一方成功，避免藏起一个仍在执行的角色。
        db.execute('BEGIN IMMEDIATE')
        row = db.execute(ROLE_ROWS + " WHERE w.id=?", (pid,)).fetchone()
        if not row:
            raise KeyError('角色不存在')
        k = (row['account'], row['zone'])
        if action == 'restore':
            db.execute('UPDATE role_preferences SET archived_at=0 WHERE a=? AND zone=? AND archived_at>0', k)
            return
        if row['archived_at']:
            if action == 'archive':
                return
            raise ValueError('角色在回收站，请先恢复')
        if action == 'set_quiet':
            from module import role_quiet
            stored_map = role_quiet.load_windows_map(db=db) if target_pids else {}
            role_quiet.save_windows(pid, normalized_quiet, db=db)
            for tp in target_pids:
                trow = db.execute(ROLE_ROWS + " WHERE w.id=?", (tp,)).fetchone()
                if trow and not trow['archived_at']:
                    merged = role_quiet.merge_windows(stored_map.get(tp, []), normalized_quiet)
                    role_quiet.save_windows(tp, merged, db=db)
            return
        if action == 'rename':
            db.execute("""INSERT INTO role_preferences(a,zone,manual_name,ocr_at_edit) VALUES(?,?,?,?)
                ON CONFLICT(a,zone) DO UPDATE SET manual_name=excluded.manual_name,
                ocr_at_edit=CASE WHEN excluded.manual_name IS NULL THEN NULL
                                ELSE COALESCE(role_preferences.ocr_at_edit, excluded.ocr_at_edit) END""",
                       (*k,name,row['recognized_name'] if name else None))
            return
        if row['running']:
            raise ValueError('该角色正在执行任务，请等本轮结束后再移入回收站')
        db.execute('UPDATE workspace SET enabled=0 WHERE id=?', (pid,))
        db.execute('UPDATE acct SET active=0,selected=NULL WHERE id=? AND selected=?', k)
        db.execute("""INSERT INTO role_preferences(a,zone,archived_at) VALUES(?,?,?)
            ON CONFLICT(a,zone) DO UPDATE SET archived_at=excluded.archived_at""", (*k,int(time.time())))

def available():
    with database() as db:
        return [dict(row) for row in db.execute(LOOKUP+' ORDER BY w.rowid')]

def get(pid):
    if not PATTERN.fullmatch(pid):raise KeyError('未知角色')
    with database() as db:
        row=db.execute(LOOKUP+' AND w.id=?',(pid,)).fetchone()
    if not row:raise KeyError('角色不存在或已不在游戏列表')
    return dict(row)

_RULE_TAG_CACHE = {}

_STAR_RULE_SHORT = {
    '6_only': '仅6★',
    '6_then_5': '先6后5',
    '5_then_6': '先5后6',
    '5_only': '仅5★',
}
_ORDER_SHORT = {
    'highest': '高',
    'lowest': '低',
}
_UTILIZE_RULE_SHORT = {
    'default': '优先斗鱼',
    'taiko_first': '优先太鼓',
    'kaiko': '仅太鼓',
    'fish': '仅斗鱼',
}
_FRIEND_LIST_SHORT = {
    'same_server': '同区',
    'different_server': '跨区',
    'same_then_cross': '先同后跨',
}
_DELEGATION_ITEMS = (
    ('miyoshino_painting', '弥助的画'),
    ('bird_feather', '鸟之羽'),
    ('find_earring', '寻找耳环'),
    ('cat_boss', '猫老大'),
    ('miyoshino', '接送弥助'),
    ('strange_trace', '奇怪的痕迹'),
)


def task_rule_summaries(cfg_dict):
    """从角色配置字典生成核心日常任务的简洁规则摘要，返回 {task: (enabled, summary)}。"""
    if not isinstance(cfg_dict, dict):
        return {}
    out = {}

    ka = cfg_dict.get('kekkai_activation')
    if isinstance(ka, dict):
        ka_en = bool((ka.get('scheduler') or {}).get('enable', False))
        ac = ka.get('activation_config') or {}
        ct = str(ac.get('card_type') or '太鼓')
        t_star = _STAR_RULE_SHORT.get(str(ac.get('taiko_star_rule') or '6_then_5'), str(ac.get('taiko_star_rule') or '先6后5'))
        t_ord = _ORDER_SHORT.get(str(ac.get('taiko_order') or 'lowest'), '低')
        f_star = _STAR_RULE_SHORT.get(str(ac.get('fish_star_rule') or '6_only'), str(ac.get('fish_star_rule') or '仅6★'))
        f_ord = _ORDER_SHORT.get(str(ac.get('fish_order') or 'highest'), '高')
        if ct == '太鼓':
            ka_txt = f'仅太鼓({t_star}·{t_ord})'
        elif ct == '斗鱼':
            ka_txt = f'仅斗鱼({f_star}·{f_ord})'
        elif ct == 'taiko_then_fish':
            ka_txt = f'太鼓({t_star}·{t_ord})→斗鱼({f_star}·{f_ord})'
        elif ct == 'fish_then_taiko':
            ka_txt = f'斗鱼({f_star}·{f_ord})→太鼓({t_star}·{t_ord})'
        else:
            ka_txt = ct
        out['KekkaiActivation'] = (ka_en, ka_txt)

    ku = cfg_dict.get('kekkai_utilize')
    if isinstance(ku, dict):
        ku_en = bool((ku.get('scheduler') or {}).get('enable', False))
        uc = ku.get('utilize_config') or {}
        u_rule = _UTILIZE_RULE_SHORT.get(str(uc.get('utilize_rule') or 'default'), str(uc.get('utilize_rule') or '优先斗鱼'))
        f_list = _FRIEND_LIST_SHORT.get(str(uc.get('select_friend_list') or 'same_server'), '')
        s_cls = str(uc.get('shikigami_class') or 'N')
        if s_cls == 'MATERIAL':
            s_cls = '素材'
        parts = [p for p in (u_rule, f_list, s_cls) if p]
        out['KekkaiUtilize'] = (ku_en, ' · '.join(parts))

    ab = cfg_dict.get('area_boss')
    if isinstance(ab, dict):
        ab_en = bool((ab.get('scheduler') or {}).get('enable', False))
        boss = ab.get('boss') or {}
        parts = []
        floor = str(boss.get('reward_floor') or '').strip()
        if floor:
            parts.append(floor)
        num = boss.get('boss_number')
        if isinstance(num, int) and not isinstance(num, bool) and num > 0:
            parts.append(f'{num}只')
        if boss.get('use_collect'):
            parts.append('优先收藏')
        if boss.get('boss_reward'):
            parts.append('领奖励')
        if parts:
            out['AreaBoss'] = (ab_en, ' · '.join(parts))

    dl = cfg_dict.get('delegation')
    if isinstance(dl, dict):
        dl_en = bool((dl.get('scheduler') or {}).get('enable', False))
        dc = dl.get('delegation_config') or {}
        if isinstance(dc, dict) and dc:
            picked = [label for key, label in _DELEGATION_ITEMS if dc.get(key)]
            if not picked:
                dl_txt = '未勾选委派项'
            elif len(picked) <= 3:
                dl_txt = ' / '.join(picked)
            else:
                dl_txt = ' / '.join(picked[:3]) + f' 等{len(picked)}项'
            out['Delegation'] = (dl_en, dl_txt)

    de = cfg_dict.get('demon_encounter')
    if isinstance(de, dict):
        de_en = bool((de.get('scheduler') or {}).get('enable', False))
        best_cfg = de.get('best_demon_boss_config') or {}
        is_best = isinstance(best_cfg, dict) and any(
            bool(v) for k, v in best_cfg.items() if str(k).endswith(('_select', '_enable'))
        )
        parts = ['极逢魔' if is_best else '常规逢魔']
        buy = de.get('box_buy_config') or {}
        if isinstance(buy, dict):
            if buy.get('box_buy_sushi'):
                parts.append('买体力')
            if buy.get('box_buy_amulet'):
                parts.append('买蓝票')
        soul_on = bool((de.get('demon_soul_config') or {}).get('enable')) or bool(
            (de.get('best_demon_soul_config') or {}).get('enable')
        )
        if soul_on:
            parts.append('换御魂')
        out['DemonEncounter'] = (de_en, ' · '.join(parts))

    ht = cfg_dict.get('hunt')
    if isinstance(ht, dict):
        ht_en = bool((ht.get('scheduler') or {}).get('enable', False))
        ht_time = ht.get('hunt_time') or {}
        parts = []
        kirin = str(ht_time.get('kirin_time') or '').strip()[:5]
        nether = str(ht_time.get('netherworld_time') or '').strip()[:5]
        if kirin:
            parts.append(f'麒麟 {kirin}')
        if nether:
            parts.append(f'阴界 {nether}')
        if parts:
            out['Hunt'] = (ht_en, ' · '.join(parts))

    return out


kekkai_rule_summaries = task_rule_summaries


def read_task_summaries(pid):
    """按文件 mtime 缓存读取角色任务规则摘要。"""
    path = CONFIG / (pid + '.json')
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return {}
    cached = _RULE_TAG_CACHE.get(pid)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        raw = read_file(path)
    except Exception:
        return {}
    summaries = task_rule_summaries(raw)
    _RULE_TAG_CACHE[pid] = (mtime, summaries)
    return summaries


read_kekkai_summaries = read_task_summaries


def read_rule_tags(pid):
    """返回角色首页展示的已启用结界规则短标签列表。"""
    summaries = read_kekkai_summaries(pid)
    tags = []
    if 'KekkaiActivation' in summaries and summaries['KekkaiActivation'][0]:
        tags.append('挂卡: ' + summaries['KekkaiActivation'][1])
    if 'KekkaiUtilize' in summaries and summaries['KekkaiUtilize'][0]:
        tags.append('蹭卡: ' + summaries['KekkaiUtilize'][1])
    return tags


def copy_task_groups(target_pid, task_key, groups_patch):
    """仅复制任务的非调度配置分组到目标角色，绝不改动目标角色的 scheduler 与启用开关。"""
    if not PATTERN.fullmatch(target_pid):
        raise KeyError('未知目标角色')
    path = CONFIG / (target_pid + '.json')
    if not path.is_file():
        raise FileNotFoundError(f'目标角色配置文件不存在：{target_pid}')
    safe_patch = {
        grp: dict(vals)
        for grp, vals in (groups_patch or {}).items()
        if grp != 'scheduler' and isinstance(vals, dict)
    }
    if not safe_patch:
        return False
    with FileLock(str(path) + '.merge.lock'):
        disk = read_file(path)
        if not isinstance(disk, dict):
            disk = {}
        task_section = dict(disk.get(task_key) or {})
        for grp, vals in safe_patch.items():
            grp_section = dict(task_section.get(grp) or {})
            grp_section.update(vals)
            task_section[grp] = grp_section
        disk[task_key] = task_section
        write_file(path, disk)
    _RULE_TAG_CACHE.pop(target_pid, None)
    return True


def public(row, notices=None, effective_quiet=None):
    from module.role_displacement import cooling
    from module import role_quiet
    result = {k:row[k] for k in ('id','label','zone','name','recognized_name','manual_name','archived_at','enabled','problem','running','account')}
    until = cooling().get(row['account'])
    result['cooldown'] = datetime.fromtimestamp(until).strftime('%H:%M') if until else ''
    items = notices if notices is not None else active_notices(row['id'])
    result['notices'] = items
    result['notice_count'] = len(items)
    auth_info = None
    try:
        from module.role_reauth import expired_accounts
        auth_info = expired_accounts().get(row['account'])
    except Exception:
        pass
    result['auth_expired'] = bool(auth_info)
    result['auth_provider'] = auth_info['provider'] if auth_info else ''
    result['auth_reason'] = auth_info['reason'] if auth_info else ''
    result['auth_expired_at'] = int(auth_info['at']) if auth_info else 0
    result['rule_tags'] = read_rule_tags(row['id'])
    own_quiet = role_quiet.load_windows_map().get(row['id'], []) if effective_quiet is None else [w for w in effective_quiet if not w.get('inherited_from')]
    eff_quiet = effective_quiet if effective_quiet is not None else own_quiet
    q_until, q_label = role_quiet.active_quiet_until(datetime.now(), eff_quiet, task=None)
    result['quiet_windows'] = own_quiet
    result['quiet_inherited'] = [w for w in eff_quiet if w.get('inherited_from')]
    result['quiet_until'] = int(q_until.timestamp()) if q_until else 0
    result['quiet_until_hm'] = q_until.strftime('%H:%M') if q_until else ''
    result['quiet_label'] = q_label if q_until else ''
    return result

def set_enabled(pid,enabled):
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute(LOOKUP+' AND w.id=?',(pid,)).fetchone()
        if not row:
            raise ValueError('角色不在当前列表，无法启用调度')
        if enabled and row['problem']:
            raise ValueError('请先在角色首页核对上次运行结果')
        db.execute('UPDATE workspace SET enabled=? WHERE id=?',(int(enabled),pid))

def acknowledge(pid, action='ack', resume=False, task=None, notice_id=None):
    if action not in {'ack', 'retry'}:
        raise ValueError('未知核对操作')
    row=get(pid)
    if action == 'retry':
        if not re.fullmatch(r'[A-Za-z0-9_]+', str(task or '')):
            raise ValueError('无效任务名称')
        if row['problem'] and row['running']:
            raise ValueError('此角色还有任务执行中')
        with database() as db:
            ensure_notices_table(db)
            if notice_id is not None:
                db.execute("UPDATE role_notices SET acked=1 WHERE pid=? AND (id=? OR task=?) AND acked=0",
                           (pid, int(notice_id), task))
            else:
                db.execute("UPDATE role_notices SET acked=1 WHERE pid=? AND task=? AND acked=0", (pid, task))
            db.execute("DELETE FROM meta WHERE k=?", (f'task_soft_fail:{pid}:{task}',))
            db.execute("UPDATE history SET status='允许重试' WHERE a=? AND zone=? AND task=? AND status='待核对'",
                       (row['account'], row['zone'], task))
            if row['problem'] and resume:
                changed = db.execute("UPDATE workspace SET problem='', enabled=1 WHERE id=? AND running='' AND problem<>''",
                                     (pid,)).rowcount
                if changed:
                    db.execute("UPDATE history SET status='允许重试' WHERE a=? AND zone=? AND status='待核对'",
                               (row['account'], row['zone']))
        from module.config.config import Config
        Config(pid).task_delay(task=task, success=True, target=datetime.now())
        return
    with database() as db:
        ensure_notices_table(db)
        if notice_id is not None:
            db.execute("UPDATE role_notices SET acked=1 WHERE pid=? AND id=? AND acked=0", (pid, int(notice_id)))
        else:
            db.execute("UPDATE role_notices SET acked=1 WHERE pid=? AND acked=0", (pid,))
        if row['problem']:
            if row['running']:
                raise ValueError('此角色还有任务执行中')
            changed=db.execute(
                "UPDATE workspace SET problem='', enabled=CASE WHEN ? THEN 1 ELSE enabled END WHERE id=? AND running='' AND problem<>''",
                (int(bool(resume)), pid),
            ).rowcount
            if changed:
                db.execute("""UPDATE history SET status='允许重试' WHERE a=? AND zone=? AND status='待核对'""",(row['account'],row['zone']))

def recover():
    with database() as db:
        ensure_notices_table(db)
        from module import role_board as board
        for row in db.execute("SELECT id,account,zone,running FROM workspace WHERE running<>''").fetchall():
            board.add(db,row['id'],row['running'],board.recent_phase(db,row['id']),"提醒","调度服务重启，上次运行已平滑释放，稍后按计划继续")
            db.execute("UPDATE history SET status='允许重试' WHERE a=? AND zone=? AND task=? AND status='待核对'",
                       (row['account'], row['zone'], row['running']))
        db.execute("""UPDATE workspace SET running='',due='' WHERE running<>''""")

def select_job(pid,command,due):
    with database() as db:
        selected=db.execute("""UPDATE workspace SET running=?,due=? WHERE id=? AND enabled AND problem='' AND running='' AND NOT EXISTS (SELECT 1 FROM role_preferences p WHERE p.a=workspace.account AND p.zone=workspace.zone AND p.archived_at>0)""",
                               (command,due,pid)).rowcount
        if selected:
            from module.role_board import add
            add(db,pid,command,"准备","信息","已领取任务，等待使用模拟器")
        return bool(selected)

def release(pid,problem=''):
    with database() as db:
        db.execute("""UPDATE workspace SET running='',due='',problem=?,enabled=CASE WHEN ?<>'' THEN 0 ELSE enabled END WHERE id=?""",
                   (problem,problem,pid))

def serialized(model):
    return json.loads(json.dumps(model.dict(),default=str))

def merge_changes(previous,updated,disk):
    # 只覆盖当前调用实际改过的字段，保留另一个标签页或调度器刚写入的参数。
    if all(isinstance(v,dict) for v in (previous,updated,disk)):
        result=dict(disk)
        for k in previous.keys()-updated.keys(): result.pop(k,None)
        for k,v in updated.items():
            if k not in previous:result[k]=v
            elif v!=previous[k]:result[k]=merge_changes(previous[k],v,result.get(k))
        return result
    return updated

def save_model(model):
    current=serialized(model)
    previous=getattr(model,'_workspace_baseline',None)
    if previous is None:raise RuntimeError('角色配置缺少原始版本')
    if previous==current:return
    path=CONFIG/(model.config_name+'.json')
    with FileLock(str(path)+'.merge.lock'):
        write_file(path,merge_changes(previous,current,read_file(path)))
    object.__setattr__(model,'_workspace_baseline',current)
