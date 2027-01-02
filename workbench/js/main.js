import { resolveWorkbenchBackAction } from "./core/back-nav.js";
import { mdHm } from "./core/format.js";
import { findDiagnosticShots, getRoleDiagnostics } from "./core/ops-model.js";
import { hasNotice } from "./core/selectors.js";
import { closeFilterMenu, initActivityPane, renderActivity } from "./features/activity-pane.js";
import { configureCtrlCard, initCtrlCard, renderCtrlCard, renderHeartbeat } from "./features/ctrl-card.js";
import {
  initOverviewChrome,
  refreshDailyYieldCard,
  renderDailyYieldCard,
  renderProgressPanel,
} from "./features/overview-widgets.js";
import {
  focusResourceTrend,
  initResourceTrends,
  refreshResourceTrends,
  renderResourceTrends,
} from "./features/resource-trends.js";
import { initPreview, openPreviewAndScroll, setPreviewOpen } from "./features/preview.js";
import { renderQueue } from "./features/queue-pane.js";
import {
  closeRoleView,
  closeRvMoreMenu,
  closeRvRoleMenu,
  configureRoleCatalog,
  initRoleCatalog,
  openRoleView,
  renderRvCatalog,
  renderRvHeader,
  renderRvHero,
  stopRvPolling,
  tickRvCountdowns,
} from "./features/role-catalog.js";
import {
  archiveRole,
  configureRolesPane,
  highlightExceptions,
  initRolesPane,
  moveRoleByDelta,
  renderDigest,
  renderRoles,
  restoreRole,
  setManaging,
  toggleSchedule,
} from "./features/roles-pane.js";
import { initScan, stopScanUi, syncScanFromText } from "./features/scan.js";
import {
  gotoQueueGroup,
  initTabsAndGestures,
  setTab,
  syncPaneHeight,
  syncTabInk,
} from "./features/tabs-gestures.js";
import {
  closeTaskDetail,
  confirmLeaveDirtyTask,
  configureTaskEditor,
  initTaskEditor,
  openTaskDetail,
  renderRvTask,
} from "./features/task-editor.js";
import { hydrateCache, loadDigestOpen, saveDigestOpen } from "./services/cache.js";
import {
  initVisibilityLifecycle,
  loadBoard,
  loadCatalog,
  pauseClock,
  refreshAll,
  registerPollerHooks,
  stopBoardPolling,
} from "./services/poller.js";
import {
  closeCheckSheet,
  configureCheckSheet,
  initCheckSheet,
  openCheckSheet,
  openShotFull,
  openShotGallery,
} from "./sheets/check-sheet.js";
import { initCopySheet, openCopySheet } from "./sheets/copy-sheet.js";
import { initDokanSheet, openDokanSheet } from "./sheets/dokan-sheet.js";
import { initLogSheet, openLogSheet } from "./sheets/log-sheet.js";
import {
  configureMatrixSheet,
  initMatrixSheet,
  openMatrixSheet,
  refreshMatrixSheetIfOpen,
} from "./sheets/matrix-sheet.js";
import { initNotifySheet, openNotifySheet } from "./sheets/notify-sheet.js";
import {
  clearManualAuth,
  configureReauthSheet,
  initReauthSheet,
  openReauthSheet,
} from "./sheets/reauth-sheet.js";
import {
  configureQuietSheet,
  initQuietSheet,
  openQuietSheet,
} from "./sheets/quiet-sheet.js";
import { initRenameModal, openRenameModal } from "./sheets/rename-modal.js";
import {
  api,
  data,
  homeUrl,
  loginUrl,
  onAuthExpired,
  roleById,
  runtime,
  rvState,
  rvTr,
  state,
} from "./state/store.js";
import { $, showAuthExpiredBanner, showErr } from "./ui/dom.js";
import { initConfirmModal } from "./ui/confirm-modal.js";
import { moonSvg, sunSvg } from "./ui/icons.js";
import { closeAllOverlays, closeTopOverlay, hasOpenSheet, initOverlaySystem } from "./ui/overlay.js";
import { toast } from "./ui/toast.js";

function syncRoleViewHeaderAndHero() {
  renderRvHeader();
  renderRvHero();
}

