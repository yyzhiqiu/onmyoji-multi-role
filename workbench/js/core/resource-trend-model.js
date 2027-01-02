/**
 * Pure presentation & SVG geometry helpers for Daily Resource Trends (勾玉 / 体力 / 蓝票 / 金币).
 * Kept 100% DOM-free so Node.js unit tests run directly.
 *
 * Modes:
 * - ``pid === "all"`` -> ``mode: "compare"``: one separate colored line per role on a shared axis.
 * - specific ``pid``  -> ``mode: "single"``: single role area-filled curve with per-point deltas.
 */

export const RESOURCE_METRICS = Object.freeze([
  { key: "jade", label: "勾玉", tone: "jade" },
  { key: "ap", label: "体力", tone: "ap" },
  { key: "blue_tickets", label: "蓝票", tone: "blue" },
  { key: "gold", label: "金币", tone: "gold" },
]);

export const ROLE_SERIES_COLOR_COUNT = 6;

function trimFixed(num, digits = 2) {
  return num.toFixed(digits).replace(/\.?0+$/, "");
}

export function formatResourceValue(metric, val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const n = Number(val);
  if (metric === "gold") {
    if (n >= 100_000_000) return `${trimFixed(n / 100_000_000, 2)}亿`;
    if (n >= 10_000) return `${Math.round(n / 10_000)}万`;
    return Math.round(n).toLocaleString("en-US");
  }
  return Math.round(n).toLocaleString("en-US");
}

export function formatResourceDelta(metric, delta) {
  if (delta === null || delta === undefined || !Number.isFinite(Number(delta))) return "";
  const n = Number(delta);
  if (n === 0) return "持平";
  const sign = n > 0 ? "+" : "-";
  const abs = Math.abs(n);
  if (metric === "gold") {
    if (abs >= 100_000_000) return `${sign}${trimFixed(abs / 100_000_000, 2)}亿`;
    if (abs >= 10_000) return `${sign}${Math.round(abs / 10_000)}万`;
    return `${sign}${Math.round(abs)}`;
  }
  return `${sign}${Math.round(abs).toLocaleString("en-US")}`;
}

export function formatAxisTick(metric, val) {
  if (!Number.isFinite(Number(val))) return "";
  const n = Math.max(0, Number(val));
  if (metric === "gold") {
    if (n >= 100_000_000) return `${trimFixed(n / 100_000_000, 2)}亿`;
    if (n >= 10_000) return `${Math.round(n / 10_000)}万`;
    return String(Math.round(n));
  }
  if (n >= 10_000) return `${trimFixed(n / 10_000, 1)}万`;
  return String(Math.round(n));
}

function shortDateStr(d) {
  const s = String(d || "");
  return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s.slice(5) : s;
}

function cutoffDateStr(anchorDate, days) {
  const lim = Math.max(1, Number(days) || 30);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(anchorDate || ""))) return "";
  const [y, m, d] = String(anchorDate).split("-").map(Number);
  const cutoffMs = Date.UTC(y, m - 1, d) - (lim - 1) * 86400 * 1000;
  const dt = new Date(cutoffMs);
  return `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, "0")}-${String(dt.getUTCDate()).padStart(2, "0")}`;
}

function filterSeriesByDays(series, days, anchorDate = "") {
  if (!Array.isArray(series) || !series.length) return [];
  const lim = Math.max(1, Number(days) || 30);
  const refDate = anchorDate || String(series[series.length - 1]?.date || "");
  const cut = cutoffDateStr(refDate, lim);
  if (!cut) return series.slice(-lim);
  return series.filter((row) => String(row?.date || "") >= cut);
}

function niceStep(roughStep) {
  if (!Number.isFinite(roughStep) || roughStep <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(roughStep));
  const frac = roughStep / pow;
  if (frac <= 1.2) return pow;
  if (frac <= 2.5) return 2 * pow;
  if (frac <= 5.5) return 5 * pow;
  return 10 * pow;
}

function computeYScale(values) {
  const rawMin = Math.min(...values);
  const rawMax = Math.max(...values);
  if (rawMax === rawMin) {
    const pad = niceStep(Math.max(1, Math.abs(rawMax) * 0.08));
    const yMin = Math.max(0, Math.floor((rawMin - pad) / pad) * pad);
    const yMax = Math.ceil((rawMax + pad) / pad) * pad;
    return { yMin, yMax, ySpan: Math.max(1e-6, yMax - yMin) };
  }
  const span = rawMax - rawMin;
  const step = niceStep(span / 2.2);
  let yMin = Math.max(0, Math.floor((rawMin - span * 0.08) / step) * step);
  let yMax = Math.ceil((rawMax + span * 0.08) / step) * step;
  if (yMax <= yMin) yMax = yMin + step;
  return { yMin, yMax, ySpan: Math.max(1e-6, yMax - yMin) };
}

