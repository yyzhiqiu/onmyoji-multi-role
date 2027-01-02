import { translateDokanStage } from "../core/dokan-report-model.js";
import { esc, mdHm, shanghaiNow } from "../core/format.js";
import {
  buildReadableLogEntries,
  extractLiveProgressSummary,
  parseRecentLogPayload,
} from "../core/log-parser.js";
import { getRoleDiagnostics } from "../core/ops-model.js";
import {
  api,
  data,
  isPageActive,
  onPageActivityChange,
  roleById,
  rvState,
  rvTr,
  state,
} from "../state/store.js";
import { $ } from "../ui/dom.js";
import { chevDownSvg, chevUpSvg } from "../ui/icons.js";
import { closeOverlay, isOverlayOpen, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

const logCtx = {
  pid: null,
  reqSeq: 0,
  controller: null,
  liveTimer: null,
  rawText: "",
  fullText: "",
  query: "",
  onlyProblems: false,
  hasHist: false,
  detailOpen: false,
  diagOpen: false,
};

function isLogRoleRunning(pid) {
  if (!pid) return false;
  if (rvState.pid === pid && rvState.role && rvState.role.id === pid) {
    return Boolean(rvState.role.running);
  }
  const r = roleById(pid);
  if (r && r.running) return true;
  return Boolean(data.lastBoard && data.lastBoard.live && data.lastBoard.live.pid === pid);
}

function stopLogLivePoll() {
  clearTimeout(logCtx.liveTimer);
  logCtx.liveTimer = null;
}

function syncLogLiveBadge() {
  const badge = $("logLiveBadge");
  if (!badge) return;
  const active = Boolean(
    isOverlayOpen("logSheet") &&
      logCtx.pid &&
      isLogRoleRunning(logCtx.pid) &&
      isPageActive() &&
      !state.authExpired &&
      !logCtx.query.trim(),
  );
  badge.hidden = !active;
}

function scheduleLogLivePoll(delayMs = 5000) {
  stopLogLivePoll();
  syncLogLiveBadge();
  if (
    !isOverlayOpen("logSheet") ||
    !logCtx.pid ||
    !isLogRoleRunning(logCtx.pid) ||
    !isPageActive() ||
    state.authExpired
  ) {
    return;
  }
  const targetPid = logCtx.pid;
  logCtx.liveTimer = setTimeout(() => {
    logCtx.liveTimer = null;
    if (!isOverlayOpen("logSheet") || logCtx.pid !== targetPid || !isPageActive() || state.authExpired) {
      syncLogLiveBadge();
      return;
    }
    if (logCtx.query.trim()) {
      scheduleLogLivePoll(5000);
      return;
    }
    refreshLogSheet(targetPid, { silent: true, preserveScroll: true });
  }, delayMs);
}

function syncLogDetailVisibility() {
  const toggleBtn = $("logSheetRawHd");
  const toolbar = $("logToolbar");
  const pre = $("logSheetPre");
  const showDetail = !logCtx.hasHist || logCtx.detailOpen;

  if (toggleBtn) {
    if (logCtx.hasHist) {
      toggleBtn.hidden = false;
      toggleBtn.setAttribute("aria-expanded", showDetail ? "true" : "false");
      toggleBtn.innerHTML =
        `<span>${showDetail ? "收起详细过程日志" : "查看详细过程日志"}</span>` +
        `<span class="log-tog-ico" aria-hidden="true">${showDetail ? chevUpSvg(13) : chevDownSvg(13)}</span>`;
    } else {
      toggleBtn.hidden = true;
    }
  }
  if (toolbar) toolbar.hidden = !showDetail;
  if (pre) pre.hidden = !showDetail;
}

function renderFilteredLogPre(opts = {}) {
  const pre = $("logSheetPre");
  if (!pre) return;
  const preserveScroll = Boolean(opts.preserveScroll);
  const prevScrollTop = pre.scrollTop;
  const wasNearBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight <= 28;

  const raw = logCtx.rawText;
  if (!raw) {
    pre.textContent = "暂无详细过程日志。";
    return;
  }
  const entries = buildReadableLogEntries(raw, {
    query: logCtx.query,
    onlyProblems: logCtx.onlyProblems,
    concise: true,
  });
  if (!entries.length) {
    pre.textContent =
      logCtx.query || logCtx.onlyProblems
        ? "当前筛选条件下没有匹配的记录。"
        : "暂无详细过程日志。";
    return;
  }
  const frag = document.createDocumentFragment();
  for (let i = 0; i < entries.length; i++) {
    const item = entries[i];
    const row = document.createElement("span");
    row.className = `log-line log-line-${item.tone || "info"}`;

    if (item.time) {
      const tm = document.createElement("span");
      tm.className = "log-tm num";
      tm.textContent = item.time;
      row.appendChild(tm);
    }

    const dot = document.createElement("span");
    dot.className = `log-dot ${item.tone || "info"}`;
    dot.setAttribute("aria-hidden", "true");
    row.appendChild(dot);

    const msg = document.createElement("span");
    msg.className = "log-msg";
    msg.textContent = item.message;
    row.appendChild(msg);

    if (item.count > 1) {
      const cnt = document.createElement("span");
      cnt.className = "log-cnt num";
      cnt.textContent = `×${item.count}`;
      row.appendChild(cnt);
    }

    frag.appendChild(row);
  }
  pre.replaceChildren(frag);
  if (!logCtx.query && !logCtx.onlyProblems) {
    if (preserveScroll && !wasNearBottom) {
      pre.scrollTop = prevScrollTop;
    } else {
      pre.scrollTop = pre.scrollHeight;
    }
  } else {
    pre.scrollTop = 0;
  }
}

function formatHistStamp(stamp) {
  const s = String(stamp || "").trim();
  const m = s.match(/^(\d{4})-(\d{2}-\d{2})\s+(\d{2}:\d{2})(?::\d{2})?$/);
  if (!m) return s;
  const nowStr = shanghaiNow();
  const todayDate = nowStr.slice(0, 10);
  const thisYear = nowStr.slice(0, 4);
  if (`${m[1]}-${m[2]}` === todayDate) return `今天 ${m[3]}`;
  if (m[1] === thisYear) return `${m[2]} ${m[3]}`;
  return `${m[1]}-${m[2]} ${m[3]}`;
}

function formatDiagShotLabel(taskCode) {
  const raw = String(taskCode || "").trim();
  const dk = raw.match(/^Dokan_R(\d+)_([A-Za-z0-9_]+)$/i);
  if (dk) {
    return `道馆第${dk[1]}场·${translateDokanStage(dk[2])}`;
  }
  return rvTr(raw, raw);
}

function renderLogDiagBar(pid) {
  const bar = $("logDiagBar");
  if (!bar) return;
  const shots = getRoleDiagnostics(data.lastBoard && data.lastBoard.diagnostics, pid);
  if (!shots.length) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const open = !!logCtx.diagOpen;
  const chipsHtml = open
    ? `<div class="ld-chips">` +
      shots
        .slice(0, 16)
        .map((s) => {
          const url = api.diagShotUrl(pid, s.task, s.at);
          const label = formatDiagShotLabel(s.task);
          const stamp = s.at ? mdHm(s.at) : "";
          return `<button type="button" class="ld-chip" data-open-shot-gallery="${esc(pid)}:${esc(s.task)}" data-open-shot-url="${esc(url)}" title="${esc(`${label}${stamp ? " · " + stamp : ""}`)}">${esc(label)}${stamp ? ` <span class="num">${esc(stamp)}</span>` : ""}</button>`;
        })
        .join("") +
      `</div>`
    : "";
  bar.classList.toggle("is-open", open);
  bar.innerHTML =
    `<button type="button" class="ld-tog" data-log-diag-toggle aria-expanded="${open ? "true" : "false"}">` +
    `<span class="ld-tog-l"><span class="ld-lbl">现场与收益截图</span><span class="ld-cnt num">${shots.length} 张</span></span>` +
    `<span class="log-tog-ico" aria-hidden="true">${open ? chevUpSvg(13) : chevDownSvg(13)}</span>` +
    `</button>` +
    chipsHtml;
  bar.hidden = false;
}

export async function openLogSheet(pid) {
  if (!pid) return;
  stopLogLivePoll();
  const runningNow = isLogRoleRunning(pid);
  logCtx.pid = pid;
  logCtx.query = "";
  logCtx.onlyProblems = false;
  logCtx.rawText = "";
  logCtx.fullText = "";
  logCtx.hasHist = false;
  logCtx.detailOpen = runningNow;
  logCtx.diagOpen = false;

  const r = roleById(pid);
  $("logSheetWho").textContent = r
    ? (r.zone ? `${r.zone} · ` : "") + r.name + (r.label ? `（${r.label}）` : "")
    : pid;
  renderLogDiagBar(pid);
  $("logSheetRaw").href = api.roleLogUrl(pid);
  $("logSheetHist").hidden = true;
  $("logSheetHist").replaceChildren();
  $("logSheetPre").classList.remove("with-hist");
  $("logSheetPre").textContent = "正在读取最近日志…";
  syncLogDetailVisibility();

  const searchEl = $("logSearch");
  if (searchEl) searchEl.value = "";
  const lvlBtn = $("logLevelBtn");
  if (lvlBtn) lvlBtn.setAttribute("aria-pressed", "false");

  openOverlay("logSheet");
  syncLogLiveBadge();
  await refreshLogSheet(pid, { silent: false, preserveScroll: false });
}

export async function refreshLogSheet(pid, opts = {}) {
  const targetPid = pid || logCtx.pid || rvState.pid;
  if (!targetPid) return;
  if (logCtx.controller) logCtx.controller.abort();
  const ac = new AbortController();
  logCtx.controller = ac;
  const seq = ++logCtx.reqSeq;
  const silent = Boolean(opts.silent);
  const preserveScroll = Boolean(opts.preserveScroll);

  const pre = $("logSheetPre");
  const histEl = $("logSheetHist");
  const refBtn = $("logSheetRefresh");
  if (!silent && refBtn) {
    refBtn.disabled = true;
    refBtn.textContent = "刷新中…";
  }

  try {
    const txt = await api.fetchText(
      `/rp/${encodeURIComponent(targetPid)}/oas1/recent-log`,
      ac.signal,
    );
    if (seq !== logCtx.reqSeq || ac.signal.aborted) return;
    renderLogDiagBar(targetPid);
    logCtx.fullText = txt || "";
    const parsed = parseRecentLogPayload(txt, rvTr);
    const curRole =
      rvState.pid === targetPid && rvState.role && rvState.role.id === targetPid
        ? rvState.role
        : roleById(targetPid);
    const runningTask = curRole && curRole.running ? String(curRole.running) : "";
    const liveInfo =
      data.lastBoard && data.lastBoard.live && data.lastBoard.live.pid === targetPid
        ? data.lastBoard.live
        : null;
    const liveSummary = runningTask
      ? extractLiveProgressSummary(parsed.raw || txt, { sinceSec: liveInfo ? liveInfo.start || 0 : 0 })
      : null;
    if (liveInfo && liveSummary) {
      data.liveStep = {
        pid: liveInfo.pid,
        task: liveInfo.task,
        start: liveInfo.start || 0,
        time: liveSummary.time,
        text: liveSummary.text,
        tone: liveSummary.tone,
        battleRound: liveSummary.battleRound,
        fetchedAt: Date.now(),
      };
    }
    if (parsed.items.length) {
      histEl.innerHTML =
        `<div class="lh-hd"><span>最近执行记录</span><span class="num">${parsed.items.length} 条</span></div>` +
        parsed.items
          .map((it, idx) => {
            const isActiveRun = idx === 0 && runningTask && it.task === runningTask && /待核对/.test(it.status);
            const tone = isActiveRun ? "run" : it.tone;
            const statusText = isActiveRun
              ? (liveSummary && liveSummary.text
                  ? `执行中 · ${liveSummary.text}`
                  : liveInfo && liveInfo.detail
                    ? `执行中 · ${liveInfo.detail}`
                    : "正在执行中…")
              : it.status;
            return (
              '<div class="lh-row">' +
              `<div class="lh-top"><span class="lh-dot${tone ? " " + tone : ""}"></span><span class="lh-task">${esc(it.taskZh)}</span>${isActiveRun ? '<span class="lh-run-tag">进行中</span>' : ""}<span class="lh-time num" title="${esc(it.stamp)}">${esc(formatHistStamp(it.stamp))}</span></div>` +
              `<div class="lh-st${tone ? " " + tone : ""}">${esc(statusText)}</div>` +
              "</div>"
            );
          })
          .join("");
      histEl.hidden = false;
      logCtx.hasHist = true;
      pre.classList.add("with-hist");
      logCtx.rawText = parsed.raw || "";
    } else {
      histEl.hidden = true;
      histEl.replaceChildren();
      logCtx.hasHist = false;
      pre.classList.remove("with-hist");
      logCtx.rawText = parsed.raw || txt || "";
    }
    syncLogDetailVisibility();
    renderFilteredLogPre({ preserveScroll });
  } catch (e) {
    if (ac.signal.aborted || seq !== logCtx.reqSeq) return;
    if (!silent) {
      histEl.hidden = true;
      logCtx.hasHist = false;
      pre.classList.remove("with-hist");
      logCtx.rawText = "";
      syncLogDetailVisibility();
      pre.textContent = e.message || "读取日志失败";
    }
  } finally {
    if (logCtx.controller === ac) logCtx.controller = null;
    if (!silent && refBtn) {
      refBtn.disabled = false;
      refBtn.textContent = "刷新日志";
    }
    if (seq === logCtx.reqSeq && isOverlayOpen("logSheet") && logCtx.pid === targetPid) {
      scheduleLogLivePoll(5000);
    } else {
      syncLogLiveBadge();
    }
  }
}

export function closeLogSheet() {
  stopLogLivePoll();
  if (logCtx.controller) {
    logCtx.controller.abort();
    logCtx.controller = null;
  }
  logCtx.reqSeq += 1;
  closeOverlay("logSheet");
  syncLogLiveBadge();
}

export function initLogSheet() {
  registerOverlay("logSheet", {
    onClose() {
      stopLogLivePoll();
      if (logCtx.controller) {
        logCtx.controller.abort();
        logCtx.controller = null;
      }
      logCtx.reqSeq += 1;
      syncLogLiveBadge();
    },
  });

  onPageActivityChange((active) => {
    if (!active) {
      stopLogLivePoll();
      syncLogLiveBadge();
    } else if (isOverlayOpen("logSheet") && logCtx.pid && isLogRoleRunning(logCtx.pid)) {
      if (!logCtx.query.trim()) {
        refreshLogSheet(logCtx.pid, { silent: true, preserveScroll: true });
      } else {
        scheduleLogLivePoll(5000);
      }
    }
  });

  $("logSheetClose").addEventListener("click", closeLogSheet);
  $("logSheetRefresh").addEventListener("click", () => {
    const pid = logCtx.pid || rvState.pid;
    if (pid) refreshLogSheet(pid, { silent: false, preserveScroll: false });
  });

  const diagBar = $("logDiagBar");
  if (diagBar) {
    diagBar.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-log-diag-toggle]");
      if (!btn) return;
      logCtx.diagOpen = !logCtx.diagOpen;
      if (logCtx.pid) renderLogDiagBar(logCtx.pid);
    });
  }

  const toggleBtn = $("logSheetRawHd");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      logCtx.detailOpen = !logCtx.detailOpen;
      syncLogDetailVisibility();
      if (logCtx.detailOpen) renderFilteredLogPre();
    });
  }

  const searchEl = $("logSearch");
  if (searchEl) {
    searchEl.addEventListener("input", (e) => {
      logCtx.query = e.target.value || "";
      if (logCtx.query && !logCtx.detailOpen) {
        logCtx.detailOpen = true;
        syncLogDetailVisibility();
      }
      syncLogLiveBadge();
      renderFilteredLogPre();
    });
  }

  const lvlBtn = $("logLevelBtn");
  if (lvlBtn) {
    lvlBtn.addEventListener("click", () => {
      logCtx.onlyProblems = !logCtx.onlyProblems;
      lvlBtn.setAttribute("aria-pressed", logCtx.onlyProblems ? "true" : "false");
      if (logCtx.onlyProblems && !logCtx.detailOpen) {
        logCtx.detailOpen = true;
        syncLogDetailVisibility();
      }
      renderFilteredLogPre();
    });
  }

  const copyBtn = $("logCopyBtn");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const textToCopy = logCtx.fullText || logCtx.rawText || $("logSheetPre").textContent || "";
      if (!textToCopy) {
        toast("暂无可复制的日志");
        return;
      }
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(textToCopy);
          toast("已复制日志到剪贴板");
        } else {
          const ta = document.createElement("textarea");
          ta.value = textToCopy;
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
          toast("已复制日志到剪贴板");
        }
      } catch (_) {
        toast("复制失败，请手动选中复制");
      }
    });
  }
}
