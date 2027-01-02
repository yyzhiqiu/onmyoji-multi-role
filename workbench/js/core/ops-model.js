/**
 * Pure presentation models for cross-role batch task matrix, 7-day health
 * telemetry, and diagnostic screenshot lookups. Zero DOM dependencies.
 */

export const MATRIX_SHORT_LABELS = Object.freeze({
  KekkaiUtilize: "蹭卡",
  KekkaiActivation: "挂卡",
  AreaBoss: "地鬼",
  DemonEncounter: "逢魔",
  Delegation: "委派",
  Hunt: "狩猎",
  RichMan: "商店",
  WeeklyTrifles: "摸鱼",
});

export function formatShortNextRun(nextRun) {
  const s = String(nextRun || "").trim();
  if (!s || s.length < 16) return "";
  // "YYYY-MM-DD HH:MM:SS" -> "MM-DD HH:MM"
  return s.slice(5, 16);
}

export function formatDurationCompact(seconds) {
  const n = Math.max(0, Math.round(Number(seconds) || 0));
  if (n === 0) return "-";
  if (n < 60) return `${n}秒`;
  const m = Math.floor(n / 60);
  const s = n % 60;
  return s ? `${m}分${String(s).padStart(2, "0")}秒` : `${m}分`;
}

export function buildMatrixView(matrix, roles, live) {
  if (!matrix || !Array.isArray(matrix.tasks) || !Array.isArray(matrix.rows)) {
    return null;
  }
  const roleList = Array.isArray(roles) ? roles : [];
  const rowByPid = new Map(matrix.rows.map((r) => [r.pid, r]));
  const nameByPid = new Map(roleList.map((r) => [r.id, r.name || r.id.slice(0, 6)]));

  const orderedPids = [];
  const seen = new Set();
  for (let i = 0; i < roleList.length; i++) {
    const pid = roleList[i].id;
    if (rowByPid.has(pid) && !seen.has(pid)) {
      seen.add(pid);
      orderedPids.push(pid);
    }
  }
  for (let i = 0; i < matrix.rows.length; i++) {
    const pid = matrix.rows[i].pid;
    if (!seen.has(pid)) {
      seen.add(pid);
      orderedPids.push(pid);
    }
  }

  const livePid = live && live.pid ? live.pid : "";
  const liveTask = live && live.task ? live.task : "";

  const colStats = new Map();
  const tasks = matrix.tasks.map((t) => {
    const info = {
      task: t.task,
      label: t.label || t.task,
      shortLabel: MATRIX_SHORT_LABELS[t.task] || t.label || t.task,
      onCount: 0,
      totalCount: orderedPids.length,
      allOn: false,
    };
    colStats.set(t.task, info);
    return info;
  });

  const rows = orderedPids.map((pid) => {
    const raw = rowByPid.get(pid);
    const taskMap = (raw && raw.tasks) || {};
    const cells = tasks.map((col) => {
      const cell = taskMap[col.task] || {};
      const enabled = !!cell.enable;
      if (enabled) colStats.get(col.task).onCount += 1;
      return {
        pid,
        task: col.task,
        label: col.label,
        enable: enabled,
        nextRun: String(cell.next_run || ""),
        nextShort: formatShortNextRun(cell.next_run),
        summary: String(cell.summary || ""),
        running: pid === livePid && col.task === liveTask,
      };
    });
    return {
      pid,
      name: nameByPid.get(pid) || pid.slice(0, 6),
      enabled: raw ? raw.enabled !== false : true,
      cells,
    };
  });

  for (let i = 0; i < tasks.length; i++) {
    tasks[i].allOn = tasks[i].totalCount > 0 && tasks[i].onCount === tasks[i].totalCount;
  }

  return { tasks, rows };
}

