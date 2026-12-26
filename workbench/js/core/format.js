const HTML_ESC_MAP = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function esc(value) {
  return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => HTML_ESC_MAP[ch]);
}

export function roleMetaText(r) {
  if (!r) return "";
  return [r.zone, r.label].filter((v) => v != null && String(v).trim() !== "").join(" · ");
}

export function cssEscape(value) {
  const str = String(value == null ? "" : value);
  if (typeof globalThis.CSS !== "undefined" && typeof globalThis.CSS.escape === "function") {
    return globalThis.CSS.escape(str);
  }
  let out = "";
  for (let i = 0; i < str.length; i++) {
    const ch = str.charAt(i);
    const code = str.charCodeAt(i);
    if (code === 0) {
      out += "\uFFFD";
    } else if (
      (code >= 0x01 && code <= 0x1f) ||
      code === 0x7f ||
      (i === 0 && code >= 0x30 && code <= 0x39) ||
      (i === 1 && code >= 0x30 && code <= 0x39 && str.charCodeAt(0) === 0x2d)
    ) {
      out += "\\" + code.toString(16) + " ";
    } else if (i === 0 && str.length === 1 && code === 0x2d) {
      out += "\\" + ch;
    } else if (
      code >= 0x80 ||
      code === 0x2d ||
      code === 0x5f ||
      (code >= 0x30 && code <= 0x39) ||
      (code >= 0x41 && code <= 0x5a) ||
      (code >= 0x61 && code <= 0x7a)
    ) {
      out += ch;
    } else {
      out += "\\" + ch;
    }
  }
  return out;
}

export function fmtElapsed(sec) {
  const safe = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
}

export function fmtCountdown(dueSec, nowSec) {
  const diff = Math.floor(dueSec - nowSec);
  if (!Number.isFinite(diff) || diff < 0 || diff > 86400) return "";
  if (diff < 60) return "<1分钟";
  const mins = Math.ceil(diff / 60);
  if (mins < 60) return mins + "分钟后";
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h + "小时" + (m ? m + "分" : "") + "后";
}

export function fmtOverdue(dueSec, nowSec) {
  const diff = Math.floor(nowSec - dueSec);
  if (!Number.isFinite(diff) || diff < 60) return "";
  const mins = Math.floor(diff / 60);
  if (mins < 60) return "逾期 " + mins + "分钟";
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return "逾期 " + h + "小时" + (m ? m + "分" : "");
}

const hmFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const dayFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

const mdHmFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const shanghaiPartsFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

export function hm(ts) {
  return hmFmt.format(new Date(ts * 1000));
}

export function mdHm(ts) {
  return mdHmFmt.format(new Date(ts * 1000));
}

export function fmtPlanTime(ts, nowSec) {
  const d = new Date(ts * 1000);
  const baseNow = nowSec != null ? nowSec : Math.floor(Date.now() / 1000);
  const n = new Date(baseNow * 1000);
  if (dayFmt.format(d) === dayFmt.format(n)) return hmFmt.format(d);
  const tom = new Date(n.getTime() + 86400000);
  if (dayFmt.format(d) === dayFmt.format(tom)) return "次日 " + hmFmt.format(d);
  return mdHmFmt.format(d);
}

export function shanghaiFormat(dateObj) {
  const parts = {};
  shanghaiPartsFmt.formatToParts(dateObj).forEach((p) => {
    parts[p.type] = p.value;
  });
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

export function shanghaiNow(nowMs = Date.now()) {
  return shanghaiFormat(new Date(nowMs));
}

export function shanghaiDeferTarget(mode, nowMs = Date.now()) {
  if (mode === "tom09") {
    const tom = new Date(nowMs + 86400000);
    return shanghaiFormat(tom).slice(0, 10) + " 09:00:00";
  }
  const mins = Number(mode) || 0;
  return shanghaiFormat(new Date(nowMs + mins * 60000));
}

export function parseShanghaiSec(dtStr) {
  if (!dtStr || typeof dtStr !== "string") return null;
  const ms = Date.parse(dtStr.trim().replace(" ", "T") + "+08:00");
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}
