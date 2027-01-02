import { esc, fmtCountdown, fmtElapsed, fmtOverdue, fmtPlanTime, hm } from "../core/format.js";
import { isBoardFresh } from "../core/selectors.js";
import {
  boardRoleInfo,
  boardRoleName,
  data,
  liveElapsedSec,
  serverNowSec,
  state,
} from "../state/store.js";
import { $, setHtml } from "../ui/dom.js";
import { chevDownSvg, chevRightSvg, chevUpSvg, logIconSvg, refreshSvg } from "../ui/icons.js";

function groupHTML(name, title, count, inner) {
  return `<div class="q-group" data-group="${name}"><div class="q-gt">${title} <span class="n num">(${count})</span></div><div class="card q-card">${inner}</div></div>`;
}

function queueRowHTML(opts) {
  const taskAttr = opts.task ? ` data-q-open-task="${esc(opts.task)}"` : "";
  const logBtn = opts.showLogBtn
    ? `<button type="button" class="q-log-btn" data-q-log="${esc(opts.pid)}" title="查看角色日志" aria-label="查看角色日志">${logIconSvg(14)}</button>`
    : "";
  return (
    `<div class="q-row${opts.running ? " running" : ""}">` +
    `<button type="button" class="q-row-main" data-q-open-pid="${esc(opts.pid)}"${taskAttr}>` +
    `<span class="q-time num${opts.timeCls ? " " + opts.timeCls : ""}">${esc(opts.time)}</span>` +
    `<span class="q-body"><div class="q-main"><span class="q-main-txt">${esc(opts.title)}</span>${opts.badgesHtml || ""}</div>` +
    (opts.subHtml
      ? `<div class="q-sub${opts.subCls ? " " + opts.subCls : ""}">${opts.subHtml}</div>`
      : "") +
    "</span></button>" +
    '<div class="q-acts">' +
    logBtn +
    `<span class="q-arr" aria-hidden="true">${chevRightSvg(14)}</span>` +
    "</div></div>"
  );
}

