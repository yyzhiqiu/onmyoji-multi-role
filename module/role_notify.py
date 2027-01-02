"""Zero-dependency SMTP email alerting for critical multi-role OAS events.

Reads credentials strictly from the host-local ``config/rotation/notify.json``
(mode 0600, never committed to git) or ``OAS_NOTIFY_SMTP_*`` environment
variables. Supports multiple global recipients plus per-role routing overrides
(inherit / append / override / mute). Runs asynchronously on a daemon thread
with persistent SQLite per-event cooldown deduplication so alerting never
blocks or spams scheduling.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
import inspect
import json
import os
from pathlib import Path
import re
import smtplib
import ssl
import threading
import time
from typing import Any

from module.role_clock import now_shanghai, to_shanghai
from module.role_store import D, database

try:
    from filelock import FileLock as _FileLock
except Exception:  # pragma: no cover - fallback for stripped test envs
    _FileLock = None

_TZ_SH = timezone(timedelta(hours=8))
_DEFAULT_COOLDOWN_SECONDS = 1800
_MAX_COOLDOWN_SECONDS = 86400
_MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024
_MAX_RECIPIENTS_PER_LIST = 20
_DEFAULT_BODY_PREFIX = '请立刻在主聊天通知我以下异常，只描述现象：'
_DEFAULT_DAILY_DIGEST_TIME = '21:30'
_DAILY_DIGEST_RETRY_COOLDOWN_SECONDS = 1200  # 20 minutes on transient SMTP failure

_EMAIL_RE = re.compile(r'^[^@\s<>",;:\r\n]+@[^@\s<>",;:\r\n]+\.[^@\s<>",;:\r\n]{2,}$')
_PID_RE = re.compile(r'^r[0-9a-f]{24}$')
_SPLIT_EMAIL_RE = re.compile(r'[\s,;，；]+')
_HHMM_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')

VALID_OVERRIDE_MODES = frozenset({'inherit', 'append', 'override', 'mute'})

ALERT_EVENT_KEYS = (
    'auth_expired',
    'hard_stop',
    'displaced',
    'task_skipped',
    'oom_kill',
    'card_depleted',
    'daily_digest',
)

EVENT_TITLES = {
    'auth_expired': '账号授权已过期（需重新扫码）',
    'hard_stop': '身份核验熔断（已暂停调度）',
    'displaced': '账号异地顶号（进入冷却）',
    'task_skipped': '任务异常跳过本轮',
    'oom_kill': '容器内存不足强杀任务',
    'card_depleted': '结界卡耗尽（未找到可用结界卡）',
    'daily_digest': '每日多号收益汇总日报',
    'test': '模拟告警连通性测试',
}

EVENT_CATALOG = [
    {'key': key, 'label': EVENT_TITLES[key]}
    for key in ALERT_EVENT_KEYS
]

_TASK_NAME_FALLBACK = {
    'NotifyCheck': '测试通知',
    'KekkaiUtilize': '结界蹭卡',
    'KekkaiActivation': '结界挂卡',
    'Dokan': '道馆',
    'RyouToppa': '寮突破',
    'AreaBoss': '地域鬼王',
    'DemonEncounter': '逢魔之时',
    'Hunt': '狩猎战',
    'Delegation': '式神委派',
    'RichMan': '每周商店',
    'WeeklyTrifles': '每周白嫖与摸鱼',
    'DailyTrifles': '每日琐事',
    'Secret': '秘闻副本',
    'RealmRaid': '个人突破',
    'TrueOrochi': '真蛇',
    'GuildBanquet': '寮宴会',
    'Restart': '重启',
}

_DOKAN_OUTCOME_FALLBACK = {
    'returned_map': '已放弃并投再战',
    'force_closed_final': '末场大退交后台',
    'won': '已攻破',
    'finished': '已结束',
    'timeout': '流程超时',
    'no_permission': '无放弃权限',
    'cooldown': '冷却跳过',
    'no_medals': '勋章不足',
    'not_found': '未刷到目标',
    'failed': '挑战失败',
    'fatal_today': '今日已终止',
    'master': '停在馆主',
    'force_close_ready': '大退就绪',
    'resumed_battle': '续打完成',
    'in_dokan': '仍在道馆内',
    'lobby': '停在道馆大厅',
    'yard': '已返庭院',
    'started': '已开战',
}

_HAS_CJK_RE = re.compile(r'[\u4e00-\u9fff]')


def task_display_name(task: str | None) -> str:
    """Translate raw OAS task codes to Chinese via role_board.translations() with safe fallback."""
    code = str(task or '').strip()
    if not code:
        return ''
    if code == 'NotifyCheck':
        return _TASK_NAME_FALLBACK['NotifyCheck']
    try:
        from module.role_board import translations
        tr = translations()
        if isinstance(tr, dict):
            mapped = str(tr.get(code) or '').strip()
            if mapped:
                return mapped
    except Exception:
        pass
    return _TASK_NAME_FALLBACK.get(code, code)


def _dokan_round_status_label(round_rec: dict[str, Any]) -> str:
    fc = str(round_rec.get('force_close_status') or '').strip()
    if fc == 'hit':
        return '大退命中'
    if fc == 'missed':
        return '大退续打'
    if fc == 'handoff':
        return '大退托管'
    label = str(round_rec.get('outcome_label') or '').strip()
    if label:
        return label
    raw_outcome = str(round_rec.get('outcome') or '').strip()
    if raw_outcome in _DOKAN_OUTCOME_FALLBACK:
        return _DOKAN_OUTCOME_FALLBACK[raw_outcome]
    if _HAS_CJK_RE.search(raw_outcome):
        return raw_outcome
    return ''


def notify_config_path() -> Path:
    return Path(D) / 'notify.json'


def _has_ctl_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def parse_email_list(raw: Any, *, strict: bool = False) -> list[str]:
    """Parse, validate, and case-insensitively deduplicate an email list."""
    if raw is None:
        items: list[str] = []
    elif isinstance(raw, str):
        items = [part.strip() for part in _SPLIT_EMAIL_RE.split(raw) if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = []
        for entry in raw:
            if entry is None:
                continue
            for part in _SPLIT_EMAIL_RE.split(str(entry)):
                part = part.strip()
                if part:
                    items.append(part)
    else:
        if strict:
            raise ValueError('收件邮箱格式无效')
        return []

    out: list[str] = []
    seen: set[str] = set()
    for addr in items:
        if len(addr) > 254 or not _EMAIL_RE.fullmatch(addr):
            if strict:
                raise ValueError(f'邮箱格式无效：{addr}')
            continue
        low = addr.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(addr)

    if strict and len(out) > _MAX_RECIPIENTS_PER_LIST:
        raise ValueError(f'单组收件邮箱最多配置 {_MAX_RECIPIENTS_PER_LIST} 个')
    return out[:_MAX_RECIPIENTS_PER_LIST]


def normalize_events(raw: Any) -> dict[str, bool]:
    src = raw if isinstance(raw, dict) else {}
    return {key: bool(src.get(key, True)) for key in ALERT_EVENT_KEYS}


def normalize_role_overrides(raw: Any, *, strict: bool = False) -> dict[str, dict[str, Any]]:
    """Validate and normalize per-role recipient routing overrides."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        if strict:
            raise ValueError('角色通知规则格式无效')
        return {}

    out: dict[str, dict[str, Any]] = {}
    for raw_pid, spec in raw.items():
        pid = str(raw_pid or '').strip()
        if not _PID_RE.fullmatch(pid):
            if strict:
                raise ValueError(f'无效的角色标识：{pid}')
            continue
        if not isinstance(spec, dict):
            if strict:
                raise ValueError(f'角色 {pid[:6]} 通知规则格式无效')
            continue

        mode = str(spec.get('mode') or 'inherit').strip().lower()
        if mode not in VALID_OVERRIDE_MODES:
            if strict:
                raise ValueError(f'无效的角色通知模式：{mode}')
            mode = 'inherit'

        if mode in ('inherit', 'mute'):
            if mode == 'mute':
                out[pid] = {'mode': 'mute', 'recipients': []}
            continue

        recips = parse_email_list(spec.get('recipients'), strict=strict)
        if not recips:
            if strict:
                mode_label = '独立邮箱' if mode == 'override' else '追加邮箱'
                raise ValueError(f'角色配置为「{mode_label}」时请至少填写 1 个有效收件邮箱')
            continue
        out[pid] = {'mode': mode, 'recipients': recips}
    return out


