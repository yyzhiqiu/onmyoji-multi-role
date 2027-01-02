import { buildDigestView } from "../core/digest-model.js";
import { buildDailyYieldView } from "../core/dokan-report-model.js";
import { esc, fmtCountdown, fmtPlanTime, hm } from "../core/format.js";
import { buildHealthView, buildSystemHealthView } from "../core/ops-model.js";
import { ROLE_SERIES_COLOR_COUNT } from "../core/resource-trend-model.js";
import { nextItem, nextUrgency } from "../core/selectors.js";
import { api, boardRoleName, data, isPageActive, serverNowSec, state } from "../state/store.js";
import { $, setHtml } from "../ui/dom.js";
import { uiIconSvg } from "../ui/icons.js";

const DAILY_YIELD_TTL_MS = 60000;
const SYSTEM_HEALTH_TTL_MS = 60000;
const yieldCache = {
  fetchedAt: 0,
  inFlight: null,
  digest: null,
};
const sysHealthCache = {
  fetchedAt: 0,
  inFlight: null,
  payload: null,
};
let onSystemHealthUpdated = () => {};

function summaryTitleHtml(titleHtml, moreLabel) {
  return `<span class="summary-title"><strong>${titleHtml}</strong><span class="summary-more">${moreLabel}${uiIconSvg("next", 14)}</span></span>`;
}

function meterHtml(label, done, total) {
  return (
    `<span class="meter"><span class="meter-name">${label}</span>` +
    `<span class="meter-value num"><b>${done}</b> / ${total}</span>` +
    `<progress max="${total || 1}" value="${done}" aria-label="${label}进度"></progress></span>`
  );
}

export function renderProgressPanel() {
  const board = data.lastBoard;
  const panel = $("progressPanel");
  const dailyBtn = $("dailyProgress");
  const countEl = $("mobileCount");
  if (countEl) {
    countEl.textContent = data.catalogLoaded ? String(data.lastRoles.length) : "";
  }
  const view = buildDigestView(board && board.digest, data.lastRoles, board && board.live);
  const health = buildHealthView(board && board.health_7d);
  const shouldHide = !view || state.managing;
  if (dailyBtn) dailyBtn.hidden = shouldHide;
  if (panel) panel.hidden = shouldHide;

  const grid = $("pickerGrid");
  if (grid) {
    grid.classList.toggle("mobile-summary-open", !shouldHide && !!state.digestOpen);
  }
  if (shouldHide || !panel || !dailyBtn) return;

  const sm = view.summary;
  const warnHtml = sm.warnCount
    ? `<span class="progress-warn">${sm.warnCount} 项提醒</span>`
    : "";
  const isOpen = !!state.digestOpen;

  dailyBtn.setAttribute("aria-expanded", String(isOpen));
  dailyBtn.setAttribute(
    "aria-label",
    `今日已完成 ${sm.dayDone} / ${sm.dayTotal}，${isOpen ? "收起" : "展开"}调度统计和任务明细`,
  );
  setHtml(
    "daily",
    dailyBtn,
    `<span>今日进度</span>` +
      `<progress aria-hidden="true" value="${sm.dayDone}" max="${sm.dayTotal || 1}"></progress>` +
      `<span class="daily-value num"><b>${sm.dayDone}</b> / ${sm.dayTotal}</span>` +
      `${warnHtml}${uiIconSvg("next", 15)}`,
  );

  const healthBtn = health
    ? `<button class="health-link" type="button" data-health aria-controls="digestCard" aria-expanded="${isOpen && state.digestTab === "health"}">` +
      `${uiIconSvg("run", 16)}<span>近 7 天成功率</span>` +
      `<b class="num tone-${esc(health.rateTone)}">${health.totalRuns ? esc(String(health.successRate)) + "%" : "—"}</b>` +
      `${uiIconSvg("next", 14)}</button>`
    : "";

  setHtml(
    "progress",
    panel,
    `<button class="progress-link" type="button" data-digest-toggle aria-expanded="${isOpen}" aria-controls="digestCard">` +
      `${summaryTitleHtml("任务进度" + warnHtml, isOpen ? "收起" : "查看明细")}` +
      `<span class="meters">${meterHtml("今日", sm.dayDone, sm.dayTotal)}${meterHtml("本周", sm.weekDone, sm.weekTotal)}</span>` +
      `</button>${healthBtn}`,
  );
  if (state.tab === "yield") {
    maybeRefreshDailyYield();
    renderDailyYieldCard();
  }
}