function buildSmoothPath(points) {
  const n = points.length;
  if (n < 2) return "";
  if (n === 2) {
    return `M${points[0].x} ${points[0].y} L${points[1].x} ${points[1].y}`;
  }
  // Fritsch-Carlson monotone cubic Hermite interpolation (smooth, zero overshoot)
  const dx = [];
  const dy = [];
  const slopes = [];
  for (let i = 0; i < n - 1; i++) {
    const dxi = points[i + 1].x - points[i].x;
    const dyi = points[i + 1].y - points[i].y;
    dx.push(dxi);
    dy.push(dyi);
    slopes.push(dxi !== 0 ? dyi / dxi : 0);
  }
  const tangents = new Array(n).fill(0);
  tangents[0] = slopes[0];
  tangents[n - 1] = slopes[n - 2];
  for (let i = 1; i < n - 1; i++) {
    if (slopes[i - 1] * slopes[i] <= 0) {
      tangents[i] = 0;
    } else {
      const w1 = 2 * dx[i] + dx[i - 1];
      const w2 = dx[i] + 2 * dx[i - 1];
      tangents[i] = (w1 + w2) / (w1 / slopes[i - 1] + w2 / slopes[i]);
    }
  }
  const r1 = (v) => Math.round(v * 10) / 10;
  let d = `M${points[0].x} ${points[0].y}`;
  for (let i = 0; i < n - 1; i++) {
    const p0 = points[i];
    const p1 = points[i + 1];
    const h = dx[i] / 3;
    const c1x = r1(p0.x + h);
    const c1y = r1(p0.y + tangents[i] * h);
    const c2x = r1(p1.x - h);
    const c2y = r1(p1.y - tangents[i + 1] * h);
    d += ` C${c1x} ${c1y} ${c2x} ${c2y} ${p1.x} ${p1.y}`;
  }
  return d;
}

function buildYTicks(metric, yMin, yMax, ySpan, padTop, plotH) {
  const steps = 3;
  const ticks = [];
  for (let i = 0; i <= steps; i++) {
    const val = yMax - (i * (yMax - yMin)) / steps;
    const y = padTop + plotH - ((val - yMin) / ySpan) * plotH;
    ticks.push({
      value: val,
      label: formatAxisTick(metric, val),
      y: Math.round(y * 10) / 10,
    });
  }
  return ticks;
}

function buildXLabels(dateItems) {
  const len = dateItems.length;
  if (!len) return [];
  const maxXLabels = Math.min(6, len);
  const indices = new Set();
  if (len <= maxXLabels) {
    for (let i = 0; i < len; i++) indices.add(i);
  } else {
    for (let k = 0; k < maxXLabels; k++) {
      indices.add(Math.round((k * (len - 1)) / (maxXLabels - 1)));
    }
  }
  return Array.from(indices)
    .sort((a, b) => a - b)
    .map((idx) => ({
      index: idx,
      label: dateItems[idx].shortDate,
      x: dateItems[idx].x,
      anchor: len === 1 ? "middle" : idx === 0 ? "start" : idx === len - 1 ? "end" : "middle",
    }));
}

function buildKpis(windowed, latestRow, activeMetric) {
  return RESOURCE_METRICS.map((m) => {
    const validVals = windowed
      .map((row) => row?.[m.key])
      .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
      .map(Number);
    const latestVal =
      validVals.length > 0
        ? validVals[validVals.length - 1]
        : latestRow && latestRow[m.key] !== null && latestRow[m.key] !== undefined
          ? Number(latestRow[m.key])
          : null;
    const deltaPeriod = validVals.length >= 2 ? validVals[validVals.length - 1] - validVals[0] : null;
    const delta1d =
      validVals.length >= 2 ? validVals[validVals.length - 1] - validVals[validVals.length - 2] : null;
    const deltaTone =
      deltaPeriod === null ? "muted" : deltaPeriod > 0 ? "up" : deltaPeriod < 0 ? "down" : "muted";
    return {
      ...m,
      latestValue: latestVal,
      formattedLatest: formatResourceValue(m.key, latestVal),
      deltaPeriod,
      formattedDelta: formatResourceDelta(m.key, deltaPeriod),
      deltaTone,
      delta1d,
      formattedDelta1d: formatResourceDelta(m.key, delta1d),
      active: m.key === activeMetric,
    };
  });
}

