import { esc } from "../core/format.js";
import { RESOURCE_METRICS, buildResourceChartModel } from "../core/resource-trend-model.js";
import { api, data, state } from "../state/store.js";
import { $, setHtml } from "../ui/dom.js";

const RESOURCE_TTL_MS = 60000;

const rtState = {
  fetchedAt: 0,
  inFlight: null,
  payload: null,
  error: "",
  pid: "all",
  metric: "jade",
  days: 7,
  selectedIdx: -1,
};

function metricMeta(key) {
  return RESOURCE_METRICS.find((m) => m.key === key) || RESOURCE_METRICS[0];
}

function buildSingleSvgHtml(model, activeIdx) {
  const { viewBox, yTicks, xLabels, points, linePath, areaPath, metric } = model;
  const { width, height, padLeft, padRight, padTop, padBottom } = viewBox;
  const baseY = padTop + (height - padTop - padBottom);
  const gradId = `rtGrad_${metric}`;

  const gridHtml = yTicks
    .map(
      (tk) =>
        `<line class="rt-grid" x1="${padLeft}" y1="${tk.y}" x2="${width - padRight}" y2="${tk.y}"/>` +
        `<text class="rt-axis-y num" x="${padLeft - 8}" y="${tk.y + 4}" text-anchor="end">${esc(tk.label)}</text>`,
    )
    .join("");

  const xAxisHtml = xLabels
    .map(
      (xl) =>
        `<text class="rt-axis-x num" x="${xl.x}" y="${baseY + 19}" text-anchor="${xl.anchor}">${esc(xl.label)}</text>`,
    )
    .join("");

  const pointsHtml = points
    .map((pt, idx) => {
      const isSel = idx === activeIdx;
      return (
        `<g class="rt-pt${isSel ? " on" : ""}" data-rt-idx="${idx}" tabindex="0" aria-label="${esc(pt.shortDate)} ${esc(metricMeta(metric).label)} ${esc(pt.formattedValue)}">` +
        `<circle class="rt-pt-hit" cx="${pt.x}" cy="${pt.y}" r="22"/>` +
        (isSel ? `<circle class="rt-pt-halo" cx="${pt.x}" cy="${pt.y}" r="8"/>` : "") +
        `<circle class="rt-pt-dot" cx="${pt.x}" cy="${pt.y}" r="${isSel ? 4.5 : 3.2}"/>` +
        `</g>`
      );
    })
    .join("");

  return (
    `<svg class="rt-svg rt-tone-${esc(metricMeta(metric).tone)}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(metricMeta(metric).label)}走势折线图">` +
    `<defs>` +
    `<linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">` +
    `<stop offset="0%" stop-color="currentColor" stop-opacity="0.22"/>` +
    `<stop offset="100%" stop-color="currentColor" stop-opacity="0.01"/>` +
    `</linearGradient>` +
    `</defs>` +
    gridHtml +
    (areaPath ? `<path class="rt-area" d="${areaPath}" fill="url(#${gradId})"/>` : "") +
    (linePath ? `<path class="rt-line" d="${linePath}"/>` : "") +
    pointsHtml +
    xAxisHtml +
    `</svg>`
  );
}

