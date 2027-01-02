export class AuthExpiredError extends Error {
  constructor(message = "登录会话已过期，请重新登录", loginUrl = "") {
    super(message);
    this.name = "AuthExpiredError";
    this.isAuthExpired = true;
    this.loginUrl = loginUrl;
  }
}

export function detectApiBase(win = globalThis, loc = globalThis.location) {
  const explicit = win && win.__OAS_API_BASE__;
  const raw =
    explicit !== undefined && explicit !== null
      ? String(explicit)
      : loc && typeof loc.pathname === "string" && loc.pathname.startsWith("/android/tasks")
        ? "/android/task-api"
        : "";
  return raw.replace(/\/+$/, "");
}

export function detectHomeUrl(loc = globalThis.location) {
  if (loc && typeof loc.pathname === "string" && loc.pathname.startsWith("/android/tasks")) {
    return "/android/tasks/";
  }
  return "/workbench/";
}

export function detectLoginUrl(loc = globalThis.location) {
  if (loc && typeof loc.pathname === "string" && loc.pathname.startsWith("/android/tasks")) {
    return "/android/login?next=tasks";
  }
  return "/login";
}

export function isAuthExpiredResponse(res) {
  if (!res) return false;
  if (res.status === 401) return true;
  if (res.redirected && /\/login\b/i.test(String(res.url || ""))) return true;
  const ct =
    res.headers && typeof res.headers.get === "function"
      ? String(res.headers.get("content-type") || "")
      : "";
  if (/^\s*text\/html\b/i.test(ct)) return true;
  return false;
}

export function computeBackoffMs(failures, baseMs = 6000, maxMs = 60000) {
  const f = Math.max(0, Math.floor(Number(failures) || 0));
  if (f <= 0) return baseMs;
  if (f === 1) return Math.min(maxMs, baseMs);
  if (f === 2) return Math.min(maxMs, baseMs * 2);
  if (f === 3) return Math.min(maxMs, baseMs * 4);
  return maxMs;
}

function isLegacyQuery422(detail) {
  if (!Array.isArray(detail)) return false;
  return detail.some(
    (item) =>
      item &&
      Array.isArray(item.loc) &&
      item.loc[0] === "query" &&
      (item.loc[1] === "types" || item.loc[1] === "value"),
  );
}

export function createApiClient({
  base = detectApiBase(),
  loginUrl = detectLoginUrl(),
  fetchImpl = (...args) => globalThis.fetch(...args),
  onAuthExpired = null,
} = {}) {
  const cleanBase = String(base || "").replace(/\/+$/, "");

  function triggerAuthExpired(res) {
    const targetUrl =
      res && res.redirected && /\/login\b/i.test(String(res.url || ""))
        ? res.url
        : loginUrl;
    const err = new AuthExpiredError("登录会话已过期，请重新登录", targetUrl);
    if (typeof onAuthExpired === "function") {
      try {
        onAuthExpired(err);
      } catch (_) {}
    }
    throw err;
  }

  async function fetchJSON(path, methodOrPost, payload, signal) {
    const method =
      typeof methodOrPost === "string"
        ? methodOrPost
        : methodOrPost
          ? "POST"
          : "GET";
    const opts = { method, cache: "no-store" };
    if (signal) opts.signal = signal;
    if (payload !== undefined) {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(payload);
    }
    const r = await fetchImpl(cleanBase + path, opts);
    if (isAuthExpiredResponse(r)) {
      triggerAuthExpired(r);
    }
    if (!r.ok || r.redirected) {
      let detail = "";
      let parsed = null;
      try {
        parsed = await r.clone().json();
        detail = parsed && parsed.detail;
      } catch (_) {}
      const err = new Error(
        typeof detail === "string" && detail
          ? detail
          : `请求失败 (HTTP ${r.status || "未知"})，请刷新或重试`,
      );
      err.status = r.status;
      err.detail = detail;
      throw err;
    }
    return r.json();
  }

  async function fetchText(path, signal) {
    const opts = { method: "GET", cache: "no-store" };
    if (signal) opts.signal = signal;
    const r = await fetchImpl(cleanBase + path, opts);
    if (isAuthExpiredResponse(r)) {
      triggerAuthExpired(r);
    }
    if (!r.ok || r.redirected) {
      const err = new Error(`读取日志失败 (HTTP ${r.status || "未知"})`);
      err.status = r.status;
      throw err;
    }
    return r.text();
  }

  async function saveTaskArg(pid, task, group, arg, types, value) {
    const basePath =
      `/rp/${encodeURIComponent(pid)}/oas1/${encodeURIComponent(task)}` +
      `/${encodeURIComponent(group)}/${encodeURIComponent(arg)}/value`;
    try {
      return await fetchJSON(basePath, "PUT", {
        types: String(types),
        value: String(value),
      });
    } catch (err) {
      if (err && err.status === 422 && isLegacyQuery422(err.detail)) {
        const qs = new URLSearchParams({
          types: String(types),
          value: String(value),
        }).toString();
        return fetchJSON(`${basePath}?${qs}`, "PUT");
      }
      throw err;
    }
  }

  async function fetchSystemHealth(signal) {
    try {
      const data = await fetchJSON("/role-catalog/system-health", "GET", undefined, signal);
      return data && typeof data === "object" ? data : null;
    } catch (_) {
      return null;
    }
  }

  return {
    base: cleanBase,
    loginUrl,
    fetchJSON,
    fetchText,
    saveTaskArg,
    fetchSystemHealth,
    roleLogUrl(pid) {
      return `${cleanBase}/rp/${encodeURIComponent(pid)}/oas1/recent-log`;
    },
    diagShotUrl(pid, task, at) {
      return `${cleanBase}/rp/${encodeURIComponent(pid)}/diagnostic/${encodeURIComponent(task)}?t=${at || Date.now()}`;
    },
    dokanShotUrl(filename) {
      return `${cleanBase}/role-catalog/dokan-shot/${encodeURIComponent(filename)}`;
    },
    reauthQrUrl(pid, seq, full, t) {
      return `${cleanBase}/rp/${encodeURIComponent(pid)}/reauth/qr?seq=${encodeURIComponent(seq || 0)}&full=${full ? "1" : "0"}&t=${t || Date.now()}`;
    },
  };
}

export async function fetchSystemHealth({
  base = detectApiBase(),
  fetchImpl = (...args) => globalThis.fetch(...args),
  signal,
} = {}) {
  const cleanBase = String(base || "").replace(/\/+$/, "");
  try {
    const opts = { method: "GET", cache: "no-store" };
    if (signal) opts.signal = signal;
    const res = await fetchImpl(`${cleanBase}/role-catalog/system-health`, opts);
    if (!res || !res.ok || res.redirected || isAuthExpiredResponse(res)) {
      return null;
    }
    const data = await res.json();
    return data && typeof data === "object" ? data : null;
  } catch (_) {
    return null;
  }
}