function wireModuleCallbacks() {
  registerPollerHooks({
    renderCtrlCard,
    renderHeartbeat,
    renderRoles: () => {
      renderRoles();
      refreshMatrixSheetIfOpen();
    },
    renderQueue,
    renderActivity,
    renderYield: () => {
      renderDailyYieldCard();
      renderResourceTrends();
    },
    syncScanFromText,
    tickRvCountdowns,
  });

  configureMatrixSheet({
    openTask(pid, task) {
      openRoleView(pid, { push: true, task: task || null });
    },
  });

  configureCtrlCard({
    syncTabInk,
    openCheckSheet,
    openReauthSheet,
  });

  configureRolesPane({
    setTab,
    syncPaneHeight,
    openCheckSheet,
    onRoleViewSync: syncRoleViewHeaderAndHero,
  });

  configureRoleCatalog({
    openTaskDetail,
    closeTaskDetail,
    renderRvTask,
    confirmLeaveDirtyTask,
    openCheckSheet,
    openReauthSheet,
    openQuietSheet,
    openNotifySheet,
    openLogSheet,
    toggleSchedule,
    initPicker,
  });

  configureTaskEditor({
    openCopySheet,
    openQuietSheet,
  });

  configureCheckSheet({
    openReauth: openReauthSheet,
    clearManualAuth,
    onRoleViewSync: syncRoleViewHeaderAndHero,
  });

  configureReauthSheet({
    onRoleViewSync: syncRoleViewHeaderAndHero,
    onOpenPreview: openPreviewAndScroll,
    onCloseCheckSheet: closeCheckSheet,
  });

  configureQuietSheet({
    closeRvRoleMenu,
    onQuietSaved() {
      renderRvHero();
      if (rvState.task) renderRvTask();
      else renderRvCatalog();
    },
  });

  onAuthExpired((err) => {
    stopBoardPolling();
    stopRvPolling();
    stopScanUi();
    pauseClock();
    showAuthExpiredBanner(
      (err && err.loginUrl) || loginUrl,
      (err && err.message) || "登录会话已过期，实时轮询已暂停。",
    );
  });
}