def resolve_recipients(cfg: dict[str, Any], pid: str = '') -> list[str]:
    """Resolve effective recipient emails for a global or role-scoped event."""
    global_recips = list(cfg.get('recipients') or [])
    if not pid:
        return global_recips

    overrides = cfg.get('role_overrides')
    if not isinstance(overrides, dict):
        return global_recips
    ov = overrides.get(pid)
    if not isinstance(ov, dict):
        return global_recips

    mode = str(ov.get('mode') or 'inherit').strip().lower()
    if mode == 'mute':
        return []
    if mode == 'override':
        return list(ov.get('recipients') or [])
    if mode == 'append':
        merged: list[str] = []
        seen: set[str] = set()
        for addr in global_recips + list(ov.get('recipients') or []):
            low = addr.lower()
            if low not in seen:
                seen.add(low)
                merged.append(addr)
        return merged[:_MAX_RECIPIENTS_PER_LIST]
    return global_recips


def _read_disk_config() -> dict[str, Any]:
    path = notify_config_path()
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding='utf-8'))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _load_merged_raw(*, include_env: bool = True) -> dict[str, Any]:
    cfg = _read_disk_config()
    if not include_env:
        return cfg

    if os.environ.get('OAS_NOTIFY_SMTP_HOST'):
        cfg['smtp_host'] = os.environ['OAS_NOTIFY_SMTP_HOST'].strip()
    if os.environ.get('OAS_NOTIFY_SMTP_PORT'):
        try:
            cfg['smtp_port'] = int(os.environ['OAS_NOTIFY_SMTP_PORT'])
        except ValueError:
            pass
    if os.environ.get('OAS_NOTIFY_SMTP_USER'):
        cfg['username'] = os.environ['OAS_NOTIFY_SMTP_USER'].strip()
    if os.environ.get('OAS_NOTIFY_SMTP_PASSWORD'):
        cfg['password'] = os.environ['OAS_NOTIFY_SMTP_PASSWORD'].strip()
    if os.environ.get('OAS_NOTIFY_SMTP_TO'):
        cfg['recipients'] = parse_email_list(os.environ['OAS_NOTIFY_SMTP_TO'])
    if 'OAS_NOTIFY_ENABLED' in os.environ:
        cfg['enabled'] = os.environ['OAS_NOTIFY_ENABLED'].strip().lower() in ('1', 'true', 'yes', 'on')
    if 'OAS_NOTIFY_BODY_PREFIX' in os.environ:
        cfg['body_prefix'] = os.environ['OAS_NOTIFY_BODY_PREFIX'].strip()
    return cfg


