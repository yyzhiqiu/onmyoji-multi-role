import { computeBackoffMs } from "../core/api-client.js";
import { fmtCountdown, fmtElapsed, fmtOverdue } from "../core/format.js";
import { extractLiveProgressSummary, parseRecentLogPayload } from "../core/log-parser.js";
import {
  api,
  data,
  dirtyPanes,
  isPageActive,
  liveElapsedSec,
  markInactivePanesDirty,
  notifyPageActivityChange,
  onPageActivityChange,
  serverNowSec,
  state,
} from "../state/store.js";
import { $, $all, showErr } from "../ui/dom.js";
import { isOverlayOpen } from "../ui/overlay.js";
import { saveCache, sortWithSavedOrder } from "./cache.js";

let boardTimer = null;
let boardController = null;
let liveStepController = null;
let consecutiveBoardFailures = 0;
let clockInterval = null;

const hooks = {
  renderCtrlCard: () => {},
  renderHeartbeat: () => {},
  renderRoles: () => {},
  renderQueue: () => {},
  renderActivity: () => {},
  renderYield: () => {},
  syncScanFromText: () => {},
  tickRvCountdowns: () => {},
};

export function registerPollerHooks(next) {
  Object.assign(hooks, next);
}

export function stopBoardPolling() {
  clearTimeout(boardTimer);
  boardTimer = null;
  if (boardController) {
    boardController.abort();
    boardController = null;
  }
  if (liveStepController) {
    liveStepController.abort();
    liveStepController = null;
  }
}

function extractBoardLiveStep(live) {
  if (!live || !live.pid || !live.step) return null;
  const raw = live.step;
  if (typeof raw === "string") {
    const txt = raw.trim();
    if (!txt) return null;
    return {
      pid: live.pid,
      task: live.task,
      start: live.start || 0,
      time: "",
      text: txt,
      tone: "info",
      battleRound: null,
      fetchedAt: Date.now(),
    };
  }
  if (typeof raw === "object") {
    const txt = String(raw.text || "").trim();
    if (!txt) return null;
    return {
      pid: live.pid,
      task: live.task,
      start: live.start || 0,
      time: String(raw.time || ""),
      text: txt,
      tone: String(raw.tone || "info"),
      battleRound: raw.battle_round ?? raw.battleRound ?? null,
      fetchedAt: Date.now(),
    };
  }
  return null;
}

async function syncLiveStep(live) {
  if (!live || !live.pid) {
    if (liveStepController) {
      liveStepController.abort();
      liveStepController = null;
    }
    if (data.liveStep !== null) {
      data.liveStep = null;
      hooks.renderCtrlCard();
      if (state.tab === "queue") hooks.renderQueue();
      else dirtyPanes.queue = true;
      if (state.tab === "roles") hooks.renderRoles();
      else dirtyPanes.roles = true;
    }
    return;
  }

  const direct = extractBoardLiveStep(live);
  if (direct) {
    if (liveStepController) {
      liveStepController.abort();
      liveStepController = null;
    }
    const changed =
      !data.liveStep ||
      data.liveStep.pid !== direct.pid ||
      data.liveStep.task !== direct.task ||
      data.liveStep.text !== direct.text ||
      data.liveStep.time !== direct.time ||
      data.liveStep.tone !== direct.tone;
    data.liveStep = direct;
    if (changed) {
      hooks.renderCtrlCard();
      if (state.tab === "queue") hooks.renderQueue();
      else dirtyPanes.queue = true;
      if (state.tab === "roles") hooks.renderRoles();
      else dirtyPanes.roles = true;
    }
    return;
  }

  const prev = data.liveStep;
  const nowMs = Date.now();
  if (
    prev &&
    prev.pid === live.pid &&
    prev.task === live.task &&
    prev.start === live.start &&
    nowMs - prev.fetchedAt < 5000
  ) {
    return;
  }
  if (prev && (prev.pid !== live.pid || prev.task !== live.task || prev.start !== live.start)) {
    data.liveStep = null;
  }

  if (!isPageActive() || isOverlayOpen("logSheet")) return;
  if (liveStepController) liveStepController.abort();
  const ac = new AbortController();
  liveStepController = ac;
  const timeoutId = setTimeout(() => ac.abort(), 8000);
  try {
    const txt = await api.fetchText(
      `/rp/${encodeURIComponent(live.pid)}/oas1/recent-log`,
      ac.signal,
    );
    if (liveStepController !== ac || ac.signal.aborted) return;
    const curLive = data.lastBoard && data.lastBoard.live;
    if (!curLive || curLive.pid !== live.pid || curLive.task !== live.task) return;
    const parsed = parseRecentLogPayload(txt);
    const summary = extractLiveProgressSummary(parsed.raw || txt, {
      sinceSec: curLive.start || 0,
    });
    const nextStep = summary
      ? {
          pid: curLive.pid,
          task: curLive.task,
          start: curLive.start || 0,
          time: summary.time,
          text: summary.text,
          tone: summary.tone,
          battleRound: summary.battleRound,
          fetchedAt: Date.now(),
        }
      : {
          pid: curLive.pid,
          task: curLive.task,
          start: curLive.start || 0,
          time: "",
          text: "",
          tone: "info",
          battleRound: null,
          fetchedAt: Date.now(),
        };
    const changed =
      !data.liveStep ||
      data.liveStep.text !== nextStep.text ||
      data.liveStep.time !== nextStep.time ||
      data.liveStep.tone !== nextStep.tone;
    data.liveStep = nextStep;
    if (changed) {
      hooks.renderCtrlCard();
      if (state.tab === "queue") hooks.renderQueue();
      else dirtyPanes.queue = true;
      if (state.tab === "roles") hooks.renderRoles();
      else dirtyPanes.roles = true;
    }
  } catch (_) {
    // Non-critical live preview fetch: keep board polling unaffected
  } finally {
    clearTimeout(timeoutId);
    if (liveStepController === ac) liveStepController = null;
  }
}

