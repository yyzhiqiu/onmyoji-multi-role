import { esc, fmtCountdown, fmtElapsed, fmtPlanTime, hm } from "../core/format.js";
import {
  alertRoles,
  isBoardFresh,
  nextItem,
  nextUrgency,
  restrictedCount,
} from "../core/selectors.js";
import {
  boardRoleInfo,
  boardRoleName,
  data,
  liveElapsedSec,
  serverNowSec,
  state,
} from "../state/store.js";
import { $, setHtml } from "../ui/dom.js";
import { chevRightSvg, uiIconSvg } from "../ui/icons.js";
import {
  buildIdleHeroHtml,
  renderProgressPanel,
  renderSideFeed,
} from "./overview-widgets.js";

let fitMidTimer = 0;
let alertActionHandler = null;

const callbacks = {
  syncTabInk: () => {},
  openCheckSheet: () => {},
  openReauthSheet: () => {},
};

export function configureCtrlCard(opts) {
  Object.assign(callbacks, opts);
}

export function renderHeartbeat() {
  const hb = $("hbDot");
  if (!hb) return;
  let cls = "hb-dot";
  let tip = "正在连接调度器";
  if (data.lastBoard) {
    if (isBoardFresh(data.lastBoard, serverNowSec(), data.boardErrText)) {
      cls += " live";
      tip = "实时连接正常 · 25s 内已同步";
    } else {
      cls += " stale";
      tip = "状态待同步 · 下拉或点击刷新";
    }
  }
  hb.className = cls;
  hb.title = tip;
  const syncLabel = $("syncLabel");
  if (syncLabel) {
    const boardAt = data.lastBoard && data.lastBoard.at;
    syncLabel.textContent = hb.classList.contains("live")
      ? "已同步 " + hm(boardAt)
      : data.boardErrText
        ? "连接中断"
        : data.lastBoard
          ? "待同步"
          : "连接中";
    if (syncLabel.parentElement) {
      syncLabel.parentElement.title = tip;
      syncLabel.parentElement.classList.toggle(
        "stale",
        !!data.boardErrText || hb.classList.contains("stale"),
      );
    }
  }
}

export function renderTabIndicators() {
  const d = data.lastBoard;
  const qCount =
    (d && Array.isArray(d.ready) ? d.ready.length : 0) + (d && d.live ? 1 : 0);
  const qb = $("queueTabBadge");
  if (qb) {
    qb.hidden = qCount <= 0;
    if (qCount > 0) qb.textContent = String(qCount);
  }
  const hasAlert =
    alertRoles(data.lastRoles).length > 0 ||
    !!(d && Array.isArray(d.logs) && d.logs[0] && d.logs[0].level === "异常");
  const ad = $("actTabDot");
  if (ad) ad.hidden = !hasAlert;
  callbacks.syncTabInk();
}

export function renderMini() {
  const m = $("miniStatus");
  if (!m) return;
  const d = data.lastBoard;
  if (d && d.live && boardRoleInfo(d, d.live.pid)) {
    const name = boardRoleName(d, d.live.pid, false);
    const ls = data.liveStep && data.liveStep.pid === d.live.pid && data.liveStep.text ? data.liveStep : null;
    const shortStep = ls
      ? ls.battleRound
        ? `第${ls.battleRound}场`
        : ls.text.length > 10
          ? `${ls.text.slice(0, 10)}…`
          : ls.text
      : "";
    const stepTag = shortStep ? ` · ${shortStep}` : "";
    m.innerHTML =
      `<span class="dot green"></span><span class="ms-txt">${esc(`${name} · ${d.live.task_name}${stepTag} · `)}` +
      `<span class="num miniElapsed">${fmtElapsed(liveElapsedSec())}</span></span>`;
    return;
  }
  if (d && d.service) {
    m.innerHTML = `<span class="dot gray"></span><span class="ms-txt">${esc(d.service.reason || "全局等待")} · 至 ${hm(d.service.until)}</span>`;
    return;
  }
  const nx = nextItem(d);
  if (nx) {
    m.innerHTML = `<span class="dot gray"></span><span class="ms-txt">空闲 · 下一项 <span class="num">${hm(nx.due)}</span> ${esc(boardRoleName(d, nx.pid, false))}</span>`;
  } else {
    m.innerHTML = `<span class="dot gray"></span><span class="ms-txt">${d ? "空闲 · 暂无待执行计划" : "加载中…"}</span>`;
  }
}

