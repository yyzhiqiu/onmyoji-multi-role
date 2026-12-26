export const EDGE_BACK_GUARD_PX = 28;

export function isEdgeBackGestureStart(clientX, viewportWidth, guardPx = EDGE_BACK_GUARD_PX) {
  if (!Number.isFinite(clientX) || !Number.isFinite(viewportWidth)) return false;
  if (viewportWidth <= guardPx * 2) return false;
  return clientX <= guardPx || clientX >= viewportWidth - guardPx;
}

/**
 * Decide which single workbench layer should consume a back gesture or Escape key.
 * Returns null when the workbench is already at its root view and the caller
 * (e.g. portal shell / Android WebView) should handle navigation instead.
 */
export function resolveWorkbenchBackAction({
  hasOverlay = false,
  hasOpenMenu = false,
  inRoleView = false,
  hasTask = false,
  hasCatalogSearch = false,
  isManaging = false,
  isPreviewOpen = false,
  trigger = "back",
} = {}) {
  if (hasOverlay) return "close_overlay";
  if (hasOpenMenu) return "close_menu";
  if (inRoleView) {
    if (hasTask) return "close_task";
    if (trigger === "escape" && hasCatalogSearch) return "clear_search";
    return "close_role";
  }
  if (isManaging) return "exit_managing";
  if (trigger === "back" && isPreviewOpen) return "close_preview";
  return null;
}

/**
 * Decide browser History API interaction for role/task navigation.
 * When embedded inside the ops portal iframe, never push to joint session history
 * so parent WebView.canGoBack() stays clean and hidden iframes never hijack back.
 */
export function planHistoryStep({ inPortal = false, historyDepth = 0, action = "push" } = {}) {
  if (inPortal) {
    return { op: "none", nextDepth: 0 };
  }
  const cur = Math.max(0, Number.isFinite(historyDepth) ? Math.floor(historyDepth) : 0);
  if (action === "push") {
    return { op: "push", nextDepth: cur + 1 };
  }
  if (action === "back") {
    if (cur > 0) {
      return { op: "back", nextDepth: cur - 1 };
    }
    return { op: "replace", nextDepth: 0 };
  }
  return { op: "none", nextDepth: cur };
}
