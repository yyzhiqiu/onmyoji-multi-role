import { computeBackoffMs } from "../core/api-client.js";
import { planHistoryStep } from "../core/back-nav.js";
import {
  cssEscape,
  esc,
  fmtCountdown,
  fmtPlanTime,
  parseShanghaiSec,
  roleMetaText,
  shanghaiNow,
} from "../core/format.js";
import { extractLiveProgressSummary, parseRecentLogPayload } from "../core/log-parser.js";
import {
  quietFormatOne,
  quietTaskOwnText,
  roleQuietInherited,
  roleQuietWindows,
} from "../core/quiet-model.js";
import { rvEffectiveDue, rvFmtDue, rvSummaryStats } from "../core/selectors.js";
import { getTaskSubtitle, partitionCatalogAllView } from "../core/task-layout.js";
import { loadI18n, sortWithSavedOrder } from "../services/cache.js";
import { refreshAll, stopBoardPolling } from "../services/poller.js";
import {
  api,
  data,
  isInPortal,
  isPageActive,
  onPageActivityChange,
  pendingSwitches,
  roleById,
  rvFieldCache,
  rvServerNowSec,
  rvState,
  rvTr,
  state,
} from "../state/store.js";
import { $, $all, showErr } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { chevDownSvg, chevRightSvg, chevUpSvg } from "../ui/icons.js";
import { isOverlayOpen } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";
import { syncPaneHeight, syncTabInk } from "./tabs-gestures.js";

let searchDebounceTimer = null;
let heroAlertHandler = null;
let heroQuietHandler = null;
let heroReauthHandler = null;
let rvPollTimer = null;
let rvPollController = null;
let rvLastSummarySig = "";
let rvConsecutiveFailures = 0;
let rvPollErrText = "";

const RV_POLL_BASE_MS = 8000;
const RV_POLL_MAX_MS = 32000;

export function stopRvPolling() {
  clearTimeout(rvPollTimer);
  rvPollTimer = null;
  if (rvPollController) {
    rvPollController.abort();
    rvPollController = null;
  }
}

function scheduleRvPolling(delayMs = RV_POLL_BASE_MS) {
  clearTimeout(rvPollTimer);
  rvPollTimer = null;
  const rvEl = $("roleview");
  if (!isPageActive() || state.authExpired || !rvState.pid || (rvEl && rvEl.hidden)) {
    return;
  }
  rvPollTimer = setTimeout(pollRoleViewLive, delayMs);
}

async function pollRoleViewLive() {
  clearTimeout(rvPollTimer);
  rvPollTimer = null;
  const rvEl = $("roleview");
  if (!isPageActive() || state.authExpired || !rvState.pid || (rvEl && rvEl.hidden)) {
    return;
  }
  if (rvState.loadingCatalog) {
    scheduleRvPolling(RV_POLL_BASE_MS);
    return;
  }
  const pid = rvState.pid;
  const seq = rvState.openSeq;
  if (rvPollController) rvPollController.abort();
  const ac = new AbortController();
  rvPollController = ac;
  const deadline = setTimeout(() => ac.abort(), 8000);

  try {
    const [info, summary] = await Promise.all([
      api.fetchJSON(`/rp/${encodeURIComponent(pid)}/info`, false, undefined, ac.signal),
      api.fetchJSON(`/rp/${encodeURIComponent(pid)}/tasks_summary`, false, undefined, ac.signal),
    ]);
    if (rvPollController !== ac || ac.signal.aborted || rvState.pid !== pid || rvState.openSeq !== seq) {
      return;
    }
    rvConsecutiveFailures = 0;
    rvPollErrText = "";
    rvState.role = info;
    rvState.summary = summary;
    rvState.summaryPid = pid;
    rvState.summaryFetchedAt = Date.now();

    if (Array.isArray(data.lastRoles)) {
      const idx = data.lastRoles.findIndex((item) => item && item.id === pid);
      if (idx >= 0) {
        data.lastRoles[idx] = { ...data.lastRoles[idx], ...info };
      }
    }

    if (info && info.running && !isOverlayOpen("logSheet")) {
      try {
        const txt = await api.fetchText(
          `/rp/${encodeURIComponent(pid)}/oas1/recent-log`,
          ac.signal,
        );
        if (rvPollController === ac && !ac.signal.aborted && rvState.pid === pid) {
          const parsed = parseRecentLogPayload(txt, rvTr);
          const liveBoard =
            data.lastBoard && data.lastBoard.live && data.lastBoard.live.pid === pid
              ? data.lastBoard.live
              : null;
          const sinceSec =
            liveBoard && (liveBoard.task === info.running || liveBoard.task_name === info.running)
              ? liveBoard.start || 0
              : 0;
          const stepSummary = extractLiveProgressSummary(parsed.raw || txt, { sinceSec });
          if (stepSummary && stepSummary.text) {
            data.liveStep = {
              pid,
              task: info.running,
              start: sinceSec,
              time: stepSummary.time,
              text: stepSummary.text,
              tone: stepSummary.tone,
              battleRound: stepSummary.battleRound,
              fetchedAt: Date.now(),
            };
          }
        }
      } catch (_) {
        // Non-critical live step refresh
      }
    } else if ((!info || !info.running) && data.liveStep && data.liveStep.pid === pid) {
      data.liveStep = null;
    }

    if (rvState.pid !== pid || rvState.openSeq !== seq) return;
    renderRvHeader();
    renderRvHero();
    if (!rvState.task) {
      const sig = JSON.stringify((summary && summary.tasks) || {});
      if (sig !== rvLastSummarySig) {
        rvLastSummarySig = sig;
        renderRvCatalog();
      }
    }
  } catch (err) {
    if (err && err.isAuthExpired) {
      stopRvPolling();
      return;
    }
    if (rvPollController === ac && isPageActive() && rvState.pid === pid && rvState.openSeq === seq) {
      rvConsecutiveFailures += 1;
      const nextMs = computeBackoffMs(rvConsecutiveFailures, RV_POLL_BASE_MS, RV_POLL_MAX_MS);
      rvPollErrText = `同步连接中断，${Math.round(nextMs / 1000)}s 后重试`;
      renderRvHero();
    }
  } finally {
    clearTimeout(deadline);
    if (rvPollController === ac) {
      rvPollController = null;
      const curRvEl = $("roleview");
      if (isPageActive() && !state.authExpired && rvState.pid === pid && curRvEl && !curRvEl.hidden) {
        const delay =
          rvConsecutiveFailures > 0
            ? computeBackoffMs(rvConsecutiveFailures, RV_POLL_BASE_MS, RV_POLL_MAX_MS)
            : RV_POLL_BASE_MS;
        scheduleRvPolling(delay);
      }
    }
  }
}

