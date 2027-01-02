import { createApiClient, detectApiBase, detectHomeUrl, detectLoginUrl } from "../core/api-client.js";
import { parseShanghaiSec } from "../core/format.js";
import { enumLabel, helpText, tr } from "../core/i18n.js";
import {
  boardRoleInfo as selectBoardRoleInfo,
  boardRoleName as selectBoardRoleName,
  resolveRoleById,
} from "../core/selectors.js";

export const TABS = ["roles", "queue", "act", "yield"];

export const state = {
  tab: "roles",
  filterRestricted: false,
  roleFilter: "all",
  queueRole: "all",
  managing: false,
  planExpanded: false,
  actRole: "all",
  actAbn: false,
  actShown: 8,
  binOpen: false,
  digestOpen: false,
  digestTab: "digest",
  recycleLoaded: false,
  previewOpen: false,
  statActive: null,
  lastSyncAt: 0,
  authExpired: false,
  paneActive: true,
};

export const data = {
  lastRoles: [],
  lastBin: [],
  lastScanText: "",
  lastBoard: null,
  liveStep: null,
  boardFetchedAt: 0,
  boardErrText: "",
  catalogLoaded: false,
  catalogVersion: 0,
  actFiltering: false,
  queueRefreshing: false,
};

export const rvState = {
  pid: null,
  role: null,
  summary: null,
  summaryPid: null,
  summaryFetchedAt: 0,
  i18n: {},
  argsCache: Object.create(null),
  cat: "all",
  onlyEnabled: false,
  search: "",
  task: null,
  taskArgs: null,
  schedOpen: false,
  groupOrder: null,
  groupOpen: Object.create(null),
  foldOpen: Object.create(null),
  moreCatsOpen: false,
  catalogScrollY: 0,
  loadingCatalog: false,
  loadingTask: false,
  pickerBooted: false,
  openSeq: 0,
  taskSeq: 0,
  taskDirtySeq: 0,
  matchedTasks: [],
  historyDepth: 0,
};

export function isInPortal() {
  try {
    return window.self !== window.top;
  } catch (_) {
    return true;
  }
}

export const pendingSwitches = Object.create(null);
export const dirtyPanes = { roles: false, queue: false, act: false, yield: false };
export const runtime = {
  drag: null,
  swipeLockX: false,
  lastTabAnimAt: 0,
  flashTimer: null,
};

const authHandlers = [];
const activityHandlers = new Set();

export function onAuthExpired(fn) {
  if (typeof fn === "function") authHandlers.push(fn);
}

export function isPageActive(doc = globalThis.document) {
  return Boolean(state.paneActive) && !(doc && doc.hidden);
}

export function onPageActivityChange(fn) {
  if (typeof fn !== "function") return () => {};
  activityHandlers.add(fn);
  return () => activityHandlers.delete(fn);
}

export function notifyPageActivityChange(active = isPageActive()) {
  const next = Boolean(active);
  activityHandlers.forEach((fn) => {
    try {
      fn(next);
    } catch (_) {}
  });
}

export function setPaneActive(nextActive, doc = globalThis.document) {
  const normalized = Boolean(nextActive);
  const prevEffective = isPageActive(doc);
  state.paneActive = normalized;
  const nextEffective = isPageActive(doc);
  const changed = prevEffective !== nextEffective;
  if (changed) {
    notifyPageActivityChange(nextEffective);
  }
  return { changed, active: nextEffective };
}

export const homeUrl = detectHomeUrl();
export const loginUrl = detectLoginUrl();

export const api = createApiClient({
  base: detectApiBase(),
  loginUrl,
  onAuthExpired(err) {
    state.authExpired = true;
    authHandlers.forEach((fn) => {
      try {
        fn(err);
      } catch (_) {}
    });
  },
});

export function roleById(pid) {
  return resolveRoleById(pid, data.lastRoles, rvState.role);
}

export function boardRoleInfo(d, pid) {
  return selectBoardRoleInfo(d, pid, data.lastRoles, rvState.role);
}

export function boardRoleName(d, pid, withZone) {
  return selectBoardRoleName(d, pid, withZone, data.lastRoles, rvState.role);
}

export function serverNowSec() {
  if (!data.lastBoard) return Math.floor(Date.now() / 1000);
  return (
    data.lastBoard.now +
    Math.max(0, Math.floor((Date.now() - data.boardFetchedAt) / 1000))
  );
}

export function liveElapsedSec() {
  if (!data.lastBoard || !data.lastBoard.live || !data.lastBoard.live.start) return 0;
  return Math.max(0, serverNowSec() - data.lastBoard.live.start);
}

export function rvServerNowSec() {
  if (rvState.summary && rvState.summary.server_now) {
    const anchor = parseShanghaiSec(rvState.summary.server_now);
    if (anchor !== null) {
      return anchor + Math.max(0, Math.floor((Date.now() - rvState.summaryFetchedAt) / 1000));
    }
  }
  return Math.floor(Date.now() / 1000);
}

export function rvTr(key, fallback) {
  return tr(rvState.i18n, key, fallback);
}

export function rvHelpText(field) {
  return helpText(rvState.i18n, field);
}

export function rvEnumLabel(fieldName, value) {
  return enumLabel(rvState.i18n, fieldName, value);
}

export function bumpTaskDirtySeq() {
  rvState.taskDirtySeq += 1;
  return rvState.taskDirtySeq;
}

export function markInactivePanesDirty(activeTab) {
  TABS.forEach((tab) => {
    if (tab !== activeTab) dirtyPanes[tab] = true;
  });
}

export function rvFieldCache(task, group, arg, val) {
  const cacheKey = `${rvState.pid || ""}:${task}`;
  const cachedArgs = rvState.argsCache[cacheKey];
  [rvState.taskArgs, cachedArgs].forEach((argsObj) => {
    if (!argsObj || !argsObj[group]) return;
    const arr = argsObj[group];
    for (let i = 0; i < arr.length; i++) {
      if (arr[i].name === arg) {
        arr[i].value = val;
        break;
      }
    }
  });
  if (
    group === "scheduler" &&
    rvState.summary &&
    rvState.summary.tasks &&
    rvState.summary.tasks[task]
  ) {
    const info = rvState.summary.tasks[task];
    if (arg === "enable") info.enable = !!val;
    else if (arg === "next_run") info.next_run = String(val || "");
    else if (arg === "priority") info.priority = Number(val);
  }
}