export function renderActivePane() {
  if (state.tab === "roles") {
    dirtyPanes.roles = false;
    hooks.renderRoles();
  } else if (state.tab === "queue") {
    dirtyPanes.queue = false;
    hooks.renderQueue();
  } else if (state.tab === "act") {
    dirtyPanes.act = false;
    hooks.renderActivity();
  } else if (state.tab === "yield") {
    dirtyPanes.yield = false;
    hooks.renderYield();
  }
}

export function renderPaneIfDirty(tab) {
  if (!dirtyPanes[tab]) return;
  dirtyPanes[tab] = false;
  if (tab === "roles") hooks.renderRoles();
  else if (tab === "queue") hooks.renderQueue();
  else if (tab === "act") hooks.renderActivity();
  else if (tab === "yield") hooks.renderYield();
}

export async function loadCatalog(forceRecycle = false) {
  if (state.authExpired) return null;
  const ver = ++data.catalogVersion;
  const needBin = forceRecycle || state.managing || !state.recycleLoaded;
  try {
    const [catalogData, bin] = await Promise.all([
      api.fetchJSON("/role-catalog"),
      needBin ? api.fetchJSON("/role-catalog/recycle") : Promise.resolve(null),
    ]);
    if (ver !== data.catalogVersion) return catalogData;
    showErr("");
    data.catalogLoaded = true;
    data.lastRoles = sortWithSavedOrder(catalogData.roles || []);
    if (bin) {
      data.lastBin = bin.roles || [];
      state.recycleLoaded = true;
    }
    data.lastScanText = catalogData.scan || "";
    state.lastSyncAt = Math.floor(Date.now() / 1000);
    hooks.syncScanFromText(data.lastScanText);
    saveCache();
    hooks.renderCtrlCard();
    if (state.tab === "roles") {
      dirtyPanes.roles = false;
      hooks.renderRoles();
    } else {
      dirtyPanes.roles = true;
    }
    markInactivePanesDirty(state.tab);
    return catalogData;
  } catch (e) {
    if (e && e.isAuthExpired) {
      stopBoardPolling();
      throw e;
    }
    if (ver === data.catalogVersion) {
      showErr(e.message || "读取角色目录失败");
    }
    throw e;
  }
}