function layoutEndLabels(seriesList, padTop, baseY, minGap = 13.5) {
  const raw = [];
  for (const s of seriesList) {
    if (!s.points || !s.points.length) continue;
    const lastPt = s.points[s.points.length - 1];
    const chars = Array.from(String(s.label || ""));
    const shortLabel = chars.length > 5 ? chars.slice(0, 5).join("") + "…" : chars.join("");
    raw.push({
      pid: s.pid,
      label: shortLabel,
      fullLabel: String(s.label || ""),
      colorIndex: s.colorIndex,
      anchorX: lastPt.x,
      anchorY: lastPt.y,
      x: Math.round((lastPt.x + 8) * 10) / 10,
      y: lastPt.y,
    });
  }
  if (!raw.length) return [];
  raw.sort((a, b) => a.anchorY - b.anchorY || a.colorIndex - b.colorIndex);

  const minY = padTop - 2;
  const maxY = baseY - 2;
  const effGap = raw.length > 1 ? Math.min(minGap, (maxY - minY) / (raw.length - 1)) : minGap;

  raw[0].y = Math.max(minY, Math.min(maxY, raw[0].y));
  for (let i = 1; i < raw.length; i++) {
    raw[i].y = Math.max(raw[i].y, raw[i - 1].y + effGap);
  }
  if (raw[raw.length - 1].y > maxY) {
    raw[raw.length - 1].y = maxY;
    for (let i = raw.length - 2; i >= 0; i--) {
      raw[i].y = Math.min(raw[i].y, raw[i + 1].y - effGap);
    }
  }
  if (raw[0].y < minY) {
    raw[0].y = minY;
    for (let i = 1; i < raw.length; i++) {
      raw[i].y = Math.max(raw[i].y, raw[i - 1].y + effGap);
    }
  }
  return raw.map((item) => ({
    ...item,
    y: Math.round(item.y * 10) / 10,
    needsLeader: Math.abs(item.y - item.anchorY) >= 2.5,
  }));
}

