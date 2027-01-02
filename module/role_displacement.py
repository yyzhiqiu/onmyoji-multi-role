"""区分明确的其他设备登录提示与普通掉线，可跨进程恢复账号冷却。"""
from datetime import timedelta
from functools import lru_cache
import hashlib
import os
import re
import threading
import time

from module.logger import logger
from module.role_clock import TZ, from_timestamp_shanghai, now_shanghai, to_shanghai
from module.role_store import database

try:
    from module.exception import OrchestratorSignalError as _OrchestratorSignalError
except ImportError:
    class _OrchestratorSignalError(RuntimeError):
        pass

COOLDOWN = 600
INTERRUPTED = '其他设备登录，等待核对'


class SessionDisplaced(_OrchestratorSignalError):
    pass


class DialogInWay(_OrchestratorSignalError):
    pass


class GameOffline(_OrchestratorSignalError):
    pass


class EntryUnavailable(_OrchestratorSignalError):
    pass


OFFLINE_INTERRUPTED = '普通断线，等待核对'


@lru_cache(maxsize=1)
def offline_markers():
    import cv2
    from pathlib import Path
    ref = Path(__file__).resolve().parents[1] / 'rotation_reference'
    return [(x, y, cv2.imread(str(ref / (name + '.png'))))
            for name, x, y in [('offline-body', 439, 307), ('offline-ok', 589, 382)]]


def offline_notice(im, bgr=False):
    import cv2
    if im is None or im.shape[:2] != (720, 1280):
        return False
    for x, y, marker in offline_markers():
        h, w = marker.shape[:2]
        crop = im[y - 4:y + h + 4, x - 4:x + w + 4]
        if not bgr:
            crop = crop[:, :, ::-1]
        if cv2.matchTemplate(crop, marker, cv2.TM_SQDIFF_NORMED).min() > .024:
            return False
        # 确认框底色相同，必须同时匹配文字笔画，避免把异地登录等提示当成普通断线。
        if cv2.matchTemplate(crop, marker, cv2.TM_CCOEFF_NORMED).max() < .93:
            return False
    return True


@lru_cache(maxsize=1)
def entry_markers():
    import cv2
    from pathlib import Path
    directory = Path(__file__).resolve().parents[1] / 'rotation_reference'
    return [(message, cv2.imread(str(directory / (name + '.png')), cv2.IMREAD_GRAYSCALE))
            for name, message in [('entry-maintenance', '游戏提示服务器维护中'),
                                  ('entry-update', '游戏提示客户端需要更新')]]


def entry_unavailable(im):
    import cv2
    gray = cv2.cvtColor(im[210:269, 355:934], cv2.COLOR_BGR2GRAY)
    for message, pattern in entry_markers():
        if cv2.matchTemplate(gray, pattern, cv2.TM_CCOEFF_NORMED).max() >= .80:
            return message
    return None


def service_pause():
    with database() as db:
        row = db.execute("SELECT v FROM meta WHERE k='game_service_pause'").fetchone()
    if row:
        until, reason = row[0].split('|', 1)
        if int(until) > time.time():
            return int(until), reason
    return None


HANDOFF_RETRY_MINUTES = 2


def service_retry_at(now, reason):
    local = to_shanghai(now)
    nine = local.replace(hour=9, minute=0, second=0, microsecond=0)
    if reason == '游戏提示服务器维护中' and local.weekday() == 2 and local < nine:
        return int(nine.timestamp())
    if reason.startswith('模拟器交接等待'):
        return int((local + timedelta(minutes=HANDOFF_RETRY_MINUTES)).timestamp())
    return int((local + timedelta(minutes=10)).timestamp())


def defer_service(reason):
    until = service_retry_at(now_shanghai(), reason)
    with database() as db:
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('game_service_pause',?)", (str(until) + '|' + reason,))
    return until