function buildCompareSvgHtml(model, activeDateIdx) {
  const { viewBox, yTicks, xLabels, seriesList, dates, metric } = model;
  const { width, height, padLeft, padRight, padTop, padBottom } = viewBox;
  const plotW = width - padLeft - padRight;
  const baseY = padTop + (height - padTop - padBottom);

  const gridHtml = yTicks
    .map(
      (tk) =>
        `<line class="rt-grid" x1="${padLeft}" y1="${tk.y}" x2="${width - padRight}" y2="${tk.y}"/>` +
        `<text class="rt-axis-y num" x="${padLeft - 8}" y="${tk.y + 4}" text-anchor="end">${esc(tk.label)}</text>`,
    )
    .join("");

  const xAxisHtml = xLabels
    .map(
      (xl) =>
        `<text class="rt-axis-x num" x="${xl.x}" y="${baseY + 19}" text-anchor="${xl.anchor}">${esc(xl.label)}</text>`,
    )
    .join("");

  const activeDate = dates[activeDateIdx];
  const crosshairHtml = activeDate
    ? `<line class="rt-crosshair" x1="${activeDate.x}" y1="${padTop}" x2="${activeDate.x}" y2="${baseY}"/>`
    : "";

  const linesHtml = seriesList
    .map((s) => {
      const cls = `rt-s${s.colorIndex}`;
      const pathHtml = s.linePath ? `<path class="rt-line ${cls}" d="${s.linePath}"/>` : "";
      const dotsHtml = s.points
        .map((pt) => {
          const isSel = pt.dateIdx === activeDateIdx;
          return (
            `<g class="rt-pt ${cls}${isSel ? " on" : ""}">` +
            (isSel ? `<circle class="rt-pt-halo" cx="${pt.x}" cy="${pt.y}" r="7.5"/>` : "") +
            `<circle class="rt-pt-dot" cx="${pt.x}" cy="${pt.y}" r="${isSel ? 4.4 : 3.0}"/>` +
            `</g>`
          );
        })
        .join("");
      return pathHtml + dotsHtml;
    })
    .join("");

  const colW = dates.length > 1 ? plotW / (dates.length - 1) : plotW;
  const hitColsHtml = dates
    .map((d, idx) => {
      const x1 = Math.max(padLeft, d.x - colW / 2);
      const x2 = Math.min(width - padRight, d.x + colW / 2);
      const w = Math.max(24, x2 - x1);
      return (
        `<rect class="rt-hit-col" x="${x1.toFixed(1)}" y="${padTop}" width="${w.toFixed(1)}" height="${baseY - padTop}" ` +
        `data-rt-date-idx="${idx}" tabindex="0" role="button" aria-label="查看 ${esc(d.date)} 各角色${esc(metricMeta(metric).label)}对比"/>`
      );
    })
    .join("");

  return (
    `<svg class="rt-svg rt-svg-compare" viewBox="0 0 ${width} ${height}" role="img" aria-label="各角色${esc(metricMeta(metric).label)}对比走势折线图">` +
    gridHtml +
    crosshairHtml +
    linesHtml +
    hitColsHtml +
    xAxisHtml +
    `</svg>`
  );
}

