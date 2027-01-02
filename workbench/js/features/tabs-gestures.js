import { isEdgeBackGestureStart } from "../core/back-nav.js";
import { hm } from "../core/format.js";
import { loadBoard, refreshAll, renderPaneIfDirty } from "../services/poller.js";
import { TABS, data, isPageActive, onPageActivityChange, runtime, state } from "../state/store.js";
import { $, $all } from "../ui/dom.js";
import { hasOpenSheet } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";
import { fitMid } from "./ctrl-card.js";
import { refreshDailyYieldCard, refreshSystemHealth, renderSideFeed } from "./overview-widgets.js";
import { refreshResourceTrends } from "./resource-trends.js";

export function tabIndex(t) {
  const i = TABS.indexOf(t);
  return i < 0 ? 0 : i;
}

export function paneByTab(t) {
  if (t === "queue") return $("paneQueue");
  if (t === "act") return $("paneAct");
  if (t === "yield") return $("paneYield");
  return $("paneRoles");
}

function measureTabInkTarget(btn, bar) {
  const isPhone = (window.innerWidth || document.documentElement.clientWidth || 1024) <= 640;
  if (isPhone) {
    const lbl = btn.querySelector(".tab-lbl");
    if (lbl && lbl.offsetWidth > 0) {
      const w = Math.min(28, lbl.offsetWidth);
      const barRect = bar.getBoundingClientRect();
      const lblRect = lbl.getBoundingClientRect();
      const left = lblRect.left - barRect.left + (lblRect.width - w) / 2;
      return { left, width: w };
    }
  }
  return { left: btn.offsetLeft, width: btn.offsetWidth };
}

export function syncTabInk(progress) {
  const bar = $("tabBar");
  const ink = $("tabInk");
  if (!bar || !ink) return;
  const picker = $("picker");
  if (picker && picker.hidden) {
    ink.style.opacity = "0";
    return;
  }
  const btns = $all("[data-tab]", bar);
  if (typeof progress === "number" && btns.length >= 3) {
    const p = Math.max(0, Math.min(btns.length - 1, progress));
    const lo = Math.floor(p);
    const hi = Math.min(btns.length - 1, Math.ceil(p));
    const t = p - lo;
    const mLo = measureTabInkTarget(btns[lo], bar);
    const mHi = measureTabInkTarget(btns[hi], bar);
    const left = mLo.left + (mHi.left - mLo.left) * t;
    const w = mLo.width + (mHi.width - mLo.width) * t;
    ink.style.width = w + "px";
    ink.style.transform = `translateX(${left}px)`;
    ink.style.opacity = "1";
    return;
  }
  const active = bar.querySelector("button.on");
  if (!active) {
    ink.style.opacity = "0";
    return;
  }
  const m = measureTabInkTarget(active, bar);
  ink.style.width = m.width + "px";
  ink.style.transform = `translateX(${m.left}px)`;
  ink.style.opacity = "1";
}

export function syncPaneHeight(animate) {
  const vp = $("paneViewport");
  const active = paneByTab(state.tab);
  const picker = $("picker");
  if (!vp || !active || (picker && picker.hidden)) return;
  const h = Math.max(120, active.offsetHeight || 0);
  if (!animate) {
    vp.classList.add("no-h-anim");
    vp.style.height = h + "px";
    void vp.offsetHeight;
    vp.classList.remove("no-h-anim");
  } else {
    runtime.lastTabAnimAt = Date.now();
    vp.style.height = h + "px";
  }
}

export function setTab(t, opts = {}) {
  const prev = state.tab;
  const idx = tabIndex(t);
  const nextTab = TABS[idx];
  state.tab = nextTab;
  renderSideFeed();
  const manageShortcut = $("manageShortcut");
  if (manageShortcut) manageShortcut.hidden = nextTab !== "roles";

  renderPaneIfDirty(nextTab);

  $all(".tabs [data-tab]").forEach((b) => {
    const on = b.getAttribute("data-tab") === nextTab;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
    b.setAttribute("tabindex", on ? "0" : "-1");
  });

  TABS.forEach((name) => {
    const p = paneByTab(name);
    const on = name === nextTab;
    if (!p) return;
    p.classList.toggle("pane-inactive", !on);
    p.setAttribute("aria-hidden", on ? "false" : "true");
    try {
      p.inert = !on;
    } catch (_) {}
  });

  const vp = $("paneViewport");
  const tr = $("paneTrack");
  if (vp) vp.scrollLeft = 0;
  if (tr) tr.style.transform = `translate3d(${-idx * 100}%,0,0)`;
  syncTabInk();
  syncPaneHeight(prev !== nextTab || !!opts.forceSnap);

  if (
    (nextTab === "queue" || nextTab === "act") &&
    (!data.lastBoard || Date.now() - data.boardFetchedAt > 4000)
  ) {
    loadBoard();
  }
  if (nextTab === "yield") {
    refreshDailyYieldCard(false);
    refreshResourceTrends(false);
  }
}

