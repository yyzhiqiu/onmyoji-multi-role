import { $, $all } from "./dom.js";

const FULLSCREEN_IDS = new Set(["shotFull"]);
const registeredIds = new Set(["shotFull"]);

const closeTimers = new Map();
const openSet = new Set();
const openStack = [];
const openers = new Map();
const handlers = new Map();
const closingGuard = new Set();

const FOCUSABLE_SEL =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusable(root) {
  if (!root) return [];
  return $all(FOCUSABLE_SEL, root).filter(
    (el) => !el.hidden && el.offsetParent !== null && !el.closest("[hidden]"),
  );
}

function setBackgroundInert(inert) {
  ["picker", "roleview"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    try {
      el.inert = !!inert;
    } catch (_) {}
  });
  document.body.classList.toggle("scroll-locked", !!inert);
}

function isFullscreenOverlay(id) {
  const h = handlers.get(id);
  if (h && typeof h.isFullscreen === "boolean") return h.isFullscreen;
  return FULLSCREEN_IDS.has(id);
}

export function hasOpenSheet(includeFullscreen = false) {
  for (const id of openSet) {
    if (!includeFullscreen && isFullscreenOverlay(id)) continue;
    return true;
  }
  for (const id of registeredIds) {
    if (!includeFullscreen && isFullscreenOverlay(id)) continue;
    const el = $(id);
    if (el && el.classList.contains("show")) return true;
  }
  return false;
}

export function isOverlayOpen(id) {
  return openSet.has(id);
}

export function updateOverlay() {
  const backdrop = $("overlay");
  const sheetOpen = hasOpenSheet(false);
  if (backdrop) backdrop.classList.toggle("show", sheetOpen);
  setBackgroundInert(hasOpenSheet(true));
}

export function registerOverlay(id, opts = {}) {
  if (!id) return;
  registeredIds.add(id);
  if (opts.isFullscreen) FULLSCREEN_IDS.add(id);
  handlers.set(id, opts);
}

export function openOverlay(id, opts = {}) {
  const el = $(id);
  if (!el) return;
  registeredIds.add(id);

  const pendingTimer = closeTimers.get(id);
  if (pendingTimer) {
    clearTimeout(pendingTimer);
    closeTimers.delete(id);
  }

  if (!openSet.has(id)) {
    const active = document.activeElement;
    if (active && active !== document.body && !el.contains(active)) {
      openers.set(id, active);
    }
    openSet.add(id);
    openStack.push(id);
  } else {
    const idx = openStack.indexOf(id);
    if (idx >= 0) {
      openStack.splice(idx, 1);
      openStack.push(id);
    }
  }

  el.hidden = false;
  el.style.transform = "";
  updateOverlay();

  requestAnimationFrame(() => {
    if (!openSet.has(id)) return;
    requestAnimationFrame(() => {
      if (!openSet.has(id)) return;
      el.classList.add("show");
      const target =
        opts.initialFocusEl ||
        getFocusable(el)[0] ||
        el;
      if (target && typeof target.focus === "function") {
        if (target === el && !el.hasAttribute("tabindex")) {
          el.setAttribute("tabindex", "-1");
        }
        try {
          target.focus({ preventScroll: true });
        } catch (_) {
          try {
            target.focus();
          } catch (_) {}
        }
      }
      if (typeof opts.onAfterShow === "function") opts.onAfterShow();
    });
  });
}

export function closeOverlay(id, opts = {}) {
  const el = $(id);
  const wasOpen = openSet.has(id) || (el && el.classList.contains("show"));
  openSet.delete(id);
  const idx = openStack.indexOf(id);
  if (idx >= 0) openStack.splice(idx, 1);

  const pendingTimer = closeTimers.get(id);
  if (pendingTimer) {
    clearTimeout(pendingTimer);
    closeTimers.delete(id);
  }

  if (el) {
    el.classList.remove("show");
    el.classList.remove("sheet-dragging");
    el.style.transform = "";
    const hideNow = () => {
      closeTimers.delete(id);
      if (!openSet.has(id)) {
        el.hidden = true;
      }
    };
    if (opts.immediate) {
      hideNow();
    } else {
      closeTimers.set(id, setTimeout(hideNow, 280));
    }
  }

  updateOverlay();

  if (wasOpen && !opts.skipCallback) {
    const h = handlers.get(id);
    if (h && typeof h.onClose === "function") {
      try {
        h.onClose();
      } catch (_) {}
    }
  }

  const opener = openers.get(id);
  openers.delete(id);
  if (wasOpen && openStack.length === 0 && opener && opener.isConnected) {
    try {
      opener.focus({ preventScroll: true });
    } catch (_) {}
  } else if (wasOpen && openStack.length > 0) {
    const topEl = $(openStack[openStack.length - 1]);
    const focusables = getFocusable(topEl);
    if (focusables[0]) {
      try {
        focusables[0].focus({ preventScroll: true });
      } catch (_) {}
    }
  }
}

