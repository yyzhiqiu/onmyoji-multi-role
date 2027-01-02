const EMAIL_RE = /^[^@\s<>",;:\r\n]+@[^@\s<>",;:\r\n]+\.[^@\s<>",;:\r\n]{2,}$/;
const SPLIT_RE = /[\s,;，；]+/;

export const MAX_RECIPIENTS_PER_LIST = 20;
export const DEFAULT_BODY_PREFIX = "请立刻在主聊天通知我以下异常，只描述现象：";
export const DEFAULT_DAILY_DIGEST_TIME = "21:30";
const HHMM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;

export const NOTIFY_MODES = [
  { key: "inherit", label: "跟随全局" },
  { key: "append", label: "全局+追加" },
  { key: "override", label: "独立邮箱" },
  { key: "mute", label: "静默" },
];

export const SMTP_PRESETS = [
  { id: "qq", label: "QQ 邮箱", host: "smtp.qq.com", port: 465, use_ssl: true },
  { id: "163", label: "163 邮箱", host: "smtp.163.com", port: 465, use_ssl: true },
  { id: "gmail", label: "Gmail", host: "smtp.gmail.com", port: 465, use_ssl: true },
];

export const DEFAULT_EVENT_CATALOG = [
  { key: "auth_expired", label: "账号授权已过期（需重新扫码）" },
  { key: "hard_stop", label: "身份核验熔断（已暂停调度）" },
  { key: "displaced", label: "账号异地顶号（进入冷却）" },
  { key: "task_skipped", label: "任务异常跳过本轮" },
  { key: "oom_kill", label: "容器内存不足强杀任务" },
  { key: "card_depleted", label: "结界卡耗尽（未找到可用结界卡）" },
  { key: "daily_digest", label: "每日多号收益汇总日报" },
];

export function isValidEmail(addr) {
  const s = String(addr || "").trim();
  return s.length > 0 && s.length <= 254 && EMAIL_RE.test(s);
}

export function parseEmailInput(raw) {
  const tokens = Array.isArray(raw)
    ? raw.flatMap((x) => String(x || "").split(SPLIT_RE))
    : String(raw || "").split(SPLIT_RE);
  const valid = [];
  const invalid = [];
  const seen = new Set();
  for (const tok of tokens) {
    const s = tok.trim();
    if (!s) continue;
    if (!isValidEmail(s)) {
      invalid.push(s);
      continue;
    }
    const low = s.toLowerCase();
    if (seen.has(low)) continue;
    seen.add(low);
    valid.push(s);
  }
  return { valid, invalid };
}

export function mergeUniqueEmails(existing, added) {
  const out = [];
  const seen = new Set();
  for (const list of [existing || [], added || []]) {
    for (const item of list) {
      const s = String(item || "").trim();
      if (!s) continue;
      const low = s.toLowerCase();
      if (seen.has(low)) continue;
      seen.add(low);
      out.push(s);
    }
  }
  return out;
}

export function normalizeOverride(raw) {
  const mode = raw && typeof raw.mode === "string" ? raw.mode : "inherit";
  const safeMode = NOTIFY_MODES.some((m) => m.key === mode) ? mode : "inherit";
  const recipients =
    safeMode === "append" || safeMode === "override"
      ? parseEmailInput((raw && raw.recipients) || []).valid
      : [];
  return { mode: safeMode, recipients };
}

export function resolveRoleRouting(globalRecipients, override) {
  const gList = Array.isArray(globalRecipients) ? globalRecipients : [];
  const ov = normalizeOverride(override);
  if (ov.mode === "mute") {
    return {
      mode: "mute",
      roleRecipients: [],
      effective: [],
      summaryText: "已静默 · 此角色不发送邮件",
      tone: "muted",
    };
  }
  if (ov.mode === "override") {
    return {
      mode: "override",
      roleRecipients: ov.recipients,
      effective: ov.recipients,
      summaryText: ov.recipients.length
        ? `仅发往（${ov.recipients.length}）：${ov.recipients.join("、")}`
        : "请至少添加 1 个专属收件邮箱",
      tone: ov.recipients.length ? "custom" : "warn",
    };
  }
  if (ov.mode === "append") {
    const merged = mergeUniqueEmails(gList, ov.recipients).slice(0, MAX_RECIPIENTS_PER_LIST);
    return {
      mode: "append",
      roleRecipients: ov.recipients,
      effective: merged,
      summaryText: ov.recipients.length
        ? `共发往（${merged.length}）：${merged.join("、")}`
        : "请至少添加 1 个追加邮箱，或切回「跟随全局」",
      tone: ov.recipients.length ? "custom" : "warn",
    };
  }
  return {
    mode: "inherit",
    roleRecipients: [],
    effective: gList,
    summaryText: gList.length
      ? `跟随全局（${gList.length}）：${gList.join("、")}`
      : "跟随全局（当前尚未配置全局收件邮箱）",
    tone: gList.length ? "ok" : "muted",
  };
}

export function createDraftFromServer(serverCfg) {
  const src = serverCfg && typeof serverCfg === "object" ? serverCfg : {};
  const overrides = Object.create(null);
  const rawOv = src.role_overrides && typeof src.role_overrides === "object" ? src.role_overrides : {};
  for (const [pid, spec] of Object.entries(rawOv)) {
    overrides[pid] = normalizeOverride(spec);
  }
  const events = Object.create(null);
  const srcEvents = src.events && typeof src.events === "object" ? src.events : {};
  const catalog = Array.isArray(src.event_catalog) && src.event_catalog.length
    ? src.event_catalog
    : DEFAULT_EVENT_CATALOG;
  for (const item of catalog) {
    events[item.key] = srcEvents[item.key] !== false;
  }
  const port = Number(src.smtp_port) || 465;
  const cooldownSec = Number.isFinite(Number(src.cooldown_seconds))
    ? Math.max(0, Math.min(86400, Math.round(Number(src.cooldown_seconds))))
    : 1800;

  return {
    enabled: Boolean(src.enabled),
    smtp_host: String(src.smtp_host || ""),
    smtp_port: port,
    use_ssl: src.use_ssl !== undefined ? Boolean(src.use_ssl) : port === 465,
    username: String(src.username || ""),
    password: "",
    password_set: Boolean(src.password_set),
    sender_name: String(src.sender_name || ""),
    body_prefix: src.body_prefix !== undefined && src.body_prefix !== null
      ? String(src.body_prefix)
      : DEFAULT_BODY_PREFIX,
    cooldown_minutes: Math.round(cooldownSec / 60),
    daily_digest_enabled: Boolean(src.daily_digest_enabled),
    daily_digest_time: HHMM_RE.test(String(src.daily_digest_time || "").trim())
      ? String(src.daily_digest_time).trim()
      : DEFAULT_DAILY_DIGEST_TIME,
    recipients: parseEmailInput(src.recipients || []).valid,
    events,
    event_catalog: catalog,
    role_overrides: overrides,
  };
}

export function validateAndBuildNotifyPayload(draft, roles = []) {
  const host = String(draft.smtp_host || "").trim();
  const port = Number(draft.smtp_port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return { ok: false, error: "SMTP 端口必须为 1–65535 的整数" };
  }
  const user = String(draft.username || "").trim();
  if (user && !isValidEmail(user)) {
    return { ok: false, error: `发件邮箱格式无效：${user}` };
  }
  const cooldownMin = Number(draft.cooldown_minutes);
  if (!Number.isFinite(cooldownMin) || cooldownMin < 0 || cooldownMin > 1440) {
    return { ok: false, error: "冷却时间须在 0–1440 分钟之间" };
  }
  const digestTime = String(draft.daily_digest_time || DEFAULT_DAILY_DIGEST_TIME).trim() || DEFAULT_DAILY_DIGEST_TIME;
  if (!HHMM_RE.test(digestTime)) {
    return { ok: false, error: "每日汇总时间格式无效，应为 HH:MM（00:00–23:59）" };
  }

  const parsedGlobal = parseEmailInput(draft.recipients || []);
  if (parsedGlobal.invalid.length) {
    return { ok: false, error: `全局收件邮箱格式无效：${parsedGlobal.invalid[0]}` };
  }
  if (parsedGlobal.valid.length > MAX_RECIPIENTS_PER_LIST) {
    return { ok: false, error: `全局收件邮箱最多配置 ${MAX_RECIPIENTS_PER_LIST} 个` };
  }

  const roleNameByPid = Object.create(null);
  for (const r of roles || []) {
    if (r && r.id) roleNameByPid[r.id] = r.name || r.id.slice(0, 6);
  }

  const cleanOverrides = {};
  for (const [pid, rawSpec] of Object.entries(draft.role_overrides || {})) {
    const mode = rawSpec && rawSpec.mode ? String(rawSpec.mode) : "inherit";
    if (mode === "inherit") continue;
    if (mode === "mute") {
      cleanOverrides[pid] = { mode: "mute", recipients: [] };
      continue;
    }
    const parsedRole = parseEmailInput((rawSpec && rawSpec.recipients) || []);
    const label = roleNameByPid[pid] || pid.slice(0, 6);
    if (parsedRole.invalid.length) {
      return { ok: false, error: `${label} 邮箱格式无效：${parsedRole.invalid[0]}` };
    }
    if (!parsedRole.valid.length) {
      const mLabel = mode === "override" ? "独立邮箱" : "全局+追加";
      return { ok: false, error: `「${label}」设为${mLabel}时，请至少添加 1 个收件邮箱` };
    }
    if (parsedRole.valid.length > MAX_RECIPIENTS_PER_LIST) {
      return { ok: false, error: `「${label}」最多配置 ${MAX_RECIPIENTS_PER_LIST} 个收件邮箱` };
    }
    cleanOverrides[pid] = { mode, recipients: parsedRole.valid };
  }

  const hasPassword = Boolean(String(draft.password || "").trim() || draft.password_set);
  const digestEnabled = Boolean(draft.daily_digest_enabled);
  if (draft.enabled || digestEnabled) {
    if (!host || !user || !hasPassword) {
      return { ok: false, error: "启用邮件告警或每日汇总前，请先在下方「发件 SMTP 服务器」填写服务器、发件邮箱与授权码" };
    }
    const hasAnyRoleRecip = Object.values(cleanOverrides).some(
      (ov) => (ov.mode === "override" || ov.mode === "append") && ov.recipients.length > 0,
    );
    if (!parsedGlobal.valid.length && !hasAnyRoleRecip) {
      return { ok: false, error: "请至少配置 1 个全局收件邮箱或角色专属收件邮箱" };
    }
    if (digestEnabled && !parsedGlobal.valid.length) {
      return { ok: false, error: "启用每日收益汇总邮件前，请至少配置 1 个全局收件邮箱" };
    }
  }

  const payload = {
    enabled: Boolean(draft.enabled),
    smtp_host: host,
    smtp_port: port,
    use_ssl: Boolean(draft.use_ssl),
    username: user,
    sender_name: String(draft.sender_name || "").trim(),
    body_prefix: String(draft.body_prefix ?? DEFAULT_BODY_PREFIX).trim(),
    cooldown_seconds: Math.round(cooldownMin * 60),
    daily_digest_enabled: digestEnabled,
    daily_digest_time: digestTime,
    recipients: parsedGlobal.valid,
    events: { ...(draft.events || {}) },
    role_overrides: cleanOverrides,
  };
  if (String(draft.password || "").trim()) {
    payload.password = String(draft.password).trim();
  }
  return { ok: true, payload };
}
