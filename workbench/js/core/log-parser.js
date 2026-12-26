import { LOG_TASK_ZH } from "./i18n.js";

const HISTORY_LINE_RE = /^(\d{2,4}-\d{2}(?:-\d{2})?\s+\d{2}:\d{2}(?::\d{2})?)\s{2,}([A-Za-z0-9_]+)\s{2,}(.+)$/;
const STRUCTURED_LOG_RE =
  /^(?:\d{4}-\d{2}-\d{2}\s+)?(\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:\s*\|\s*|\s{2,})(信息|警告|错误|异常|严重|INFO|WARNING|WARN|ERROR|CRITICAL|DEBUG)(?:\s*\|\s*|\s+)(.*)$/i;
const ERR_TONE_RE = /待核对|异常|失败|停止|熔断|授权已过期|ERROR|CRITICAL|Traceback|Exception/i;
const WARN_TONE_RE = /已跳过|延后|待复查|未完成|冷却|中断|WARNING|WARN\b/i;

export function formatDisplayLogLine(line) {
  if (!line || typeof line !== "string") return "";
  const trimmed = line.trim();
  if (!trimmed) return "";
  const m = trimmed.match(STRUCTURED_LOG_RE);
  if (m) {
    const time = m[1];
    const lvlRaw = m[2].toUpperCase();
    const msg = m[3].replace(/\s{2,}/g, " ").trim();
    if (lvlRaw === "ERROR" || lvlRaw === "CRITICAL" || lvlRaw === "错误" || lvlRaw === "异常" || lvlRaw === "严重") {
      return `${time} · [异常] ${msg}`;
    }
    if (lvlRaw === "WARNING" || lvlRaw === "WARN" || lvlRaw === "警告") {
      return `${time} · [警告] ${msg}`;
    }
    return msg ? `${time} · ${msg}` : time;
  }
  return trimmed.replace(/\s{3,}/g, " ");
}

export function parseRecentLogPayload(txt, translateFn) {
  if (!txt || typeof txt !== "string") return { items: [], raw: "", header: "" };
  const normalized = txt.replace(/\r\n/g, "\n");
  const sep = normalized.indexOf("\n\n");
  if (sep < 0) return { items: [], raw: normalized, header: "" };

  const headLines = normalized
    .slice(0, sep)
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);

  if (!headLines.length || headLines[0].indexOf("·") < 0) {
    return { items: [], raw: normalized, header: "" };
  }

  const trFn =
    typeof translateFn === "function"
      ? translateFn
      : (k, fb) => fb || k;

  const items = [];
  const strayLines = [];
  for (let i = 1; i < headLines.length; i++) {
    const line = headLines[i];
    const m = line.match(HISTORY_LINE_RE);
    if (!m) {
      strayLines.push(line);
      continue;
    }
    const st = m[3].trim();
    const tone = /待核对|异常|失败|停止/.test(st)
      ? "err"
      : /已跳过|延后|待复查|未完成|冷却|中断/.test(st)
        ? "warn"
        : "";
    items.push({
      stamp: m[1],
      task: m[2],
      taskZh: trFn(m[2], LOG_TASK_ZH[m[2]] || m[2]),
      status: st,
      tone,
    });
  }

  const rawBody = normalized.slice(sep + 2).replace(/^\n+/, "");
  if (!items.length && strayLines.length) {
    return { items: [], raw: normalized, header: "" };
  }
  const combinedRaw = strayLines.length
    ? (strayLines.join("\n") + (rawBody ? "\n" + rawBody : ""))
    : rawBody;
  return { items, raw: combinedRaw, header: headLines[0] };
}

export function classifyLogLine(line) {
  if (!line) return "info";
  if (ERR_TONE_RE.test(line)) return "err";
  if (WARN_TONE_RE.test(line)) return "warn";
  return "info";
}

export function filterLogLines(raw, { query = "", onlyProblems = false } = {}) {
  if (!raw || typeof raw !== "string") return [];
  const q = String(query || "").trim().toLowerCase();
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const text = lines[i];
    if (!text.trim()) continue;
    const tone = classifyLogLine(text);
    if (onlyProblems && tone === "info") continue;
    const displayText = formatDisplayLogLine(text);
    if (q && text.toLowerCase().indexOf(q) < 0 && displayText.toLowerCase().indexOf(q) < 0) continue;
    out.push({ text, displayText, tone });
  }
  return out;
}
