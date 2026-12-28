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
import json
import os
from pathlib import Path
import re
import smtplib
import threading
import time
from typing import Any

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

_EMAIL_RE = re.compile(r'^[^@\s<>",;:\r\n]+@[^@\s<>",;:\r\n]+\.[^@\s<>",;:\r\n]{2,}$')
_PID_RE = re.compile(r'^r[0-9a-f]{24}$')
_SPLIT_EMAIL_RE = re.compile(r'[\s,;，；]+')

VALID_OVERRIDE_MODES = frozenset({'inherit', 'append', 'override', 'mute'})

ALERT_EVENT_KEYS = (
    'auth_expired',
    'hard_stop',
    'displaced',
    'task_skipped',
    'oom_kill',
    'card_depleted',
)

EVENT_TITLES = {
    'auth_expired': '账号授权已过期（需重新扫码）',
    'hard_stop': '身份核验熔断（已暂停调度）',
    'displaced': '账号异地顶号（进入冷却）',
    'task_skipped': '任务异常跳过本轮',
    'oom_kill': '容器内存不足强杀任务',
    'card_depleted': '结界卡耗尽（未找到可用结界卡）',
    'test': '模拟告警连通性测试',
}

EVENT_CATALOG = [
    {'key': key, 'label': EVENT_TITLES[key]}
    for key in ALERT_EVENT_KEYS
]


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
        'events': normalize_events(cfg.get('events')),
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

        if enabled:
            if not (smtp_host and username and effective_password):
                raise ValueError('启用邮件告警前，请完整填写发件 SMTP 服务器、发件邮箱和授权码')
            has_any_recipient = bool(recipients) or any(
                ov.get('mode') in ('override', 'append') and ov.get('recipients')
                for ov in role_overrides.values()
            )
            if not has_any_recipient:
                raise ValueError('请至少配置 1 个全局收件邮箱或角色专属收件邮箱')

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

    subject_parts = [f'[OAS告警] {title}']
    if role_label:
        subject_parts.append(role_label)
    if task:
        subject_parts.append(task)

    lines: list[str] = []
    body_prefix = str(cfg.get('body_prefix') or '').strip()
    if body_prefix:
        lines.append(body_prefix)
    lines.extend([
        f'告警类型：{title}',
        f'发生时间：{stamp} (Asia/Shanghai)',
    ])
    if role_label:
        lines.append(f'涉及角色：{role_label}')
    if task:
        lines.append(f'涉及任务：{task}')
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
    if cfg.get('use_ssl', True):
        with smtplib.SMTP_SSL(host, port, timeout=timeout) as server:
            server.login(cfg['username'], cfg['password'])
            server.send_message(msg, from_addr=from_addr, to_addrs=to_addrs)
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            server.ehlo()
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