export function fitMid() {
  const inner = $("ctrlMidIn");
  const mid = $("ctrlMid");
  if (!inner || !mid) return;
  const apply = () => {
    const h = Math.ceil(inner.getBoundingClientRect().height);
    if (h > 0) {
      mid.style.height = h + "px";
      clearTimeout(fitMidTimer);
      fitMidTimer = setTimeout(() => {
        mid.style.height = "auto";
      }, 260);
    }
  };
  apply();
  requestAnimationFrame(apply);
}

export function renderStats() {
  const d = data.lastBoard;
  if (!d && !data.catalogLoaded) {
    let skHtml = "";
    for (let i = 0; i < 4; i++) {
      skHtml +=
        '<div class="stat"><div class="stat-sk"><i class="sk-shimmer"></i><i class="sk-shimmer"></i></div></div>';
    }
    setHtml("ctrlStats", $("ctrlStats"), skHtml);
    return;
  }
  const running = d && d.live ? 1 : 0;
  const dueCnt = d && Array.isArray(d.ready) ? d.ready.length : null;
  const resCnt = restrictedCount(data.lastRoles, d);
  const onCnt = data.lastRoles.filter((r) => !!r.enabled).length;
  const totalCnt = data.lastRoles.length;
  const cells = [
    { k: "run", v: d ? String(running) : "–", l: "运行中", cls: running ? "run-on" : "" },
    { k: "due", v: dueCnt == null ? "–" : String(dueCnt), l: "待执行", cls: dueCnt && dueCnt > 0 ? "due-on" : "" },
    { k: "res", v: String(resCnt), l: "受限", cls: resCnt > 0 ? "warn" : "" },
    { k: "role", v: data.catalogLoaded ? `${onCnt}<small>/${totalCnt}</small>` : "–", l: "已开启", cls: "" },
  ];
  const statIcons = { run: "run", due: "clock", res: "alert", role: "roles" };
  const sHtml = cells
    .map((c) => {
      const cls =
        "stat" +
        (c.cls ? " " + c.cls : "") +
        (state.statActive === c.k || (c.k === "res" && state.filterRestricted) ? " active" : "");
      return `<button type="button" class="${cls}" data-stat="${c.k}"><span class="v num">${c.v}</span><span class="l">${uiIconSvg(statIcons[c.k], 16)}${c.l}</span></button>`;
    })
    .join("");
  setHtml("ctrlStats", $("ctrlStats"), sHtml);
}

function phaseStepperHtml(phase) {
  const p = String(phase || "准备");
  let activeIdx = 0;
  if (p === "切号" || p === "核对身份") activeIdx = 1;
  else if (p === "执行任务" || p === "收尾" || p === "等待复查") activeIdx = 2;
  const labels = ["准备", "切号", "执行任务"];
  return (
    '<div class="phase-stepper" aria-label="执行阶段">' +
    labels
      .map((lbl, i) => {
        const cls = "ps-step" + (i < activeIdx ? " done" : i === activeIdx ? " active" : "");
        const dot = i === activeIdx ? '<span class="ps-dot" aria-hidden="true"></span>' : "";
        return (
          (i > 0 ? '<span class="ps-sep" aria-hidden="true">›</span>' : "") +
          `<span class="${cls}">${dot}${lbl}</span>`
        );
      })
      .join("") +
    "</div>"
  );
}