def reconnect_before_login():
    from module.role_vision import frame, tap
    if not offline_notice(frame(), bgr=True):
        return
    with database() as db:
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
    if owner and owner[0] in cooling():
        raise DialogInWay('当前账号仍在异地登录冷却，暂不重连')
    logger.info('游戏提示服务器连接已断开，已确认普通断线，点击重连')
    tap(640, 405)
    end = time.monotonic() + 55
    stable = 0
    while time.monotonic() < end:
        if offline_notice(frame(), bgr=True):
            stable = 0
        else:
            stable += 1
            if stable >= 3:
                time.sleep(3)
                logger.info('断线提示已消失，重新核对目标角色')
                return
        time.sleep(1)
    raise GameOffline('游戏断线弹窗在点击重连后仍未消失')


_DISPLACED_INIT_LOCK = threading.RLock()
_INITIALIZED_DISPLACED_DBS: dict[str, tuple[int, int]] = {}


def _conn_file_identity(db) -> tuple[str, tuple[int, int]] | None:
    try:
        rows = db.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row[1] == 'main' and row[2]:
                path = os.path.realpath(row[2])
                st = os.stat(path)
                if st.st_size > 0:
                    return path, (st.st_dev, st.st_ino)
    except Exception:
        pass
    return None


def _reset_displaced_cache(resolved_path: str | None) -> None:
    with _DISPLACED_INIT_LOCK:
        if resolved_path is None:
            _INITIALIZED_DISPLACED_DBS.clear()
        else:
            _INITIALIZED_DISPLACED_DBS.pop(resolved_path, None)


try:
    from module.role_store import register_schema_reset_hook as _reg_reset
    _reg_reset(_reset_displaced_cache)
except Exception:
    pass


def ensure_displacement_table(db) -> None:
    ident = _conn_file_identity(db)
    if ident is not None and _INITIALIZED_DISPLACED_DBS.get(ident[0]) == ident[1]:
        return
    with _DISPLACED_INIT_LOCK:
        ident = _conn_file_identity(db)
        if ident is not None and _INITIALIZED_DISPLACED_DBS.get(ident[0]) == ident[1]:
            return
        db.execute("""CREATE TABLE IF NOT EXISTS displaced_account
            (account TEXT PRIMARY KEY, until REAL NOT NULL, pending INTEGER NOT NULL)""")
        if not getattr(db, 'in_transaction', False):
            new_ident = _conn_file_identity(db)
            if new_ident is not None:
                _INITIALIZED_DISPLACED_DBS[new_ident[0]] = new_ident[1]


def initialize():
    with database() as db:
        ensure_displacement_table(db)


def cooling(db=None):
    now_ts = time.time()
    if db is not None:
        ensure_displacement_table(db)
        return dict(db.execute('SELECT account,until FROM displaced_account WHERE until>?', (now_ts,)))
    with database() as conn:
        ensure_displacement_table(conn)
        return dict(conn.execute('SELECT account,until FROM displaced_account WHERE until>?', (now_ts,)))


def login_key(name):
    return hashlib.sha256(name.encode()).hexdigest()[:24]


def set_owner(account):
    with database() as db:
        db.execute("INSERT OR REPLACE INTO meta VALUES('emulator_login_account',?)", (account,))


def before_login(name):
    account = login_key(name)
    if account in cooling():
        raise SessionDisplaced('该网易登录账号仍在冷却，暂不登录')
    set_owner(account)


