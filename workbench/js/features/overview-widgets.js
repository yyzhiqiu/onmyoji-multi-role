import { buildDigestView } from "../core/digest-model.js";
import { esc, fmtCountdown, fmtPlanTime, hm } from "../core/format.js";
import { buildHealthView } from "../core/ops-model.js";
import { nextItem, nextUrgency } from "../core/selectors.js";
import { boardRoleName, data, serverNowSec, state } from "../state/store.js";
import { $, setHtml } from "../ui/dom.js";
import { uiIconSvg } from "../ui/icons.js";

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
    label = (live && live.task_name) || "正在执行";
    timeText = (live && live.phase) || "执行中";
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

export function initOverviewChrome({ setTab, renderRoles, saveDigestOpen }) {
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
    });
  }
}