export function renderCtrlCard() {
  renderHeartbeat();
  renderProgressPanel();
  renderTabIndicators();
  renderSideFeed();

  const bad = alertRoles(data.lastRoles);
  const alertEl = $("ctrlAlert");
  if (bad.length) {
    const first = bad[0];
    const isAuth = !!first.auth_expired;
    const hard = isAuth || !!first.problem;
    alertEl.hidden = false;
    alertEl.className = "ctrl-alert" + (hard ? "" : " warn");
    const firstTask = (first.notices && first.notices[0] && first.notices[0].task_name) || "";
    if (isAuth) {
      $("ctrlAlertText").textContent =
        bad.length === 1
          ? `${first.name} 的授权已过期`
          : `${bad.length} 个角色待处理 · ${first.name} 授权过期`;
      $("ctrlAlertGo").innerHTML = "去授权" + chevRightSvg(13);
      alertActionHandler = () => callbacks.openReauthSheet(first, true);
    } else {
      $("ctrlAlertText").textContent = hard
        ? `${bad.length} 个角色待核对 · ${first.name}${firstTask ? " · " + firstTask : " · 已熔断"}`
        : `${bad.length} 个角色待核对 · ${first.name}${firstTask ? " · " + firstTask + " 已跳过" : ""}`;
      $("ctrlAlertGo").innerHTML = "去核对" + chevRightSvg(13);
      alertActionHandler = () => callbacks.openCheckSheet(first, false);
    }
  } else {
    alertEl.hidden = true;
    alertActionHandler = null;
  }

  const d = data.lastBoard;
  const nowSec = serverNowSec();
  const isLive = !!(d && d.live && boardRoleInfo(d, d.live.pid));
  $("ctrlCard").classList.toggle("is-live", isLive);

  const midIn = $("ctrlMidIn");
  let mHtml = "";
  if (!d) {
    mHtml = '<div class="skel"><i class="sk-shimmer"></i><i class="sk-shimmer"></i></div>';
  } else if (isLive) {
    const info = boardRoleInfo(d, d.live.pid);
    const nx = nextItem(d);
    const urg = nextUrgency(d, nx, nowSec);
    const urgMark =
      urg === "due"
        ? '<span class="due-badge">已到点</span>'
        : urg === "soon"
          ? '<span class="amber-dot" aria-hidden="true"></span>'
          : "";
    const cd = nx && urg !== "due" ? fmtCountdown(nx.due, nowSec) : "";
    const cdHtml = cd ? `<span class="rel-cd num" data-cd-due="${nx.due}">${cd}</span>` : "";
    const nextHtml = nx
      ? `<button type="button" class="live-next" id="nextBar" data-next-due="${urg === "due" ? "1" : "0"}">${urgMark}<span>下一项</span><span class="num">${esc(fmtPlanTime(nx.due, nowSec))}</span><span class="live-title">${esc(boardRoleName(d, nx.pid, false))} · ${esc(nx.task_name)}</span>${cdHtml}${uiIconSvg("next", 14)}</button>`
      : "";
    const liveStep =
      data.liveStep &&
      data.liveStep.pid === d.live.pid &&
      data.liveStep.task === d.live.task &&
      data.liveStep.text
        ? data.liveStep
        : null;
    const subParts = liveStep
      ? [liveStep.time, liveStep.text].filter(Boolean).join(" · ")
      : [info.zone, d.live.detail].filter(Boolean).join(" · ");
    const subTitle = liveStep
      ? [info.zone, liveStep.time, liveStep.text].filter(Boolean).join(" · ")
      : subParts;
    const subToneCls =
      liveStep && (liveStep.tone === "ok" || liveStep.tone === "warn" || liveStep.tone === "err")
        ? ` tone-${liveStep.tone}`
        : "";
    mHtml =
      `<button type="button" class="hero track-run" id="trackRun">` +
      `<span class="hero-kicker"><span class="hero-state">正在执行</span><span class="kicker-divider"></span>已用 <span class="elapsed num">${fmtElapsed(liveElapsedSec())}</span></span>` +
      `<span class="hero-title"><strong>${esc(d.live.task_name)}</strong><span class="hero-who">${esc(info.name)}</span></span>` +
      phaseStepperHtml(d.live.phase) +
      (subParts
        ? `<span class="hero-sub${subToneCls}" title="${esc(subTitle)}">${uiIconSvg("run", 15)}<span>${esc(subParts)}</span>${uiIconSvg("next", 14)}</span>`
        : "") +
      `</button>${nextHtml}`;
  } else {
    mHtml = buildIdleHeroHtml(d, nowSec);
  }

  if (setHtml("ctrlMid", midIn, mHtml)) fitMid();
  renderStats();

  const ps = $("previewState");
  if (ps) ps.classList.toggle("run", isLive);
  const pst = $("previewStateText");
  if (pst) pst.textContent = isLive ? "执行中" : "空闲";
  renderMini();
}

export function initCtrlCard() {
  const goBtn = $("ctrlAlertGo");
  if (goBtn) {
    goBtn.addEventListener("click", () => {
      if (typeof alertActionHandler === "function") alertActionHandler();
    });
  }
}