function bindGlobalClicks() {
  document.addEventListener("click", (e) => {
    const st = e.target.closest("[data-stat]");
    if (st) {
      const k = st.getAttribute("data-stat");
      clearTimeout(runtime.flashTimer);
      if (k === "run") {
        state.statActive = "run";
        renderCtrlCard();
        gotoQueueGroup("running");
        runtime.flashTimer = setTimeout(() => {
          state.statActive = null;
          renderCtrlCard();
        }, 1600);
      } else if (k === "due") {
        state.statActive = "due";
        renderCtrlCard();
        gotoQueueGroup("due");
        runtime.flashTimer = setTimeout(() => {
          state.statActive = null;
          renderCtrlCard();
        }, 1600);
      } else if (k === "res") {
        state.filterRestricted = !state.filterRestricted;
        state.roleFilter = state.filterRestricted ? "restricted" : "all";
        state.statActive = state.filterRestricted ? "res" : null;
        setTab("roles");
        renderCtrlCard();
        renderRoles();
        syncPaneHeight(false);
        if (state.filterRestricted) {
          toast("已筛选受限与待核对角色");
          setTimeout(highlightExceptions, 80);
        } else {
          $("rolesCard").scrollIntoView({ behavior: "smooth", block: "center" });
        }
      } else if (k === "role") {
        state.filterRestricted = false;
        state.roleFilter = "all";
        state.statActive = null;
        setTab("roles");
        renderCtrlCard();
        renderRoles();
        syncPaneHeight(false);
        $("rolesCard").scrollIntoView({ behavior: "smooth", block: "center" });
      }
      return;
    }

    const tb = e.target.closest("[data-tab]");
    if (tb) {
      setTab(tb.getAttribute("data-tab"));
      return;
    }

    const qRef = e.target.closest("#btnQueueRefresh");
    if (qRef && !data.queueRefreshing) {
      data.queueRefreshing = true;
      qRef.classList.add("spinning");
      qRef.disabled = true;
      refreshAll(false)
        .then(() => toast("已同步最新队列"))
        .catch(() => toast("同步失败，请稍后重试"))
        .finally(() => {
          data.queueRefreshing = false;
          renderQueue();
        });
      return;
    }

    const ra = e.target.closest("[data-reauth]");
    if (ra) {
      e.stopPropagation();
      openReauthSheet(roleById(ra.getAttribute("data-reauth")), false);
      return;
    }

    const qo = e.target.closest("[data-quiet-open]");
    if (qo) {
      e.stopPropagation();
      openQuietSheet(null, qo.getAttribute("data-quiet-open"));
      return;
    }

    const ck = e.target.closest("[data-check]");
    if (ck) {
      e.stopPropagation();
      openCheckSheet(roleById(ck.getAttribute("data-check")), false);
      return;
    }

    const sw = e.target.closest("[data-switch]");
    if (sw) {
      toggleSchedule(sw.getAttribute("data-switch"));
      return;
    }

    const mu = e.target.closest("[data-move-up]");
    if (mu && !mu.disabled) {
      moveRoleByDelta(mu.getAttribute("data-move-up"), -1);
      return;
    }

    const md = e.target.closest("[data-move-down]");
    if (md && !md.disabled) {
      moveRoleByDelta(md.getAttribute("data-move-down"), 1);
      return;
    }

    const rn = e.target.closest("[data-rename]");
    if (rn) {
      openRenameModal(rn.getAttribute("data-rename"));
      return;
    }

    const ar = e.target.closest("[data-archive]");
    if (ar) {
      archiveRole(ar.getAttribute("data-archive"));
      return;
    }

    const rs = e.target.closest("[data-restore]");
    if (rs) {
      rs.disabled = true;
      restoreRole(rs.getAttribute("data-restore"));
      return;
    }

    const op = e.target.closest("[data-open]");
    if (op && !state.managing) {
      const pid = op.getAttribute("data-open");
      const card = op.closest(".role");
      if (card) {
        card.classList.add("opening");
        const ch = card.querySelector(".role-chev");
        if (ch) ch.innerHTML = '<span class="spin-xs"></span>';
      }
      requestAnimationFrame(() => openRoleView(pid, { push: true }));
      return;
    }

    const galleryTrigger = e.target.closest("[data-open-shot-gallery]");
    if (galleryTrigger) {
      e.stopPropagation();
      const spec = galleryTrigger.getAttribute("data-open-shot-gallery") || "";
      const sep = spec.indexOf(":");
      const gPid = sep > 0 ? spec.slice(0, sep) : "";
      const gTask = sep > 0 ? spec.slice(sep + 1) : "";
      const diagMap = data.lastBoard && data.lastBoard.diagnostics;
      let list = gPid && gTask ? findDiagnosticShots(diagMap, gPid, gTask) : [];
      let startIdx = 0;
      if (gPid && gTask && gTask.startsWith("Dokan_")) {
        const allDokan = findDiagnosticShots(diagMap, gPid, "Dokan");
        if (allDokan.length) {
          list = allDokan;
          const hit = allDokan.findIndex((it) => it.task === gTask);
          if (hit >= 0) startIdx = hit;
        }
      } else if (gPid && !list.length) {
        list = getRoleDiagnostics(diagMap, gPid);
      }
      if (list.length) {
        openShotGallery(
          list.map((it) => ({
            url: api.diagShotUrl(gPid, it.task, it.at),
            label: rvTr(it.task, it.task),
            stamp: it.at ? mdHm(it.at) : "",
          })),
          startIdx,
        );
        return;
      }
      const fallbackUrl = galleryTrigger.getAttribute("data-open-shot-url");
      if (fallbackUrl) openShotFull(fallbackUrl);
      return;
    }

    const shotTrigger = e.target.closest("[data-open-shot-url]");
    if (shotTrigger) {
      e.stopPropagation();
      const url = shotTrigger.getAttribute("data-open-shot-url");
      if (url) openShotFull(url);
      return;
    }

    const dgTab = e.target.closest("[data-digest-tab]");
    if (dgTab) {
      const nextTab = dgTab.getAttribute("data-digest-tab");
      if (nextTab === "digest" || nextTab === "health") {
        state.digestTab = nextTab;
        renderProgressPanel();
        renderDigest();
      }
      return;
    }

    const dgTog = e.target.closest("[data-digest-toggle], #dailyProgress");
    if (dgTog) {
      state.digestOpen = !state.digestOpen;
      if (state.digestOpen) state.digestTab = "digest";
      saveDigestOpen(state.digestOpen);
      renderProgressPanel();
      renderDigest();
      return;
    }

    const dkOpen = e.target.closest("[data-open-dokan-report]");
    if (dkOpen) {
      openDokanSheet();
      return;
    }

    const ysFocus = e.target.closest("[data-ys-focus-pid]");
    if (ysFocus) {
      focusResourceTrend({
        pid: ysFocus.getAttribute("data-ys-focus-pid") || "all",
        metric: ysFocus.getAttribute("data-ys-focus-metric") || "",
      });
      return;
    }

    const rfChip = e.target.closest("[data-role-filter]");
    if (rfChip) {
      const nextRf = rfChip.getAttribute("data-role-filter");
      state.roleFilter = nextRf || "all";
      state.filterRestricted = state.roleFilter === "restricted";
      state.statActive = state.filterRestricted ? "res" : null;
      renderCtrlCard();
      renderRoles();
      syncPaneHeight(false);
      return;
    }

    const qChip = e.target.closest("[data-q-role]");
    if (qChip) {
      state.queueRole = qChip.getAttribute("data-q-role") || "all";
      renderQueue();
      syncPaneHeight(false);
      return;
    }

    const qLog = e.target.closest("[data-q-log]");
    if (qLog) {
      e.stopPropagation();
      openLogSheet(qLog.getAttribute("data-q-log"));
      return;
    }

    const qOpen = e.target.closest("[data-q-open-pid]");
    if (qOpen) {
      const qPid = qOpen.getAttribute("data-q-open-pid");
      const qTask = qOpen.getAttribute("data-q-open-task") || null;
      if (qPid) openRoleView(qPid, { push: true, task: qTask });
      return;
    }

    const pm = e.target.closest(".planMore");
    if (pm) {
      state.planExpanded = !state.planExpanded;
      renderQueue();
      syncPaneHeight(false);
      return;
    }

    const am = e.target.closest(".actMore");
    if (am) {
      state.actShown += 8;
      renderActivity();
      syncPaneHeight(false);
      return;
    }

    const fr = e.target.closest("[data-frole]");
    if (fr) {
      state.actRole = fr.getAttribute("data-frole");
      state.actShown = 8;
      data.actFiltering = true;
      closeFilterMenu();
      renderActivity();
      loadBoard();
      return;
    }

    const ac = e.target.closest("[data-act]");
    if (ac && data.lastBoard && Array.isArray(data.lastBoard.logs)) {
      const ev = data.lastBoard.logs[Number(ac.getAttribute("data-act"))];
      if (ev) {
        const rr = roleById(ev.pid);
        if ((ev.level === "异常" || ev.level === "提醒") && hasNotice(rr)) {
          openCheckSheet(rr, false);
        } else {
          openLogSheet(ev.pid);
        }
      }
      return;
    }

    if (e.target.closest("#trackRun")) {
      gotoQueueGroup("running");
      return;
    }
    const nb = e.target.closest("#nextBar");
    if (nb) {
      gotoQueueGroup(nb.getAttribute("data-next-due") === "1" ? "due" : "plan");
      return;
    }
    const ti = e.target.closest("#trackIdle");
    if (ti) {
      gotoQueueGroup(ti.getAttribute("data-next-due") === "1" ? "due" : "plan");
      return;
    }

    if (!e.target.closest("#actTools")) closeFilterMenu();
    if (!e.target.closest("#rvRoleMenuBtn,#rvRoleMenu")) closeRvRoleMenu();
    if (!e.target.closest("#toolsMenuWrap")) closeToolsMenu();
    if (!e.target.closest("#rvMoreWrap")) closeRvMoreMenu();
  });
}