const callbacks = {
  openTaskDetail: async () => {},
  closeTaskDetail: () => {},
  renderRvTask: () => {},
  confirmLeaveDirtyTask: () => true,
  openCheckSheet: () => {},
  openReauthSheet: () => {},
  openQuietSheet: () => {},
  openNotifySheet: () => {},
  openLogSheet: () => {},
  toggleSchedule: () => {},
  initPicker: async () => {},
};

export function configureRoleCatalog(opts) {
  Object.assign(callbacks, opts);
}

export function closeRvRoleMenu(restoreFocus = false) {
  const m = $("rvRoleMenu");
  const b = $("rvRoleMenuBtn");
  if (m) m.classList.remove("show");
  if (b) {
    b.classList.remove("open");
    b.setAttribute("aria-expanded", "false");
    if (restoreFocus) b.focus();
  }
}

export function tickRvCountdowns() {
  if (!rvState.summary) return;
  const now = rvServerNowSec();
  $all("[data-rv-due]").forEach((el) => {
    const due = Number(el.getAttribute("data-rv-due"));
    if (!Number.isFinite(due) || due <= 0) return;
    const prefix = el.getAttribute("data-rv-prefix") || "";
    const clsOn = el.getAttribute("data-rv-cls-on") || "";
    const clsDue = el.getAttribute("data-rv-cls-due") || "";
    if (due <= now) {
      el.textContent = el.getAttribute("data-rv-due-txt") || "已到点 · 待调度";
      if (clsDue) el.className = clsDue;
    } else {
      const rel = fmtCountdown(due, now);
      el.textContent = prefix + fmtPlanTime(due, now) + (rel ? " · " + rel : "");
      if (clsOn) el.className = clsOn;
    }
  });
}

async function ensureRoleCatalog() {
  if (data.lastRoles.length) return;
  try {
    const res = await api.fetchJSON("/role-catalog");
    if (res && Array.isArray(res.roles)) {
      data.lastRoles = sortWithSavedOrder(res.roles);
      renderRvRoleMenu();
      renderRvHeader();
    }
  } catch (_) {}
}

function rvRoleMenuRoles() {
  if (data.lastRoles.length) return data.lastRoles;
  return rvState.role ? [rvState.role] : [];
}

export function renderRvRoleMenu() {
  const roles = rvRoleMenuRoles();
  const menu = $("rvRoleMenu");
  const chev = $("rvRoleChev");
  if (chev) chev.hidden = roles.length < 2;
  if (!menu) return;
  if (roles.length < 2) {
    menu.replaceChildren();
    return;
  }
  menu.innerHTML = roles
    .map((r) => {
      const isOn = r.id === rvState.pid;
      const dotCls =
        r.problem || r.auth_expired ? "err" : r.running ? "run" : r.enabled ? "on" : "";
      return (
        `<button type="button" class="rv-rm-item${isOn ? " on" : ""}" data-rv-switch-role="${esc(r.id)}" role="menuitem">` +
        `<span class="rv-rm-dot ${dotCls}"></span>` +
        `<span class="rv-rm-txt">${esc(r.name)}</span>` +
        `<span class="rv-rm-zone">${esc(r.zone)}</span></button>`
      );
    })
    .join("");
}

export function renderRvHeader() {
  const r = rvState.role;
  const roles = rvRoleMenuRoles();
  const multiRole = roles.length >= 2;
  const roleBtn = $("rvRoleMenuBtn");
  renderRvRoleMenu();
  if (rvState.task) {
    if (roleBtn) {
      roleBtn.classList.add("is-task");
      roleBtn.title = multiRole ? "点击切换角色（保留当前任务）" : "";
    }
    $("rvBackText").textContent = "任务列表";
    $("rvTitle").textContent = rvTr(rvState.task, rvState.task);
    const subEl = $("rvSub");
    const roleLabel = r ? `${r.zone} · ${r.name}` : rvTr(rvState.task, rvState.task);
    subEl.textContent = r && multiRole ? `${roleLabel} · 切号` : roleLabel;
    $("rvRoleSwWrap").hidden = true;
    $("rvTaskRefresh").hidden = false;
    if (r) document.title = `${rvTr(rvState.task, rvState.task)} · ${r.name}`;
  } else {
    if (roleBtn) {
      roleBtn.classList.remove("is-task");
      roleBtn.title = multiRole ? "点击切换其他角色" : "";
    }
    $("rvBackText").textContent = "返回";
    $("rvTitle").textContent = r ? r.name : "角色配置";
    $("rvSub").textContent = roleMetaText(r);
    $("rvRoleSwWrap").hidden = !r;
    $("rvTaskRefresh").hidden = true;
    if (r) {
      const sw = $("rvRoleSwitch");
      sw.setAttribute("aria-checked", r.enabled ? "true" : "false");
      sw.disabled = !!pendingSwitches[r.id];
      document.title = `${r.name} · 脚本配置`;
    }
  }
}

