"""Zero-dependency SMTP email alerting for critical multi-role OAS events.

Reads credentials strictly from the host-local ``config/rotation/notify.json``
(mode 0600, never committed to git) or ``OAS_NOTIFY_SMTP_*`` environment
variables. Runs asynchronously on a daemon thread with persistent SQLite
per-event cooldown deduplication so alerting never blocks or spams scheduling.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
import json
import os
from pathlib import Path
import smtplib
import threading
import time
from typing import Any

from module.role_store import D, database

_TZ_SH = timezone(timedelta(hours=8))
_DEFAULT_COOLDOWN_SECONDS = 1800
_MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024
_DEFAULT_BODY_PREFIX = '请立刻在主聊天通知我以下异常，只描述现象：'

EVENT_TITLES = {
    'auth_expired': '账号授权已过期（需重新扫码）',
    'hard_stop': '身份核验熔断（已暂停调度）',
    'displaced': '账号异地顶号（进入冷却）',
    'task_skipped': '任务异常跳过本轮',
    'oom_kill': '容器内存不足强杀任务',
    'test': '模拟告警连通性测试',
}


def notify_config_path() -> Path:
    return Path(D) / 'notify.json'


def load_notify_config() -> dict[str, Any] | None:
    """Load SMTP notification config from rotation/notify.json + env overrides."""
    cfg: dict[str, Any] = {}
    path = notify_config_path()
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass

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
        cfg['recipients'] = [
            x.strip() for x in os.environ['OAS_NOTIFY_SMTP_TO'].split(',') if x.strip()
        ]
    if 'OAS_NOTIFY_ENABLED' in os.environ:
        cfg['enabled'] = os.environ['OAS_NOTIFY_ENABLED'].strip().lower() in ('1', 'true', 'yes', 'on')
    if 'OAS_NOTIFY_BODY_PREFIX' in os.environ:
        cfg['body_prefix'] = os.environ['OAS_NOTIFY_BODY_PREFIX'].strip()

    if not cfg.get('enabled'):
        return None
    host = str(cfg.get('smtp_host') or '').strip()
    user = str(cfg.get('username') or '').strip()
    pwd = str(cfg.get('password') or '').strip()
    raw_to = cfg.get('recipients')
    if isinstance(raw_to, str):
        recipients = [x.strip() for x in raw_to.split(',') if x.strip()]
    elif isinstance(raw_to, list):
        recipients = [str(x).strip() for x in raw_to if str(x).strip()]
    else:
        recipients = []
    if not (host and user and pwd and recipients):
        return None

    try:
        port = int(cfg.get('smtp_port') or 465)
    except (TypeError, ValueError):
        port = 465
    try:
        cooldown = max(0, int(cfg.get('cooldown_seconds', _DEFAULT_COOLDOWN_SECONDS)))
    except (TypeError, ValueError):
        cooldown = _DEFAULT_COOLDOWN_SECONDS

    return {
        'enabled': True,
        'smtp_host': host,
        'smtp_port': port,
        'use_ssl': bool(cfg.get('use_ssl', port == 465)),
        'username': user,
        'password': pwd,
        'sender_name': str(cfg.get('sender_name') or '').strip(),
        'body_prefix': (
            str(cfg['body_prefix']).strip()
            if 'body_prefix' in cfg and cfg['body_prefix'] is not None
            else _DEFAULT_BODY_PREFIX
        ),
        'recipients': recipients,
        'cooldown_seconds': cooldown,
        'events': cfg.get('events') if isinstance(cfg.get('events'), dict) else {},
    }


def _event_enabled(cfg: dict[str, Any], event_kind: str) -> bool:
    if event_kind == 'test':
        return True
    events = cfg.get('events') or {}
    if not events:
        return True
    return bool(events.get(event_kind, True))


def _consume_cooldown(dedup_key: str, cooldown_seconds: int, *, now_ts: float | None = None) -> bool:
    """Return True if alert is allowed now (and records timestamp), False if still cooling."""
    if cooldown_seconds <= 0:
        return True
    now = float(time.time() if now_ts is None else now_ts)
    meta_key = f'notify_sent:{dedup_key}'
    try:
        with database() as db:
            row = db.execute('SELECT v FROM meta WHERE k=?', (meta_key,)).fetchone()
            if row and row[0]:
                try:
                    last_ts = float(row[0])
                    if now - last_ts < cooldown_seconds:
                        return False
                except (TypeError, ValueError):
                    pass
            db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (meta_key, str(int(now))))
    except Exception:
        # Never drop a critical alert merely due to a transient SQLite lookup issue
        return True
    return True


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
) -> EmailMessage:
    """Build a UTF-8 alert EmailMessage (optionally attaching diagnostic frame)."""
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

    msg = EmailMessage()
    msg['Subject'] = ' · '.join(subject_parts)
    msg['From'] = formataddr((sender_name, sender_addr)) if sender_name else sender_addr
    msg['To'] = ', '.join(cfg['recipients'])
    msg['Date'] = format_datetime(sh_now)
    msg['Message-ID'] = make_msgid(domain=sender_domain or None)
    msg.set_content('\n'.join(lines) + '\n', charset='utf-8')

    if attachment is not None:
        raw, subtype, filename = attachment
        msg.add_attachment(raw, maintype='image', subtype=subtype, filename=filename)
    return msg


def _deliver_smtp(cfg: dict[str, Any], msg: EmailMessage, *, timeout: float = 15.0) -> None:
    host = cfg['smtp_host']
    port = int(cfg['smtp_port'])
    from_addr = cfg['username']
    to_addrs = list(cfg['recipients'])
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
) -> bool:
    """Dispatch an email alert for a critical OAS event.

    Returns True if a delivery was scheduled (async) or succeeded (sync),
    False if disabled, filtered, in cooldown, or failed.
    """
    cfg = load_notify_config()
    if cfg is None or not _event_enabled(cfg, event_kind):
        return False

    dedup_key = f'{event_kind}:{pid or role_label or "global"}:{task or "-"}'
    if not bypass_cooldown and not _consume_cooldown(dedup_key, cfg['cooldown_seconds'], now_ts=now_ts):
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
    )

    def _run() -> bool:
        try:
            _deliver_smtp(cfg, msg)
            return True
        except Exception as exc:
            try:
                from module.logger import logger
                logger.warning(f'邮件告警发送失败 ({event_kind}): {type(exc).__name__}')
            except Exception:
                pass
            return False

    if sync:
        return _run()

    t = threading.Thread(target=_run, name=f'oas-notify-{event_kind}', daemon=True)
    t.start()
    return True
