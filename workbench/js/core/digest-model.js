/**
 * Pure presentation helpers for the Workbench Home "今日 / 本周收菜总览" matrix.
 */

export const DIGEST_COLUMNS = [
  { key: "checkin", label: "签到", period: "day", task: "KekkaiUtilize" },
  { key: "gift", label: "礼包", period: "day", task: "KekkaiUtilize" },
  { key: "area_boss", label: "地鬼", period: "day", task: "AreaBoss" },
  { key: "demon", label: "逢魔", period: "day", task: "DemonEncounter" },
  { key: "rich_man", label: "商店", period: "week", task: "RichMan" },
  { key: "weekly", label: "摸鱼", period: "week", task: "WeeklyTrifles" },
];

const STATE_SYMBOLS = {
  done: "✓",
  warn: "!",
  pending: "·",
  off: "—",
};

const STATE_LABELS = {
  done: "已完成",
  warn: "需关注",
  pending: "待执行",
  off: "未启用",
};

export function normalizeDigestState(rawState) {
  if (rawState === "done" || rawState === "warn" || rawState === "pending" || rawState === "off") {
    return rawState;
  }
  return "pending";
}

/**
 * Aligns backend digest rows with the user's ordered role catalog and computes
 * daily/weekly completion counters, live running highlights, and warning list.
 */
export function buildDigestView(digest, roles, live = null) {
  if (!digest || typeof digest !== "object" || !Array.isArray(digest.rows) || !digest.rows.length) {
    return null;
  }

  const columns =
    Array.isArray(digest.columns) && digest.columns.length
      ? digest.columns.map((c) => ({
          key: String(c.key || ""),
          label: String(c.label || c.key || ""),
          period: c.period === "week" ? "week" : "day",
          task: String(c.task || ""),
        }))
      : DIGEST_COLUMNS.map((c) => ({ ...c }));

  const rowByPid = new Map();
  for (const row of digest.rows) {
    if (row && row.pid) rowByPid.set(row.pid, row);
  }

  const roleList = Array.isArray(roles) ? roles : [];
  const roleByPid = new Map();
  const orderedPids = [];
  for (const r of roleList) {
    if (!r || !r.id) continue;
    roleByPid.set(r.id, r);
    if (rowByPid.has(r.id)) orderedPids.push(r.id);
  }
  for (const row of digest.rows) {
    if (row && row.pid && !roleByPid.has(row.pid)) {
      orderedPids.push(row.pid);
    }
  }
  if (!orderedPids.length) return null;

  const livePid = live && typeof live === "object" ? String(live.pid || "") : "";
  const liveTask = live && typeof live === "object" ? String(live.task || "") : "";

  let dayDone = 0;
  let dayTotal = 0;
  let weekDone = 0;
  let weekTotal = 0;
  let warnCount = 0;
  const warns = [];

  const rows = orderedPids.map((pid) => {
    const rawRow = rowByPid.get(pid) || {};
    const roleMeta = roleByPid.get(pid) || null;
    const roleName = (roleMeta && roleMeta.name) || pid;
    const roleEnabled = roleMeta ? !!roleMeta.enabled : !!rawRow.enabled;
    const rawItems = rawRow.items && typeof rawRow.items === "object" ? rawRow.items : {};

    const dayCells = [];
    const weekCells = [];

    for (const col of columns) {
      const cellRaw = rawItems[col.key] || {};
      const st = normalizeDigestState(cellRaw.state);
      const task = String(cellRaw.task || col.task || "");
      const running = Boolean(livePid && livePid === pid && liveTask && liveTask === task && st !== "done" && st !== "off");
      const detail = running
        ? "执行中"
        : String(cellRaw.detail || STATE_LABELS[st] || "");
      const periodLabel = col.period === "week" ? "本周" : "今日";
      const cell = {
        key: col.key,
        label: col.label,
        period: col.period,
        task,
        state: st,
        running,
        symbol: STATE_SYMBOLS[st],
        detail,
        title: `${roleName} · ${periodLabel}${col.label}：${detail}`,
      };

      if (st !== "off") {
        if (col.period === "week") {
          weekTotal += 1;
          if (st === "done") weekDone += 1;
        } else {
          dayTotal += 1;
          if (st === "done") dayDone += 1;
        }
        if (st === "warn" && !running) {
          warnCount += 1;
          warns.push({ pid, roleName, label: col.label, task, detail });
        }
      }

      if (col.period === "week") weekCells.push(cell);
      else dayCells.push(cell);
    }

    return {
      pid,
      name: roleName,
      enabled: roleEnabled,
      dayCells,
      weekCells,
    };
  });

  const dateStr = String(digest.date || "");
  const shortDate = /^\d{4}-\d{2}-\d{2}$/.test(dateStr) ? dateStr.slice(5) : dateStr;

  return {
    date: dateStr,
    shortDate,
    weekStart: String(digest.week_start || ""),
    columns,
    rows,
    warns,
    summary: {
      dayDone,
      dayTotal,
      weekDone,
      weekTotal,
      warnCount,
      allDayDone: dayTotal > 0 && dayDone === dayTotal,
      allWeekDone: weekTotal > 0 && weekDone === weekTotal,
    },
  };
}