export function renderDailyYieldCard() {
  const card = $("yieldSummaryCard");
  if (!card) return;
  const view = buildDailyYieldView(yieldCache.digest, data.lastRoles);
  const dot = $("yieldTabDot");
  if (dot) {
    dot.hidden = !(view && view.totals && view.totals.cardAlertCount > 0);
  }
  card.hidden = false;

  if (!yieldCache.digest && yieldCache.inFlight) {
    setHtml(
      "yieldSummary",
      card,
      '<div class="ys-empty">正在读取多号日常收益与道馆战报…</div>',
    );
    return;
  }

  if (!view || (!view.roles.length && !view.totals.dokanRoundsToday)) {
    setHtml(
      "yieldSummary",
      card,
      `<div class="ys-head"><div class="ys-head-top">` +
        `<div class="ys-title-wrap"><strong class="ys-title">今日总览</strong></div>` +
        `<button type="button" class="ys-open-btn" data-open-dokan-report>道馆战报${uiIconSvg("next", 14)}</button>` +
        `</div></div>` +
        `<div class="ys-empty">今日暂无结界蹭卡与道馆记录，可点击右上角查看近 14 天道馆战报。</div>`,
    );
    return;
  }

  const t = view.totals;
  const alertHtml = view.alerts.length
    ? `<div class="ys-alert-strip"><span>库存预警：${esc(view.alerts.map((a) => `${a.roleName || a.role_name || a.pid || ""}·${a.message}`).join("；"))}</span></div>`
    : "";

  const rolesHtml = view.roles
    .map((r, idx) => {
      const colorCls = `rt-s${idx % ROLE_SERIES_COLOR_COUNT}`;
      const dkHtml = r.roundChips.length
        ? `<div class="ys-dokan-chips">` +
          r.roundChips
            .map(
              (c) =>
                `<span class="ys-dk-chip ${esc(c.fcTone)}">第${c.round}场 ${esc(c.guildName)}${c.bountyWan !== null && c.bountyWan !== undefined ? `(${esc(String(c.bountyWan))}万)` : ""}·${esc(c.fcText)}</span>`,
            )
            .join("") +
          `</div>`
        : "";

      const resHtml =
        r.resources && r.resources.hasResources
          ? `<div class="ys-res-strip" aria-label="${esc(r.roleName)}当前资源库存">` +
            r.resources.metrics
              .map(
                (m) =>
                  `<button type="button" class="ys-res-cell rt-tone-${esc(m.tone)}" data-ys-focus-pid="${esc(r.pid)}" data-ys-focus-metric="${esc(m.key)}" title="点击查看${esc(r.roleName)}的${esc(m.label)}走势">` +
                  `<span class="ys-res-lbl">${esc(m.label)}</span>` +
                  `<strong class="ys-res-val num">${esc(m.formattedValue)}</strong>` +
                  (m.formattedDelta1d
                    ? `<span class="ys-res-delta num ${esc(m.deltaTone)}">${esc(m.formattedDelta1d)}</span>`
                    : "") +
                  `</button>`,
              )
              .join("") +
            `</div>`
          : `<div class="ys-res-pending">今日资源库存待首次任务后盘点</div>`;

      return (
        `<div class="ys-role-card" data-ys-pid="${esc(r.pid)}">` +
        `<button type="button" class="ys-role-top" data-ys-focus-pid="${esc(r.pid)}" title="点击查看 ${esc(r.roleName)} 的资源走势">` +
        `<span class="ys-role-id"><span class="ys-role-dot ${colorCls}" aria-hidden="true"></span><span class="ys-role-name">${esc(r.roleName)}</span></span>` +
        (r.zone ? `<span class="ys-role-zone">${esc(r.zone)}</span>` : "") +
        `</button>` +
        `<div class="ys-kekkai-strip">` +
        `<div class="ys-kk-item"><span class="ys-kk-k">蹭卡</span><span class="ys-kk-v ${esc(r.utilizeTone)}" title="${esc(r.utilizeLabel)}">${esc(r.utilizeLabel)}</span></div>` +
        `<span class="ys-kk-sep" aria-hidden="true"></span>` +
        `<div class="ys-kk-item"><span class="ys-kk-k">挂卡</span><span class="ys-kk-v ${esc(r.stockTone)}" title="${esc(r.stockDetail || r.stockLabel)}">${esc(r.stockLabel)}</span></div>` +
        `</div>` +
        resHtml +
        dkHtml +
        `</div>`
      );
    })
    .join("");

  const dokanSummary =
    t.hitRateText !== "—"
      ? `道馆 ${t.dokanRoundsToday} 场 · 大退命中 ${t.hitRateText}`
      : t.dokanRoundsToday > 0
        ? `今日道馆 ${t.dokanRoundsToday} 场`
        : "今日暂无道馆";

  const metaLine = `太鼓 ${t.taikoRoles} / 斗鱼 ${t.fishRoles} · ${dokanSummary}`;
  const html =
    `<div class="ys-head">` +
    `<div class="ys-head-top">` +
    `<div class="ys-title-block">` +
    `<div class="ys-title-wrap">` +
    `<strong class="ys-title">今日总览</strong>` +
    (view.shortDate ? `<span class="ys-date num">${esc(view.shortDate)}</span>` : "") +
    (t.cardAlertCount > 0
      ? `<span class="ys-pill warn num">预警 ${t.cardAlertCount}</span>`
      : "") +
    `</div>` +
    `<div class="ys-meta-line num">${esc(metaLine)}</div>` +
    `</div>` +
    `<button type="button" class="ys-open-btn" data-open-dokan-report>道馆战报${uiIconSvg("next", 14)}</button>` +
    `</div>` +
    `</div>` +
    alertHtml +
    `<div class="ys-grid">${rolesHtml}</div>`;
  setHtml("yieldSummary", card, html);
}