export function renderRvHero() {
  const r = rvState.role;
  const pid = rvState.pid;
  const hero = $("rvHero");
  const al = $("rvAlert");
  const hasFreshRole = Boolean(r && r.id === pid);
  const boardLive =
    data.lastBoard && data.lastBoard.live && data.lastBoard.live.pid === pid
      ? data.lastBoard.live
      : null;
  // Prefer fresh rvState.role.running — when r is loaded and not running, NEVER display stale data.lastBoard.live!
  const isLive = hasFreshRole ? Boolean(r.running) : Boolean(boardLive);
  hero.classList.toggle("is-live", isLive);

  const ncnt = r ? r.notice_count || (r.notices ? r.notices.length : 0) : 0;
  const urgentReauth = $("rvReauthUrgent");
  if (urgentReauth) {
    urgentReauth.hidden = !(r && r.auth_expired);
  }
  const moreWrap = $("rvMoreWrap");
  if (moreWrap) {
    moreWrap.hidden = !r;
  }
  heroReauthHandler = r ? () => callbacks.openReauthSheet(r, false) : null;

  const quietBtn = $("rvQuietBtn");
  const quietStrip = $("rvQuietStrip");
  const activeWins = r ? roleQuietWindows(r).filter((w) => w.enabled !== false) : [];
  const inhWins = r ? roleQuietInherited(r) : [];
  const totalActiveQuiet = activeWins.length + inhWins.length;
  heroQuietHandler = r ? () => callbacks.openQuietSheet(null) : null;

  if (quietBtn) {
    quietBtn.hidden = !r;
    quietBtn.textContent = totalActiveQuiet ? `免打扰 · ${totalActiveQuiet}` : "免打扰";
  }
  if (quietStrip) {
    if (r && totalActiveQuiet) {
      quietStrip.hidden = false;
      const parts = activeWins.map((w) => quietFormatOne(w, rvTr));
      inhWins.forEach((w) => parts.push(`同号 ${w.start}–${w.end}`));
      $("rvQuietStripText").textContent = parts.join(" · ");
    } else {
      quietStrip.hidden = true;
    }
  }

  if (r && r.auth_expired) {
    al.hidden = false;
    al.classList.remove("warn");
    $("rvAlertText").textContent = "账号登录授权已过期，请扫码重新授权";
    $("rvAlertGo").innerHTML = "重新授权" + chevRightSvg(13);
    heroAlertHandler = () => callbacks.openReauthSheet(r, false);
  } else if (r && (r.problem || ncnt > 0)) {
    al.hidden = false;
    al.classList.toggle("warn", !r.problem);
    $("rvAlertText").textContent = r.problem
      ? `已熔断暂停 · ${r.problem}`
      : `有 ${ncnt} 项异常跳过提醒`;
    $("rvAlertGo").innerHTML = "去核对" + chevRightSvg(13);
    heroAlertHandler = () => callbacks.openCheckSheet(r, false);
  } else {
    al.hidden = true;
    heroAlertHandler = null;
  }

  const stEl = $("rvHeroSt");
  const stTxt = $("rvHeroStText");
  const zoneEl = $("rvHeroZone");
  const liveObj =
    isLive &&
    boardLive &&
    (!hasFreshRole ||
      boardLive.task === r.running ||
      boardLive.task_name === r.running)
      ? boardLive
      : null;
  const liveTask = !isLive
    ? ""
    : liveObj
      ? liveObj.task_name
      : r && r.running
        ? rvTr(r.running, r.running)
        : "";
  const liveStep =
    isLive &&
    data.liveStep &&
    data.liveStep.pid === pid &&
    data.liveStep.text &&
    (!hasFreshRole ||
      !data.liveStep.task ||
      data.liveStep.task === r.running ||
      (liveObj && data.liveStep.task === liveObj.task))
      ? data.liveStep
      : null;
  if (zoneEl) {
    if (liveStep) {
      zoneEl.hidden = false;
      zoneEl.className = "rv-hero-live-step";
      zoneEl.textContent = [liveStep.time, liveStep.text].filter(Boolean).join(" · ");
    } else {
      zoneEl.hidden = true;
      zoneEl.textContent = "";
    }
  }
  if (liveTask) {
    stEl.className = "rv-hero-st run";
    stTxt.textContent = "正在运行 · " + liveTask;
  } else if (r && r.auth_expired) {
    stEl.className = "rv-hero-st err";
    stTxt.textContent = "授权已过期";
  } else if (r && r.problem) {
    stEl.className = "rv-hero-st err";
    stTxt.textContent = "已触发保护暂停";
  } else if (r && r.enabled && r.quiet_until_hm) {
    stEl.className = "rv-hero-st";
    stTxt.textContent = "免打扰至 " + r.quiet_until_hm;
  } else if (r && r.enabled) {
    stEl.className = "rv-hero-st on";
    stTxt.textContent = "调度运行中";
  } else if (r) {
    stEl.className = "rv-hero-st";
    stTxt.textContent = "调度已暂停";
  } else {
    stEl.className = "rv-hero-st";
    stTxt.textContent = "读取中…";
  }

  const offlineHint = $("rvOfflineHint");
  const offlineText = $("rvOfflineText");
  if (offlineHint) {
    offlineHint.hidden = !rvPollErrText;
    if (offlineText) offlineText.textContent = rvPollErrText;
  }

  if (!rvState.summary || rvState.loadingCatalog) {
    $("rvEnabledCnt").textContent = "-/-";
    $("rvNextPlan").hidden = true;
    return;
  }
  const st = rvSummaryStats(rvState.summary);
  $("rvEnabledCnt").textContent = `${st.schedOn} / ${st.schedTotal}`;
  const np = $("rvNextPlan");
  if (st.nextTask) {
    const info = rvState.summary.tasks[st.nextTask];
    const effNext = info.effective_next_run || info.next_run;
    const due = rvFmtDue(effNext, true, rvServerNowSec());
    np.hidden = false;
    np.setAttribute("data-rv-next-task", st.nextTask);
    $("rvNextTime").textContent =
      due.cls === "due" ? "已到点" : fmtPlanTime(st.nextSec || rvServerNowSec(), rvServerNowSec());
    $("rvNextName").textContent =
      "· " + rvTr(st.nextTask, st.nextTask) + (info.effective_next_run ? " (顺延)" : "");
  } else {
    np.hidden = true;
  }
}

