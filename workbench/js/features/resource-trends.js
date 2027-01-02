import { esc } from "../core/format.js";
import { RESOURCE_METRICS, buildResourceChartModel } from "../core/resource-trend-model.js";
import { api, data, state } from "../state/store.js";
import { $ } from "../ui/dom.js";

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
  lastRoleSig: "",
  lastStageHtml: "",
};

function metricMeta(key) {
  return RESOURCE_METRICS.find((m) => m.key === key) || RESOURCE_METRICS[0];
}

function metricIndex(key) {
  const i = RESOURCE_METRICS.findIndex((m) => m.key === key);
  return i >= 0 ? i : 0;
}

function shortDate(d) {
  const s = String(d || "");
  return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s.slice(5) : s;
}

function buildSingleSvgHtml(model, activeIdx, animate) {
  const { viewBox, yTicks, xLabels, points, linePath, areaPath, metric } = model;
  const { width, height, padLeft, padRight, padTop, padBottom } = viewBox;
  const baseY = padTop + (height - padTop - padBottom);
  const gradId = `rtGrad_${metric}`;
  const isSingleDay = points.length === 1;

  const gridHtml = yTicks
    .map(
      (tk) =>
        `<line class="rt-grid" x1="${padLeft}" y1="${tk.y}" x2="${width - padRight}" y2="${tk.y}"/>` +
        `<text class="rt-axis-y num" x="${padLeft - 10}" y="${tk.y + 4}" text-anchor="end">${esc(tk.label)}</text>`,
    )
    .join("");

  const xAxisHtml = xLabels
    .map(
      (xl) =>
        `<text class="rt-axis-x num" x="${xl.x}" y="${baseY + 19}" text-anchor="${xl.anchor}">${esc(xl.label)}</text>`,
    )
    .join("");

  const activePt = points[activeIdx];
  const crosshairHtml = activePt
    ? `<line class="rt-crosshair" x1="${activePt.x}" y1="${padTop}" x2="${activePt.x}" y2="${baseY}"/>`
    : "";

  const pointsHtml = points
    .map((pt, idx) => {
      const isSel = idx === activeIdx;
      const dotR = isSingleDay ? 5.2 : isSel ? 4.8 : 3.2;
      const haloR = isSingleDay ? 10 : 8.5;
      return (
        `<g class="rt-pt${isSel ? " on" : ""}" data-rt-idx="${idx}" tabindex="0" aria-label="${esc(pt.shortDate)} ${esc(metricMeta(metric).label)} ${esc(pt.formattedValue)}">` +
        `<circle class="rt-pt-hit" cx="${pt.x}" cy="${pt.y}" r="22"/>` +
        (isSel ? `<circle class="rt-pt-halo" cx="${pt.x}" cy="${pt.y}" r="${haloR}"/>` : "") +
        `<circle class="rt-pt-dot" cx="${pt.x}" cy="${pt.y}" r="${dotR}"/>` +
        `</g>`
      );
    })
    .join("");

  const svgCls = `rt-svg rt-tone-${esc(metricMeta(metric).tone)}${animate ? " is-anim" : ""}`;
  return (
    `<svg class="${svgCls}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(metricMeta(metric).label)}走势折线图">` +
    `<defs>` +
    `<linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">` +
    `<stop offset="0%" stop-color="currentColor" stop-opacity="0.22"/>` +
    `<stop offset="100%" stop-color="currentColor" stop-opacity="0.01"/>` +
    `</linearGradient>` +
    `</defs>` +
    gridHtml +
    crosshairHtml +
    (areaPath ? `<path class="rt-area" d="${areaPath}" fill="url(#${gradId})"/>` : "") +
    (linePath ? `<path class="rt-line" pathLength="1" d="${linePath}"/>` : "") +
    pointsHtml +
    xAxisHtml +
    `</svg>`
  );
}