export function renderQueue() {
  const pane = $("paneQueue");
  const d = data.lastBoard;
  if (!pane) return;
  if (!d) {
    setHtml(
      "queue",
      pane,
      '<div class="card q-card"><div class="skel"><i class="sk-shimmer"></i><i class="sk-shimmer"></i></div></div>',
    );
    return;
  }

  const nowSec = serverNowSec();
  const fresh = isBoardFresh(d, nowSec, data.boardErrText);
  const stale = !d.at || nowSec - d.at > 25;
  const metaTxt = data.boardErrText || (d.at ? hm(d.at) + " 更新" : "等待调度器状态");
  let out =
    `<div class="q-meta"><span class="q-meta-l"><span class="hb-dot${fresh ? " live" : " stale"}"></span><span class="num">${esc(metaTxt)}</span></span>` +
    `<button type="button" class="q-ref-btn${data.queueRefreshing ? " spinning" : ""}" id="btnQueueRefresh"${data.queueRefreshing ? " disabled" : ""}>${refreshSvg()}刷新</button></div>`;

  const qPids = Object.create(null);
  const qOrder = [];
  const addQPid = (pid) => {
    if (pid && !qPids[pid] && boardRoleInfo(d, pid)) {
      qPids[pid] = true;
      qOrder.push(pid);
    }
  };
  if (d.live) addQPid(d.live.pid);
  (d.ready || []).forEach((t) => addQPid(t.pid));
  (d.blocked || []).forEach((b) => addQPid(b.pid));
  (d.quiet || []).forEach((q) => addQPid(q.pid));
  (d.waiting || []).forEach((t) => addQPid(t.pid));
  (d.idle || []).forEach(addQPid);
  if (state.queueRole !== "all" && !qPids[state.queueRole]) state.queueRole = "all";

  if (qOrder.length > 1) {
    let chips = `<button type="button" class="q-chip${state.queueRole === "all" ? " on" : ""}" data-q-role="all" aria-label="全部角色"><span>全部<span class="q-extra">角色</span></span></button>`;
    qOrder.forEach((pid) => {
      chips += `<button type="button" class="q-chip${state.queueRole === pid ? " on" : ""}" data-q-role="${esc(pid)}"><span>${esc(boardRoleName(d, pid, false))}</span></button>`;
    });
    out += `<div class="q-roles-bar" role="group" aria-label="按角色筛选队列">${chips}</div>`;
  }

  const qf = state.queueRole;
  let hasAny = false;

  if ((d.live && (qf === "all" || d.live.pid === qf)) || d.service || stale) {
    hasAny = true;
    if (d.live && (qf === "all" || d.live.pid === qf)) {
      const ls =
        data.liveStep &&
        data.liveStep.pid === d.live.pid &&
        data.liveStep.task === d.live.task &&
        data.liveStep.text
          ? data.liveStep
          : null;
      const step = ls
        ? [ls.time, ls.text].filter(Boolean).join(" ")
        : [d.live.phase, d.live.detail].filter(Boolean).join(" · ");
      const liveHtml = queueRowHTML({
        running: true,
        showLogBtn: true,
        pid: d.live.pid,
        task: d.live.task,
        time: "运行中",
        timeCls: "run",
        title: `${boardRoleName(d, d.live.pid, false)} · ${d.live.task_name}`,
        subHtml:
          esc(step || "执行中") +
          (d.live.start
            ? ` · <span class="qElapsed num" data-live-start="${d.live.start}">已用 ${fmtElapsed(liveElapsedSec())}</span>`
            : ""),
      });
      out += groupHTML("running", "正在执行", 1, liveHtml);
    } else if (d.service || stale) {
      const msg = stale
        ? "等待调度器更新"
        : `${esc(d.service.reason || "全局等待")} · 至 ${hm(d.service.until)}（北京时间），到时自动复查`;
      out += groupHTML(
        "running",
        "调度状态",
        0,
        `<div class="q-row hold-row"><span class="q-time warn num">等待中</span><div class="q-body"><div class="q-sub warn q-sub-flush">${msg}</div></div></div>`,
      );
    }
  }

  const ready = (Array.isArray(d.ready) ? d.ready : []).filter(
    (t) => qf === "all" || t.pid === qf,
  );
  if (ready.length) {
    hasAny = true;
    const hold = d.service;
    const readyRows = ready
      .map((t, i) => {
        const isNextUp = !hold && i === 0 && !t.behind && !t.after_force_quit;
        const badgeHtml = isNextUp
          ? `<span class="q-badge pri">${t.relay_next ? "同号接力" : "下一个"}</span>`
          : hold && i === 0
            ? '<span class="q-badge">等待恢复</span>'
            : "";
        const reason = hold
          ? i === 0
            ? "游戏恢复后优先执行"
            : "等待游戏恢复"
          : t.after_force_quit
            ? "大退后顺排"
            : t.behind || (t.relay_next && !isNextUp)
              ? "同号接力"
              : "";
        const overTxt = fmtOverdue(t.due, nowSec);
        const subParts = [];
        if (reason) subParts.push(`<span>${esc(reason)}</span>`);
        if (overTxt) {
          subParts.push(`<span class="q-over-txt num" data-cd-overdue="${t.due}">${esc(overTxt)}</span>`);
        }
        return queueRowHTML({
          pid: t.pid,
          task: t.task,
          time: fmtPlanTime(t.due, d.now),
          timeCls: "due",
          title: `${boardRoleName(d, t.pid, false)} · ${t.task_name}`,
          badgesHtml: badgeHtml,
          subHtml: subParts.join('<span class="q-sub-dot" aria-hidden="true">·</span>'),
        });
      })
      .join("");
    out += groupHTML("due", "已到点", ready.length, readyRows);
  }

  const planItems = [];
  (d.blocked || []).forEach((b) => {
    if (qf !== "all" && b.pid !== qf) return;
    const info = boardRoleInfo(d, b.pid);
    const z = info ? info.zone : "";
    planItems.push({
      kind: "blocked",
      pid: b.pid,
      task: "",
      time: "受限",
      timeCls: "warn",
      title: boardRoleName(d, b.pid, false),
      subHtml: esc(
        (z ? z + " · " : "") +
          (b.reason || "受限") +
          (b.until ? " · 至 " + fmtPlanTime(b.until, d.now) : ""),
      ),
      subCls: "err",
    });
  });
  (d.quiet || []).forEach((q) => {
    if (qf !== "all" && q.pid !== qf) return;
    const info = boardRoleInfo(d, q.pid);
    const z = info ? info.zone : "";
    planItems.push({
      kind: "quiet",
      pid: q.pid,
      task: "",
      time: "免打扰",
      timeCls: "idle",
      title: boardRoleName(d, q.pid, false),
      subHtml: esc(
        (z ? z + " · " : "") +
          (q.reason || "免打扰时段") +
          (q.until ? " · 至 " + fmtPlanTime(q.until, d.now) : ""),
      ),
    });
  });
  (d.waiting || []).forEach((t) => {
    if (qf !== "all" && t.pid !== qf) return;
    const cd = fmtCountdown(t.due, nowSec);
    const cdBadge = cd
      ? `<span class="q-badge cd num" data-cd-due="${t.due}">${esc(cd)}</span>`
      : "";
    const qNote = t.quiet_until
      ? "禁跑顺延" + (t.quiet_label ? `（${t.quiet_label}）` : "")
      : "";
    planItems.push({
      kind: "waiting",
      pid: t.pid,
      task: t.task,
      time: fmtPlanTime(t.due, d.now),
      timeCls: "",
      title: `${boardRoleName(d, t.pid, false)} · ${t.task_name}`,
      badgesHtml: cdBadge,
      subHtml: qNote ? esc(qNote) : "",
    });
  });
  (d.idle || []).forEach((pid) => {
    if (qf !== "all" && pid !== qf) return;
    const info = boardRoleInfo(d, pid);
    const z = info ? info.zone : "";
    planItems.push({
      kind: "idle",
      pid,
      task: "",
      time: "空闲",
      timeCls: "idle",
      title: boardRoleName(d, pid, false),
      subHtml: esc((z ? z + " · " : "") + "角色调度已开启，尚未启用任务"),
    });
  });

  if (planItems.length) {
    hasAny = true;
    const limit = state.planExpanded ? planItems.length : Math.min(6, planItems.length);
    const showItems = planItems.slice(0, limit);
    const rowsHtml = showItems.map((p) => queueRowHTML(p)).join("");
    let moreBtn = "";
    if (planItems.length > 6) {
      moreBtn =
        '<button type="button" class="more-btn planMore">' +
        (state.planExpanded
          ? "收起 " + chevUpSvg(14)
          : `展开其余 ${planItems.length - 6} 条 ` + chevDownSvg(14)) +
        "</button>";
    }
    out += groupHTML("plan", "后续计划", planItems.length, rowsHtml + moreBtn);
  }

  if (!hasAny) {
    out += `<div class="card q-card"><p class="boardEmpty">${
      qf !== "all" ? "该角色当前暂无排队计划" : "暂无待执行计划。"
    }</p></div>`;
  }

  // Normalize volatile countdown text out of cache key when structure is identical
  // so 6s background polls don't trash DOM while 1s live clock patches elapsed/countdowns in place
  const structuralKey = out
    .replace(/(<span class="qElapsed num"[^>]*>)[^<]*/g, "$1")
    .replace(/(<span class="q-badge cd num"[^>]*>)[^<]*/g, "$1")
    .replace(/(<span class="q-over-txt num"[^>]*>)[^<]*/g, "$1");

  if (pane.dataset.structKey === structuralKey) {
    // Only patch the meta timestamp & refresh button state in place
    const metaNum = pane.querySelector(".q-meta .num");
    if (metaNum && metaNum.textContent !== metaTxt) metaNum.textContent = metaTxt;
    const hb = pane.querySelector(".q-meta .hb-dot");
    if (hb) hb.className = "hb-dot" + (fresh ? " live" : " stale");
    const refBtn = pane.querySelector("#btnQueueRefresh");
    if (refBtn) {
      refBtn.classList.toggle("spinning", !!data.queueRefreshing);
      refBtn.disabled = !!data.queueRefreshing;
    }
    return;
  }
  pane.dataset.structKey = structuralKey;
  setHtml("queue", pane, out);
}