export function renderResourceTrends() {
  const card = $("resourceTrendCard");
  if (!card) return;
  card.hidden = false;

  if (!rtState.payload && rtState.inFlight) {
    setHtml("resourceTrends", card, '<div class="rt-empty">正在读取每日资源走势…</div>');
    return;
  }

  const model = buildResourceChartModel(rtState.payload, {
    pid: rtState.pid,
    metric: rtState.metric,
    days: rtState.days,
  });

  const roleCatalog = model.roles.length ? model.roles : data.lastRoles || [];
  const roleOpts = [
    `<option value="all"${model.pid === "all" ? " selected" : ""}>全部角色对比</option>`,
    ...roleCatalog.map(
      (r) =>
        `<option value="${esc(r.id)}"${r.id === model.pid ? " selected" : ""}>${esc(r.manual_name || r.name || r.id.slice(0, 6))}${r.zone ? ` · ${esc(r.zone)}` : ""}</option>`,
    ),
  ].join("");

  const headHtml =
    `<div class="rt-head">` +
    `<div class="rt-title-wrap">` +
    `<strong class="rt-title">资源走势</strong>` +
    `<span class="rt-sub">${model.mode === "compare" ? "各角色分线对比 · 每日首次任务后自动盘点" : "单角色明细 · 每日首次任务后自动盘点"}</span>` +
    `</div>` +
    `<div class="rt-controls">` +
    `<select class="rt-select" id="rtRoleSelect" aria-label="按角色查看资源走势">${roleOpts}</select>` +
    `<div class="rt-days" role="group" aria-label="走势周期">` +
    `<button type="button" class="rt-day-btn${rtState.days === 7 ? " on" : ""}" data-rt-days="7" aria-pressed="${rtState.days === 7 ? "true" : "false"}">7天</button>` +
    `<button type="button" class="rt-day-btn${rtState.days === 30 ? " on" : ""}" data-rt-days="30" aria-pressed="${rtState.days === 30 ? "true" : "false"}">30天</button>` +
    `</div>` +
    `</div>` +
    `</div>`;

  if (!model.hasData) {
    setHtml(
      "resourceTrends",
      card,
      headHtml +
        `<div class="rt-empty">` +
        `暂无资源快照记录。各角色每日首次任务完成后，会自动顺路进纳物库记录勾玉、体力、蓝票与金币，累计后在此展示多角色对比趋势曲线。` +
        `</div>`,
    );
    return;
  }

  const kpisHtml =
    `<div class="rt-kpis">` +
    model.kpis
      .map((k) => {
        const prefix = model.mode === "compare" ? "合计 " : "";
        const deltaText = k.formattedDelta ? `${rtState.days}日 ${k.formattedDelta}` : "首日基线";
        return (
          `<button type="button" class="rt-kpi rt-tone-${esc(k.tone)}${k.active ? " on" : ""}" data-rt-metric="${esc(k.key)}" aria-pressed="${k.active ? "true" : "false"}">` +
          `<span class="rt-kpi-lbl">${esc(k.label)}</span>` +
          `<strong class="rt-kpi-val num">${esc(prefix)}${esc(k.formattedLatest)}</strong>` +
          `<span class="rt-kpi-delta num ${esc(k.deltaTone)}">${esc(deltaText)}</span>` +
          `</button>`
        );
      })
      .join("") +
    `</div>`;

  let chartBlockHtml = "";
  const meta = metricMeta(model.metric);

  if (model.mode === "compare") {
    if (!model.seriesList.length || !model.dates.length) {
      chartBlockHtml = `<div class="rt-empty">当前筛选下暂无「${esc(meta.label)}」记录。</div>`;
    } else {
      const activeDateIdx =
        rtState.selectedIdx >= 0 && rtState.selectedIdx < model.dates.length
          ? rtState.selectedIdx
          : model.dates.length - 1;
      const dBucket = model.dates[activeDateIdx];

      const legendHtml =
        `<div class="rt-legend" role="list" aria-label="点击角色可查看单号曲线">` +
        model.seriesList
          .map((s) => {
            const deltaChip = s.formattedDelta
              ? `<span class="rt-legend-delta num ${esc(s.deltaTone)}">${esc(s.formattedDelta)}</span>`
              : "";
            return (
              `<button type="button" class="rt-legend-item rt-s${s.colorIndex}" data-rt-focus-pid="${esc(s.pid)}" title="点击只看 ${esc(s.label)}">` +
              `<span class="rt-legend-dot" aria-hidden="true"></span>` +
              `<span class="rt-legend-name">${esc(s.label)}</span>` +
              `<strong class="rt-legend-val num">${esc(s.formattedLatest)}</strong>` +
              deltaChip +
              `</button>`
            );
          })
          .join("") +
        `</div>`;

      const readoutEntries = dBucket.entries
        .map(
          (en) =>
            `<span class="rt-cmp-chip rt-s${en.colorIndex}">` +
            `<span class="rt-legend-dot" aria-hidden="true"></span>` +
            `<span>${esc(en.label)}</span>` +
            `<strong class="num">${esc(en.formattedValue)}</strong>` +
            (en.formattedDeltaPrev
              ? `<em class="num ${en.deltaPrev > 0 ? "up" : en.deltaPrev < 0 ? "down" : "muted"}">${esc(en.formattedDeltaPrev)}</em>`
              : "") +
            `</span>`,
        )
        .join("");

      const singleDayHint =
        model.dates.length === 1
          ? `<span class="rt-readout-delta muted">已采首日基线，次日起绘制多线对比曲线</span>`
          : "";

      chartBlockHtml =
        `<div class="rt-chart-wrap">` +
        legendHtml +
        `<div class="rt-readout rt-readout-compare">` +
        `<span class="rt-readout-date num">${esc(dBucket.date)}</span>` +
        readoutEntries +
        singleDayHint +
        `</div>` +
        buildCompareSvgHtml(model, activeDateIdx) +
        `</div>`;
    }
  } else if (!model.points.length) {
    chartBlockHtml = `<div class="rt-empty">当前角色暂无「${esc(meta.label)}」记录。</div>`;
  } else {
    const activeIdx =
      rtState.selectedIdx >= 0 && rtState.selectedIdx < model.points.length
        ? rtState.selectedIdx
        : model.points.length - 1;
    const pt = model.points[activeIdx];
    const deltaChip = pt.formattedDeltaPrev
      ? `<span class="rt-readout-delta num ${pt.deltaPrev > 0 ? "up" : pt.deltaPrev < 0 ? "down" : "muted"}">较前次 ${esc(pt.formattedDeltaPrev)}</span>`
      : `<span class="rt-readout-delta muted">${model.points.length === 1 ? "已采首日基线，次日起绘制曲线" : "区间起点"}</span>`;

    chartBlockHtml =
      `<div class="rt-chart-wrap">` +
      `<div class="rt-readout">` +
      `<span class="rt-readout-date num">${esc(pt.date)}</span>` +
      `<strong class="rt-readout-val num">${esc(meta.label)} ${esc(pt.formattedValue)}</strong>` +
      deltaChip +
      `<button type="button" class="rt-back-all-btn" data-rt-focus-pid="all">返回全部对比</button>` +
      `</div>` +
      buildSingleSvgHtml(model, activeIdx) +
      `</div>`;
  }

  setHtml("resourceTrends", card, headHtml + kpisHtml + chartBlockHtml);
}