export function flashGroup(name) {
  const g =
    document.querySelector(`#paneQueue .q-group[data-group="${name}"]`) ||
    document.querySelector("#paneQueue .q-group");
  if (!g) return;
  g.scrollIntoView({ behavior: "smooth", block: "start" });
  const c = g.querySelector(".q-card");
  if (!c) return;
  c.classList.remove("flash");
  void c.offsetWidth;
  c.classList.add("flash");
  setTimeout(() => c.classList.remove("flash"), 1500);
}

export function gotoQueueGroup(name) {
  setTab("queue");
  setTimeout(() => flashGroup(name), 140);
}

function initTabKeyboardNav() {
  const bar = $("tabBar");
  if (!bar) return;
  bar.addEventListener("keydown", (e) => {
    const tabs = $all('[role="tab"]', bar);
    if (!tabs.length) return;
    const idx = tabs.indexOf(document.activeElement);
    if (idx < 0) return;
    let nextIdx = -1;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
    else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = tabs.length - 1;
    if (nextIdx >= 0) {
      e.preventDefault();
      const targetTab = tabs[nextIdx];
      setTab(targetTab.getAttribute("data-tab"));
      targetTab.focus();
    }
  });
}

function initSwipeCarousel() {
  const vp = $("paneViewport");
  const tr = $("paneTrack");
  const ink = $("tabInk");
  if (!vp || !tr) return;

  let sx = 0;
  let sy = 0;
  let dx = 0;
  let dy = 0;
  let startT = 0;
  let baseIdx = 0;
  let vpW = 0;
  let mode = "";

  function canSwipe(e) {
    if (e.touches.length !== 1 || state.managing || runtime.drag) return false;
    if ($("picker").hidden) return false;
    if (hasOpenSheet(true)) return false;
    if ($("filterMenu").classList.contains("show")) return false;
    if (e.target.closest("iframe,input,textarea,.handle,.switch,.sheet-tabs")) return false;
    return true;
  }

  function clearSwipe() {
    tr.classList.remove("swiping");
    if (ink) ink.classList.remove("swiping");
    runtime.swipeLockX = false;
    mode = "";
  }

  vp.addEventListener(
    "touchstart",
    (e) => {
      if (!canSwipe(e)) {
        mode = "";
        return;
      }
      const touchX = e.touches[0].clientX;
      const viewW = window.innerWidth || document.documentElement.clientWidth || 0;
      if (isEdgeBackGestureStart(touchX, viewW)) {
        mode = "";
        return;
      }
      sx = touchX;
      sy = e.touches[0].clientY;
      dx = 0;
      dy = 0;
      startT = Date.now();
      baseIdx = tabIndex(state.tab);
      vpW = vp.clientWidth || window.innerWidth || 375;
      mode = "pending";
    },
    { passive: true },
  );

  vp.addEventListener(
    "touchmove",
    (e) => {
      if (!mode || mode === "y" || e.touches.length !== 1) return;
      dx = e.touches[0].clientX - sx;
      dy = e.touches[0].clientY - sy;
      if (mode === "pending") {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
        if (Math.abs(dy) >= Math.abs(dx) * 0.85) {
          mode = "y";
          return;
        }
        if (Math.abs(dx) > Math.abs(dy) * 1.15) {
          mode = "x";
          runtime.swipeLockX = true;
          tr.classList.add("swiping");
          if (ink) ink.classList.add("swiping");
          TABS.forEach((n) => {
            renderPaneIfDirty(n);
            const p = paneByTab(n);
            if (p) p.classList.remove("pane-inactive");
          });
        } else {
          return;
        }
      }
      e.preventDefault();
      let eff = dx;
      if ((baseIdx === 0 && dx > 0) || (baseIdx === TABS.length - 1 && dx < 0)) {
        eff = dx * 0.28;
      }
      const tx = -baseIdx * vpW + eff;
      tr.style.transform = `translate3d(${tx}px,0,0)`;
      const progress = Math.max(0, Math.min(TABS.length - 1, baseIdx - eff / vpW));
      syncTabInk(progress);
    },
    { passive: false },
  );

  function onEnd() {
    if (mode !== "x") {
      clearSwipe();
      return;
    }
    clearSwipe();
    const dt = Math.max(1, Date.now() - startT);
    const vx = dx / dt;
    let target = baseIdx;
    if (dx < -vpW * 0.22 || (dx < -24 && vx < -0.35)) {
      target = Math.min(TABS.length - 1, baseIdx + 1);
    } else if (dx > vpW * 0.22 || (dx > 24 && vx > 0.35)) {
      target = Math.max(0, baseIdx - 1);
    }
    setTab(TABS[target], { forceSnap: true });
  }

  vp.addEventListener("touchend", onEnd, { passive: true });
  vp.addEventListener("touchcancel", onEnd, { passive: true });

  if ("ResizeObserver" in window) {
    const ro = new ResizeObserver((entries) => {
      if (mode === "x") return;
      const active = paneByTab(state.tab);
      for (let i = 0; i < entries.length; i++) {
        if (entries[i].target === active) {
          syncPaneHeight(Date.now() - runtime.lastTabAnimAt < 300);
          break;
        }
      }
    });
    TABS.forEach((n) => {
      const p = paneByTab(n);
      if (p) ro.observe(p);
    });
  }
}