def _normalize_loaded_config(cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        port = int(cfg.get('smtp_port') or 465)
    except (TypeError, ValueError):
        port = 465
    if port < 1 or port > 65535:
        port = 465

    try:
        cooldown = int(cfg.get('cooldown_seconds', _DEFAULT_COOLDOWN_SECONDS))
    except (TypeError, ValueError):
        cooldown = _DEFAULT_COOLDOWN_SECONDS
    cooldown = max(0, min(_MAX_COOLDOWN_SECONDS, cooldown))

    body_prefix = (
        str(cfg['body_prefix']).strip()
        if 'body_prefix' in cfg and cfg['body_prefix'] is not None
        else _DEFAULT_BODY_PREFIX
    )

    raw_digest_time = str(cfg.get('daily_digest_time') or _DEFAULT_DAILY_DIGEST_TIME).strip()
    digest_time = raw_digest_time if _HHMM_RE.fullmatch(raw_digest_time) else _DEFAULT_DAILY_DIGEST_TIME

    daily_digest_enabled = bool(cfg.get('daily_digest_enabled', False))
    events = normalize_events(cfg.get('events'))
    if daily_digest_enabled:
        events['daily_digest'] = True

    return {
        'enabled': bool(cfg.get('enabled', False)),
        'smtp_host': str(cfg.get('smtp_host') or '').strip(),
        'smtp_port': port,
        'use_ssl': bool(cfg.get('use_ssl', port == 465)),
        'username': str(cfg.get('username') or '').strip(),
        'password': str(cfg.get('password') or '').strip(),
        'sender_name': str(cfg.get('sender_name') or '').strip(),
        'body_prefix': body_prefix,
        'recipients': parse_email_list(cfg.get('recipients'), strict=False),
        'cooldown_seconds': cooldown,
        'daily_digest_enabled': daily_digest_enabled,
        'daily_digest_time': digest_time,
        'events': events,
        'role_overrides': normalize_role_overrides(cfg.get('role_overrides'), strict=False),
    }


def load_notify_config(*, require_enabled: bool = True) -> dict[str, Any] | None:
    """Load SMTP notification config from rotation/notify.json + env overrides."""
    norm = _normalize_loaded_config(_load_merged_raw(include_env=True))
    if require_enabled and not norm['enabled']:
        return None
    if not (norm['smtp_host'] and norm['username'] and norm['password']):
        return None
    return norm


def get_public_notify_settings(roles: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Return UI-safe notification settings without ever exposing plaintext password."""
    norm = _normalize_loaded_config(_load_merged_raw(include_env=True))
    effective_by_role: dict[str, list[str]] = {}
    if roles:
        for row in roles:
            pid = str(row.get('id') or '').strip()
            if pid:
                effective_by_role[pid] = resolve_recipients(norm, pid)

    return {
        'enabled': norm['enabled'],
        'smtp_host': norm['smtp_host'],
        'smtp_port': norm['smtp_port'],
        'use_ssl': norm['use_ssl'],
        'username': norm['username'],
        'password_set': bool(norm['password']),
        'sender_name': norm['sender_name'],
        'body_prefix': norm['body_prefix'],
        'cooldown_seconds': norm['cooldown_seconds'],
        'daily_digest_enabled': norm['daily_digest_enabled'],
        'daily_digest_time': norm['daily_digest_time'],
        'recipients': norm['recipients'],
        'events': norm['events'],
        'role_overrides': norm['role_overrides'],
        'event_catalog': list(EVENT_CATALOG),
        'effective_by_role': effective_by_role,
    }


def save_notify_settings(
    payload: dict[str, Any],
    *,
    roles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist notify.json with 0600 permissions.

    Preserves the existing stored SMTP password whenever ``password`` is empty
    or omitted (unless ``clear_password`` is explicitly True).
    """
    if not isinstance(payload, dict):
        raise ValueError('通知配置内容无效')

    path = notify_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_ctx = _FileLock(str(path) + '.lock', timeout=5) if _FileLock is not None else nullcontext()

    with lock_ctx:
        existing = _read_disk_config()
        enabled = bool(payload.get('enabled', False))

        smtp_host = str(payload.get('smtp_host') or '').strip()
        if len(smtp_host) > 253 or any(ch.isspace() for ch in smtp_host) or _has_ctl_chars(smtp_host):
            raise ValueError('SMTP 服务器地址格式无效')

        try:
            smtp_port = int(payload.get('smtp_port', 465))
        except (TypeError, ValueError) as exc:
            raise ValueError('SMTP 端口必须为 1–65535 的整数') from exc
        if smtp_port < 1 or smtp_port > 65535:
            raise ValueError('SMTP 端口必须为 1–65535 的整数')

        use_ssl = bool(payload.get('use_ssl', smtp_port == 465))

        username = str(payload.get('username') or '').strip()
        if username and (len(username) > 254 or not _EMAIL_RE.fullmatch(username)):
            raise ValueError('发件邮箱格式无效')

        clear_password = bool(payload.get('clear_password', False))
        raw_pwd = payload.get('password')
        if clear_password:
            password = ''
        elif raw_pwd is not None and str(raw_pwd).strip():
            password = str(raw_pwd).strip()
            if len(password) > 256 or _has_ctl_chars(password):
                raise ValueError('SMTP 授权码/密码包含非法字符或过长')
        else:
            password = str(existing.get('password') or '').strip()
        env_password = os.environ.get('OAS_NOTIFY_SMTP_PASSWORD', '').strip()
        effective_password = password or ('' if clear_password else env_password)

        sender_name = str(payload.get('sender_name') or '').strip()
        if len(sender_name) > 64 or _has_ctl_chars(sender_name):
            raise ValueError('发件人显示名不能包含换行或超过 64 字')

        raw_prefix = payload.get('body_prefix')
        body_prefix = _DEFAULT_BODY_PREFIX if raw_prefix is None else str(raw_prefix).strip()
        if len(body_prefix) > 200 or _has_ctl_chars(body_prefix):
            raise ValueError('正文首行指令不能包含换行或超过 200 字')

        try:
            cooldown_seconds = int(payload.get('cooldown_seconds', _DEFAULT_COOLDOWN_SECONDS))
        except (TypeError, ValueError) as exc:
            raise ValueError('冷却时间必须为整数秒') from exc
        if cooldown_seconds < 0 or cooldown_seconds > _MAX_COOLDOWN_SECONDS:
            raise ValueError(f'冷却时间须在 0–{_MAX_COOLDOWN_SECONDS} 秒之间')

        recipients = parse_email_list(payload.get('recipients'), strict=True)
        events = normalize_events(payload.get('events'))
        role_overrides = normalize_role_overrides(payload.get('role_overrides'), strict=True)

        daily_digest_enabled = bool(payload.get('daily_digest_enabled', False))
        events['daily_digest'] = daily_digest_enabled
        raw_digest_time = payload.get('daily_digest_time')
        daily_digest_time = (
            _DEFAULT_DAILY_DIGEST_TIME
            if raw_digest_time is None or str(raw_digest_time).strip() == ''
            else str(raw_digest_time).strip()
        )
        if not _HHMM_RE.fullmatch(daily_digest_time):
            raise ValueError('每日汇总时间格式无效，应为 HH:MM（00:00–23:59）')

        if enabled or daily_digest_enabled:
            if not (smtp_host and username and effective_password):
                raise ValueError('启用邮件告警或每日汇总前，请完整填写发件 SMTP 服务器、发件邮箱和授权码')
            has_any_recipient = bool(recipients) or any(
                ov.get('mode') in ('override', 'append') and ov.get('recipients')
                for ov in role_overrides.values()
            )
            if not has_any_recipient:
                raise ValueError('请至少配置 1 个全局收件邮箱或角色专属收件邮箱')
            if daily_digest_enabled and not recipients:
                raise ValueError('启用每日收益汇总邮件前，请至少配置 1 个全局收件邮箱')

        record = {
            'enabled': enabled,
            'smtp_host': smtp_host,
            'smtp_port': smtp_port,
            'use_ssl': use_ssl,
            'username': username,
            'password': password,
            'sender_name': sender_name,
            'body_prefix': body_prefix,
            'cooldown_seconds': cooldown_seconds,
            'daily_digest_enabled': daily_digest_enabled,
            'daily_digest_time': daily_digest_time,
            'recipients': recipients,
            'events': events,
            'role_overrides': role_overrides,
        }

        tmp = path.with_name(f'.{path.name}.tmp.{os.getpid()}')
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(record, f, ensure_ascii=False, indent=2)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    return get_public_notify_settings(roles=roles)


def _event_enabled(cfg: dict[str, Any], event_kind: str) -> bool:
    if event_kind == 'test':
        return True
    events = cfg.get('events') or {}
    if not events:
        return True
    return bool(events.get(event_kind, True))


def _is_in_cooldown(dedup_key: str, cooldown_seconds: int, *, now_ts: float | None = None) -> bool:
    """Return True if an alert for ``dedup_key`` was sent within ``cooldown_seconds``."""
    if cooldown_seconds <= 0:
        return False
    now = float(time.time() if now_ts is None else now_ts)
    meta_key = f'notify_sent:{dedup_key}'
    try:
        with database() as db:
            row = db.execute('SELECT v FROM meta WHERE k=?', (meta_key,)).fetchone()
            if row and row[0]:
                try:
                    last_ts = float(row[0])
                    if now - last_ts < cooldown_seconds:
                        return True
                except (TypeError, ValueError):
                    pass
    except Exception:
        return False
    return False


def _record_cooldown(dedup_key: str, *, now_ts: float | None = None) -> None:
    now = float(time.time() if now_ts is None else now_ts)
    meta_key = f'notify_sent:{dedup_key}'
    try:
        with database() as db:
            db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (meta_key, str(int(now))))
    except Exception:
        pass


def _clear_cooldown(dedup_key: str) -> None:
    meta_key = f'notify_sent:{dedup_key}'
    try:
        with database() as db:
            db.execute('DELETE FROM meta WHERE k=?', (meta_key,))
    except Exception:
        pass


def _resolve_attachment(pid: str, task: str) -> tuple[bytes, str, str] | None:
    if not (pid and task):
        return None
    try:
        from module import role_profiles as profiles
        path = profiles.diagnostic_frame_path(pid, task)
        if not path.is_file():
            return None
        size = path.stat().st_size
        if size <= 0 or size > _MAX_ATTACHMENT_BYTES:
            return None
        subtype = 'jpeg' if path.suffix.lower() == '.jpg' else 'png'
        return path.read_bytes(), subtype, path.name
    except Exception:
        return None


def build_alert_message(
    cfg: dict[str, Any],
    *,
    event_kind: str,
    role_label: str,
    task: str,
    detail: str,
    next_run: str = '',
    attachment: tuple[bytes, str, str] | None = None,
    now_dt: datetime | None = None,
    recipients: list[str] | None = None,
) -> EmailMessage:
    """Build a standard RFC 5322 UTF-8 alert EmailMessage."""
    sh_now = now_dt or datetime.now(_TZ_SH)
    if sh_now.tzinfo is None:
        sh_now = sh_now.replace(tzinfo=_TZ_SH)
    stamp = sh_now.strftime('%Y-%m-%d %H:%M:%S')
    title = EVENT_TITLES.get(event_kind, event_kind)
    task_label = task_display_name(task)

    subject_parts = [f'[OAS告警] {title}']
    if role_label:
        subject_parts.append(role_label)
    if task_label:
        subject_parts.append(task_label)

    lines: list[str] = []
    body_prefix = str(cfg.get('body_prefix') or '').strip()
    if body_prefix:
        lines.append(body_prefix)
    lines.extend([
        f'告警类型：{title}',
        f'发生时间：{stamp}（北京时间）',
    ])
    if role_label:
        lines.append(f'涉及角色：{role_label}')
    if task_label:
        lines.append(f'涉及任务：{task_label}')
    if detail:
        lines.append(f'详细信息：{detail}')
    if next_run:
        lines.append(f'下次计划：{next_run}')
    if attachment is not None:
        lines.append(f'现场截图：已附带 ({attachment[2]})')

    sender_addr = cfg['username']
    sender_name = str(cfg.get('sender_name') or '').strip()
    sender_domain = sender_addr.rsplit('@', 1)[1].strip() if '@' in sender_addr else None
    to_list = list(recipients if recipients is not None else cfg.get('recipients') or [])

    msg = EmailMessage()
    msg['Subject'] = ' · '.join(subject_parts)
    msg['From'] = formataddr((sender_name, sender_addr)) if sender_name else sender_addr
    msg['To'] = ', '.join(to_list)
    msg['Date'] = format_datetime(sh_now)
    msg['Message-ID'] = make_msgid(domain=sender_domain or None)
    msg.set_content('\n'.join(lines) + '\n', charset='utf-8')

    if attachment is not None:
        raw, subtype, filename = attachment
        msg.add_attachment(raw, maintype='image', subtype=subtype, filename=filename)
    return msg


def _accepts_kwarg(callable_obj: Any, name: str) -> bool:
    try:
        sig = inspect.signature(callable_obj)
    except (TypeError, ValueError):
        return True
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def _deliver_smtp(
    cfg: dict[str, Any],
    msg: EmailMessage,
    *,
    recipients: list[str] | None = None,
    timeout: float = 15.0,
) -> None:
    host = cfg['smtp_host']
    port = int(cfg['smtp_port'])
    from_addr = cfg['username']
    to_addrs = list(recipients if recipients is not None else cfg.get('recipients') or [])
    ssl_ctx = ssl.create_default_context()
    if cfg.get('use_ssl', True):
        smtp_cls = smtplib.SMTP_SSL
        smtp_kwargs: dict[str, Any] = {'timeout': timeout}
        if _accepts_kwarg(smtp_cls, 'context'):
            smtp_kwargs['context'] = ssl_ctx
        with smtp_cls(host, port, **smtp_kwargs) as server:
            server.login(cfg['username'], cfg['password'])
            server.send_message(msg, from_addr=from_addr, to_addrs=to_addrs)
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            server.ehlo()
            if _accepts_kwarg(server.starttls, 'context'):
                server.starttls(context=ssl_ctx)
            else:
                server.starttls()
            server.login(cfg['username'], cfg['password'])
            server.send_message(msg, from_addr=from_addr, to_addrs=to_addrs)


def send_test_alert(pid: str = '', role_label: str = '') -> dict[str, Any]:
    """Synchronously send a test email for global or a specific role's routing."""
    cfg = load_notify_config(require_enabled=False)
    if cfg is None:
        raise ValueError('发件 SMTP 配置不完整，请先填写并保存发件服务器、邮箱和授权码')

    targets = resolve_recipients(cfg, pid)
    if not targets:
        ov = (cfg.get('role_overrides') or {}).get(pid) if pid else None
        if isinstance(ov, dict) and ov.get('mode') == 'mute':
            raise ValueError('该角色已设为「静默」，不会发送告警邮件')
        raise ValueError('当前目标未配置有效收件邮箱，请先填写收件邮箱并保存')

    label = role_label or ('全局默认' if not pid else pid[:6])
    msg = build_alert_message(
        cfg,
        event_kind='test',
        role_label=label,
        task='NotifyCheck',
        detail=f'运维工作台手动触发的连通性测试邮件（目标：{label}，非真实故障）',
        recipients=targets,
    )
    try:
        _deliver_smtp(cfg, msg, recipients=targets)
    except smtplib.SMTPAuthenticationError as exc:
        raise RuntimeError('SMTP 认证失败，请检查发件邮箱与授权码是否正确') from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise RuntimeError(f'SMTP 发件失败（{type(exc).__name__}），请检查服务器地址、端口及网络') from exc

    return {'ok': True, 'recipients': targets, 'role_label': label}


def send_alert(
    event_kind: str,
    *,
    pid: str = '',
    role_label: str = '',
    task: str = '',
    detail: str = '',
    next_run: str = '',
    attach_diagnostic: bool = False,
    sync: bool = False,
    bypass_cooldown: bool = False,
    now_ts: float | None = None,
    timeout: float = 12.0,
) -> bool:
    """Dispatch an email alert for a critical OAS event.

    Returns True if a delivery was scheduled (async) or succeeded (sync),
    False if disabled, muted, unconfigured, filtered, in cooldown, or failed.
    """
    cfg = load_notify_config(require_enabled=True)
    if cfg is None or not _event_enabled(cfg, event_kind):
        return False

    targets = resolve_recipients(cfg, pid)
    if not targets:
        return False

    dedup_key = f'{event_kind}:{pid or role_label or "global"}:{task or "-"}'
    cooldown_sec = cfg['cooldown_seconds']
    if not bypass_cooldown and _is_in_cooldown(dedup_key, cooldown_sec, now_ts=now_ts):
        return False

    attachment = _resolve_attachment(pid, task) if attach_diagnostic else None
    msg = build_alert_message(
        cfg,
        event_kind=event_kind,
        role_label=role_label,
        task=task,
        detail=detail,
        next_run=next_run,
        attachment=attachment,
        recipients=targets,
    )

    def _run(*, pre_recorded: bool = False) -> bool:
        try:
            _deliver_smtp(cfg, msg, recipients=targets, timeout=timeout)
            if not pre_recorded and not bypass_cooldown and cooldown_sec > 0:
                _record_cooldown(dedup_key, now_ts=now_ts)
            return True
        except Exception as exc:
            if pre_recorded:
                _clear_cooldown(dedup_key)
            try:
                from module.logger import logger
                logger.warning(f'邮件告警发送失败 ({event_kind}): {type(exc).__name__}')
            except Exception:
                pass
            return False

    if sync:
        return _run(pre_recorded=False)

    if not bypass_cooldown and cooldown_sec > 0:
        _record_cooldown(dedup_key, now_ts=now_ts)
    t = threading.Thread(target=_run, kwargs={'pre_recorded': True}, name=f'oas-notify-{event_kind}', daemon=True)
    t.start()
    return True


def build_daily_digest_message(
    cfg: dict[str, Any],
    digest: dict[str, Any],
    *,
    now_dt: datetime | None = None,
    recipients: list[str] | None = None,
) -> EmailMessage:
    """Build a UTF-8 daily multi-role yield & Dokan summary EmailMessage."""
    sh_now = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    target_date = str(digest.get('date') or sh_now.strftime('%Y-%m-%d'))
    totals = digest.get('totals') or {}
    role_rows = digest.get('roles') or []
    alerts = digest.get('alerts') or []

    hit_rate = totals.get('force_close_hit_rate_today')
    hit_rate_str = f'{hit_rate:.1f}%' if isinstance(hit_rate, (int, float)) else '—'
    role_count = int(totals.get('role_count') or len(role_rows))
    alert_count = int(totals.get('card_alert_count') or len(alerts))
    dokan_rounds = int(totals.get('dokan_rounds_today') or 0)
    handoff_today = int(totals.get('dokan_handoff_count_today') or 0)
    fc_breakdown = (
        f'{totals.get("dokan_hit_count_today", 0)}命中 / {totals.get("dokan_miss_count_today", 0)}续打'
        + (f' / {handoff_today}大退托管' if handoff_today else '')
    )

    subject = (
        f'[OAS日报] {target_date} 多号收益总账 · '
        f'{role_count}号 / 道馆{dokan_rounds}场 / 预警{alert_count}项'
    )

    lines = [
        f'标题：{EVENT_TITLES["daily_digest"]}',
        f'统计日期：{target_date}（北京时间）',
        f'生成时间：{sh_now.strftime("%Y-%m-%d %H:%M:%S")}（北京时间）',
        '',
        '【今日汇总】',
        (
            f'- 角色数：{role_count} | 太鼓寄养：{totals.get("taiko_roles", 0)} 角色 | '
            f'斗鱼寄养：{totals.get("fish_roles", 0)} 角色'
        ),
        (
            f'- 道馆战绩：共 {dokan_rounds} 场 | '
            f'10分钟大退命中率：{hit_rate_str} ({fc_breakdown})'
        ),
        (
            f'- 今日道馆总计：赏金 {totals.get("total_bounty_wan_today", 0)} 万'
            + (
                f' | 勋章 +{totals.get("total_medals_today", 0)} | 金币 +{totals.get("total_gold_today", 0)}'
                if (totals.get("total_medals_today", 0) or totals.get("total_gold_today", 0))
                else ''
            )
        ),
        f'- 结界卡库存预警：{alert_count} 项',
    ]

    task_summary = digest.get('task_summary') if isinstance(digest.get('task_summary'), dict) else {}
    ts_total = int(task_summary.get('total_runs') or 0)
    ts_done = int(task_summary.get('done_runs') or 0)
    ts_warn = int(task_summary.get('warn_runs') or 0)
    ts_anomalies = task_summary.get('anomalies') if isinstance(task_summary.get('anomalies'), list) else []
    lines.append('')
    lines.append('【今日任务完成与异常汇总】')
    if ts_total > 0 or ts_anomalies:
        lines.append(f'- 执行统计：共 {ts_total} 次（完成 {ts_done} 次 / 异常或未完成 {ts_warn} 次）')
        if ts_anomalies:
            for item in ts_anomalies[:8]:
                r_lbl = str(item.get('role_name') or item.get('pid') or '').strip()
                t_lbl = task_display_name(item.get('task'))
                st_txt = str(item.get('status') or '').strip()
                lines.append(f'- {r_lbl} · {t_lbl}：{st_txt}')
            if len(ts_anomalies) > 8:
                lines.append(f'- 其余 {len(ts_anomalies) - 8} 项异常请查看工作台动态')
        else:
            lines.append('- 今日无任务异常')
    else:
        lines.append('- 今日暂无任务执行记录')

    if alerts:
        lines.append('')
        lines.append('【结界卡预警明细】')
        for item in alerts:
            lines.append(f'- {item.get("role_name", item.get("pid", ""))}：{item.get("message", "库存预警")}')

    lines.append('')
    lines.append('【分角色收益明细】')
    for row in role_rows:
        rname = str(row.get('role_name') or row.get('pid') or '')
        rzone = str(row.get('zone') or '').strip()
        head = f'{rname} ({rzone})' if rzone else rname

        u = row.get('utilize') or {}
        u_type = u.get('card_type_cn') or u.get('card_type') or '未记录'
        u_unit = '勾' if u_type == '太鼓' else ('体' if u_type == '斗鱼' else '')
        u_star = f'{u["star"]}★' if u.get('star') else ''
        u_rate = f'{u["hourly_rate"]}{u_unit}/次' if u.get('hourly_rate') else ''
        u_desc = ' '.join(p for p in (u_star + u_type if u_star and u_type != '未记录' else u_type, u_rate) if p)
        if u.get('is_today') is False and u_type != '未记录':
            u_desc += '（非今日）'

        act = row.get('activation') or {}
        a_type = act.get('card_type_cn') or ''
        a_unit = '勾' if a_type == '太鼓' else ('体' if a_type == '斗鱼' else '')
        a_star = f'{act["star"]}★' if act.get('star') else ''
        a_rate = f'{act["hourly_rate"]}{a_unit}/h' if act.get('hourly_rate') else ''
        rem_sec = act.get('remaining_seconds')
        rem_hours_txt = (
            f'剩余 {rem_sec / 3600:.1f} 小时'
            if isinstance(rem_sec, (int, float)) and not isinstance(rem_sec, bool) and rem_sec > 0
            else ''
        )
        if act.get('enabled') is False:
            stock_desc = '未开启'
        else:
            act_parts: list[str] = []
            if a_type and a_type != '未知' and a_rate:
                active_seg = f'{a_star}{a_type} {a_rate}'
                if rem_hours_txt:
                    active_seg += f'（{rem_hours_txt}）'
                act_parts.append(active_seg)
            elif rem_hours_txt:
                act_parts.append(f'生效中（{rem_hours_txt}）')
            elif act.get('status'):
                act_parts.append(str(act['status']))

            ht = act.get('high_star_taiko')
            hf = act.get('high_star_fish')
            htot = act.get('high_star_total')
            scanned = bool(act.get('inventory_scanned')) or (htot is not None)
            if scanned:
                if ht is not None and hf is not None:
                    act_parts.append(f'高星库存 太鼓{ht}张/斗鱼{hf}张')
                elif htot is not None:
                    act_parts.append(f'高星库存 {htot}张')
                else:
                    act_parts.append('待盘点')
            else:
                act_parts.append('待盘点')
            stock_desc = ' · '.join(act_parts) if act_parts else '待盘点'

        if act.get('depleted'):
            stock_desc += ' [已耗尽]'
        elif act.get('low_stock'):
            stock_desc += ' [低库存]'

        dk = row.get('dokan_today') or {}
        dk_rounds = dk.get('rounds') or []
        if dk_rounds:
            dk_parts = []
            for r in dk_rounds:
                rnum = r.get('round', 1)
                gname = str(r.get('guild_name') or '').strip()
                bounty = f'{r["bounty_wan"]}万' if r.get('bounty_wan') is not None else '-'
                fc_tag = _dokan_round_status_label(r)
                detail_seg = f'{bounty}，{fc_tag}' if fc_tag else bounty
                if gname:
                    dk_parts.append(f'第{rnum}场 {gname}（{detail_seg}）')
                else:
                    dk_parts.append(f'第{rnum}场（{detail_seg}）')
            dk_desc = '；'.join(dk_parts)
        else:
            dk_desc = '今日暂无记录'

        lines.append(f'- {head}')
        lines.append(f'  蹭卡：{u_desc} | 结界卡库存：{stock_desc}')
        lines.append(f'  道馆：{dk_desc}')
        res = row.get('resources')
        if isinstance(res, dict):
            d1 = res.get('delta_1d') if isinstance(res.get('delta_1d'), dict) else {}
            r_parts = []
            if res.get('jade') is not None:
                dj = d1.get('jade')
                r_parts.append(f'勾玉 {res["jade"]:,}' + (f' ({dj:+d})' if dj is not None else ''))
            if res.get('ap') is not None:
                da = d1.get('ap')
                r_parts.append(f'体力 {res["ap"]:,}' + (f' ({da:+d})' if da is not None else ''))
            if res.get('blue_tickets') is not None:
                db_t = d1.get('blue_tickets')
                r_parts.append(f'蓝票 {res["blue_tickets"]}' + (f' ({db_t:+d})' if db_t is not None else ''))
            if res.get('gold') is not None:
                gv = int(res['gold'])
                g_str = f'{gv / 100_000_000:.2f}亿' if gv >= 100_000_000 else (f'{round(gv / 10_000)}万' if gv >= 10_000 else str(gv))
                r_parts.append(f'金币 {g_str}')
            if r_parts:
                lines.append(f'  资源：{" | ".join(r_parts)}')

    sender_addr = cfg['username']
    sender_name = str(cfg.get('sender_name') or '').strip()
    sender_domain = sender_addr.rsplit('@', 1)[1].strip() if '@' in sender_addr else None
    to_list = list(recipients if recipients is not None else cfg.get('recipients') or [])

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = formataddr((sender_name, sender_addr)) if sender_name else sender_addr
    msg['To'] = ', '.join(to_list)
    msg['Date'] = format_datetime(sh_now)
    msg['Message-ID'] = make_msgid(domain=sender_domain or None)
    msg.set_content('\n'.join(lines) + '\n', charset='utf-8')
    return msg


def get_daily_digest_schedule_state(
    *,
    now_dt: datetime | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Inspect whether the scheduled daily digest should fire now in Asia/Shanghai."""
    sh_now = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    today_str = sh_now.strftime('%Y-%m-%d')
    now_epoch = float(time.time() if now_ts is None else now_ts)

    cfg = load_notify_config(require_enabled=False)
    if cfg is None or not cfg.get('daily_digest_enabled'):
        return {'due': False, 'reason': 'disabled', 'date': today_str}
    if not resolve_recipients(cfg, ''):
        return {'due': False, 'reason': 'no_recipients', 'date': today_str}

    target_hm = str(cfg.get('daily_digest_time') or _DEFAULT_DAILY_DIGEST_TIME)
    if sh_now.strftime('%H:%M') < target_hm:
        return {'due': False, 'reason': 'before_time', 'date': today_str, 'target_time': target_hm}

    sent_key = f'daily_digest_sent:{today_str}'
    try:
        with database() as db:
            row_sent = db.execute('SELECT v FROM meta WHERE k=?', (sent_key,)).fetchone()
            if row_sent and row_sent[0]:
                return {'due': False, 'reason': 'already_sent', 'date': today_str}
            row_retry = db.execute("SELECT v FROM meta WHERE k='daily_digest_retry_after'").fetchone()
            if row_retry and row_retry[0]:
                try:
                    if now_epoch < float(row_retry[0]):
                        return {'due': False, 'reason': 'cooldown', 'date': today_str}
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass

    return {'due': True, 'reason': 'due', 'date': today_str, 'target_time': target_hm}


def _claim_daily_digest_slot(sent_key: str, now_epoch: float) -> bool:
    """Atomically claim ``daily_digest_sent:<YYYY-MM-DD>`` via SQLite BEGIN IMMEDIATE."""
    with database() as db:
        if not getattr(db, 'in_transaction', False):
            db.execute('BEGIN IMMEDIATE')
        existing = db.execute('SELECT v FROM meta WHERE k=?', (sent_key,)).fetchone()
        if existing and existing[0]:
            return False
        row_retry = db.execute("SELECT v FROM meta WHERE k='daily_digest_retry_after'").fetchone()
        if row_retry and row_retry[0]:
            try:
                if now_epoch < float(row_retry[0]):
                    return False
            except (TypeError, ValueError):
                pass
        db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (sent_key, str(int(now_epoch))))
        return True


def send_daily_digest(
    *,
    date: str = '',
    force: bool = False,
    sync: bool = False,
    now_dt: datetime | None = None,
    now_ts: float | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Build and send the 4-role daily yield & Dokan digest email."""
    sh_now = to_shanghai(now_dt) if now_dt is not None else now_shanghai()
    target_date = str(date or '').strip() or sh_now.strftime('%Y-%m-%d')
    now_epoch = float(time.time() if now_ts is None else now_ts)

    cfg = load_notify_config(require_enabled=False)
    if cfg is None:
        if force:
            raise ValueError('发件 SMTP 配置不完整，请先填写并保存发件服务器、邮箱和授权码')
        return {'ok': False, 'sent': False, 'date': target_date, 'reason': 'unconfigured'}

    if not force:
        if not cfg.get('daily_digest_enabled'):
            return {'ok': False, 'sent': False, 'date': target_date, 'reason': 'disabled'}

    targets = resolve_recipients(cfg, '')
    if not targets:
        if force:
            raise ValueError('请至少配置 1 个全局收件邮箱并保存')
        return {'ok': False, 'sent': False, 'date': target_date, 'reason': 'no_recipients'}

    sent_key = f'daily_digest_sent:{target_date}'
    claimed = False
    if not force:
        try:
            claimed = _claim_daily_digest_slot(sent_key, now_epoch)
        except Exception:
            claimed = False
        if not claimed:
            return {'ok': True, 'sent': False, 'date': target_date, 'reason': 'already_sent_or_cooldown'}

    stage = 'build'
    try:
        from module import role_digest
        digest = role_digest.build_daily_yield_digest(date=target_date, now_dt=sh_now)
        msg = build_daily_digest_message(cfg, digest, now_dt=sh_now, recipients=targets)
        stage = 'smtp'
        _deliver_smtp(cfg, msg, recipients=targets, timeout=timeout)
    except Exception as exc:
        if claimed:
            try:
                with database() as db:
                    db.execute('DELETE FROM meta WHERE k=?', (sent_key,))
                    db.execute(
                        "INSERT OR REPLACE INTO meta(k,v) VALUES('daily_digest_retry_after',?)",
                        (str(int(now_epoch + _DAILY_DIGEST_RETRY_COOLDOWN_SECONDS)),),
                    )
            except Exception:
                pass
        try:
            from module.logger import logger
            logger.warning(f'每日汇总日报发送失败 ({target_date}, stage={stage}): {type(exc).__name__}')
        except Exception:
            pass
        if force:
            if stage == 'build':
                raise RuntimeError(f'日报生成失败（{type(exc).__name__}）') from exc
            if isinstance(exc, smtplib.SMTPAuthenticationError):
                raise RuntimeError('SMTP 认证失败，请检查发件邮箱与授权码是否正确') from exc
            raise RuntimeError(f'SMTP 发件失败（{type(exc).__name__}），请检查服务器地址、端口及网络') from exc
        return {
            'ok': False,
            'sent': False,
            'date': target_date,
            'reason': 'smtp_error' if stage == 'smtp' else 'build_error',
            'error': type(exc).__name__,
        }

    try:
        with database() as db:
            if force:
                db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (sent_key, str(int(now_epoch))))
            db.execute("DELETE FROM meta WHERE k='daily_digest_retry_after'")
    except Exception:
        pass

    return {
        'ok': True,
        'sent': True,
        'date': target_date,
        'recipients': targets,
        'totals': digest.get('totals', {}),
    }