function buildCompareSvgHtml(model, activeDateIdx, animate) {
  const { viewBox, yTicks, xLabels, seriesList, dates, metric } = model;
  const { width, height, padLeft, padRight, padTop, padBottom } = viewBox;
  const plotW = width - padLeft - padRight;
  const baseY = padTop + (height - padTop - padBottom);
  const isSingleDay = dates.length === 1;

  const gridHtml = yTicks
    .map(
      (tk) =>
        `<line class="rt-grid" x1="${padLeft}" y1="${tk.y}" x2="${width - padRight}" y2="${tk.y}"/>` +
        `<text class="rt-axis-y num" x="${padLeft - 10}" y="${tk.y + 4}" text-anchor="end">${esc(tk.label)}</text>`,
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
      const pathHtml = s.linePath ? `<path class="rt-line ${cls}" pathLength="1" d="${s.linePath}"/>` : "";
      const dotsHtml = s.points
        .map((pt) => {
          const isSel = pt.dateIdx === activeDateIdx;
          const dotR = isSingleDay ? 5.2 : isSel ? 4.6 : 3.0;
          const haloR = isSingleDay ? 10 : 8.5;
          return (
            `<g class="rt-pt ${cls}${isSel ? " on" : ""}">` +
            (isSel ? `<circle class="rt-pt-halo" cx="${pt.x}" cy="${pt.y}" r="${haloR}"/>` : "") +
            `<circle class="rt-pt-dot" cx="${pt.x}" cy="${pt.y}" r="${dotR}"/>` +
            `</g>`
          );
        })
        .join("");
      return pathHtml + dotsHtml;
    })
    .join("");

  const endLabelsHtml = (Array.isArray(model.endLabels) ? model.endLabels : [])
    .map((lb) => {
      const cls = `rt-s${lb.colorIndex}`;
      const lx = isSingleDay ? lb.anchorX + 11 : lb.x;
      const leaderHtml = lb.needsLeader
        ? `<path class="rt-end-leader ${cls}" d="M${(lb.anchorX + 4.5).toFixed(1)} ${lb.anchorY} L${(lx - 2).toFixed(1)} ${lb.y}"/>`
        : "";
      return (
        leaderHtml +
        `<text class="rt-end-lbl ${cls}" x="${lx.toFixed(1)}" y="${(lb.y + 3.2).toFixed(1)}" text-anchor="start">${esc(lb.label)}</text>`
      );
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

  const svgCls = `rt-svg rt-svg-compare${animate ? " is-anim" : ""}`;
  return (
    `<svg class="${svgCls}" viewBox="0 0 ${width} ${height}" role="img" aria-label="各角色${esc(metricMeta(metric).label)}对比走势折线图">` +
    gridHtml +
    crosshairHtml +
    linesHtml +
    endLabelsHtml +
    hitColsHtml +
    xAxisHtml +
    `</svg>`
  );
}

function ensureShell(card) {
  let shell = card.querySelector(".rt-shell");
  if (shell) return shell;

  const tabsButtons = RESOURCE_METRICS.map(
    (m, i) =>
      `<button type="button" role="tab" class="rt-mtab rt-tone-${esc(m.tone)}" data-rt-metric="${esc(m.key)}" data-idx="${i}" aria-selected="false">` +
      `<span class="rt-mtab-dot" aria-hidden="true"></span>` +
      `<span>${esc(m.label)}</span>` +
      `</button>`,
  ).join("");

  card.innerHTML =
    `<div class="rt-shell">` +
    `<div class="rt-head">` +
    `<strong class="rt-title">资源走势</strong>` +
    `<div class="rt-controls">` +
    `<select class="rt-select" id="rtRoleSelect" aria-label="按角色查看资源走势"><option value="all">全部对比</option></select>` +
    `<div class="rt-days" id="rtDays" role="group" aria-label="走势周期" data-days="7">` +
    `<span class="rt-days-thumb" aria-hidden="true"></span>` +
    `<button type="button" class="rt-day-btn on" data-rt-days="7" aria-pressed="true">7天</button>` +
    `<button type="button" class="rt-day-btn" data-rt-days="30" aria-pressed="false">30天</button>` +
    `</div>` +
    `</div>` +
    `</div>` +
    `<div class="rt-metric-tabs" id="rtMetricTabs" role="tablist" aria-label="切换资源指标" data-active-idx="0" data-tone="jade">` +
    `<span class="rt-mtab-thumb" aria-hidden="true"></span>` +
    tabsButtons +
    `</div>` +
    `<div class="rt-stage" id="rtStage"></div>` +
    `</div>`;

  rtState.lastRoleSig = "";
  rtState.lastStageHtml = "";
  return card.querySelector(".rt-shell");
}

function syncRoleSelect(sel, roleCatalog, activePid) {
  if (!sel) return;
  const sig = roleCatalog
    .map((r) => `${r.id}:${r.manual_name || r.name || ""}`)
    .join("|");
  if (sig !== rtState.lastRoleSig) {
    rtState.lastRoleSig = sig;
    sel.innerHTML = [
      `<option value="all">全部对比</option>`,
      ...roleCatalog.map(
        (r) =>
          `<option value="${esc(r.id)}">${esc(r.manual_name || r.name || r.id.slice(0, 6))}</option>`,
      ),
    ].join("");
  }
  if (sel.value !== activePid) {
    sel.value = activePid;
  }
}

export function renderResourceTrends(reason = "switch") {
  const card = $("resourceTrendCard");
  if (!card) return;
  card.hidden = false;

  const shell = ensureShell(card);
  const stage = shell.querySelector("#rtStage");
  const tabsEl = shell.querySelector("#rtMetricTabs");
  const daysEl = shell.querySelector("#rtDays");
  const roleSel = shell.querySelector("#rtRoleSelect");

  if (!rtState.payload && rtState.inFlight) {
    if (tabsEl) tabsEl.hidden = true;
    const loadingHtml = '<div class="rt-empty">正在读取每日资源走势…</div>';
    if (rtState.lastStageHtml !== loadingHtml) {
      rtState.lastStageHtml = loadingHtml;
      stage.innerHTML = loadingHtml;
    }
    return;
  }

  const model = buildResourceChartModel(rtState.payload, {
    pid: rtState.pid,
    metric: rtState.metric,
    days: rtState.days,
  });

  const roleCatalog = model.roles.length ? model.roles : data.lastRoles || [];
  syncRoleSelect(roleSel, roleCatalog, model.pid);

  // Update sliding 7天 / 30天 toggle without destroying DOM
  if (daysEl) {
    daysEl.dataset.days = String(rtState.days);
    daysEl.querySelectorAll(".rt-day-btn").forEach((btn) => {
      const on = Number(btn.getAttribute("data-rt-days")) === rtState.days;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  // Update sliding 4-metric tab indicator without destroying DOM
  const activeMeta = metricMeta(model.metric);
  if (tabsEl) {
    tabsEl.hidden = !model.hasData;
    tabsEl.dataset.activeIdx = String(metricIndex(model.metric));
    tabsEl.dataset.tone = activeMeta.tone;
    tabsEl.querySelectorAll(".rt-mtab").forEach((btn) => {
      const on = btn.getAttribute("data-rt-metric") === model.metric;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  if (!model.hasData) {
    const emptyHtml =
      `<div class="rt-empty">` +
      `暂无资源快照记录。各角色每日首次任务完成后，会自动顺路进纳物库记录勾玉、体力、蓝票与金币，累计后在此展示各角色对比走势。` +
      `</div>`;
    if (rtState.lastStageHtml !== emptyHtml) {
      rtState.lastStageHtml = emptyHtml;
      stage.innerHTML = emptyHtml;
    }
    return;
  }

  const animateLines = reason !== "date";
  let chartBlockHtml = "";

  if (model.mode === "compare") {
    if (!model.seriesList.length || !model.dates.length) {
      chartBlockHtml = `<div class="rt-empty">当前筛选下暂无「${esc(activeMeta.label)}」记录。</div>`;
    } else {
      const activeDateIdx =
        rtState.selectedIdx >= 0 && rtState.selectedIdx < model.dates.length
          ? rtState.selectedIdx
          : model.dates.length - 1;
      const dBucket = model.dates[activeDateIdx];
      const entryByPid = new Map(dBucket.entries.map((en) => [en.pid, en]));

      const metaNote =
        model.dates.length === 1
          ? `${activeMeta.label} · 首日基线，次日起绘折线`
          : `${activeMeta.label} · 点图表切日期`;

      const legendChipsHtml =
        `<div class="rt-leg-strip" role="list" aria-label="点击角色查看单号曲线">` +
        model.seriesList
          .map((s) => {
            const en = entryByPid.get(s.pid);
            const valText = en ? en.formattedValue : "—";
            const deltaText = en && en.formattedDeltaPrev ? en.formattedDeltaPrev : "";
            const deltaCls =
              en && en.deltaPrev > 0 ? "up" : en && en.deltaPrev < 0 ? "down" : "muted";
            return (
              `<button type="button" class="rt-leg-chip rt-s${s.colorIndex}" data-rt-focus-pid="${esc(s.pid)}" title="点击只看 ${esc(s.label)}">` +
              `<span class="rt-legend-dot" aria-hidden="true"></span>` +
              `<span class="rt-leg-name">${esc(s.label)}</span>` +
              `<strong class="rt-leg-val num">${esc(valText)}</strong>` +
              (deltaText ? `<span class="rt-leg-delta num ${deltaCls}">${esc(deltaText)}</span>` : "") +
              `</button>`
            );
          })
          .join("") +
        `</div>`;

      chartBlockHtml =
        `<div class="rt-chart-wrap${animateLines ? " is-enter" : " is-date-bump"}">` +
        `<div class="rt-chart-top">` +
        `<span class="rt-readout-date num">${esc(shortDate(dBucket.date))}</span>` +
        `<span class="rt-chart-hint">${esc(metaNote)}</span>` +
        `</div>` +
        buildCompareSvgHtml(model, activeDateIdx, animateLines) +
        legendChipsHtml +
        `</div>`;
    }
  } else if (!model.points.length) {
    chartBlockHtml = `<div class="rt-empty">当前角色暂无「${esc(activeMeta.label)}」记录。</div>`;
  } else {
    const activeIdx =
      rtState.selectedIdx >= 0 && rtState.selectedIdx < model.points.length
        ? rtState.selectedIdx
        : model.points.length - 1;
    const pt = model.points[activeIdx];
    const activeKpi = model.kpis.find((k) => k.key === model.metric);
    const deltaChip = pt.formattedDeltaPrev
      ? `<span class="rt-readout-delta num ${pt.deltaPrev > 0 ? "up" : pt.deltaPrev < 0 ? "down" : "muted"}">${esc(pt.formattedDeltaPrev)}</span>`
      : activeKpi && activeKpi.formattedDelta
        ? `<span class="rt-readout-delta num ${esc(activeKpi.deltaTone)}">${rtState.days}日 ${esc(activeKpi.formattedDelta)}</span>`
        : `<span class="rt-readout-delta muted">${model.points.length === 1 ? "首日基线" : "起点"}</span>`;

    chartBlockHtml =
      `<div class="rt-chart-wrap${animateLines ? " is-enter" : " is-date-bump"}">` +
      `<div class="rt-chart-top">` +
      `<div class="rt-readout">` +
      `<span class="rt-readout-date num">${esc(shortDate(pt.date))}</span>` +
      `<strong class="rt-readout-val num">${esc(activeMeta.label)} ${esc(pt.formattedValue)}</strong>` +
      deltaChip +
      `</div>` +
      `<button type="button" class="rt-back-all-btn" data-rt-focus-pid="all">全部对比</button>` +
      `</div>` +
      buildSingleSvgHtml(model, activeIdx, animateLines) +
      `<div class="rt-foot">每日首次任务后自动盘点 · 点节点查看当日明细</div>` +
      `</div>`;
  }

  if (rtState.lastStageHtml !== chartBlockHtml || reason !== "poll") {
    rtState.lastStageHtml = chartBlockHtml;
    stage.innerHTML = chartBlockHtml;
  }
}

export async function refreshResourceTrends(force = false) {
  if (state.authExpired) return null;
  const now = Date.now();
  if (!force && rtState.payload && now - rtState.fetchedAt < RESOURCE_TTL_MS) {
    renderResourceTrends("poll");
    return rtState.payload;
  }
  if (rtState.inFlight) return rtState.inFlight;
  rtState.inFlight = api
    .fetchJSON("/role-catalog/resource-trends?days=30", "GET")
    .then((res) => {
      const hadPayload = Boolean(rtState.payload);
      rtState.payload = res;
      rtState.fetchedAt = Date.now();
      rtState.error = "";
      renderResourceTrends(hadPayload ? "poll" : "switch");
      return res;
    })
    .catch((err) => {
      rtState.error = (err && err.message) || "";
      renderResourceTrends("poll");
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
  renderResourceTrends("switch");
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
      renderResourceTrends("switch");
    }
  });

  card.addEventListener("click", (e) => {
    const focusBtn = e.target.closest("[data-rt-focus-pid]");
    if (focusBtn) {
      const nextPid = focusBtn.getAttribute("data-rt-focus-pid") || "all";
      if (nextPid !== rtState.pid) {
        rtState.pid = nextPid;
        rtState.selectedIdx = -1;
        renderResourceTrends("switch");
      }
      return;
    }

    const mBtn = e.target.closest("[data-rt-metric]");
    if (mBtn) {
      const next = mBtn.getAttribute("data-rt-metric");
      if (next && next !== rtState.metric) {
        rtState.metric = next;
        rtState.selectedIdx = -1;
        renderResourceTrends("switch");
      }
      return;
    }

    const dBtn = e.target.closest("[data-rt-days]");
    if (dBtn) {
      const d = Number(dBtn.getAttribute("data-rt-days"));
      if ((d === 7 || d === 30) && d !== rtState.days) {
        rtState.days = d;
        rtState.selectedIdx = -1;
        renderResourceTrends("switch");
      }
      return;
    }

    const dateCol = e.target.closest("[data-rt-date-idx]");
    if (dateCol) {
      const idx = Number(dateCol.getAttribute("data-rt-date-idx"));
      if (Number.isInteger(idx) && idx >= 0 && idx !== rtState.selectedIdx) {
        rtState.selectedIdx = idx;
        renderResourceTrends("date");
      }
      return;
    }

    const ptEl = e.target.closest("[data-rt-idx]");
    if (ptEl) {
      const idx = Number(ptEl.getAttribute("data-rt-idx"));
      if (Number.isInteger(idx) && idx >= 0 && idx !== rtState.selectedIdx) {
        rtState.selectedIdx = idx;
        renderResourceTrends("date");
      }
    }
  });

  card.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const dateCol = e.target.closest("[data-rt-date-idx]");
    if (dateCol) {
      e.preventDefault();
      const idx = Number(dateCol.getAttribute("data-rt-date-idx"));
      if (Number.isInteger(idx) && idx >= 0 && idx !== rtState.selectedIdx) {
        rtState.selectedIdx = idx;
        renderResourceTrends("date");
      }
      return;
    }
    const ptEl = e.target.closest("[data-rt-idx]");
    if (!ptEl) return;
    e.preventDefault();
    const idx = Number(ptEl.getAttribute("data-rt-idx"));
    if (Number.isInteger(idx) && idx >= 0 && idx !== rtState.selectedIdx) {
      rtState.selectedIdx = idx;
      renderResourceTrends("date");
    }
  });
}