function closeToolsMenu(restoreFocus = false) {
  const m = $("toolsMenu");
  const b = $("btnToolsMenu");
  if (!m || !b) return;
  const wasOpen = m.classList.contains("show");
  m.classList.remove("show");
  b.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) b.focus();
}

function hasOpenMenu() {
  return !!(
    ($("toolsMenu") && $("toolsMenu").classList.contains("show")) ||
    ($("rvMoreMenu") && $("rvMoreMenu").classList.contains("show")) ||
    ($("rvRoleMenu") && $("rvRoleMenu").classList.contains("show")) ||
    ($("filterMenu") && $("filterMenu").classList.contains("show"))
  );
}

function closeOpenMenu(restoreFocus = false) {
  if ($("toolsMenu") && $("toolsMenu").classList.contains("show")) {
    closeToolsMenu(restoreFocus);
    return true;
  }
  if ($("rvMoreMenu") && $("rvMoreMenu").classList.contains("show")) {
    closeRvMoreMenu(restoreFocus);
    return true;
  }
  if ($("rvRoleMenu") && $("rvRoleMenu").classList.contains("show")) {
    closeRvRoleMenu(restoreFocus);
    return true;
  }
  if ($("filterMenu") && $("filterMenu").classList.contains("show")) {
    closeFilterMenu(restoreFocus);
    return true;
  }
  return false;
}