function initPullToRefresh() {
  const ptr = $("ptr");
  const ptrText = $("ptrText");
  if (!ptr || !ptrText) return;
  let startX = null;
  let startY = null;
  let pulling = false;
  let refreshing = false;

  function eligible(e) {
    if (refreshing || runtime.drag || runtime.swipeLockX) return false;
    if ($("picker").hidden) return false;
    if (hasOpenSheet(true)) return false;
    if (window.scrollY > 0) return false;
    if (e.target.closest("iframe,.events,.filter-menu,input,textarea,.handle")) return false;
    return true;
  }

  function reset() {
    startX = null;
    startY = null;
    pulling = false;
    if (!refreshing) {
      ptr.classList.remove("go");
      ptr.style.height = "0px";
    }
  }

  document.addEventListener("touchcancel", reset, { passive: true });
  onPageActivityChange((active) => {
    if (!active) reset();
  });
  document.addEventListener(
    "visibilitychange",
    () => {
      if (!isPageActive()) reset();
    },
    { passive: true },
  );

  document.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches.length !== 1 || !eligible(e)) {
        startX = null;
        startY = null;
        return;
      }
      startX = e.touches[0].clientX;
      startY = e.touches[0].clientY;
      pulling = false;
    },
    { passive: true },
  );

  document.addEventListener(
    "touchmove",
    (e) => {
      if (startY === null || e.touches.length !== 1) return;
      if (runtime.swipeLockX) {
        reset();
        return;
      }
      const dx = Math.abs(e.touches[0].clientX - startX);
      const dy = e.touches[0].clientY - startY;
      if (dy <= 0 || window.scrollY > 0 || dx * 1.15 > dy) {
        reset();
        return;
      }
      if (dy > 8) {
        pulling = true;
        e.preventDefault();
        ptr.style.height = Math.min(dy * 0.55, 52) + "px";
        const syncStr = state.lastSyncAt ? " · 上次同步 " + hm(state.lastSyncAt) : "";
        ptrText.textContent = dy > 100 ? "松开刷新" : "下拉刷新" + syncStr;
      }
    },
    { passive: false },
  );

  document.addEventListener(
    "touchend",
    async () => {
      if (startY === null) return;
      const h = parseFloat(ptr.style.height || "0");
      const wasPulling = pulling;
      startX = null;
      startY = null;
      pulling = false;
      if (!wasPulling || h < 44) {
        ptr.style.height = "0px";
        return;
      }
      refreshing = true;
      ptr.classList.add("go");
      ptr.style.height = "40px";
      ptrText.textContent = "正在同步调度状态…";
      const safety = setTimeout(() => {
        refreshing = false;
        ptr.classList.remove("go");
        ptr.style.height = "0px";
      }, 8000);
      try {
        // Deliberately do NOT reload the embedded scrcpy iframe on pull-to-refresh
        const jobs = [
          refreshAll(state.binOpen || state.managing),
          refreshDailyYieldCard(true),
          refreshResourceTrends(true),
        ];
        if (state.digestOpen) jobs.push(refreshSystemHealth(true));
        await Promise.all(jobs);
        if (data.boardErrText) {
          toast("部分状态同步失败，请稍后重试");
        } else {
          toast("已同步最新状态 · 刚刚");
        }
      } catch (err) {
        if (!err || !err.isAuthExpired) {
          toast("同步失败：" + ((err && err.message) || "请稍后重试"));
        }
      } finally {
        clearTimeout(safety);
        refreshing = false;
        ptr.classList.remove("go");
        ptr.style.height = "0px";
      }
    },
    { passive: true },
  );
}

function initStickyToolbar() {
  if ("IntersectionObserver" in window) {
    const io = new IntersectionObserver(
      (en) => {
        const picker = $("picker");
        if (picker && !picker.hidden) {
          $("toolbar").classList.toggle("compact", !en[0].isIntersecting);
        }
      },
      { rootMargin: "-48px 0px 0px 0px" },
    );
    io.observe($("ctrlCard"));
  } else {
    window.addEventListener(
      "scroll",
      () => {
        const picker = $("picker");
        if (picker && !picker.hidden) {
          $("toolbar").classList.toggle("compact", window.scrollY > 80);
        }
      },
      { passive: true },
    );
  }
}

export function initTabsAndGestures() {
  initTabKeyboardNav();
  initSwipeCarousel();
  initPullToRefresh();
  initStickyToolbar();

  window.addEventListener("resize", () => {
    fitMid();
    syncTabInk();
    syncPaneHeight(false);
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      syncTabInk();
      syncPaneHeight(false);
    });
  }
}