export function requestCloseOverlay(id) {
  if (!id) return false;
  const el = $(id);
  const isOpen = openSet.has(id) || (el && el.classList.contains("show"));
  if (!isOpen) return false;
  if (closingGuard.has(id)) return true;
  const h = handlers.get(id);
  if (h && typeof h.beforeClose === "function") {
    let res;
    try {
      res = h.beforeClose();
    } catch (_) {
      res = true;
    }
    if (res && typeof res.then === "function") {
      closingGuard.add(id);
      Promise.resolve(res)
        .then((allow) => {
          closingGuard.delete(id);
          if (allow && (openSet.has(id) || (el && el.classList.contains("show")))) {
            closeOverlay(id);
          }
        })
        .catch(() => {
          closingGuard.delete(id);
        });
      return true;
    }
    if (res === false) return true;
  }
  closeOverlay(id);
  return true;
}

export function closeTopOverlay() {
  if (openStack.length > 0) {
    const topId = openStack[openStack.length - 1];
    return requestCloseOverlay(topId);
  }
  const all = Array.from(registeredIds);
  for (let i = all.length - 1; i >= 0; i--) {
    const el = $(all[i]);
    if (el && el.classList.contains("show")) {
      return requestCloseOverlay(all[i]);
    }
  }
  return false;
}

export function closeAllOverlays() {
  const ids = Array.from(new Set([...openStack, ...registeredIds]));
  for (let i = ids.length - 1; i >= 0; i--) {
    const id = ids[i];
    const el = $(id);
    if (openSet.has(id) || (el && el.classList.contains("show"))) {
      closeOverlay(id);
    }
  }
}

function initFocusTrap() {
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Tab" || openStack.length === 0) return;
    const topId = openStack[openStack.length - 1];
    const topEl = $(topId);
    if (!topEl) return;
    const focusables = getFocusable(topEl);
    if (!focusables.length) {
      e.preventDefault();
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey) {
      if (document.activeElement === first || !topEl.contains(document.activeElement)) {
        e.preventDefault();
        last.focus();
      }
    } else if (document.activeElement === last || !topEl.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    }
  });
}

function initSheetGrabDismiss() {
  let dragState = null;

  document.addEventListener("pointerdown", (e) => {
    let handle = e.target.closest(".sheet .grab");
    if (!handle) {
      const head = e.target.closest(".sheet .sheet-head");
      if (head && !e.target.closest("button, a, input, select, textarea, label")) {
        const sheet = head.closest(".sheet");
        if (sheet && sheet.scrollTop <= 0) handle = head;
      }
    }
    if (!handle) return;
    const sheet = handle.closest(".sheet");
    if (!sheet || !sheet.id || !openSet.has(sheet.id)) return;
    if (handle.classList.contains("grab")) e.preventDefault();
    try {
      handle.setPointerCapture(e.pointerId);
    } catch (_) {}
    dragState = {
      id: sheet.id,
      sheet,
      startY: e.clientY,
      startTime: Date.now(),
      dy: 0,
    };
    sheet.classList.add("sheet-dragging");
  });

  document.addEventListener("pointermove", (e) => {
    if (!dragState) return;
    const dy = Math.max(0, e.clientY - dragState.startY);
    dragState.dy = dy;
    dragState.sheet.style.transform = `translate(-50%, ${dy}px)`;
  });

  const endDrag = () => {
    if (!dragState) return;
    const d = dragState;
    dragState = null;
    d.sheet.classList.remove("sheet-dragging");
    const elapsed = Math.max(1, Date.now() - d.startTime);
    const velocity = d.dy / elapsed;
    if (d.dy > 72 || (d.dy > 32 && velocity > 0.35)) {
      d.sheet.style.transform = "";
      requestCloseOverlay(d.id);
    } else {
      d.sheet.style.transform = "";
    }
  };

  document.addEventListener("pointerup", endDrag);
  document.addEventListener("pointercancel", endDrag);
}

export function initOverlaySystem() {
  const backdrop = $("overlay");
  if (backdrop) {
    backdrop.addEventListener("click", () => {
      closeTopOverlay();
    });
  }
  document.addEventListener("click", (e) => {
    const closeBtn = e.target.closest("[data-sheet-close]");
    if (!closeBtn) return;
    const sheet = closeBtn.closest(".sheet");
    if (sheet && sheet.id) {
      requestCloseOverlay(sheet.id);
    } else {
      closeTopOverlay();
    }
  });
  initFocusTrap();
  initSheetGrabDismiss();
}