function handleWorkbenchBack(trigger = "back") {
  const rv = $("roleview");
  const inRoleView = !!(rv && !rv.hidden);
  const catalog = $("rvCatalog");
  const action = resolveWorkbenchBackAction({
    hasOverlay: hasOpenSheet(true),
    hasOpenMenu: hasOpenMenu(),
    inRoleView,
    hasTask: Boolean(rvState.task),
    hasCatalogSearch: Boolean(catalog && !catalog.hidden && rvState.search),
    isManaging: Boolean(state.managing),
    isPreviewOpen: Boolean(state.previewOpen),
    trigger,
  });
  switch (action) {
    case "close_overlay":
      return closeTopOverlay();
    case "close_menu":
      return closeOpenMenu(trigger === "escape");
    case "clear_search":
      rvState.search = "";
      if ($("rvSearch")) {
        $("rvSearch").value = "";
        $("rvSearch").blur();
      }
      renderRvCatalog();
      return true;
    case "close_task":
      closeTaskDetail();
      return true;
    case "close_role":
      closeRoleView();
      return true;
    case "exit_managing":
      setManaging(false);
      return true;
    case "close_preview": {
      const slot = $("previewSlot");
      const frame = slot && slot.querySelector("iframe");
      if (frame && frame.contentWindow) {
        try {
          if (typeof frame.contentWindow.__opsHandleBack === "function" && frame.contentWindow.__opsHandleBack()) {
            return true;
          }
        } catch (_) {}
      }
      setPreviewOpen(false);
      return true;
    }
    default:
      return false;
  }
}

function bindGlobalKeyboardAndToolbar() {
  window.__opsHandleBack = () => handleWorkbenchBack("back");

  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const inEdit =
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      (e.target && e.target.isContentEditable);
    const modalOpen = hasOpenSheet(true);

    if (e.key === "Escape") {
      handleWorkbenchBack("escape");
      return;
    }

    if (inEdit || modalOpen || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "/" && !$("roleview").hidden && !$("rvCatalog").hidden && $("rvSearch")) {
      e.preventDefault();
      $("rvSearch").focus();
      return;
    }
    if (e.key === "r" || e.key === "R") {
      if (!$("picker").hidden && $("btnRefresh")) {
        e.preventDefault();
        $("btnRefresh").click();
      } else if (!$("roleview").hidden && !$("rvCatalog").hidden && $("rvRefreshBtn")) {
        e.preventDefault();
        $("rvRefreshBtn").click();
      } else if (!$("roleview").hidden && !$("rvTask").hidden && $("rvTaskRefresh")) {
        e.preventDefault();
        $("rvTaskRefresh").click();
      }
    }
  });

  const btnToolsMenu = $("btnToolsMenu");
  const toolsMenu = $("toolsMenu");
  if (btnToolsMenu && toolsMenu) {
    btnToolsMenu.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !toolsMenu.classList.contains("show");
      toolsMenu.classList.toggle("show", willOpen);
      btnToolsMenu.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
  }

  const btnDokanReport = $("btnDokanReport");
  if (btnDokanReport) {
    btnDokanReport.addEventListener("click", () => {
      closeToolsMenu();
      openDokanSheet();
    });
  }

  const btnNotify = $("btnNotify");
  if (btnNotify) {
    btnNotify.addEventListener("click", () => {
      closeToolsMenu();
      openNotifySheet();
    });
  }

  const btnMatrix = $("btnMatrix");
  if (btnMatrix) {
    btnMatrix.addEventListener("click", () => {
      closeToolsMenu();
      openMatrixSheet();
    });
  }

  const btnManage = $("btnManage");
  if (btnManage) {
    btnManage.addEventListener("click", () => {
      closeToolsMenu();
    });
  }

  const btnRefresh = $("btnRefresh");
  if (btnRefresh) {
    btnRefresh.addEventListener("click", async () => {
      if (btnRefresh.disabled) return;
      btnRefresh.disabled = true;
      btnRefresh.classList.add("spinning");
      try {
        await Promise.all([
          refreshAll(false),
          refreshDailyYieldCard(true),
          refreshResourceTrends(true),
        ]);
        if (data.boardErrText) {
          toast("部分状态同步失败，请稍后重试");
        } else {
          toast("已同步最新状态");
        }
      } catch (err) {
        if (!err || !err.isAuthExpired) {
          toast("刷新失败：" + ((err && err.message) || "请稍后重试"));
        }
      } finally {
        btnRefresh.classList.remove("spinning");
        btnRefresh.disabled = false;
      }
    });
  }

  // Theme toggle (standalone only)
  const btnTheme = $("btnTheme");
  function syncThemeBtn() {
    if (!btnTheme) return;
    const dark =
      document.documentElement.getAttribute("data-theme") === "dark" &&
      !document.documentElement.classList.contains("in-portal");
    const label = dark ? "切换浅色模式" : "切换深色模式";
    btnTheme.title = label;
    btnTheme.setAttribute("aria-label", label);
    const ico = $("btnThemeIcon");
    const lbl = $("btnThemeLabel");
    if (ico) ico.innerHTML = dark ? sunSvg(15) : moonSvg(15);
    if (lbl) lbl.textContent = dark ? "浅色模式" : "深色模式";
  }
  if (btnTheme) {
    syncThemeBtn();
    btnTheme.addEventListener("click", () => {
      closeToolsMenu();
      const root = document.documentElement;
      if (root.classList.contains("in-portal")) return;
      const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      if (next === "dark") root.setAttribute("data-theme", "dark");
      else root.removeAttribute("data-theme");
      const m = document.querySelector('meta[name="color-scheme"]');
      if (m) m.setAttribute("content", next);
      const tc = document.querySelector('meta[name="theme-color"]');
      if (tc) tc.setAttribute("content", next === "dark" ? "#101a1d" : "#f5f8f8");
      try {
        localStorage.setItem("oas-theme-v1", next);
      } catch (_) {}
      syncThemeBtn();
    });
  }

  window.addEventListener("popstate", (ev) => {
    rvState.historyDepth =
      ev && ev.state && typeof ev.state.depth === "number" ? Math.max(0, ev.state.depth) : 0;
    // Bug #7 fix: close ALL overlays including quietSheet & shotFull on popstate!
    closeAllOverlays();
    closeToolsMenu();
    closeRvMoreMenu();
    closeRvRoleMenu();
    closeFilterMenu();
    const sp = new URL(location.href).searchParams;
    const pid = sp.get("role");
    const task = sp.get("task");
    if (!pid) {
      closeRoleView({ skipPush: true, force: true });
    } else if (rvState.pid === pid && rvState.summary) {
      if (task) openTaskDetail(task, { skipPush: true });
      else closeTaskDetail({ skipPush: true, force: true });
    } else {
      openRoleView(pid, { push: false, task });
    }
  });
}

