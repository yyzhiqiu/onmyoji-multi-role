import { $ } from "./dom.js";

let toastTimer = null;
let toastRemainingMs = 0;
let toastStartedAt = 0;
let toastPaused = false;
let toastEventsBound = false;

function scheduleHide(ms) {
  clearTimeout(toastTimer);
  toastRemainingMs = ms;
  toastStartedAt = Date.now();
  toastTimer = setTimeout(hideToast, ms);
}

function bindToastHoverPause(t) {
  if (toastEventsBound || !t) return;
  toastEventsBound = true;
  const pause = () => {
    if (!toastTimer || toastPaused) return;
    toastPaused = true;
    const elapsed = Date.now() - toastStartedAt;
    toastRemainingMs = Math.max(600, toastRemainingMs - elapsed);
    clearTimeout(toastTimer);
    toastTimer = null;
  };
  const resume = () => {
    if (!toastPaused) return;
    toastPaused = false;
    if (t.classList.contains("show")) {
      scheduleHide(toastRemainingMs || 1800);
    }
  };
  t.addEventListener("mouseenter", pause);
  t.addEventListener("mouseleave", resume);
  t.addEventListener("focusin", pause);
  t.addEventListener("focusout", resume);
}

export function toast(msg, actLabel, actFn) {
  const t = $("toast");
  if (!t) return;
  bindToastHoverPause(t);
  t.replaceChildren();
  const s = document.createElement("span");
  s.textContent = msg;
  t.appendChild(s);
  const hasAction = Boolean(actLabel && typeof actFn === "function");
  if (hasAction) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "t-act";
    b.textContent = actLabel;
    b.addEventListener("click", () => {
      hideToast();
      actFn();
    });
    t.appendChild(b);
  }
  toastPaused = false;
  t.classList.add("show");
  scheduleHide(hasAction ? 5000 : 2600);
}

export function hideToast() {
  const t = $("toast");
  if (t) t.classList.remove("show");
  clearTimeout(toastTimer);
  toastTimer = null;
  toastPaused = false;
}