export function buildHealthView(health7d) {
  if (!health7d || typeof health7d !== "object") return null;
  const total = Number(health7d.total_runs) || 0;
  const ok = Number(health7d.ok_runs) || 0;
  const warn = Number(health7d.warn_runs) || 0;
  const rate = total > 0 ? Number(health7d.success_rate) : 100;
  const rateTone = total === 0 ? "neutral" : rate >= 90 ? "ok" : rate >= 75 ? "warn" : "err";
  const avgSwitch = Number(health7d.avg_switch_sec) || 0;
  const diagCount = Number(health7d.diag_count) || 0;
  const diagKb = Number(health7d.diag_kb) || 0;
  const diagLabel =
    diagCount === 0
      ? "0 张"
      : diagKb >= 1024
        ? `${diagCount} 张 · ${(diagKb / 1024).toFixed(1)}MB`
        : `${diagCount} 张 · ${diagKb}KB`;

  const rawTasks = Array.isArray(health7d.tasks) ? health7d.tasks : [];
  let maxMin = 0;
  for (let i = 0; i < rawTasks.length; i++) {
    const m = Number(rawTasks[i].total_min) || 0;
    if (m > maxMin) maxMin = m;
  }
  const tasks = rawTasks.slice(0, 6).map((t) => {
    const mins = Number(t.total_min) || 0;
    const pct = maxMin > 0 ? Math.max(8, Math.round((mins / maxMin) * 100)) : 8;
    return {
      task: t.task,
      label: t.task_name || t.task,
      runs: Number(t.runs) || 0,
      ok: Number(t.ok) || 0,
      warn: Number(t.warn) || 0,
      avgSec: Number(t.avg_sec) || 0,
      avgLabel: formatDurationCompact(t.avg_sec),
      totalMin: mins,
      pct,
    };
  });

  const hotspots = (Array.isArray(health7d.hotspots) ? health7d.hotspots : [])
    .slice(0, 4)
    .map((h) => ({
      task: h.task,
      label: h.task_name || h.task,
      count: Number(h.count) || 0,
      detail: String(h.detail || ""),
    }));

  return {
    windowDays: Number(health7d.window_days) || 7,
    totalRuns: total,
    okRuns: ok,
    warnRuns: warn,
    successRate: rate,
    rateTone,
    avgSwitchSec: avgSwitch,
    avgSwitchLabel: avgSwitch > 0 ? formatDurationCompact(avgSwitch) : "-",
    diagCount,
    diagKb,
    diagLabel,
    tasks,
    hotspots,
  };
}

export function getRoleDiagnostics(diagnosticsMap, pid) {
  if (!diagnosticsMap || typeof diagnosticsMap !== "object" || !pid) return [];
  const list = diagnosticsMap[pid];
  if (!Array.isArray(list)) return [];
  return list
    .filter((it) => it && it.task)
    .map((it) => ({
      task: String(it.task),
      at: Number(it.at) || 0,
      size: Number(it.size) || 0,
      kb: Math.max(1, Math.round((Number(it.size) || 0) / 1024)),
    }))
    .sort((a, b) => b.at - a.at || a.task.localeCompare(b.task));
}

const _DOKAN_STAGE_ORDER = Object.freeze({
  Dokan_R1_Target: 10,
  Dokan_R1_Daruma: 11,
  Dokan_R1_Master: 12,
  Dokan_R1_VoteBefore: 13,
  Dokan_R1_VoteAfter: 14,
  Dokan_R1_Rank: 15,
  Dokan_R1_Reward: 16,
  Dokan_R2_Target: 20,
  Dokan_R2_Daruma: 21,
  Dokan_R2_Master: 22,
  Dokan_R2_VoteBefore: 23,
  Dokan_R2_VoteAfter: 24,
  Dokan_R2_Rank: 25,
  Dokan_R2_Reward: 26,
  Dokan_Debug: 90,
});

export function findDiagnosticShots(diagnosticsMap, pid, task) {
  if (!task) return [];
  const list = getRoleDiagnostics(diagnosticsMap, pid);
  const prefix = `${task}_`;
  const matched = list.filter((it) => it.task === task || it.task.startsWith(prefix));
  if (task === "Dokan" && matched.length > 1) {
    matched.sort((a, b) => {
      const oa = _DOKAN_STAGE_ORDER[a.task] ?? 50;
      const ob = _DOKAN_STAGE_ORDER[b.task] ?? 50;
      return oa - ob || b.at - a.at || a.task.localeCompare(b.task);
    });
  }
  return matched;
}

export function findDiagnosticShot(diagnosticsMap, pid, task) {
  const matched = findDiagnosticShots(diagnosticsMap, pid, task);
  if (!matched.length) return null;
  for (let i = 0; i < matched.length; i++) {
    if (matched[i].task === task) return matched[i];
  }
  // For Dokan multi-stage gallery, prefer newest screenshot as single-shot preview
  let best = matched[0];
  for (let i = 1; i < matched.length; i++) {
    if (matched[i].at > best.at) best = matched[i];
  }
  return best;
}