async function initPicker() {
  rvState.pickerBooted = true;
  $("picker").hidden = false;
  state.digestOpen = loadDigestOpen();
  hydrateCache();
  renderCtrlCard();
  renderRoles();
  renderQueue();
  renderActivity();
  setTab(location.hash === "#schedule" ? "queue" : "roles");
  requestAnimationFrame(() => {
    syncTabInk();
    syncPaneHeight(false);
  });
  await Promise.all([loadCatalog(false), loadBoard()]);
}

async function boot() {
  wireModuleCallbacks();
  initOverlaySystem();
  initConfirmModal();
  initPreview();
  initScan();
  initCtrlCard();
  initOverviewChrome({ setTab, renderRoles, saveDigestOpen });
  initRolesPane();
  initActivityPane();
  initTabsAndGestures();
  initRoleCatalog();
  initTaskEditor();
  initCheckSheet();
  initReauthSheet();
  initCopySheet();
  initQuietSheet();
  initNotifySheet();
  initDokanSheet();
  initResourceTrends();
  initLogSheet();
  initMatrixSheet();
  initRenameModal();
  bindGlobalClicks();
  bindGlobalKeyboardAndToolbar();
  initVisibilityLifecycle();

  const authLink = $("authBannerLink");
  if (authLink) authLink.href = loginUrl;

  const sp = new URL(location.href).searchParams;
  const roleParam = sp.get("role");
  const taskParam = sp.get("task");
  if (!roleParam) {
    await initPicker();
    return;
  }
  await openRoleView(roleParam, { push: false, task: taskParam });
}

boot().catch((e) => {
  const sp = new URL(location.href).searchParams;
  const roleParam = sp.get("role");
  if ($("picker").hidden && !roleParam) $("picker").hidden = false;
  if (e && e.isAuthExpired) return;
  showErr((e && e.message) || "加载失败，请刷新重试");
  if (roleParam) {
    const el = $("error");
    el.hidden = false;
    el.append(" ", Object.assign(document.createElement("a"), { href: homeUrl, textContent: "返回角色列表" }));
  }
});