def explicit_displacement(text):
    text = re.sub(r'[\s，。,.：:！!；;]', '', text)
    text = text.replace('帳號', '账号').replace('帳戶', '账户').replace('裝置', '设备').replace('登入', '登录')
    if re.search('是否允许|尝试登录|申请登录|登录请求|验证码', text):
        return False
    match = re.search(
        r'(?:您的?|你的?|本)?(?:帐号|账号|帐户|账户|角色)(?:已(?:经)?|正在|当前)?(?:在|于|被)(?:其他|其它|另一(?:台|部)?|别的)(?:设备|装置|客户端|手机|地方|地点|位置|终端)(?:上)?(?:已|被|成功)?(?:登录|登陆)'
        r'|(?:帐号|账号|帐户|账户)(?:已经|已|正在)(?:在)?(?:别处|他处|異地|异地)(?:登录|登陆)'
        r'|(?:其他|其它)(?:设备|客户端)(?:已|正在)(?:登录|登陆)(?:了)?(?:您的|你的)(?:帐号|账号)', text)
    # 明确通知后可能附有“如果不是您本人……”；只排除条件句中的假设登录。
    return bool(match and not re.search(r'(?:如果|假如|若|当)$', text[:match.start()]))


SAFE_ACTIONS = {'确定', '确认', '知道了', '我知道了', '取消', '返回登录', '返回登录界面', '切换账号', '重新登录'}


def parse_words(words):
    content = ''.join(text for text, x, y in words if y < 485)
    if not explicit_displacement(content):
        return None
    actions = {text: (x, y) for text, x, y in words if text in SAFE_ACTIONS and y >= 290}
    return content, actions


target = None
observed_at = 0.0
last_view = None
last_decision = None


def arm(row):
    global target, observed_at, last_view, last_decision
    target = row
    observed_at = 0.0
    last_view = None
    last_decision = None


def popup(im, bgr=False, force=False):
    global observed_at, last_view, last_decision
    import cv2
    import numpy as np
    now = time.monotonic()
    if not force and now - observed_at < 0.7:
        return None
    observed_at = now
    # 游戏聊天位于画面顶部，排除聊天、系统栏和底部操作区，仅阅读中央的弹窗。
    # 真正异地登录弹窗会在四周覆盖暗色遮罩（左右边栏均低于 ~82），
    # 避免寮突破/结界/商店等浅色羊皮纸界面（sides ~90+）每帧误触发 4s 全屏 OCR。
    rgb = im[:, :, ::-1] if bgr else im
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    center = grey[220:460, 360:920]
    sides = np.concatenate((grey[220:460, 45:195], grey[220:460, 1085:1235]), axis=1)
    bright_modal = center.mean() > sides.mean() + 40 and sides.mean() < 82
    if bright_modal and not force and getattr(grey, 'ndim', 0) == 2 and getattr(grey, 'shape', (0, 0))[0] >= 700:
        # 校验上下边缘同样被弹窗遮罩压暗，排除仅有左右边框较暗的普通玩法界面
        top_strip = grey[0:85, 220:1060]
        bot_strip = grey[620:720, 220:1060]
        if float(top_strip.mean()) > 95 and float(bot_strip.mean()) > 95:
            bright_modal = False
    if not force and not bright_modal:
        from tasks.GlobalGame.assets import GlobalGameAssets as G
        if not (G.I_UI_CONFIRM.match(rgb) or G.I_UI_CONFIRM_SAMLL.match(rgb)):
            return None
    thumb = cv2.resize(grey[200:555, 270:1010], (128, 64), interpolation=cv2.INTER_AREA)
    if not force and last_view is not None and getattr(thumb, 'shape', None) == getattr(last_view, 'shape', None):
        diff = cv2.absdiff(thumb, last_view)
        if float(diff.mean()) < 2.0 and float(np.percentile(diff, 95)) < 12.0 and float(diff.max()) < 35.0:
            return last_decision
    last_view = thumb
    from module.ocr.models import get_ocr_model
    crop = np.ascontiguousarray(rgb[170:565, 212:1068, ::-1])
    ocr_scale = 1.0
    nd_type = getattr(np, 'ndarray', None)
    if nd_type is not None and isinstance(crop, nd_type) and crop.ndim == 3 and crop.shape[1] >= 600:
        # 弹窗提示字号较大，缩放到 0.7x 可将 CPU OCR 耗时减半以上且保持高识别率
        ocr_scale = 0.7
        crop = cv2.resize(crop, (int(crop.shape[1] * ocr_scale), int(crop.shape[0] * ocr_scale)), interpolation=cv2.INTER_AREA)
    words = []
    for obj in get_ocr_model().detect_and_ocr(crop):
        if obj.score > .78:
            x, y = obj.box.mean(axis=0)
            words.append((obj.ocr_text.replace(' ', ''), int(x / ocr_scale) + 212, int(y / ocr_scale) + 170))
    last_decision = parse_words(words)
    return last_decision


