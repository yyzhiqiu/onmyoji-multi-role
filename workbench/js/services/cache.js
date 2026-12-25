import { I18N_KEY, I18N_TTL_MS } from "../core/i18n.js";
import { sortRolesByOrder } from "../core/selectors.js";
import { api, data, rvState, state } from "../state/store.js";

export const ORDER_KEY = "oas-role-order-v1";
export const CACHE_KEY = "oas-workbench-cache-v1";
export const DIGEST_OPEN_KEY = "oas-digest-open-v1";
export const CACHE_TTL_MS = 5 * 60 * 1000;

export function loadDigestOpen() {
  try {
    const v = localStorage.getItem(DIGEST_OPEN_KEY);
    return v === null ? true : v !== "0";
  } catch (_) {
    return true;
  }
}

export function saveDigestOpen(open) {
  try {
    localStorage.setItem(DIGEST_OPEN_KEY, open ? "1" : "0");
  } catch (_) {}
}

export function loadOrder() {
  try {
    const v = JSON.parse(localStorage.getItem(ORDER_KEY));
    return Array.isArray(v) ? v.filter((x) => typeof x === "string") : [];
  } catch (_) {
    return [];
  }
}

export function saveOrder(ids) {
  try {
    localStorage.setItem(ORDER_KEY, JSON.stringify(ids));
  } catch (_) {}
}

export function sortWithSavedOrder(list) {
  return sortRolesByOrder(list, loadOrder());
}

export function saveCache() {
  try {
    sessionStorage.setItem(
      CACHE_KEY,
      JSON.stringify({
        roles: data.lastRoles,
        bin: data.lastBin,
        scan: data.lastScanText,
        board: data.lastBoard,
        boardFetchedAt: data.boardFetchedAt,
        savedAt: Date.now(),
      }),
    );
  } catch (_) {}
}

export function hydrateCache() {
  try {
    const raw = sessionStorage.getItem(CACHE_KEY);
    if (!raw) return false;
    const c = JSON.parse(raw);
    if (!c || !c.savedAt || Date.now() - c.savedAt > CACHE_TTL_MS) return false;
    if (Array.isArray(c.roles)) {
      data.lastRoles = sortWithSavedOrder(c.roles);
      data.catalogLoaded = true;
    }
    if (Array.isArray(c.bin)) {
      data.lastBin = c.bin;
      state.recycleLoaded = true;
    }
    if (typeof c.scan === "string") data.lastScanText = c.scan;
    if (c.board) {
      data.lastBoard = c.board;
      data.boardFetchedAt = c.boardFetchedAt || c.savedAt;
    }
    state.lastSyncAt = Math.floor(c.savedAt / 1000);
    return true;
  } catch (_) {
    return false;
  }
}

export async function loadI18n(pid) {
  try {
    const raw = sessionStorage.getItem(I18N_KEY);
    if (raw) {
      const c = JSON.parse(raw);
      if (
        c &&
        c.savedAt &&
        Date.now() - c.savedAt < I18N_TTL_MS &&
        c.data &&
        Object.keys(c.data).length > 200
      ) {
        rvState.i18n = c.data;
        return c.data;
      }
    }
  } catch (_) {}
  const fresh = await api.fetchJSON(`/rp/${encodeURIComponent(pid)}/i18n`);
  rvState.i18n = fresh || {};
  try {
    sessionStorage.setItem(
      I18N_KEY,
      JSON.stringify({ savedAt: Date.now(), data: rvState.i18n }),
    );
  } catch (_) {}
  return rvState.i18n;
}