export async function refreshDailyYieldCard(force = false) {
  if (state.authExpired) return null;
  const now = Date.now();
  if (!force && yieldCache.digest && now - yieldCache.fetchedAt < DAILY_YIELD_TTL_MS) {
    renderDailyYieldCard();
    return yieldCache.digest;
  }
  if (yieldCache.inFlight) return yieldCache.inFlight;
  yieldCache.inFlight = api
    .fetchJSON("/role-catalog/daily-digest", "GET")
    .then((res) => {
      yieldCache.digest = res;
      yieldCache.fetchedAt = Date.now();
      renderDailyYieldCard();
      return res;
    })
    .catch(() => null)
    .finally(() => {
      yieldCache.inFlight = null;
    });
  return yieldCache.inFlight;
}

function maybeRefreshDailyYield() {
  if (state.authExpired || state.managing || state.tab !== "yield") return;
  const now = Date.now();
  if (now - yieldCache.fetchedAt >= DAILY_YIELD_TTL_MS) {
    refreshDailyYieldCard(false);
  }
}

export async function refreshSystemHealth(force = false) {
  if (state.authExpired) return null;
  if (!force && !isPageActive()) return sysHealthCache.payload;
  const now = Date.now();
  if (!force && sysHealthCache.fetchedAt > 0 && now - sysHealthCache.fetchedAt < SYSTEM_HEALTH_TTL_MS) {
    return sysHealthCache.payload;
  }
  if (sysHealthCache.inFlight) return sysHealthCache.inFlight;
  sysHealthCache.inFlight = api
    .fetchSystemHealth()
    .then((res) => {
      if (res && typeof res === "object") {
        sysHealthCache.payload = res;
      } else if (force && !sysHealthCache.payload) {
        sysHealthCache.payload = null;
      }
      sysHealthCache.fetchedAt = Date.now();
      onSystemHealthUpdated();
      return sysHealthCache.payload;
    })
    .catch(() => null)
    .finally(() => {
      sysHealthCache.inFlight = null;
    });
  return sysHealthCache.inFlight;
}

export function buildSystemHealthStripHtml(overrideRaw) {
  const raw = overrideRaw !== undefined ? overrideRaw : sysHealthCache.payload;
  const view = buildSystemHealthView(raw);
  if (!view || !view.items.length) return "";
  const itemsHtml = view.items
    .map((it, idx) => {
      const sep = idx > 0 ? '<span class="sh-sep" aria-hidden="true">·</span>' : "";
      const dot = it.key === "ocr" ? '<span class="sh-dot" aria-hidden="true"></span>' : "";
      const numCls = it.key === "ocr" ? "" : " num";
      return (
        sep +
        `<span class="sh-item tone-${esc(it.tone)}">${dot}<span class="sh-k">${esc(it.label)}</span>` +
        `<span class="sh-v${numCls}">${esc(it.value)}</span></span>`
      );
    })
    .join("");
  return `<div class="sys-health-strip" aria-label="运行环境状态">${itemsHtml}</div>`;
}