def _resolve_displaced_identity(db, account: str, target_row, *, verified_yard_raw: str = '') -> tuple[str, str]:
    """Resolve the displaced role's (pid, role_label) belonging to ``account`` instead of blaming an incoming target."""
    if isinstance(target_row, dict) and target_row.get('account') == account:
        t_pid = str(target_row.get('id') or '')
        t_zone = str(target_row.get('zone') or '').strip()
        t_name = str(target_row.get('manual_name') or target_row.get('name') or '').strip()
        return t_pid, f'{t_zone} · {t_name}'.strip(' ·')

    preferred_pid = ''
    if verified_yard_raw:
        try:
            import json as _json
            marker = _json.loads(verified_yard_raw)
            if isinstance(marker, dict) and marker.get('account') == account and marker.get('pid'):
                preferred_pid = str(marker['pid']).strip()
        except Exception:
            pass

    for sql, params in (
        (
            """SELECT w.id, w.zone, COALESCE(p.manual_name, r.name, '') AS display_name
               FROM workspace w
               LEFT JOIN role r ON r.a=w.account AND r.zone=w.zone
               LEFT JOIN role_preferences p ON p.a=w.account AND p.zone=w.zone
               WHERE w.account=?
               ORDER BY (w.id=?) DESC, (COALESCE(p.archived_at,0)=0) DESC, w.enabled DESC, w.rowid ASC
               LIMIT 1""",
            (account, preferred_pid),
        ),
        (
            """SELECT w.id, w.zone, COALESCE(r.name, '') AS display_name
               FROM workspace w
               LEFT JOIN role r ON r.a=w.account AND r.zone=w.zone
               WHERE w.account=?
               ORDER BY (w.id=?) DESC, w.rowid ASC
               LIMIT 1""",
            (account, preferred_pid),
        ),
        (
            """SELECT id, zone, '' AS display_name
               FROM workspace
               WHERE account=?
               ORDER BY (id=?) DESC, rowid ASC
               LIMIT 1""",
            (account, preferred_pid),
        ),
    ):
        try:
            hit = db.execute(sql, params).fetchone()
            if hit:
                pid = str(hit[0] or '')
                zone = str(hit[1] or '').strip()
                name = str(hit[2] or '').strip() or pid[:6]
                return pid, f'{zone} · {name}'.strip(' ·')
        except Exception:
            continue

    try:
        arow = db.execute("SELECT label FROM acct WHERE id=?", (account,)).fetchone()
        if arow and arow[0]:
            return '', str(arow[0]).strip()
    except Exception:
        pass

    return '', f'账号 {str(account)[:8]}'