function firstFiniteNum(...vals) {
  for (let i = 0; i < vals.length; i++) {
    const v = vals[i];
    if (v === null || v === undefined || v === "") continue;
    const n = Number(v);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function formatBackupMmDd(val) {
  if (val === null || val === undefined || val === "") return "";
  if (typeof val === "number" && Number.isFinite(val) && val > 1e8) {
    const ms = val > 1e12 ? val : val * 1000;
    const d = new Date(ms + 8 * 3600 * 1000);
    if (!Number.isNaN(d.getTime())) {
      const m = String(d.getUTCMonth() + 1).padStart(2, "0");
      const day = String(d.getUTCDate()).padStart(2, "0");
      return `${m}-${day}`;
    }
  }
  const s = String(val).trim();
  if (!s) return "";
  const full = s.match(/(\d{4})[-/](\d{2})[-/](\d{2})/);
  if (full) return `${full[2]}-${full[3]}`;
  const short = s.match(/\b(\d{2})[-/](\d{2})\b/);
  if (short) return `${short[1]}-${short[2]}`;
  return "";
}

function extractOcrHealth(raw) {
  const obj =
    (raw.ocr && typeof raw.ocr === "object" ? raw.ocr : null) ||
    (raw.ocr_server && typeof raw.ocr_server === "object" ? raw.ocr_server : null);

  if (obj && typeof obj.label === "string" && obj.label.trim()) {
    const lbl = obj.label.trim();
    const okFlag = obj.connected ?? obj.alive ?? obj.reachable ?? obj.ok;
    const tone =
      okFlag === true || /常驻|共享|正常|在线/.test(lbl)
        ? "ok"
        : okFlag === false || /回退|离线|异常|失败/.test(lbl)
          ? "warn"
          : "muted";
    return { key: "ocr", label: "OCR", value: lbl, tone };
  }

  const modeRaw = String(
    (obj && (obj.mode ?? obj.status)) ?? raw.ocr_mode ?? raw.ocr_status ?? "",
  )
    .trim()
    .toLowerCase();
  const connected = obj ? obj.connected ?? obj.alive ?? obj.reachable ?? obj.ok : undefined;
  const enabled = obj ? obj.enabled ?? obj.use_server ?? obj.configured : raw.use_ocr_server;
  const sharedBool =
    raw.ocr_shared ?? raw.ocr_server_ok ?? raw.ocr_daemon ?? (typeof raw.ocr === "boolean" ? raw.ocr : undefined);

  const hasAnyOcrSignal =
    Boolean(obj) ||
    Boolean(modeRaw) ||
    sharedBool !== undefined ||
    enabled !== undefined;
  if (!hasAnyOcrSignal) return null;

  if (
    connected === true ||
    sharedBool === true ||
    /^(shared|daemon|rpc|server|remote|connected|online|ok)$/.test(modeRaw)
  ) {
    return { key: "ocr", label: "OCR", value: "常驻共享", tone: "ok" };
  }
  if (
    (enabled === true && connected === false) ||
    /^(fallback|degraded|offline|disconnected|error|down)$/.test(modeRaw)
  ) {
    return { key: "ocr", label: "OCR", value: "进程内(回退)", tone: "warn" };
  }
  return { key: "ocr", label: "OCR", value: "进程内", tone: "muted" };
}

function extractMemoryHealth(raw) {
  const obj =
    (raw.memory && typeof raw.memory === "object" ? raw.memory : null) ||
    (raw.mem && typeof raw.mem === "object" ? raw.mem : null);

  let usedMb = firstFiniteNum(
    obj && obj.container_mb,
    obj && obj.used_mb,
    obj && obj.rss_mb,
    obj && obj.current_mb,
    raw.container_mb,
    raw.memory_used_mb,
    raw.mem_used_mb,
    raw.memory_mb,
    raw.mem_mb,
    raw.rss_mb,
  );
  if (usedMb === null) {
    const usedBytes = firstFiniteNum(
      obj && obj.used_bytes,
      obj && obj.rss_bytes,
      raw.memory_used_bytes,
      raw.mem_used_bytes,
    );
    if (usedBytes !== null && usedBytes >= 0) usedMb = usedBytes / 1048576;
  }
  if (usedMb === null || usedMb < 0) return null;

  let limitMb = firstFiniteNum(
    obj && obj.limit_mb,
    obj && obj.total_mb,
    obj && obj.max_mb,
    raw.memory_limit_mb,
    raw.mem_limit_mb,
    raw.mem_total_mb,
  );
  if (limitMb === null) {
    const limitBytes = firstFiniteNum(
      obj && obj.limit_bytes,
      obj && obj.total_bytes,
      raw.memory_limit_bytes,
      raw.mem_limit_bytes,
    );
    if (limitBytes !== null && limitBytes > 0) limitMb = limitBytes / 1048576;
  }
  // Ignore unrealistic cgroup "max" sentinel values (> 1 TiB)
  const hasLimit = limitMb !== null && limitMb > 0 && limitMb < 1048576;
  const usedRounded = Math.round(usedMb);
  const limitRounded = hasLimit ? Math.round(limitMb) : 0;
  let tone = "ok";
  if (hasLimit) {
    const ratio = usedMb / limitMb;
    if (ratio >= 0.88) tone = "err";
    else if (ratio >= 0.75) tone = "warn";
  } else {
    tone = "muted";
  }
  return {
    key: "mem",
    label: "内存",
    value: hasLimit ? `${usedRounded}/${limitRounded}M` : `${usedRounded}M`,
    tone,
  };
}

function extractDiskHealth(raw) {
  const obj = raw.disk && typeof raw.disk === "object" ? raw.disk : null;
  let freeGb = firstFiniteNum(
    obj && obj.free_gb,
    obj && obj.avail_gb,
    obj && obj.available_gb,
    raw.disk_free_gb,
    raw.disk_avail_gb,
    raw.disk_available_gb,
  );
  if (freeGb === null) {
    const freeMb = firstFiniteNum(obj && obj.free_mb, obj && obj.avail_mb, raw.disk_free_mb);
    if (freeMb !== null && freeMb >= 0) freeGb = freeMb / 1024;
  }
  if (freeGb === null) {
    const freeBytes = firstFiniteNum(
      obj && obj.free_bytes,
      obj && obj.avail_bytes,
      raw.disk_free_bytes,
    );
    if (freeBytes !== null && freeBytes >= 0) freeGb = freeBytes / (1024 * 1024 * 1024);
  }
  if (freeGb === null || freeGb < 0) return null;

  const value =
    freeGb < 1
      ? `${Math.round(freeGb * 1024)}M`
      : freeGb < 10
        ? `${Number(freeGb.toFixed(1))}G`
        : `${Math.round(freeGb)}G`;
  const tone = freeGb < 1 ? "err" : freeGb < 3 ? "warn" : "ok";
  return { key: "disk", label: "磁盘剩余", value, tone };
}

function extractBackupHealth(raw) {
  const obj =
    (raw.backup && typeof raw.backup === "object" ? raw.backup : null) ||
    (raw.maintenance && typeof raw.maintenance === "object" ? raw.maintenance : null);
  const candidates = [
    obj && obj.last_day,
    obj && obj.latest_day,
    obj && obj.last_date,
    obj && obj.latest_date,
    obj && obj.last_backup_day,
    obj && obj.latest_file,
    obj && obj.latest,
    obj && obj.at,
    obj && obj.mtime,
    raw.last_backup_day,
    raw.last_backup,
    raw.latest_backup,
    raw.last_maintenance_day,
    raw.backup_day,
    raw.backup_date,
  ];
  const hasField =
    Boolean(obj) ||
    "last_backup_day" in raw ||
    "last_backup" in raw ||
    "latest_backup" in raw ||
    "last_maintenance_day" in raw ||
    "backup_day" in raw ||
    "backup_date" in raw;
  if (!hasField) return null;

  for (let i = 0; i < candidates.length; i++) {
    const mmdd = formatBackupMmDd(candidates[i]);
    if (mmdd) {
      return { key: "backup", label: "最近热备", value: mmdd, tone: "ok" };
    }
  }
  return { key: "backup", label: "最近热备", value: "未备份", tone: "muted" };
}

export function buildSystemHealthView(raw) {
  if (!raw || typeof raw !== "object") return null;
  const items = [
    extractOcrHealth(raw),
    extractMemoryHealth(raw),
    extractDiskHealth(raw),
    extractBackupHealth(raw),
  ].filter(Boolean);
  if (!items.length) return null;
  return {
    items,
    summaryText: items.map((it) => `${it.label} ${it.value}`).join(" · "),
  };
}
