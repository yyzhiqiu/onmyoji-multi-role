import { state } from "../state/store.js";
import { $ } from "../ui/dom.js";
import { toast } from "../ui/toast.js";

let previewUnmountTimer = null;
let previewSafetyTimer = null;

function mountPreview(immediateUnmount = false) {
  const slot = $("previewSlot");
  if (!slot) return;
  clearTimeout(previewUnmountTimer);
  clearTimeout(previewSafetyTimer);
  if (!state.previewOpen) {
    if (immediateUnmount) {
      slot.classList.remove("loaded");
      slot.replaceChildren();
      return;
    }
    previewUnmountTimer = setTimeout(() => {
      if (!state.previewOpen) {
        slot.classList.remove("loaded");
        slot.replaceChildren();
      }
    }, 280);
    return;
  }
  if (slot.firstElementChild) return;
  slot.classList.remove("loaded");
  slot.style.aspectRatio = "16/9";
  const loader = document.createElement("div");
  loader.className = "scr-loader";
  loader.innerHTML = '<span class="spin-sm"></span><span>正在连接模拟器画面流…</span>';
  const frame = document.createElement("iframe");
  frame.title = "模拟器实时画面与操作";
  frame.allowFullscreen = true;
  frame.addEventListener("load", () => {
    slot.classList.add("loaded");
    clearTimeout(previewSafetyTimer);
  });
  frame.src = window.__OAS_PREVIEW_URL__ || "/android/preview";
  slot.append(loader, frame);
  previewSafetyTimer = setTimeout(() => {
    slot.classList.add("loaded");
  }, 3500);
}

export function setPreviewOpen(open, opts = {}) {
  state.previewOpen = !!open;
  const acc = $("previewAcc");
  const btn = $("btnScreen");
  if (acc) acc.classList.toggle("open", state.previewOpen);
  if (btn) {
    btn.classList.toggle("on", state.previewOpen);
    btn.setAttribute("aria-expanded", state.previewOpen ? "true" : "false");
  }
  mountPreview(Boolean(opts && opts.immediate));
}

export function openPreviewAndScroll() {
  setPreviewOpen(true);
  const acc = $("previewAcc");
  if (acc) acc.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

export function initPreview() {
  const btnScreen = $("btnScreen");
  if (btnScreen) {
    btnScreen.addEventListener("click", () => setPreviewOpen(!state.previewOpen));
  }

  const btnRefresh = $("btnShotRefresh");
  if (btnRefresh) {
    btnRefresh.addEventListener("click", () => {
      const slot = $("previewSlot");
      const f = slot && slot.querySelector("iframe");
      if (f && f.contentWindow) {
        slot.classList.remove("loaded");
        clearTimeout(previewSafetyTimer);
        previewSafetyTimer = setTimeout(() => {
          slot.classList.add("loaded");
        }, 3500);
        f.contentWindow.location.reload();
        toast("已刷新模拟器画面");
      }
    });
  }

  const btnClose = $("btnShotClose");
  if (btnClose) {
    btnClose.addEventListener("click", () => {
      setPreviewOpen(false);
      toast("已收起预览，画面流已释放");
    });
  }

  window.addEventListener("message", (ev) => {
    const slot = $("previewSlot");
    const f = slot && slot.querySelector("iframe");
    if (!f || ev.origin !== location.origin || ev.source !== f.contentWindow) return;
    if (!ev.data || ev.data.type !== "android-preview-height") return;
    const h = ev.data.height;
    if (Number.isFinite(h) && h > 0 && h <= 4096) {
      slot.style.aspectRatio = "auto";
      f.style.height = Math.ceil(h) + "px";
      slot.classList.add("loaded");
    }
  });

  window.addEventListener("pagehide", () => {
    if (state.previewOpen) {
      state.previewOpen = false;
      const acc = $("previewAcc");
      const slot = $("previewSlot");
      if (acc) acc.classList.remove("open");
      if (slot) slot.replaceChildren();
    }
  });
}