function rvTaskRowHtml(t, info) {
  const zh = rvTr(t, t);
  const { due, isQuietDeferred, subText, stateCls } = rvEffectiveDue(info, rvServerNowSec());
  const subAttr =
    info.has_scheduler && info.enable && !isQuietDeferred && due.sec !== null
      ? ` data-rv-due="${due.sec}" data-rv-cls-on="rv-t-sub on num" data-rv-cls-due="rv-t-sub due num"`
      : "";
  const subHtml = `<span class="rv-t-sub ${due.cls}${info.has_scheduler ? " num" : ""}"${subAttr}>${esc(subText)}</span>`;
  const qOwn = quietTaskOwnText(rvState.role, t);
  const fallbackSub = !info.summary ? getTaskSubtitle(t) : "";
  const ruleText = [info.summary || fallbackSub, qOwn ? `禁跑 ${qOwn}` : ""].filter(Boolean).join(" · ");
  const ruleHtml = ruleText ? `<span class="rv-t-rule">${esc(ruleText)}</span>` : "";
  const nowBtnHtml =
    info.has_scheduler && info.enable && due.cls !== "due"
      ? `<button type="button" class="rv-row-now" data-rv-run-now="${esc(t)}" title="将下次运行时间设为现在">立即</button>`
      : "";
  const swHtml = info.has_scheduler
    ? `<span class="switch-zone"><button type="button" class="switch" role="switch" aria-checked="${info.enable ? "true" : "false"}" aria-label="启用${esc(zh)}" data-rv-task-toggle="${esc(t)}"><span class="pill"></span></button></span>`
    : "";

  return (
    `<div class="rv-task-row ${stateCls}" data-rv-row="${esc(t)}">` +
    '<span class="rv-t-bar" aria-hidden="true"></span>' +
    `<button type="button" class="rv-task-main" data-rv-task="${esc(t)}">` +
    `<span class="rv-t-top"><span class="rv-t-name">${esc(zh)}</span></span>` +
    subHtml +
    ruleHtml +
    "</button>" +
    nowBtnHtml +
    swHtml +
    `<span class="rv-t-chev" aria-hidden="true">${chevRightSvg(15)}</span></div>`
  );
}

export function renderRvCatChips() {
  if (!rvState.summary) return;
  const menu = rvState.summary.menu || {};
  const tasks = rvState.summary.tasks || {};
  const cats = Object.keys(menu);
  let total = 0;
  let enabledAll = 0;
  cats.forEach((cat) => {
    (menu[cat] || []).forEach((t) => {
      total++;
      if (tasks[t] && tasks[t].enable) enabledAll++;
    });
  });

  let chipHtml = `<button type="button" role="tab" aria-selected="${rvState.cat === "all" ? "true" : "false"}" class="rv-cat-chip${rvState.cat === "all" ? " on" : ""}" data-rv-cat="all">全部 <span class="cnt num">${total}</span></button>`;
  cats.forEach((cat) => {
    const list = menu[cat] || [];
    let onCnt = 0;
    list.forEach((t) => {
      if (tasks[t] && tasks[t].enable) onCnt++;
    });
    const isOn = rvState.cat === cat;
    chipHtml += `<button type="button" role="tab" aria-selected="${isOn ? "true" : "false"}" class="rv-cat-chip${isOn ? " on" : ""}" data-rv-cat="${esc(cat)}">${esc(rvTr(cat, cat))}${onCnt ? ` <span class="cnt num">${onCnt}</span>` : ""}</button>`;
  });
  $("rvCats").innerHTML = chipHtml;
  $("rvEnabledCnt").textContent = `${enabledAll} / ${rvSummaryStats(rvState.summary).schedTotal}`;
}

export function rvSyncToggleInPlace(task) {
  const info = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
  if (!info) return;
  // Bug #9 fix: respect info.effective_next_run || info.next_run and quiet deferral badge!
  const { due, isQuietDeferred, subText, stateCls } = rvEffectiveDue(info, rvServerNowSec());
  const escapedTask = cssEscape(task);
  $all(`#rvList .rv-task-row[data-rv-row="${escapedTask}"]`).forEach((row) => {
    row.className = "rv-task-row " + stateCls;
    const sw = row.querySelector("[data-rv-task-toggle]");
    if (sw) {
      sw.setAttribute("aria-checked", info.enable ? "true" : "false");
      sw.classList.remove("pending");
      sw.disabled = false;
    }
    const sub = row.querySelector(".rv-t-sub");
    if (sub) {
      sub.className = `rv-t-sub ${due.cls} num`;
      sub.textContent = subText;
      if (info.enable && !isQuietDeferred && due.sec !== null) {
        sub.setAttribute("data-rv-due", String(due.sec));
        sub.setAttribute("data-rv-cls-on", "rv-t-sub on num");
        sub.setAttribute("data-rv-cls-due", "rv-t-sub due num");
      } else {
        sub.removeAttribute("data-rv-due");
      }
    }
    const nowBtn = row.querySelector("[data-rv-run-now]");
    const wantNowBtn = !!(info.has_scheduler && info.enable && due.cls !== "due");
    if (nowBtn && !wantNowBtn) nowBtn.remove();
    else if (!nowBtn && wantNowBtn) {
      const swZone = row.querySelector(".switch-zone");
      if (swZone) {
        const nb = document.createElement("button");
        nb.type = "button";
        nb.className = "rv-row-now";
        nb.setAttribute("data-rv-run-now", task);
        nb.title = "将下次运行时间设为现在";
        nb.textContent = "立即";
        row.insertBefore(nb, swZone);
      }
    }
  });
  renderRvHero();
  renderRvCatChips();
}

