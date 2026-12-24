const DATE_TIME_RE = /^(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01]) ([01]\d|2[0-3]):([0-5]\d):([0-5]\d)$/;
const TIME_RE = /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/;
const HM_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

function isRealCalendarDate(year, month, day) {
  const dt = new Date(Date.UTC(year, month - 1, day));
  return (
    dt.getUTCFullYear() === year &&
    dt.getUTCMonth() === month - 1 &&
    dt.getUTCDate() === day
  );
}

export function validateRvInput(tp, raw) {
  const v = raw == null ? "" : String(raw);
  if (tp === "integer") {
    if (!/^-?\d+$/.test(v.trim())) return { err: "请输入有效整数" };
    return { val: String(parseInt(v.trim(), 10)) };
  }
  if (tp === "number") {
    const trimmed = v.trim();
    if (trimmed === "" || !Number.isFinite(Number(trimmed))) {
      return { err: "请输入有效数字" };
    }
    return { val: String(Number(trimmed)) };
  }
  if (tp === "date_time") {
    const t = v.trim();
    const m = t.match(DATE_TIME_RE);
    if (!m) {
      return { err: "请使用 YYYY-MM-DD HH:MM:SS 格式" };
    }
    if (!isRealCalendarDate(Number(m[1]), Number(m[2]), Number(m[3]))) {
      return { err: "日期不存在，请检查年月日" };
    }
    return { val: t };
  }
  if (tp === "time") {
    const tm = v.trim();
    if (!TIME_RE.test(tm)) {
      return { err: "请使用 HH:MM:SS 格式（24 小时制）" };
    }
    return { val: tm };
  }
  if (tp === "time_delta") {
    let td = v.trim();
    if (/^\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(td)) td = "0" + td;
    if (!/^0\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(td)) {
      return { err: "请使用 0D HH:MM:SS 格式（天数 00~09）" };
    }
    return { val: td };
  }
  return { val: v };
}

export function validateRoleName(raw) {
  const value = String(raw == null ? "" : raw).trim();
  if (Array.from(value).length > 32) {
    return { ok: false, err: "角色名称最多 32 个字符" };
  }
  return { ok: true, value };
}

export function validateQuietWindow(win) {
  const start = String(win && win.start ? win.start : "").trim();
  const end = String(win && win.end ? win.end : "").trim();
  if (!start || !end) {
    return { ok: false, err: "请选择完整的开始和结束时间" };
  }
  if (!HM_RE.test(start) || !HM_RE.test(end)) {
    return { ok: false, err: "时间格式无效，请使用 HH:MM" };
  }
  if (start === end) {
    return { ok: false, err: "开始时间和结束时间不能相同" };
  }
  const scope = win && win.scope === "task" ? "task" : "role";
  const task = scope === "task" ? String(win && win.task ? win.task : "").trim() : "";
  if (scope === "task" && !task) {
    return { ok: false, err: "请选择要限制的任务" };
  }
  return { ok: true };
}
