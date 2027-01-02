import { esc, shanghaiNow } from "../core/format.js";
import { buildMatrixView } from "../core/ops-model.js";
import { loadBoard, loadCatalog, refreshAll } from "../services/poller.js";
import { api, data, roleById, rvState, rvTr } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { closeOverlay, isOverlayOpen, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

const busyKeys = new Set();

const callbacks = {
  openTask: null,
};

export function configureMatrixSheet(opts) {
  Object.assign(callbacks, opts);
}

export function captureMatrixScroll(bodyEl) {
  const wrap =
    bodyEl && typeof bodyEl.querySelector === "function"
      ? bodyEl.querySelector("#mxWrap")
      : null;
  const scroller =
    bodyEl && typeof bodyEl.closest === "function"
      ? bodyEl.closest(".sheet-scroll")
      : null;
  return {
    scrollLeft: wrap ? Number(wrap.scrollLeft) || 0 : 0,
    scrollTop: scroller ? Number(scroller.scrollTop) || 0 : 0,
    scroller,
  };
}

export function restoreMatrixScroll(bodyEl, saved) {
  if (!saved) return;
  const wrap =
    bodyEl && typeof bodyEl.querySelector === "function"
      ? bodyEl.querySelector("#mxWrap")
      : null;
  if (wrap && saved.scrollLeft > 0) {
    wrap.scrollLeft = saved.scrollLeft;
  }
  if (saved.scroller && saved.scrollTop > 0) {
    saved.scroller.scrollTop = saved.scrollTop;
  }
}

export function renderMatrixSheet() {
  const body = $("matrixBody");
  if (!body) return;
  const savedScroll = captureMatrixScroll(body);
  const board = data.lastBoard;
  const view = buildMatrixView(board && board.matrix, data.lastRoles, board && board.live);
  if (!view || !view.rows.length) {
    body.innerHTML = '<div class="mx-empty">暂无可批量管理的角色数据，请稍后刷新。</div>';
    return;
  }

  const headCols = view.tasks
    .map((col) => {
      const busy = busyKeys.has(`col:${col.task}`);
      const nextEnable = !col.allOn;
      const btnText = col.allOn ? "全停" : "全开";
      return (
        `<th class="mx-col">` +
        `<div class="mx-col-t">${esc(col.shortLabel)}</div>` +
        `<div class="mx-col-sub num">${col.onCount}/${col.totalCount}</div>` +
        `<button type="button" class="mx-col-btn${col.allOn ? " on" : ""}" data-mx-col-task="${esc(col.task)}" data-mx-col-enable="${nextEnable ? "1" : "0"}"${busy ? " disabled" : ""}>${btnText}</button>` +
        `</th>`
      );
    })
    .join("");

  const bodyRows = view.rows
    .map((row) => {
      const cells = row.cells
        .map((c) => {
          const busy = busyKeys.has(`cell:${c.pid}:${c.task}`) || busyKeys.has(`col:${c.task}`);
          const runBusy = busyKeys.has(`run:${c.pid}:${c.task}`);
          const cls =
            "mx-cell" +
            (c.running ? " is-run" : c.enable ? " is-on" : " is-off") +
            (busy ? " is-busy" : "");
          const title = `${row.name} · ${c.label}${c.summary ? `（${c.summary}）` : ""}${c.nextShort ? ` · 下次 ${c.nextShort}` : ""}`;
          return (
            `<td class="${cls}" title="${esc(title)}">` +
            `<div class="mx-cell-in">` +
            `<button type="button" class="mx-tog${c.enable ? " on" : ""}" role="switch" aria-checked="${c.enable ? "true" : "false"}" aria-label="${esc(`${row.name} ${c.label}`)}" data-mx-toggle-pid="${esc(c.pid)}" data-mx-toggle-task="${esc(c.task)}" data-mx-toggle-next="${c.enable ? "0" : "1"}"${busy ? " disabled" : ""}>${c.running ? "运行中" : c.enable ? "已开" : "关闭"}</button>` +
            `<div class="mx-cell-meta">` +
            `<button type="button" class="mx-open-link num" data-mx-open-pid="${esc(c.pid)}" data-mx-open-task="${esc(c.task)}" title="打开参数配置">${esc(c.enable && c.nextShort ? c.nextShort : "配置")}</button>` +
            `<button type="button" class="mx-run-btn" data-mx-run-pid="${esc(c.pid)}" data-mx-run-task="${esc(c.task)}" data-mx-run-enabled="${c.enable ? "1" : "0"}" title="立即执行一次（设为当前时间）"${runBusy ? " disabled" : ""}>⚡</button>` +
            `</div></div></td>`
          );
        })
        .join("");
      return (
        `<tr class="${row.enabled ? "" : "is-paused"}">` +
        `<th scope="row" class="mx-role"><button type="button" class="mx-role-btn" data-mx-open-pid="${esc(row.pid)}">${esc(row.name)}</button></th>` +
        cells +
        `</tr>`
      );
    })
    .join("");

  body.innerHTML =
    `<div class="mx-wrap-outer" id="mxWrapOuter"><div class="mx-wrap" id="mxWrap"><table class="mx-table">` +
    `<thead><tr><th class="mx-corner">角色</th>${headCols}</tr></thead>` +
    `<tbody>${bodyRows}</tbody>` +
    `</table></div></div>`;

  restoreMatrixScroll(body, savedScroll);

  const wrapOuter = $("mxWrapOuter");
  const wrap = $("mxWrap");
  if (wrapOuter && wrap) {
    const syncFade = () => {
      const canScroll = wrap.scrollWidth - wrap.clientWidth > 4;
      const atEnd = wrap.scrollLeft + wrap.clientWidth >= wrap.scrollWidth - 4;
      wrapOuter.classList.toggle("has-more-right", canScroll && !atEnd);
    };
    wrap.addEventListener("scroll", syncFade, { passive: true });
    requestAnimationFrame(syncFade);
  }
}

export function refreshMatrixSheetIfOpen() {
  if (isOverlayOpen("matrixSheet")) {
    renderMatrixSheet();
  }
}

export async function openMatrixSheet() {
  const errEl = $("matrixError");
  if (errEl) {
    errEl.hidden = true;
    errEl.textContent = "";
  }
  renderMatrixSheet();
  openOverlay("matrixSheet", { initialFocusEl: $("matrixClose") });
  if (!data.lastBoard || !data.lastBoard.matrix) {
    await loadBoard();
    renderMatrixSheet();
  }
}

export function closeMatrixSheet() {
  closeOverlay("matrixSheet");
}

function showMatrixErr(msg) {
  const errEl = $("matrixError");
  if (!errEl) return;
  errEl.textContent = msg || "";
  errEl.hidden = !msg;
}

function invalidateRoleTaskCache(pid, task) {
  if (rvState.argsCache) delete rvState.argsCache[`${pid}:${task}`];
  if (rvState.summaryPid === pid) rvState.summaryPid = null;
}

async function handleCellToggle(pid, task, nextEnable) {
  const key = `cell:${pid}:${task}`;
  if (busyKeys.has(key)) return;
  busyKeys.add(key);
  showMatrixErr("");
  renderMatrixSheet();
  try {
    await api.saveTaskArg(pid, task, "scheduler", "enable", "boolean", nextEnable);
    invalidateRoleTaskCache(pid, task);
    await Promise.all([loadBoard(), loadCatalog(false)]);
    toast(`${rvTr(task, task)}已${nextEnable ? "开启" : "暂停"}`);
  } catch (e) {
    showMatrixErr((e && e.message) || "切换失败，请重试");
  } finally {
    busyKeys.delete(key);
    renderMatrixSheet();
  }
}

async function handleColToggle(task, nextEnable) {
  const key = `col:${task}`;
  if (busyKeys.has(key)) return;
  const board = data.lastBoard;
  const view = buildMatrixView(board && board.matrix, data.lastRoles, board && board.live);
  if (!view || !view.rows.length) return;
  const pids = view.rows.map((r) => r.pid);
  const taskName = rvTr(task, task);
  const confirmed = await confirmDialog({
    title: nextEnable
      ? `对全部 ${pids.length} 个角色开启「${taskName}」？`
      : `对全部 ${pids.length} 个角色停用「${taskName}」？`,
    message: nextEnable
      ? "所有角色都将开启该任务并按各自计划参与调度。"
      : "所有角色都将停用该任务，不再自动执行。",
    confirmText: nextEnable ? "全部开启" : "全部停用",
    cancelText: "取消",
    tone: nextEnable ? "primary" : "danger",
  });
  if (!confirmed) return;

  busyKeys.add(key);
  showMatrixErr("");
  renderMatrixSheet();
  try {
    const results = await Promise.allSettled(
      pids.map((pid) => api.saveTaskArg(pid, task, "scheduler", "enable", "boolean", nextEnable)),
    );
    results.forEach((r, idx) => {
      if (r.status === "fulfilled") invalidateRoleTaskCache(pids[idx], task);
    });
    const failed = results.filter((r) => r.status === "rejected").length;
    await Promise.all([loadBoard(), loadCatalog(false)]);
    if (failed) {
      showMatrixErr(`部分角色更新失败（${failed}/${pids.length}），请刷新重试`);
    } else {
      toast(`已对全部 ${pids.length} 个角色${nextEnable ? "开启" : "暂停"}「${taskName}」`);
    }
  } catch (e) {
    showMatrixErr((e && e.message) || "批量操作失败");
  } finally {
    busyKeys.delete(key);
    renderMatrixSheet();
  }
}

async function handleRunNow(pid, task, isEnabled = true) {
  const key = `run:${pid}:${task}`;
  if (busyKeys.has(key)) return;
  const role = roleById(pid);
  const roleName = (role && role.name) || pid;
  const taskName = rvTr(task, task);
  const confirmed = await confirmDialog({
    title: `立即运行「${roleName} · ${taskName}」？`,
    message: isEnabled
      ? "将把该任务下次运行时间设为现在并排入就绪队列。"
      : "该任务当前处于关闭状态！确认后将同时自动启用该任务，并把下次运行时间设为现在。",
    detail: isEnabled
      ? ""
      : `注意：此操作会开启「${roleName}」的「${taskName}」开关并立即排入调度队列。`,
    confirmText: isEnabled ? "立即运行" : "启用并立即运行",
    cancelText: "取消",
    tone: isEnabled ? "primary" : "danger",
  });
  if (!confirmed) return;

  busyKeys.add(key);
  showMatrixErr("");
  renderMatrixSheet();
  try {
    const nowStr = shanghaiNow();
    await api.saveTaskArg(pid, task, "scheduler", "enable", "boolean", true);
    await api.saveTaskArg(pid, task, "scheduler", "next_run", "date_time", nowStr);
    invalidateRoleTaskCache(pid, task);
    await refreshAll();
    toast(`已将「${roleName} · ${taskName}」设为立即执行`);
  } catch (e) {
    showMatrixErr((e && e.message) || "设置立即执行失败");
  } finally {
    busyKeys.delete(key);
    renderMatrixSheet();
  }
}

export function initMatrixSheet() {
  registerOverlay("matrixSheet", {
    onClose() {
      const wrap = $("mxWrap");
      if (wrap) wrap.scrollLeft = 0;
      const body = $("matrixBody");
      const scroller = body && typeof body.closest === "function" ? body.closest(".sheet-scroll") : null;
      if (scroller) scroller.scrollTop = 0;
    },
  });
  const closeBtn = $("matrixClose");
  if (closeBtn) closeBtn.addEventListener("click", closeMatrixSheet);
  const refreshBtn = $("matrixRefresh");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", async () => {
      if (refreshBtn.disabled) return;
      refreshBtn.disabled = true;
      refreshBtn.textContent = "刷新中…";
      showMatrixErr("");
      try {
        await Promise.all([loadBoard(), loadCatalog(false)]);
        renderMatrixSheet();
        toast("矩阵状态已同步");
      } catch (e) {
        showMatrixErr((e && e.message) || "刷新失败，请稍后重试");
      } finally {
        refreshBtn.disabled = false;
        refreshBtn.textContent = "刷新状态";
      }
    });
  }

  const body = $("matrixBody");
  if (body) {
    body.addEventListener("click", (e) => {
      const colBtn = e.target.closest("[data-mx-col-task]");
      if (colBtn && !colBtn.disabled) {
        const task = colBtn.getAttribute("data-mx-col-task");
        const nextEn = colBtn.getAttribute("data-mx-col-enable") === "1";
        if (task) handleColToggle(task, nextEn);
        return;
      }
      const togBtn = e.target.closest("[data-mx-toggle-pid]");
      if (togBtn && !togBtn.disabled) {
        const pid = togBtn.getAttribute("data-mx-toggle-pid");
        const task = togBtn.getAttribute("data-mx-toggle-task");
        const nextEn = togBtn.getAttribute("data-mx-toggle-next") === "1";
        if (pid && task) handleCellToggle(pid, task, nextEn);
        return;
      }
      const runBtn = e.target.closest("[data-mx-run-pid]");
      if (runBtn && !runBtn.disabled) {
        const pid = runBtn.getAttribute("data-mx-run-pid");
        const task = runBtn.getAttribute("data-mx-run-task");
        const isEnabled = runBtn.getAttribute("data-mx-run-enabled") !== "0";
        if (pid && task) handleRunNow(pid, task, isEnabled);
        return;
      }
      const openBtn = e.target.closest("[data-mx-open-pid]");
      if (openBtn) {
        const pid = openBtn.getAttribute("data-mx-open-pid");
        const task = openBtn.getAttribute("data-mx-open-task") || null;
        closeMatrixSheet();
        if (pid && callbacks.openTask) callbacks.openTask(pid, task);
      }
    });
  }
}