export function renderSideFeed() {
  const board = data.lastBoard;
  const side = $("sideFeed");
  if (!side) return;
  side.hidden = !board || state.managing;
  if (side.hidden) return;

  const showUpcoming = state.tab === "act";
  const items = showUpcoming
    ? [...(board.ready || []), ...(board.waiting || [])]
    : board.logs || [];
  const filtered = !showUpcoming && (state.actRole !== "all" || state.actAbn);
  const title = showUpcoming ? "接下来" : filtered ? "已筛选动态" : "最近动态";

  const rowsHtml = items
    .slice(0, 5)
    .map((ev, idx) => {
      const who = boardRoleName(board, ev.pid, false);
      const isAlert = ev.level === "异常" || ev.level === "提醒";
      const isOk = /完成|成功|结束|交还/.test(ev.phase || "");
      const iconKind = showUpcoming ? "clock" : isAlert ? "info" : isOk ? "success" : "run";
      const timeStr = showUpcoming ? fmtPlanTime(ev.due, board.now) : hm(ev.at);
      const subStr = showUpcoming ? who : [who, ev.phase].filter(Boolean).join(" · ");
      const actionAttr = showUpcoming
        ? `data-q-open-pid="${esc(ev.pid)}" data-q-open-task="${esc(ev.task)}"`
        : `data-act="${idx}"`;
      const nameStr = ev.task_name || ev.task || "调度事件";
      return (
        `<button type="button" class="feed-row" ${actionAttr} title="${esc(ev.detail || subStr)}">` +
        `<span class="event-icon ${iconKind}">${uiIconSvg(iconKind, 14)}</span>` +
        `<span class="event-info"><strong>${esc(nameStr)}</strong><span>${esc(subStr)}</span></span>` +
        `<span class="event-time num">${esc(timeStr)}</span>` +
        `</button>`
      );
    })
    .join("");

  side.setAttribute("aria-label", title);
  setHtml(
    "sideFeed",
    side,
    `<button type="button" class="feed-link" data-feed-tab="${showUpcoming ? "queue" : "act"}">${summaryTitleHtml(title, "查看全部")}</button>` +
      `<div class="feed-list">${rowsHtml || '<p class="feed-empty">暂无记录</p>'}</div>`,
  );
}

export function buildRolePlanHtml(r) {
  const board = data.lastBoard;
  const nowSec = serverNowSec();
  const live = board && board.live && board.live.pid === r.id ? board.live : null;
  const ready = board && Array.isArray(board.ready) ? board.ready.find((x) => x.pid === r.id) : null;
  const next =
    ready ||
    (board && Array.isArray(board.waiting) ? board.waiting.find((x) => x.pid === r.id) : null);
  const quiet = board && Array.isArray(board.quiet) ? board.quiet.find((x) => x.pid === r.id) : null;
  const blocked =
    board && Array.isArray(board.blocked) ? board.blocked.find((x) => x.pid === r.id) : null;

  let label = "";
  let timeText = "";
  let tone = "";
  if (r.problem || r.auth_expired) {
    label = r.auth_expired ? "调度暂停" : "待核对";
    tone = "err";
  } else if (live || (!board && r.running)) {
    const ls =
      live &&
      data.liveStep &&
      data.liveStep.pid === live.pid &&
      data.liveStep.task === live.task &&
      data.liveStep.text
        ? data.liveStep
        : null;
    label = (live && live.task_name) || "正在执行";
    timeText = ls && ls.battleRound ? `第 ${ls.battleRound} 场` : (live && live.phase) || "执行中";
    tone = "run";
  } else if (r.cooldown || blocked) {
    label = (blocked && blocked.reason) || "冷却中";
    timeText = r.cooldown || (blocked && blocked.until ? fmtPlanTime(blocked.until, nowSec) : "");
    tone = "warn";
  } else if (r.enabled) {
    if (quiet || r.quiet_until_hm) {
      label = "免打扰";
      timeText = "至 " + (r.quiet_until_hm || (quiet && quiet.until ? hm(quiet.until) : ""));
    } else if (next) {
      label = next.task_name;
      timeText = ready ? "已到点" : fmtPlanTime(next.due, nowSec);
      if (ready) tone = "warn";
    } else {
      label = board ? "暂无计划" : "同步中…";
      tone = "muted";
    }
  } else {
    label = "已暂停";
    tone = "muted";
  }

  return (
    `<span class="plan${tone ? " " + tone : ""}">` +
    `<span class="plan-name" title="${esc(label)}">${esc(label)}</span>` +
    (timeText
      ? `<span class="plan-time num">${uiIconSvg(tone === "run" ? "run" : "clock", 14)}${esc(timeText)}</span>`
      : "") +
    `</span>`
  );
}