export function buildResourceChartModel(payload, opts = {}) {
  const metric = RESOURCE_METRICS.some((m) => m.key === opts.metric) ? opts.metric : "jade";
  const days = Number(opts.days) === 7 ? 7 : 30;
  const pid = String(opts.pid || "all");

  const width = 440;
  const height = 246;
  const padLeft = 48;
  const isCompareLayout = pid === "all";
  const padRight = isCompareLayout ? 64 : 14;
  const padTop = 18;
  const padBottom = 28;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;
  const baseY = padTop + plotH;
  const viewBox = { width, height, padLeft, padRight, padTop, padBottom };

  const emptyKpis = RESOURCE_METRICS.map((m) => ({
    ...m,
    latestValue: null,
    formattedLatest: "—",
    deltaPeriod: null,
    formattedDelta: "",
    deltaTone: "muted",
    delta1d: null,
    formattedDelta1d: "",
    active: m.key === metric,
  }));

  if (!payload || typeof payload !== "object") {
    return {
      mode: pid === "all" ? "compare" : "single",
      pid,
      metric,
      days,
      roles: [],
      hasData: false,
      kpis: emptyKpis,
      points: [],
      seriesList: [],
      endLabels: [],
      dates: [],
      yTicks: [],
      xLabels: [],
      linePath: "",
      areaPath: "",
      viewBox,
    };
  }

  const roles = Array.isArray(payload.roles) ? payload.roles : [];
  const byRole = payload.by_role && typeof payload.by_role === "object" ? payload.by_role : {};
  const useRole = pid !== "all" && byRole[pid];

  // ── Single-role view ───────────────────────────────────────────────
  if (useRole) {
    const scope = byRole[pid];
    const rawSeries = Array.isArray(scope.series) ? scope.series : [];
    const windowed = filterSeriesByDays(rawSeries, days);
    const latestRow = windowed.length ? windowed[windowed.length - 1] : scope.latest || null;
    const kpis = buildKpis(windowed, latestRow, metric);

    const metricRows = windowed.filter(
      (row) => row && row[metric] !== null && row[metric] !== undefined && Number.isFinite(Number(row[metric])),
    );
    if (!metricRows.length) {
      return {
        mode: "single",
        pid,
        metric,
        days,
        roles,
        hasData: kpis.some((k) => k.latestValue !== null),
        latestDate: latestRow?.date || "",
        kpis,
        points: [],
        seriesList: [],
        endLabels: [],
        dates: [],
        yTicks: [],
        xLabels: [],
        linePath: "",
        areaPath: "",
        viewBox,
      };
    }

    const values = metricRows.map((r) => Number(r[metric]));
    const { yMin, yMax, ySpan } = computeYScale(values);

    const points = metricRows.map((row, i) => {
      const val = Number(row[metric]);
      const prevVal = i > 0 ? Number(metricRows[i - 1][metric]) : null;
      const deltaPrev = prevVal !== null ? val - prevVal : null;
      const x =
        metricRows.length === 1
          ? padLeft + plotW / 2
          : padLeft + (plotW * i) / (metricRows.length - 1);
      const y = padTop + plotH - ((val - yMin) / ySpan) * plotH;
      return {
        index: i,
        date: String(row.date || ""),
        shortDate: shortDateStr(row.date),
        value: val,
        formattedValue: formatResourceValue(metric, val),
        deltaPrev,
        formattedDeltaPrev: formatResourceDelta(metric, deltaPrev),
        roleCount: row.role_count ?? null,
        capturedRoles: row.captured_roles ?? null,
        x: Math.round(x * 10) / 10,
        y: Math.round(y * 10) / 10,
      };
    });

    const linePath = buildSmoothPath(points);
    const areaPath =
      points.length >= 2
        ? `${linePath} L${points[points.length - 1].x} ${baseY} L${points[0].x} ${baseY} Z`
        : "";

    const yTicks = buildYTicks(metric, yMin, yMax, ySpan, padTop, plotH);

    return {
      mode: "single",
      pid,
      metric,
      days,
      roles,
      hasData: true,
      latestDate: latestRow?.date || points[points.length - 1].date,
      kpis,
      points,
      seriesList: [],
      dates: [],
      yTicks,
      xLabels: buildXLabels(points),
      linePath,
      areaPath,
      viewBox,
    };
  }

  // ── Multi-role comparison view (default: pid === "all") ────────────
  // Order roles by catalog order, appending any extra pid present in by_role
  const orderedMeta = [];
  const seenPid = new Set();
  for (const r of roles) {
    const id = String(r?.id || "");
    if (!id || seenPid.has(id)) continue;
    seenPid.add(id);
    orderedMeta.push({
      pid: id,
      label: String(r.manual_name || r.name || byRole[id]?.role_name || id.slice(0, 6)),
      zone: String(r.zone || byRole[id]?.zone || ""),
    });
  }
  for (const id of Object.keys(byRole)) {
    if (seenPid.has(id)) continue;
    seenPid.add(id);
    orderedMeta.push({
      pid: id,
      label: String(byRole[id]?.role_name || id.slice(0, 6)),
      zone: String(byRole[id]?.zone || ""),
    });
  }

  // Determine the latest date across all roles & aggregate so the N-day window is aligned
  const allDatesSet = new Set();
  for (const meta of orderedMeta) {
    const raw = Array.isArray(byRole[meta.pid]?.series) ? byRole[meta.pid].series : [];
    for (const row of raw) {
      if (row && row.date) allDatesSet.add(String(row.date));
    }
  }
  const aggRaw = Array.isArray(payload.aggregate?.series) ? payload.aggregate.series : [];
  for (const row of aggRaw) {
    if (row && row.date) allDatesSet.add(String(row.date));
  }
  const sortedAllDates = Array.from(allDatesSet).sort();
  const anchorDate = sortedAllDates.length ? sortedAllDates[sortedAllDates.length - 1] : "";
  const cut = cutoffDateStr(anchorDate, days);

  const aggWindowed = filterSeriesByDays(aggRaw, days, anchorDate);
  const aggLatest = aggWindowed.length ? aggWindowed[aggWindowed.length - 1] : payload.aggregate?.latest || null;
  const kpis = buildKpis(aggWindowed, aggLatest, metric);

  // Collect per-role filtered rows for the active metric
  const roleMetricRows = [];
  const metricDatesSet = new Set();
  const allMetricVals = [];
  orderedMeta.forEach((meta, idx) => {
    const raw = Array.isArray(byRole[meta.pid]?.series) ? byRole[meta.pid].series : [];
    const filtered = raw.filter((row) => {
      if (!row || !row.date) return false;
      if (cut && String(row.date) < cut) return false;
      const v = row[metric];
      return v !== null && v !== undefined && Number.isFinite(Number(v));
    });
    if (!filtered.length) return;
    filtered.forEach((row) => {
      metricDatesSet.add(String(row.date));
      allMetricVals.push(Number(row[metric]));
    });
    roleMetricRows.push({
      ...meta,
      colorIndex: idx % ROLE_SERIES_COLOR_COUNT,
      rows: filtered,
    });
  });

  const sortedMetricDates = Array.from(metricDatesSet).sort();
  if (!sortedMetricDates.length || !allMetricVals.length) {
    return {
      mode: "compare",
      pid: "all",
      metric,
      days,
      roles,
      hasData: kpis.some((k) => k.latestValue !== null),
      latestDate: anchorDate,
      kpis,
      points: [],
      seriesList: [],
      endLabels: [],
      dates: [],
      yTicks: [],
      xLabels: [],
      linePath: "",
      areaPath: "",
      viewBox,
    };
  }

  const { yMin, yMax, ySpan } = computeYScale(allMetricVals);
  const dateIndexMap = new Map(sortedMetricDates.map((d, i) => [d, i]));
  const dateX = (i) =>
    sortedMetricDates.length === 1
      ? Math.round((padLeft + plotW / 2) * 10) / 10
      : Math.round((padLeft + (plotW * i) / (sortedMetricDates.length - 1)) * 10) / 10;

  const dateBuckets = sortedMetricDates.map((d, i) => ({
    index: i,
    date: d,
    shortDate: shortDateStr(d),
    x: dateX(i),
    entries: [],
  }));

  const seriesList = roleMetricRows.map((rm) => {
    const pts = rm.rows.map((row, idx) => {
      const val = Number(row[metric]);
      const prevVal = idx > 0 ? Number(rm.rows[idx - 1][metric]) : null;
      const deltaPrev = prevVal !== null ? val - prevVal : null;
      const dateStr = String(row.date);
      const dIdx = dateIndexMap.get(dateStr);
      const x = dateX(dIdx);
      const y = Math.round((padTop + plotH - ((val - yMin) / ySpan) * plotH) * 10) / 10;
      const pt = {
        index: idx,
        dateIdx: dIdx,
        date: dateStr,
        shortDate: shortDateStr(dateStr),
        value: val,
        formattedValue: formatResourceValue(metric, val),
        deltaPrev,
        formattedDeltaPrev: formatResourceDelta(metric, deltaPrev),
        x,
        y,
      };
      dateBuckets[dIdx].entries.push({
        pid: rm.pid,
        label: rm.label,
        zone: rm.zone,
        colorIndex: rm.colorIndex,
        value: val,
        formattedValue: pt.formattedValue,
        deltaPrev,
        formattedDeltaPrev: pt.formattedDeltaPrev,
        y,
      });
      return pt;
    });

    const latestPt = pts[pts.length - 1];
    const deltaPeriod = pts.length >= 2 ? latestPt.value - pts[0].value : null;
    const deltaTone =
      deltaPeriod === null ? "muted" : deltaPeriod > 0 ? "up" : deltaPeriod < 0 ? "down" : "muted";
    const linePath = buildSmoothPath(pts);

    return {
      pid: rm.pid,
      label: rm.label,
      zone: rm.zone,
      colorIndex: rm.colorIndex,
      points: pts,
      linePath,
      latestValue: latestPt.value,
      formattedLatest: latestPt.formattedValue,
      deltaPeriod,
      formattedDelta: formatResourceDelta(metric, deltaPeriod),
      deltaTone,
    };
  });

  const yTicks = buildYTicks(metric, yMin, yMax, ySpan, padTop, plotH);
  const endLabels = layoutEndLabels(seriesList, padTop, baseY);

  return {
    mode: "compare",
    pid: "all",
    metric,
    days,
    roles,
    hasData: true,
    latestDate: sortedMetricDates[sortedMetricDates.length - 1],
    kpis,
    points: [],
    seriesList,
    endLabels,
    dates: dateBuckets,
    yTicks,
    xLabels: buildXLabels(dateBuckets),
    linePath: "",
    areaPath: "",
    viewBox,
  };
}