function renderRvCatalogSkeleton() {
  $("rvCats").innerHTML =
    '<span class="rv-cat-chip sk-shimmer rv-cat-skel-sm">&nbsp;</span>' +
    '<span class="rv-cat-chip sk-shimmer rv-cat-skel-md">&nbsp;</span>' +
    '<span class="rv-cat-chip sk-shimmer rv-cat-skel-lg">&nbsp;</span>';
  let lines = "";
  for (let i = 0; i < 5; i++) {
    lines +=
      '<div class="rv-task-row"><div class="rv-task-main rv-task-main-skel">' +
      '<span class="rv-skel-line sk-shimmer rv-skel-w45"></span>' +
      '<span class="rv-skel-line sk-shimmer rv-skel-sm"></span></div></div>';
  }
  $("rvList").innerHTML = `<div class="card rv-sec">${lines}</div>`;
}

export function renderRvCatalog(anim) {
  renderRvHeader();
  renderRvHero();
  $("rvCatalog").hidden = false;
  $("rvTask").hidden = true;
  if (anim === "back") {
    $("rvCatalog").classList.remove("rv-enter-back");
    void $("rvCatalog").offsetWidth;
    $("rvCatalog").classList.add("rv-enter-back");
  }
  if (rvState.loadingCatalog || !rvState.summary) {
    renderRvCatalogSkeleton();
    return;
  }

  const menu = rvState.summary.menu || {};
  const tasks = rvState.summary.tasks || {};
  const cats = Object.keys(menu);
  renderRvCatChips();
  $("rvOnlyEnabled").setAttribute("aria-pressed", rvState.onlyEnabled ? "true" : "false");
  $("rvSearchClr").hidden = !rvState.search;

  const q = rvState.search.trim().toLowerCase();
  let secsHtml = "";
  rvState.matchedTasks = [];

  if (rvState.cat === "all" && !q && !rvState.onlyEnabled) {
    const enabledList = [];
    cats.forEach((cat) => {
      (menu[cat] || []).forEach((t) => {
        const info = tasks[t];
        if (info && info.has_scheduler && info.enable) {
          enabledList.push({
            t,
            info,
            sec: parseShanghaiSec(info.effective_next_run || info.next_run) || 1e15,
          });
        }
      });
    });
    enabledList.sort((a, b) => a.sec - b.sec);
    if (enabledList.length) {
      enabledList.forEach((x) => rvState.matchedTasks.push(x.t));
      secsHtml +=
        '<section class="rv-sec" data-rv-pinned="1">' +
        `<div class="rv-sec-hd"><span>已启用 · 按计划排序</span><span class="cnt num">${enabledList.length}</span></div>` +
        `<div class="card">${enabledList.map((x) => rvTaskRowHtml(x.t, x.info, "")).join("")}</div>` +
        "</section>";
    }

    const { coreQuick, moreCategories, moreCount } = partitionCatalogAllView(menu, tasks);
    if (coreQuick.length) {
      coreQuick.forEach((t) => rvState.matchedTasks.push(t));
      secsHtml +=
        '<section class="rv-sec" data-rv-core="1">' +
        `<div class="rv-sec-hd"><span>常用推荐 · 一键启用</span><span class="cnt num">${coreQuick.length}</span></div>` +
        `<div class="card">${coreQuick.map((t) => rvTaskRowHtml(t, tasks[t] || {}, "")).join("")}</div>` +
        "</section>";
    }

    if (moreCount > 0) {
      const openMore = !!rvState.moreCatsOpen;
      let moreInner = "";
      moreCategories.forEach(({ cat, items }) => {
        items.forEach((t) => rvState.matchedTasks.push(t));
        const rowsHtml = items.map((t) => rvTaskRowHtml(t, tasks[t] || {}, "")).join("");
        moreInner +=
          '<section class="rv-sec">' +
          `<div class="rv-sec-hd"><span>${esc(rvTr(cat, cat))}</span><span class="cnt num">${items.length}</span></div>` +
          `<div class="card">${rowsHtml}</div></section>`;
      });
      secsHtml +=
        '<div class="rv-more-cats">' +
        `<button type="button" class="rv-more-cats-btn" id="rvMoreCatsTog" aria-expanded="${openMore ? "true" : "false"}">` +
        `<span>${openMore ? `收起其余 ${moreCount} 项副本与历史任务` : `展开其余 ${moreCount} 项副本与历史任务`}</span>` +
        `<span class="rv-more-cats-ico" aria-hidden="true">${openMore ? chevUpSvg(14) : chevDownSvg(14)}</span>` +
        "</button>" +
        `<div class="acc-wrap${openMore ? " open" : ""}" id="rvMoreCatsBody"><div class="acc-in">${moreInner}</div></div>` +
        "</div>";
    }
  } else {
    cats.forEach((cat) => {
      if (rvState.cat !== "all" && rvState.cat !== cat) return;
      const items = (menu[cat] || []).filter((t) => {
        const info = tasks[t] || {};
        if (rvState.onlyEnabled && !(info.has_scheduler && info.enable)) return false;
        if (q) {
          const zh = rvTr(t, "").toLowerCase();
          const sub = getTaskSubtitle(t).toLowerCase();
          if (zh.indexOf(q) < 0 && t.toLowerCase().indexOf(q) < 0 && sub.indexOf(q) < 0) return false;
        }
        return true;
      });
      if (!items.length) return;
      items.forEach((t) => rvState.matchedTasks.push(t));
      const rowsHtml = items.map((t) => rvTaskRowHtml(t, tasks[t] || {}, q)).join("");
      secsHtml +=
        '<section class="rv-sec">' +
        `<div class="rv-sec-hd"><span>${esc(rvTr(cat, cat))}</span><span class="cnt num">${items.length}</span></div>` +
        `<div class="card">${rowsHtml}</div></section>`;
    });
  }

  if (!secsHtml) {
    secsHtml = `<div class="card rv-empty">${
      rvState.onlyEnabled || q ? "没有匹配的任务，试试清空搜索或关闭筛选" : "暂无可配置任务"
    }</div>`;
  }
  $("rvList").innerHTML = secsHtml;
}