def observe(im, bgr=False):
    if not target:
        return
    if offline_notice(im, bgr):
        raise GameOffline('游戏明确提示已断开服务器连接，当前操作已停止')
    result = popup(im, bgr)
    if not result:
        return
    now_ts = time.time()
    alert_pid = ''
    alert_label = ''
    with database() as db:
        ensure_displacement_table(db)
        owner = db.execute("SELECT v FROM meta WHERE k='emulator_login_account'").fetchone()
        if not owner:
            raise DialogInWay('看到异地登录提示，但未取得所属账号，未尝试登录')
        account = owner[0]
        row = db.execute('SELECT until,pending FROM displaced_account WHERE account=?', (account,)).fetchone()
        newly_displaced = not row or not row['pending'] or float(row['until']) <= now_ts
        if newly_displaced:
            until = now_ts + COOLDOWN
            db.execute('INSERT OR REPLACE INTO displaced_account VALUES(?,?,1)', (account, until))
        else:
            until = float(row['until'])
        if newly_displaced:
            yard_row = db.execute("SELECT v FROM meta WHERE k='verified_yard_role'").fetchone()
            yard_raw = str(yard_row[0] or '') if yard_row else ''
            alert_pid, alert_label = _resolve_displaced_identity(
                db, account, target, verified_yard_raw=yard_raw
            )
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
    until_str = from_timestamp_shanghai(until).strftime('%H:%M:%S')
    if newly_displaced:
        try:
            from module import role_notify
            role_notify.send_alert(
                'displaced',
                pid=alert_pid,
                role_label=alert_label,
                detail=f'游戏提示其他设备登录，同账号角色冷却至 {until_str}',
                sync=True,
            )
        except Exception:
            pass
    raise SessionDisplaced(
        '游戏明确提示其他设备登录；同账号所有角色冷却至 ' + until_str
    )


def _detect_game_running() -> bool | None:
    try:
        from module.role_vision import adb
        out = adb('shell', 'sh', '-c', 'pidof com.netease.onmyoji || echo __STOPPED__')
        text = out.decode('utf-8', errors='replace') if isinstance(out, (bytes, bytearray)) else str(out)
        if '__STOPPED__' in text:
            return False
        if re.search(r'\b\d+\b', text):
            return True
    except Exception:
        return None
    return None


def prepare(row, app_running: bool | None = None):
    """已识别的弹窗只使用已读到的安全操作，其他账号不触发原账号重新登录。"""
    with database() as db:
        ensure_displacement_table(db)
        cooled = cooling(db=db)
        pending = db.execute("""SELECT a.* FROM displaced_account a JOIN meta m ON m.v=a.account
                              WHERE m.k='emulator_login_account' AND a.pending""").fetchone()
    if row['account'] in cooled:
        raise SessionDisplaced('该网易账号仍在冷却')
    if not pending:
        if app_running is False:
            return
        reconnect_before_login()
        return

    running = app_running if app_running is not None else _detect_game_running()
    if running is False:
        with database() as db:
            db.execute('UPDATE displaced_account SET pending=0 WHERE account=?', (pending['account'],))
            db.execute("DELETE FROM meta WHERE k='emulator_login_account' AND v=?", (pending['account'],))
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
        logger.info('游戏进程已停止，已清除残留异地登录弹窗标记（原账号冷却期仍保留）')
        return

    from module.role_vision import frame, kind, tap
    im = frame()   # 此时尚未开启本次观察
    notice = popup(im, bgr=True, force=True)
    if not notice and kind(im) not in {'title', 'login', 'center', 'list', 'roles', 'yard', 'profile'}:
        raise DialogInWay('等待可识别的登录页面，未操作未知弹窗')
    if notice:
        body, buttons = notice
        choices = ['切换账号', '返回登录界面', '返回登录', '取消', '我知道了', '知道了']
        if '是否' not in body and '重新登录' not in body:
            choices += ['确定', '确认']
        if row['account'] == pending['account'] and time.time() >= pending['until']:
            choices += ['确定', '确认', '重新登录']
        point = next((buttons[x] for x in choices if x in buttons), None)
        if not point:
            raise DialogInWay('当前弹窗未提供安全的切换入口，未抢登')
        tap(*point)
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if kind(frame()) in {'title', 'login', 'center', 'list', 'roles', 'yard', 'profile'}:
                break
            time.sleep(.8)
        else:
            raise DialogInWay('等待异地登录弹窗关闭')
    with database() as db:
        db.execute('UPDATE displaced_account SET pending=0 WHERE account=?', (pending['account'],))
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('verified_yard_role','')")
    logger.info('已回到可识别页面，按调度顺序核对目标角色')
