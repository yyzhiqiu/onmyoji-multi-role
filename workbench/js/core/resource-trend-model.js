/**
 * Pure presentation & SVG geometry helpers for Daily Resource Trends (勾玉 / 体力 / 蓝票 / 金币).
 * Kept 100% DOM-free so Node.js unit tests run directly.
 */

export const RESOURCE_METRICS = Object.freeze([
  { key: "jade", label: "勾玉", tone: "jade" },
  { key: "ap", label: "体力", tone: "ap" },
  { key: "blue_tickets", label: "蓝票", tone: "blue" },
  { key: "gold", label: "金币", tone: "gold" },
]);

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
  if (n >= 100_000) return `${trimFixed(n / 10_000, 1)}万`;
  if (n >= 10_000) return `${trimFixed(n / 10_000, 1)}万`;
  return String(Math.round(n));
}

function shortDateStr(d) {
  const s = String(d || "");
  return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s.slice(5) : s;
}

function filterSeriesByDays(series, days) {
  if (!Array.isArray(series) || !series.length) return [];
  const lim = Math.max(1, Number(days) || 30);
  if (series.length <= 1) return series.slice();
  const lastDate = String(series[series.length - 1]?.date || "");
  if (!/^\d{4}-\d{2}-\d{2}$/.test(lastDate)) {
    return series.slice(-lim);
  }
  const [y, m, d] = lastDate.split("-").map(Number);
  const cutoffMs = Date.UTC(y, m - 1, d) - (lim - 1) * 86400 * 1000;
  const dt = new Date(cutoffMs);
  const cutoffStr =
    `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, "0")}-${String(dt.getUTCDate()).padStart(2, "0")}`;
  return series.filter((row) => String(row?.date || "") >= cutoffStr);
}

export function buildResourceChartModel(payload, opts = {}) {
  const metric = RESOURCE_METRICS.some((m) => m.key === opts.metric) ? opts.metric : "jade";
  const days = Number(opts.days) === 7 ? 7 : 30;
  const pid = String(opts.pid || "all");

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
      pid,
      metric,
      days,
      roles: [],
      hasData: false,
      kpis: emptyKpis,
      points: [],
      yTicks: [],
      xLabels: [],
      linePath: "",
      areaPath: "",
      viewBox: { width: 600, height: 190, padLeft: 56, padRight: 18, padTop: 18, padBottom: 30 },
    };
  }

  const roles = Array.isArray(payload.roles) ? payload.roles : [];
  const byRole = payload.by_role && typeof payload.by_role === "object" ? payload.by_role : {};
  const useRole = pid !== "all" && byRole[pid];
  const scope = useRole ? byRole[pid] : payload.aggregate || {};
  const rawSeries = Array.isArray(scope.series) ? scope.series : [];
  const windowed = filterSeriesByDays(rawSeries, days);
  const latestRow = windowed.length ? windowed[windowed.length - 1] : scope.latest || null;

  const kpis = RESOURCE_METRICS.map((m) => {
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
      active: m.key === metric,
    };
  });

  const metricRows = windowed.filter(
    (row) => row && row[metric] !== null && row[metric] !== undefined && Number.isFinite(Number(row[metric])),
  );

  const width = 600;
  const height = 190;
  const padLeft = 56;
  const padRight = 18;
  const padTop = 18;
  const padBottom = 30;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;
  const baseY = padTop + plotH;

  if (!metricRows.length) {
    return {
      pid: useRole ? pid : "all",
      metric,
      days,
      roles,
      hasData: kpis.some((k) => k.latestValue !== null),
      latestDate: latestRow?.date || "",
      kpis,
      points: [],
      yTicks: [],
      xLabels: [],
      linePath: "",
      areaPath: "",
      viewBox: { width, height, padLeft, padRight, padTop, padBottom },
    };
  }

  const values = metricRows.map((r) => Number(r[metric]));
  const rawMin = Math.min(...values);
  const rawMax = Math.max(...values);
  let yMin = rawMin;
  let yMax = rawMax;
  if (rawMax === rawMin) {
    const pad = Math.max(1, Math.round(Math.abs(rawMax) * 0.06));
    yMin = Math.max(0, rawMin - pad);
    yMax = rawMax + pad;
  } else {
    const span = rawMax - rawMin;
    yMin = Math.max(0, rawMin - span * 0.14);
    yMax = rawMax + span * 0.14;
  }
  const ySpan = Math.max(1e-6, yMax - yMin);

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

  const linePath =
    points.length >= 2
      ? points.map((p, idx) => `${idx === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ")
      : "";
  const areaPath =
    points.length >= 2
      ? `${linePath} L${points[points.length - 1].x} ${baseY} L${points[0].x} ${baseY} Z`
      : "";

  const yTicks = [yMax, (yMax + yMin) / 2, yMin].map((val) => {
    const y = padTop + plotH - ((val - yMin) / ySpan) * plotH;
    return {
      value: val,
      label: formatAxisTick(metric, val),
      y: Math.round(y * 10) / 10,
    };
  });

  const maxXLabels = Math.min(6, points.length);
  const xLabelIndices = new Set();
  if (points.length <= maxXLabels) {
    for (let i = 0; i < points.length; i++) xLabelIndices.add(i);
  } else {
    for (let k = 0; k < maxXLabels; k++) {
      xLabelIndices.add(Math.round((k * (points.length - 1)) / (maxXLabels - 1)));
    }
  }
  const xLabels = Array.from(xLabelIndices)
    .sort((a, b) => a - b)
    .map((idx) => ({
      index: idx,
      label: points[idx].shortDate,
      x: points[idx].x,
      anchor: idx === 0 ? "start" : idx === points.length - 1 ? "end" : "middle",
    }));

  return {
    pid: useRole ? pid : "all",
    metric,
    days,
    roles,
    hasData: true,
    latestDate: latestRow?.date || points[points.length - 1].date,
    kpis,
    points,
    yTicks,
    xLabels,
    linePath,
    areaPath,
    viewBox: { width, height, padLeft, padRight, padTop, padBottom },
  };
}
