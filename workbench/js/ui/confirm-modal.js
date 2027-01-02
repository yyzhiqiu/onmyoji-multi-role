import { $ } from "./dom.js";
import { closeOverlay, openOverlay, registerOverlay } from "./overlay.js";

let pendingResolve = null;

function settle(result) {
  const resolve = pendingResolve;
  pendingResolve = null;
  if (typeof resolve === "function") {
    resolve(Boolean(result));
  }
}

export function confirmDialog({
  title = "确认操作",
  message = "",
  detail = "",
  confirmText = "确认",
  cancelText = "取消",
  tone = "primary",
} = {}) {
  const modal = $("confirmModal");
  if (!modal) return Promise.resolve(false);

  if (pendingResolve) {
    settle(false);
  }

  const titleEl = $("confirmTitle");
  const msgEl = $("confirmMessage");
  const detailEl = $("confirmDetail");
  const okBtn = $("confirmOk");
  const cancelBtn = $("confirmCancel");

  if (titleEl) titleEl.textContent = title || "确认操作";
  if (msgEl) {
    msgEl.textContent = message || "";
    msgEl.hidden = !message;
  }
  if (detailEl) {
    detailEl.textContent = detail || "";
    detailEl.hidden = !detail;
  }

  const isDanger = tone === "danger";
  if (okBtn) {
    okBtn.textContent = confirmText || "确认";
    okBtn.classList.toggle("danger", isDanger);
  }
  if (cancelBtn) {
    cancelBtn.textContent = cancelText || "取消";
  }

  return new Promise((resolve) => {
    pendingResolve = resolve;
    openOverlay("confirmModal", {
      initialFocusEl: isDanger ? cancelBtn : okBtn,
    });
  });
}

export function initConfirmModal() {
  registerOverlay("confirmModal", {
    isFullscreen: true,
    onClose() {
      settle(false);
    },
  });

  const modal = $("confirmModal");
  const okBtn = $("confirmOk");
  const cancelBtn = $("confirmCancel");

  if (okBtn) {
    okBtn.addEventListener("click", () => {
      settle(true);
      closeOverlay("confirmModal", { skipCallback: true });
    });
  }
  if (cancelBtn) {
    cancelBtn.addEventListener("click", () => {
      settle(false);
      closeOverlay("confirmModal", { skipCallback: true });
    });
  }
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) {
        settle(false);
        closeOverlay("confirmModal", { skipCallback: true });
      }
    });
  }
}