export async function loadBoard() {
  clearTimeout(boardTimer);
  boardTimer = null;
  if (boardController) boardController.abort();
  const pickerEl = $("picker");
  if (!isPageActive() || state.authExpired || (pickerEl && pickerEl.hidden)) return;

  const active = new AbortController();
  boardController = active;
  const deadline = setTimeout(() => active.abort(), 12000);
  try {
    const params = new URLSearchParams({
      pid: state.actRole === "all" ? "" : state.actRole,
      errors: String(state.actAbn),
    });
    const d = await api.fetchJSON(
      `/role-catalog/board?${params.toString()}`,
      false,
      undefined,
      active.signal,
    );
    if (boardController !== active) return;
    consecutiveBoardFailures = 0;
    data.lastBoard = d;
    data.boardFetchedAt = Date.now();
    data.boardErrText = "";
    data.actFiltering = false;
    state.lastSyncAt = Math.floor(Date.now() / 1000);
    if (state.actRole === "all" && !state.actAbn) saveCache();
    const directStep = d && d.live ? extractBoardLiveStep(d.live) : null;
    if (directStep) {
      if (liveStepController) {
        liveStepController.abort();
        liveStepController = null;
      }
      data.liveStep = directStep;
    } else if (!d || !d.live) {
      if (liveStepController) {
        liveStepController.abort();
        liveStepController = null;
      }
      data.liveStep = null;
    }
    hooks.renderCtrlCard();
    renderActivePane();
    markInactivePanesDirty(state.tab);
    if (!directStep && d && d.live) {
      syncLiveStep(d.live);
    }
  } catch (err) {
    if (boardController === active) {
      data.actFiltering = false;
      const actCard = $("actCard");
      if (actCard) actCard.classList.remove("loading");
      if (err && err.isAuthExpired) {
        stopBoardPolling();
        return;
      }
      if (isPageActive()) {
        consecutiveBoardFailures += 1;
        data.boardErrText = "连接暂时中断，保留上次结果";
        hooks.renderHeartbeat();
        if (state.tab === "queue") hooks.renderQueue();
        else dirtyPanes.queue = true;
      }
    }
  } finally {
    clearTimeout(deadline);
    if (boardController === active) {
      boardController = null;
      const picker = $("picker");
      if (isPageActive() && !state.authExpired && picker && !picker.hidden) {
        const hasLive = !!(data.lastBoard && data.lastBoard.live);
        const normalMs = hasLive || state.tab === "queue" || state.tab === "act" ? 6000 : 15000;
        const delay =
          consecutiveBoardFailures > 0
            ? computeBackoffMs(consecutiveBoardFailures, 6000, 60000)
            : normalMs;
        boardTimer = setTimeout(loadBoard, delay);
      }
    }
  }
}

export async function refreshAll(forceRecycle = false) {
  if (state.authExpired) return;
  await Promise.all([loadCatalog(forceRecycle), loadBoard()]);
}

export function tickLiveClocks() {
  if (!isPageActive()) return;
  $all("[data-reauth-exp]").forEach((el) => {
    const exp = Number(el.getAttribute("data-reauth-exp"));
    if (Number.isFinite(exp) && exp > 0) {
      el.textContent = "剩余 " + fmtElapsed(Math.max(0, Math.floor(exp - Date.now() / 1000)));
    }
  });
  const rvEl = $("roleview");
  if (rvEl && !rvEl.hidden) {
    hooks.tickRvCountdowns();
  }
  if (!data.lastBoard) return;
  const now = serverNowSec();
  if (data.lastBoard.live) {
    const txt = fmtElapsed(liveElapsedSec());
    $all(".track-run .elapsed").forEach((el) => {
      if (el.textContent !== txt) el.textContent = txt;
    });
    const qTxt = "已用 " + txt;
    $all(".qElapsed").forEach((el) => {
      if (el.textContent !== qTxt) el.textContent = qTxt;
    });
    $all("#miniStatus .miniElapsed").forEach((el) => {
      if (el.textContent !== txt) el.textContent = txt;
    });
  }
  $all("[data-cd-due]").forEach((el) => {
    const due = Number(el.getAttribute("data-cd-due"));
    const rel = fmtCountdown(due, now);
    if (rel) {
      if (el.textContent !== rel) el.textContent = rel;
      el.classList.remove("overdue");
    } else {
      const nextText = due <= now ? "已到点" : "";
      if (el.textContent !== nextText) el.textContent = nextText;
      if (due <= now) el.classList.add("overdue");
    }
  });
  $all("[data-cd-overdue]").forEach((el) => {
    const due = Number(el.getAttribute("data-cd-overdue"));
    const ov = fmtOverdue(due, now);
    if (el.textContent !== ov) el.textContent = ov;
    el.hidden = !ov;
  });
}

export function startClock() {
  if (clockInterval || !isPageActive()) return;
  clockInterval = setInterval(tickLiveClocks, 1000);
}

export function pauseClock() {
  if (clockInterval) {
    clearInterval(clockInterval);
    clockInterval = null;
  }
}

export function initVisibilityLifecycle() {
  let lastEffective = isPageActive();
  if (lastEffective) startClock();

  onPageActivityChange((active) => {
    lastEffective = Boolean(active);
    if (!lastEffective) {
      pauseClock();
      stopBoardPolling();
    } else {
      tickLiveClocks();
      startClock();
      const pickerEl = $("picker");
      if (!state.authExpired && pickerEl && !pickerEl.hidden) {
        refreshAll(false).catch(() => {});
      }
    }
  });

  document.addEventListener("visibilitychange", () => {
    const nextEffective = isPageActive();
    if (nextEffective !== lastEffective) {
      lastEffective = nextEffective;
      notifyPageActivityChange(nextEffective);
    }
  });
}