export async function refreshResourceTrends(force = false) {
  if (state.authExpired) return null;
  const now = Date.now();
  if (!force && rtState.payload && now - rtState.fetchedAt < RESOURCE_TTL_MS) {
    renderResourceTrends();
    return rtState.payload;
  }
  if (rtState.inFlight) return rtState.inFlight;
  rtState.inFlight = api
    .fetchJSON("/role-catalog/resource-trends?days=30", "GET")
    .then((res) => {
      rtState.payload = res;
      rtState.fetchedAt = Date.now();
      rtState.error = "";
      renderResourceTrends();
      return res;
    })
    .catch((err) => {
      rtState.error = (err && err.message) || "";
      renderResourceTrends();
      return null;
    })
    .finally(() => {
      rtState.inFlight = null;
    });
  return rtState.inFlight;
}

export function focusResourceTrend({ pid = "all", metric = "" } = {}) {
  if (pid) rtState.pid = pid;
  if (metric && RESOURCE_METRICS.some((m) => m.key === metric)) {
    rtState.metric = metric;
  }
  rtState.selectedIdx = -1;
  renderResourceTrends();
  const card = $("resourceTrendCard");
  if (card) {
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

export function initResourceTrends() {
  const card = $("resourceTrendCard");
  if (!card) return;

  card.addEventListener("change", (e) => {
    const sel = e.target.closest("#rtRoleSelect");
    if (sel) {
      rtState.pid = sel.value || "all";
      rtState.selectedIdx = -1;
      renderResourceTrends();
    }
  });

  card.addEventListener("click", (e) => {
    const focusBtn = e.target.closest("[data-rt-focus-pid]");
    if (focusBtn) {
      const nextPid = focusBtn.getAttribute("data-rt-focus-pid") || "all";
      rtState.pid = nextPid;
      rtState.selectedIdx = -1;
      renderResourceTrends();
      return;
    }

    const mBtn = e.target.closest("[data-rt-metric]");
    if (mBtn) {
      const next = mBtn.getAttribute("data-rt-metric");
      if (next && next !== rtState.metric) {
        rtState.metric = next;
        rtState.selectedIdx = -1;
        renderResourceTrends();
      }
      return;
    }

    const dBtn = e.target.closest("[data-rt-days]");
    if (dBtn) {
      const d = Number(dBtn.getAttribute("data-rt-days"));
      if (d === 7 || d === 30) {
        rtState.days = d;
        rtState.selectedIdx = -1;
        renderResourceTrends();
      }
      return;
    }

    const dateCol = e.target.closest("[data-rt-date-idx]");
    if (dateCol) {
      const idx = Number(dateCol.getAttribute("data-rt-date-idx"));
      if (Number.isInteger(idx) && idx >= 0) {
        rtState.selectedIdx = idx;
        renderResourceTrends();
      }
      return;
    }

    const ptEl = e.target.closest("[data-rt-idx]");
    if (ptEl) {
      const idx = Number(ptEl.getAttribute("data-rt-idx"));
      if (Number.isInteger(idx) && idx >= 0) {
        rtState.selectedIdx = idx;
        renderResourceTrends();
      }
    }
  });

  card.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const dateCol = e.target.closest("[data-rt-date-idx]");
    if (dateCol) {
      e.preventDefault();
      const idx = Number(dateCol.getAttribute("data-rt-date-idx"));
      if (Number.isInteger(idx) && idx >= 0) {
        rtState.selectedIdx = idx;
        renderResourceTrends();
      }
      return;
    }
    const ptEl = e.target.closest("[data-rt-idx]");
    if (!ptEl) return;
    e.preventDefault();
    const idx = Number(ptEl.getAttribute("data-rt-idx"));
    if (Number.isInteger(idx) && idx >= 0) {
      rtState.selectedIdx = idx;
      renderResourceTrends();
    }
  });
}