export async function openRoleView(pid, opts = {}) {
  const seq = ++rvState.openSeq;
  closeRvRoleMenu();
  stopBoardPolling();
  stopRvPolling();
  rvConsecutiveFailures = 0;
  rvPollErrText = "";
  $("picker").hidden = true;
  $("roleview").hidden = false;
  showErr("");

  const savedScrollY = opts.preserveScroll ? window.scrollY || 0 : 0;
  if (!opts.preserveScroll) window.scrollTo(0, 0);

  rvState.pid = pid;
  const knownRole = roleById(pid);
  rvState.role = knownRole || (rvState.role && rvState.role.id === pid ? rvState.role : null);
  rvState.task = opts.task || null;
  rvState.taskArgs = null;
  rvState.schedOpen = false;
  if (!opts.preserveScroll) rvState.catalogScrollY = 0;
  rvState.loadingCatalog = !rvState.summary || rvState.summaryPid !== pid;
  if (rvState.summaryPid !== pid) {
    rvState.summary = null;
    rvState.cat = "all";
    rvState.onlyEnabled = false;
    rvState.search = "";
    rvState.moreCatsOpen = false;
  }
  if (opts.push) {
    const step = planHistoryStep({
      inPortal: isInPortal(),
      historyDepth: rvState.historyDepth,
      action: "push",
    });
    rvState.historyDepth = step.nextDepth;
    if (step.op === "push") {
      const url =
        `?role=${encodeURIComponent(pid)}` +
        (rvState.task ? `&task=${encodeURIComponent(rvState.task)}` : "");
      history.pushState({ pid, task: rvState.task, depth: step.nextDepth }, "", url);
    }
  }

  if (rvState.task) {
    const cached = rvState.argsCache[`${pid}:${rvState.task}`];
    rvState.taskArgs = cached || null;
    rvState.loadingTask = !cached;
    callbacks.renderRvTask();
  } else if (!opts.preserveScroll || !rvState.summary) {
    renderRvCatalog();
  }
  ensureRoleCatalog();

  try {
    const [info, summary] = await Promise.all([
      api.fetchJSON(`/rp/${encodeURIComponent(pid)}/info`),
      api.fetchJSON(`/rp/${encodeURIComponent(pid)}/tasks_summary`),
      loadI18n(pid),
    ]);
    if (seq !== rvState.openSeq || rvState.pid !== pid) return false;
    rvConsecutiveFailures = 0;
    rvPollErrText = "";
    rvState.role = info;
    rvState.summary = summary;
    rvState.summaryPid = pid;
    rvState.summaryFetchedAt = Date.now();
    rvState.loadingCatalog = false;
    rvLastSummarySig = JSON.stringify((summary && summary.tasks) || {});
    $("rvSearch").value = rvState.search;
    if (rvState.task) {
      await callbacks.openTaskDetail(rvState.task, {
        skipPush: true,
        silent: !!rvState.taskArgs,
      });
    } else {
      renderRvCatalog();
      if (opts.preserveScroll) {
        requestAnimationFrame(() => window.scrollTo(0, savedScrollY));
      }
    }
    scheduleRvPolling(RV_POLL_BASE_MS);
    return true;
  } catch (e) {
    if (seq !== rvState.openSeq) return false;
    rvState.loadingCatalog = false;
    rvState.loadingTask = false;
    if (!e || !e.isAuthExpired) {
      rvConsecutiveFailures += 1;
      const nextMs = computeBackoffMs(rvConsecutiveFailures, RV_POLL_BASE_MS, RV_POLL_MAX_MS);
      rvPollErrText = `同步连接中断，${Math.round(nextMs / 1000)}s 后重试`;
      renderRvHero();
      toast("加载失败：" + ((e && e.message) || "请稍后重试"));
    }
    if (!rvState.summary) {
      $("rvList").innerHTML = `<div class="card rv-empty">${esc((e && e.message) || "加载失败，请点击刷新重试")}</div>`;
    }
    scheduleRvPolling(computeBackoffMs(rvConsecutiveFailures, RV_POLL_BASE_MS, RV_POLL_MAX_MS));
    return false;
  }
}

export async function closeRoleView(opts = {}) {
  if (!opts.force && rvState.task && !(await callbacks.confirmLeaveDirtyTask())) return false;
  stopRvPolling();
  rvConsecutiveFailures = 0;
  rvPollErrText = "";
  if (!opts.skipPush) {
    const step = planHistoryStep({
      inPortal: isInPortal(),
      historyDepth: rvState.historyDepth,
      action: "back",
    });
    if (step.op === "back") {
      history.back();
      return true;
    }
    rvState.historyDepth = step.nextDepth;
    if (step.op === "replace") {
      history.replaceState({ pid: null, task: null, depth: 0 }, "", location.pathname);
    }
  }
  closeRvRoleMenu();
  // Bug #4 fix: always clear rvState.role when closing roleview!
  rvState.pid = null;
  rvState.role = null;
  rvState.task = null;
  rvState.taskArgs = null;
  $("roleview").hidden = true;
  $("picker").hidden = false;
  document.title = "运维工作台 · 阴阳师";
  $all("#rolesCard .role.opening").forEach((c) => {
    c.classList.remove("opening");
    const ch = c.querySelector(".role-chev");
    if (ch) ch.innerHTML = chevRightSvg(15);
  });
  window.scrollTo(0, 0);
  if (!rvState.pickerBooted) {
    await callbacks.initPicker();
  } else {
    requestAnimationFrame(() => {
      syncTabInk();
      syncPaneHeight(false);
    });
    refreshAll(false).catch(() => {});
  }
  return true;
}

