import { esc, mdHm } from "../core/format.js";
import { filterLogLines, parseRecentLogPayload } from "../core/log-parser.js";
import { getRoleDiagnostics } from "../core/ops-model.js";
import { api, data, roleById, rvState, rvTr } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { chevDownSvg, chevUpSvg } from "../ui/icons.js";
import { closeOverlay, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

const logCtx = {
  pid: null,
  reqSeq: 0,
  controller: null,
  rawText: "",
  fullText: "",
  query: "",
  onlyProblems: false,
  hasHist: false,
  detailOpen: false,
};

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

function renderFilteredLogPre() {
  const pre = $("logSheetPre");
  if (!pre) return;
  const raw = logCtx.rawText;
  if (!raw) {
    pre.textContent = "暂无详细过程日志。";
    return;
  }
  const lines = filterLogLines(raw, {
    query: logCtx.query,
    onlyProblems: logCtx.onlyProblems,
  });
  if (!lines.length) {
    pre.textContent =
      logCtx.query || logCtx.onlyProblems
        ? "当前筛选条件下没有匹配的记录。"
        : "暂无详细过程日志。";
    return;
  }
  const frag = document.createDocumentFragment();
  for (let i = 0; i < lines.length; i++) {
    const item = lines[i];
    const span = document.createElement("span");
    span.className =
      item.tone === "err"
        ? "log-line log-line-err"
        : item.tone === "warn"
          ? "log-line log-line-warn"
          : "log-line";
    span.textContent = item.displayText || item.text;
    frag.appendChild(span);
  }
  pre.replaceChildren(frag);
  if (!logCtx.query && !logCtx.onlyProblems) {
    pre.scrollTop = pre.scrollHeight;
  } else {
    pre.scrollTop = 0;
  }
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
  bar.innerHTML =
    `<span class="ld-lbl">现场与收益截图</span>` +
    `<div class="ld-chips">` +
    shots
      .slice(0, 16)
      .map((s) => {
        const url = api.diagShotUrl(pid, s.task, s.at);
        const label = rvTr(s.task, s.task);
        const stamp = s.at ? mdHm(s.at) : "";
        return `<button type="button" class="ld-chip" data-open-shot-gallery="${esc(pid)}:${esc(s.task)}" data-open-shot-url="${esc(url)}" title="${esc(`${label}${stamp ? " · " + stamp : ""}`)}">${esc(label)}${stamp ? ` <span class="num">${esc(stamp)}</span>` : ""}</button>`;
      })
      .join("") +
    `</div>`;
  bar.hidden = false;
}

export async function openLogSheet(pid) {
  if (!pid) return;
  logCtx.pid = pid;
  logCtx.query = "";
  logCtx.onlyProblems = false;
  logCtx.rawText = "";
  logCtx.fullText = "";
  logCtx.hasHist = false;
  logCtx.detailOpen = false;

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
  await refreshLogSheet(pid);
}

export async function refreshLogSheet(pid) {
  const targetPid = pid || logCtx.pid || rvState.pid;
  if (!targetPid) return;
  if (logCtx.controller) logCtx.controller.abort();
  const ac = new AbortController();
  logCtx.controller = ac;
  const seq = ++logCtx.reqSeq;

  const pre = $("logSheetPre");
  const histEl = $("logSheetHist");

  try {
    const txt = await api.fetchText(
      `/rp/${encodeURIComponent(targetPid)}/oas1/recent-log`,
      ac.signal,
    );
    if (seq !== logCtx.reqSeq || ac.signal.aborted) return;
    renderLogDiagBar(targetPid);
    logCtx.fullText = txt || "";
    const parsed = parseRecentLogPayload(txt, rvTr);
    if (parsed.items.length) {
      histEl.innerHTML =
        `<div class="lh-hd"><span>最近执行记录</span><span class="num">${parsed.items.length} 条</span></div>` +
        parsed.items
          .map(
            (it) =>
              '<div class="lh-row">' +
              `<div class="lh-top"><span class="lh-dot${it.tone ? " " + it.tone : ""}"></span><span class="lh-task">${esc(it.taskZh)}</span><span class="lh-time num">${esc(it.stamp)}</span></div>` +
              `<div class="lh-st${it.tone ? " " + it.tone : ""}">${esc(it.status)}</div>` +
              "</div>",
          )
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
    renderFilteredLogPre();
  } catch (e) {
    if (ac.signal.aborted || seq !== logCtx.reqSeq) return;
    histEl.hidden = true;
    logCtx.hasHist = false;
    pre.classList.remove("with-hist");
    logCtx.rawText = "";
    syncLogDetailVisibility();
    pre.textContent = e.message || "读取日志失败";
  } finally {
    if (logCtx.controller === ac) logCtx.controller = null;
  }
}

export function closeLogSheet() {
  if (logCtx.controller) {
    logCtx.controller.abort();
    logCtx.controller = null;
  }
  logCtx.reqSeq += 1;
  closeOverlay("logSheet");
}

export function initLogSheet() {
  registerOverlay("logSheet", {
    onClose() {
      if (logCtx.controller) {
        logCtx.controller.abort();
        logCtx.controller = null;
      }
      logCtx.reqSeq += 1;
    },
  });

  $("logSheetClose").addEventListener("click", closeLogSheet);
  $("logSheetRefresh").addEventListener("click", () => {
    const pid = logCtx.pid || rvState.pid;
    if (pid) refreshLogSheet(pid);
  });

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