export function buildIdleHeroHtml(board, nowSec) {
  const nx = nextItem(board);
  const hold = board.service;
  const dueTs = hold ? hold.until : nx && nx.due;
  const isDue = !hold && nextUrgency(board, nx, nowSec) === "due";
  const cd = dueTs && !isDue ? fmtCountdown(dueTs, nowSec) : "";
  const timeHtml = dueTs ? `<span class="hero-time num">${esc(fmtPlanTime(dueTs, nowSec))}</span>` : "";
  const stateLabel = hold ? "等待恢复" : isDue ? "等待调度" : "调度空闲";
  const nextHint = nx && !hold ? "下一项任务" : "";
  const titleText = hold ? "自动复查" : (nx && nx.task_name) || "暂无待执行任务";
  const whoText = hold
    ? hold.reason || "全局等待"
    : nx
      ? boardRoleName(board, nx.pid, false)
      : "查看调度队列";
  const zoneText = !hold && nx && board.roles && board.roles[nx.pid] ? board.roles[nx.pid].zone : "";

  return (
    `<button type="button" class="hero idle" id="trackIdle" data-next-due="${isDue ? "1" : "0"}">` +
    `<span class="hero-kicker">` +
    `<span class="hero-state${hold || isDue ? " warn" : ""}">${stateLabel}</span>` +
    (nextHint ? `<span class="kicker-divider"></span><span class="next-hint">${nextHint}</span>` : "") +
    (cd ? `<span class="num countdown" data-cd-due="${Number(dueTs)}">${esc(cd)}</span>` : "") +
    `</span>` +
    `<span class="hero-title">${timeHtml}<strong>${esc(titleText)}</strong></span>` +
    `<span class="hero-sub">${uiIconSvg(hold ? "info" : nx ? "user" : "queue", 16)}` +
    `<span>${esc(whoText)}${zoneText ? `<span class="hero-zone"> · ${esc(zoneText)}</span>` : ""}</span>` +
    `${uiIconSvg("next", 14)}</span>` +
    `</button>`
  );
}

export function initOverviewChrome({ setTab, renderRoles, renderDigest, saveDigestOpen }) {
  if (typeof renderDigest === "function") {
    onSystemHealthUpdated = renderDigest;
  }
  document.querySelectorAll("#tabBar [data-tab]").forEach((btn) => {
    const tab = btn.dataset.tab;
    if (tab && !btn.querySelector("svg")) {
      btn.insertAdjacentHTML("afterbegin", uiIconSvg(tab, 17));
    }
  });
  const binBtn = $("btnBinToggle");
  if (binBtn && !binBtn.querySelector("svg[data-trash]")) {
    binBtn.insertAdjacentHTML("afterbegin", uiIconSvg("trash", 14));
  }
  const manageBtn = $("manageShortcut");
  if (manageBtn) {
    if (!manageBtn.querySelector("svg")) {
      manageBtn.insertAdjacentHTML("afterbegin", uiIconSvg("manage", 16));
    }
    manageBtn.addEventListener("click", () => {
      const target = $("btnManage");
      if (target) target.click();
    });
  }
  const side = $("sideFeed");
  if (side) {
    side.addEventListener("click", (e) => {
      const tab = e.target.closest("[data-feed-tab]")?.dataset.feedTab;
      if (!tab) return;
      if (tab === "queue") state.queueRole = "all";
      setTab(tab);
      const bar = $("tabBar");
      if (bar) bar.scrollIntoView({ block: "nearest" });
      const active = document.querySelector("#tabBar .on");
      if (active) active.focus({ preventScroll: true });
    });
  }
  const panel = $("progressPanel");
  if (panel) {
    panel.addEventListener("click", (e) => {
      if (!e.target.closest("[data-health]")) return;
      state.digestOpen = !state.digestOpen || state.digestTab !== "health";
      state.digestTab = "health";
      saveDigestOpen(state.digestOpen);
      renderProgressPanel();
      renderRoles();
      if (state.digestOpen) {
        refreshSystemHealth(false);
      }
    });
  }
}