export function closeRvMoreMenu(restoreFocus = false) {
  const m = $("rvMoreMenu");
  const b = $("rvMoreBtn");
  if (!m || !b) return;
  const wasOpen = m.classList.contains("show");
  m.classList.remove("show");
  b.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) b.focus();
}

export function initRoleCatalog() {
  $("rvAlertGo").addEventListener("click", () => {
    if (typeof heroAlertHandler === "function") heroAlertHandler();
  });
  $("rvQuietBtn").addEventListener("click", () => {
    closeRvMoreMenu();
    if (typeof heroQuietHandler === "function") heroQuietHandler();
  });
  const rvMoreBtn = $("rvMoreBtn");
  const rvMoreMenu = $("rvMoreMenu");
  if (rvMoreBtn && rvMoreMenu) {
    rvMoreBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !rvMoreMenu.classList.contains("show");
      rvMoreMenu.classList.toggle("show", willOpen);
      rvMoreBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
  }
  const rvNotifyBtn = $("rvNotifyBtn");
  if (rvNotifyBtn) {
    rvNotifyBtn.addEventListener("click", () => {
      closeRvMoreMenu();
      if (rvState.pid) callbacks.openNotifySheet(rvState.pid);
    });
  }
  $("rvQuietStrip").addEventListener("click", () => {
    if (typeof heroQuietHandler === "function") heroQuietHandler();
  });
  const urgentReauth = $("rvReauthUrgent");
  if (urgentReauth) {
    urgentReauth.addEventListener("click", () => {
      closeRvMoreMenu();
      if (typeof heroReauthHandler === "function") heroReauthHandler();
    });
  }
  $("rvReauthBtn").addEventListener("click", () => {
    closeRvMoreMenu();
    if (typeof heroReauthHandler === "function") heroReauthHandler();
  });

  $("rvBack").addEventListener("click", () => {
    if (rvState.task) callbacks.closeTaskDetail();
    else closeRoleView();
  });

  const roleMenuBtn = $("rvRoleMenuBtn");
  const roleMenu = $("rvRoleMenu");
  roleMenuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const roles = rvRoleMenuRoles();
    if (roles.length < 2) return;
    const willShow = !roleMenu.classList.contains("show");
    roleMenu.classList.toggle("show", willShow);
    roleMenuBtn.classList.toggle("open", willShow);
    roleMenuBtn.setAttribute("aria-expanded", willShow ? "true" : "false");
    if (willShow) {
      const active = roleMenu.querySelector("button.on") || roleMenu.querySelector("button");
      if (active) active.focus();
    }
  });

  // WAI-ARIA dropdown keyboard navigation for role switcher
  roleMenu.addEventListener("keydown", (e) => {
    const items = $all("button", roleMenu);
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(idx + 1 + items.length) % items.length].focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(idx - 1 + items.length) % items.length].focus();
    } else if (e.key === "Home") {
      e.preventDefault();
      items[0].focus();
    } else if (e.key === "End") {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeRvRoleMenu(true);
    }
  });

  roleMenu.addEventListener("click", async (e) => {
    const item = e.target.closest("[data-rv-switch-role]");
    if (!item) return;
    const newPid = item.getAttribute("data-rv-switch-role");
    closeRvRoleMenu();
    if (newPid && newPid !== rvState.pid) {
      if (rvState.task && !(await callbacks.confirmLeaveDirtyTask())) return;
      openRoleView(newPid, { push: true, task: rvState.task });
    }
  });

  onPageActivityChange((active) => {
    const rvEl = $("roleview");
    if (!active) {
      stopRvPolling();
    } else if (!state.authExpired && rvState.pid && rvEl && !rvEl.hidden) {
      pollRoleViewLive();
    }
  });

  const offlineRetry = $("rvOfflineRetry");
  if (offlineRetry) {
    offlineRetry.addEventListener("click", () => {
      if (!rvState.pid) return;
      rvConsecutiveFailures = 0;
      rvPollErrText = "";
      renderRvHero();
      if (!rvState.summary) {
        openRoleView(rvState.pid, { push: false, preserveScroll: true });
      } else {
        pollRoleViewLive();
      }
    });
  }

  $("rvRoleSwitch").addEventListener("click", () => {
    if (rvState.pid) callbacks.toggleSchedule(rvState.pid);
  });

  $("rvLogBtn").addEventListener("click", () => {
    if (rvState.pid) callbacks.openLogSheet(rvState.pid);
  });

  $("rvNextPlan").addEventListener("click", () => {
    const t = $("rvNextPlan").getAttribute("data-rv-next-task");
    if (t) callbacks.openTaskDetail(t);
  });

  $("rvRefreshBtn").addEventListener("click", () => {
    if (!rvState.pid) return;
    const b = $("rvRefreshBtn");
    b.classList.add("spinning");
    b.disabled = true;
    // Bug #13 fix: preserve scroll position on manual refresh, only toast on actual success
    openRoleView(rvState.pid, { push: false, preserveScroll: true })
      .then((ok) => {
        if (ok) toast("已同步任务状态");
      })
      .finally(() => {
        b.classList.remove("spinning");
        b.disabled = false;
      });
  });

  // Bug #13 fix: debounce #rvSearch by 120ms
  $("rvSearch").addEventListener("input", (e) => {
    rvState.search = e.target.value || "";
    $("rvSearchClr").hidden = !rvState.search;
    clearTimeout(searchDebounceTimer);
    searchDebounceTimer = setTimeout(() => {
      renderRvCatalog();
    }, 120);
  });

  $("rvSearch").addEventListener("keydown", (e) => {
    if (
      e.key === "Enter" &&
      Array.isArray(rvState.matchedTasks) &&
      rvState.matchedTasks.length === 1
    ) {
      e.preventDefault();
      clearTimeout(searchDebounceTimer);
      callbacks.openTaskDetail(rvState.matchedTasks[0]);
    }
  });

  $("rvSearchClr").addEventListener("click", () => {
    clearTimeout(searchDebounceTimer);
    rvState.search = "";
    $("rvSearch").value = "";
    renderRvCatalog();
    $("rvSearch").focus();
  });

  $("rvOnlyEnabled").addEventListener("click", () => {
    rvState.onlyEnabled = !rvState.onlyEnabled;
    renderRvCatalog();
  });

  $("rvCats").addEventListener("click", (e) => {
    const b = e.target.closest("[data-rv-cat]");
    if (!b) return;
    rvState.cat = b.getAttribute("data-rv-cat");
    renderRvCatalog();
    const activeChip = document.querySelector(
      `#rvCats .rv-cat-chip[data-rv-cat="${cssEscape(rvState.cat)}"]`,
    );
    if (activeChip && activeChip.scrollIntoView) {
      try {
        activeChip.scrollIntoView({ inline: "center", block: "nearest", behavior: "smooth" });
      } catch (_) {}
    }
  });

  // WAI-ARIA ArrowLeft/ArrowRight on #rvCats tablist
  $("rvCats").addEventListener("keydown", (e) => {
    const chips = $all('[role="tab"]', $("rvCats"));
    if (!chips.length) return;
    const idx = chips.indexOf(document.activeElement);
    if (idx < 0) return;
    let next = -1;
    if (e.key === "ArrowRight") next = (idx + 1) % chips.length;
    else if (e.key === "ArrowLeft") next = (idx - 1 + chips.length) % chips.length;
    if (next >= 0) {
      e.preventDefault();
      const targetCat = chips[next].getAttribute("data-rv-cat");
      rvState.cat = targetCat;
      renderRvCatalog();
      const fresh = document.querySelector(
        `#rvCats .rv-cat-chip[data-rv-cat="${cssEscape(targetCat)}"]`,
      );
      if (fresh) fresh.focus();
    }
  });

  $("rvList").addEventListener("click", async (e) => {
    const moreBtn = e.target.closest("#rvMoreCatsTog");
    if (moreBtn) {
      rvState.moreCatsOpen = !rvState.moreCatsOpen;
      moreBtn.setAttribute("aria-expanded", rvState.moreCatsOpen ? "true" : "false");
      const bodyEl = $("rvMoreCatsBody");
      if (bodyEl) bodyEl.classList.toggle("open", rvState.moreCatsOpen);
      const lbl = moreBtn.querySelector("span");
      const ico = moreBtn.querySelector(".rv-more-cats-ico");
      if (lbl) {
        lbl.textContent = rvState.moreCatsOpen
          ? lbl.textContent.replace(/^展开/, "收起")
          : lbl.textContent.replace(/^收起/, "展开");
      }
      if (ico) ico.innerHTML = rvState.moreCatsOpen ? chevUpSvg(14) : chevDownSvg(14);
      return;
    }

    const nowBtn = e.target.closest("[data-rv-run-now]");
    if (nowBtn) {
      e.stopPropagation();
      if (nowBtn.disabled || !rvState.pid) return;
      const nowTask = nowBtn.getAttribute("data-rv-run-now");
      const taskName = rvTr(nowTask, nowTask);
      const ok = await confirmDialog({
        title: `立即运行「${taskName}」？`,
        message: "确认后将把该任务排入当前就绪队列。",
        detail: "将把该任务下次运行时间设为现在并排入就绪队列",
        confirmText: "立即运行",
        cancelText: "取消",
        tone: "primary",
      });
      if (!ok || !rvState.pid) return;
      const nowInfo =
        rvState.summary && rvState.summary.tasks && rvState.summary.tasks[nowTask];
      if (!nowInfo) return;
      const prevNext = nowInfo.next_run;
      const prevEff = nowInfo.effective_next_run;
      const prevQLbl = nowInfo.quiet_label;
      const nowStr = shanghaiNow();
      nowBtn.disabled = true;
      nowInfo.next_run = nowStr;
      // Bug #9 fix: clear stale effective_next_run on Run Now!
      nowInfo.effective_next_run = null;
      nowInfo.quiet_label = "";
      rvFieldCache(nowTask, "scheduler", "next_run", nowStr);
      api
        .saveTaskArg(rvState.pid, nowTask, "scheduler", "next_run", "date_time", nowStr)
        .then(() => {
          renderRvCatalog();
          toast(`已将「${taskName}」排入当前就绪队列`);
        })
        .catch((err) => {
          nowInfo.next_run = prevNext;
          nowInfo.effective_next_run = prevEff;
          nowInfo.quiet_label = prevQLbl;
          rvFieldCache(nowTask, "scheduler", "next_run", prevNext);
          nowBtn.disabled = false;
          rvSyncToggleInPlace(nowTask);
          toast("设置失败：" + ((err && err.message) || "请稍后重试"));
        });
      return;
    }

    const sw = e.target.closest("[data-rv-task-toggle]");
    if (sw) {
      e.stopPropagation();
      if (sw.disabled || !rvState.pid) return;
      const task = sw.getAttribute("data-rv-task-toggle");
      const info = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
      if (!info) return;
      const prev = !!info.enable;
      const want = !prev;
      info.enable = want;
      rvFieldCache(task, "scheduler", "enable", want);
      sw.setAttribute("aria-checked", want ? "true" : "false");
      sw.classList.add("pending");
      sw.disabled = true;
      rvSyncToggleInPlace(task);
      api
        .saveTaskArg(rvState.pid, task, "scheduler", "enable", "boolean", want)
        .then(() => {
          toast(`${want ? "已启用「" : "已停用「"}${rvTr(task, task)}」`);
        })
        .catch((err) => {
          info.enable = prev;
          rvFieldCache(task, "scheduler", "enable", prev);
          toast("切换失败：" + ((err && err.message) || "请稍后重试"));
        })
        .finally(() => {
          rvSyncToggleInPlace(task);
        });
      return;
    }

    const row = e.target.closest("[data-rv-task]");
    if (row) callbacks.openTaskDetail(row.getAttribute("data-rv-task"));
  });
}
