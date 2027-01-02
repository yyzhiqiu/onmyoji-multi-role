import { esc, fmtElapsed } from "../core/format.js";
import { refreshAll } from "../services/poller.js";
import { api, rvState } from "../state/store.js";
import { $, $all } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { closeOverlay, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

const ACTIVE_STATUSES = ["starting", "navigating", "waiting_qr", "qr_ready", "verifying"];

let reauthCtx = {
  open: false,
  role: null,
  data: null,
  timer: null,
  controller: null,
  polling: false,
  busy: false,
  busyAction: "",
  full: false,
  lastQrKey: "",
  reqSeq: 0,
};

const callbacks = {
  onRoleViewSync: null,
  onOpenPreview: null,
  onCloseCheckSheet: null,
};

export function configureReauthSheet(opts) {
  Object.assign(callbacks, opts);
}

function reauthRemainText(st) {
  if (!st || !st.expires_at) return "";
  const nowSec = st.now
    ? Math.max(st.now, Math.floor(Date.now() / 1000))
    : Math.floor(Date.now() / 1000);
  const rem = Math.max(0, Math.floor(st.expires_at - nowSec));
  return "剩余 " + fmtElapsed(rem);
}

function buildHintText(st) {
  if (st.scanned) {
    return "已扫码，请在手机端点击确认授权（确认后将自动恢复调度）";
  }
  const provider = st.provider ? String(st.provider) : "";
  return `请用对应${provider}手机客户端扫码授权；确认后无需其他操作，页面会自动完成核验`;
}

function bindReauthQrImage(container) {
  const img = container.querySelector("#reauthQrImg");
  if (!img) return;
  const shimmer = container.querySelector("#reauthQrShimmer");
  const errEl = container.querySelector("#reauthQrErr");
  const onLoad = () => {
    img.classList.add("loaded");
    if (shimmer) shimmer.hidden = true;
    if (errEl) errEl.hidden = true;
  };
  const onError = () => {
    img.hidden = true;
    if (shimmer) shimmer.hidden = true;
    if (errEl) errEl.hidden = false;
  };
  img.addEventListener("load", onLoad, { once: true });
  img.addEventListener("error", onError, { once: true });
  if (img.complete) {
    if (img.naturalWidth > 0) onLoad();
    else onError();
  }
}
function stopReauthPoll() {
  clearTimeout(reauthCtx.timer);
  reauthCtx.timer = null;
  if (reauthCtx.controller) {
    reauthCtx.controller.abort();
    reauthCtx.controller = null;
  }
  reauthCtx.polling = false;
}

function scheduleReauthPoll(delayMs = 2000) {
  clearTimeout(reauthCtx.timer);
  reauthCtx.timer = null;
  if (!reauthCtx.open || !reauthCtx.role) return;
  const st = reauthCtx.data;
  if (!st) return;
  if (ACTIVE_STATUSES.includes(st.status)) {
    const seq = reauthCtx.reqSeq;
    reauthCtx.timer = setTimeout(() => {
      if (reauthCtx.open && reauthCtx.reqSeq === seq) {
        pollReauthStatus();
      }
    }, delayMs);
  }
}

function renderReauthSheet() {
  const r = reauthCtx.role;
  const st = reauthCtx.data || { status: "idle" };
  if (!r) return;

  $("reauthWho").textContent =
    (r.zone ? r.zone + " · " : "") + r.name + (r.label ? "（" + r.label + "）" : "");
  const body = $("reauthBody");
  const acts = $("reauthActions");
  const links = $("reauthLinks");
  const status = st.status || "idle";
  const isActive = ACTIVE_STATUSES.includes(status);
  const qrKey =
    status === "qr_ready"
      ? `${st.session_id || ""}:${String(st.qr_seq || 0)}:${reauthCtx.full ? "1" : "0"}`
      : "";
  const existingImg = body.querySelector("#reauthQrImg");

  if (status === "qr_ready" && qrKey && qrKey === reauthCtx.lastQrKey && existingImg) {
    const stTextEl = body.querySelector("#reauthStageText");
    if (stTextEl) stTextEl.textContent = st.stage_text || "请使用手机扫码确认授权";
    const expEl = body.querySelector("[data-reauth-exp]");
    if (expEl && st.expires_at) {
      expEl.setAttribute("data-reauth-exp", String(st.expires_at));
      expEl.textContent = reauthRemainText(st);
    }
    const hintEl = body.querySelector("#reauthHintText");
    if (hintEl) hintEl.textContent = buildHintText(st);
  } else {
    reauthCtx.lastQrKey = qrKey;
    let html = "";
    if (status === "idle") {
      html =
        '<div class="reauth-status-box">' +
        (r.auth_expired
          ? "检测到该账号授权已过期。点击下方按钮将自动在模拟器内打开登录页并截取授权二维码。"
          : "即将重新验证或刷新该账号的第三方登录授权。操作期间调度器会暂停其他任务，并在完成后自动恢复。") +
        "</div>";
    } else if (status === "busy") {
      html =
        `<div class="reauth-stage"><span class="spin-xs"></span><span>${esc(st.stage_text || "其他账号正在重新授权，请稍候")}</span></div>` +
        '<div class="reauth-status-box">同一台模拟器一次只能为一个账号进行扫码授权，请稍后再试。</div>';
    } else if (
      status === "starting" ||
      status === "navigating" ||
      status === "waiting_qr" ||
      status === "verifying"
    ) {
      html =
        `<div class="reauth-stage"><span class="spin-xs"></span><span id="reauthStageText">${esc(st.stage_text || "正在处理，请稍候…")}</span></div>` +
        '<div class="reauth-status-box">请保持当前弹窗开启，系统正在安全切换账号并等待进入授权页面。' +
        (st.expires_at
          ? `<div class="reauth-meta reauth-meta-top"><span class="num" data-reauth-exp="${esc(st.expires_at)}">${esc(reauthRemainText(st))}</span></div>`
          : "") +
        "</div>";
    } else if (status === "qr_ready") {
      const qUrl = api.reauthQrUrl(r.id, st.qr_seq, reauthCtx.full, st.qr_updated_at);
      html =
        `<div class="reauth-stage">${st.scanned ? '<span class="spin-xs"></span>' : ""}<span id="reauthStageText">${esc(st.stage_text || "请使用手机扫码授权")}</span></div>` +
        `<div class="reauth-qr-wrap${reauthCtx.full ? " full" : ""}">` +
        '<div class="reauth-qr-stage">' +
        `<img id="reauthQrImg" class="reauth-qr-img" src="${esc(qUrl)}" alt="授权登录二维码" />` +
        '<div class="reauth-qr-shimmer sk-shimmer" id="reauthQrShimmer"></div>' +
        '<div class="reauth-qr-err" id="reauthQrErr" hidden>二维码加载失败，请点击下方「刷新二维码」重试</div>' +
        "</div>" +
        "</div>" +
        '<div class="reauth-meta">' +
        (st.provider ? `<span>${esc(st.provider)} 授权</span><span>·</span>` : "") +
        (st.expires_at
          ? `<span class="num" data-reauth-exp="${esc(st.expires_at)}">${esc(reauthRemainText(st))}</span>`
          : "") +
        "</div>" +
        `<div class="reauth-hint" id="reauthHintText">${esc(buildHintText(st))}</div>`;
    } else if (status === "success") {
      html =
        `<div class="reauth-stage ok"><span>✓</span><span>${esc(st.stage_text || "重新授权成功，该账号调度已自动恢复")}</span></div>` +
        '<div class="reauth-status-box ok">已确认登录状态，相关待执行任务将按原计划继续调度。</div>';
    } else {
      const errMsg =
        st.error ||
        st.stage_text ||
        (status === "cancelled" ? "已取消重新授权" : "授权未完成，请重试");
      const isCanceled = status === "cancelled";
      html =
        `<div class="reauth-stage${isCanceled ? "" : " err"}"><span>${esc(errMsg)}</span></div>` +
        `<div class="reauth-status-box${isCanceled ? "" : " err"}">可重新获取授权二维码，或打开实时画面检查模拟器当前界面。</div>`;
    }
    body.innerHTML = html;
    if (status === "qr_ready") {
      bindReauthQrImage(body);
    }
  }

  acts.replaceChildren();
  links.replaceChildren();
  if (
    status === "idle" ||
    status === "failed" ||
    status === "expired" ||
    status === "cancelled"
  ) {
    const goBtn = document.createElement("button");
    goBtn.type = "button";
    goBtn.className = "btn-main";
    goBtn.textContent =
      reauthCtx.busy && reauthCtx.busyAction === "start"
        ? "正在发起授权…"
        : status === "idle"
          ? "开始获取授权二维码"
          : "重新获取二维码";
    goBtn.disabled = reauthCtx.busy;
    goBtn.addEventListener("click", startReauthAction);
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "btn-sub";
    closeBtn.textContent = "关闭";
    closeBtn.disabled = reauthCtx.busy;
    closeBtn.addEventListener("click", closeReauthSheet);
    acts.append(goBtn, closeBtn);
  } else if (status === "qr_ready") {
    const refBtn = document.createElement("button");
    refBtn.type = "button";
    refBtn.className = "btn-main";
    refBtn.textContent =
      reauthCtx.busy && reauthCtx.busyAction === "refresh" ? "正在刷新…" : "刷新二维码";
    refBtn.disabled = reauthCtx.busy;
    refBtn.addEventListener("click", refreshReauthQr);
    const stopBtn = document.createElement("button");
    stopBtn.type = "button";
    stopBtn.className = "btn-sub";
    stopBtn.textContent =
      reauthCtx.busy && reauthCtx.busyAction === "cancel" ? "正在取消…" : "取消授权";
    stopBtn.disabled = reauthCtx.busy;
    stopBtn.addEventListener("click", cancelReauthAction);
    acts.append(refBtn, stopBtn);
  } else if (isActive) {
    const cancelOnly = document.createElement("button");
    cancelOnly.type = "button";
    cancelOnly.className = "btn-sub btn-full";
    cancelOnly.textContent =
      reauthCtx.busy && reauthCtx.busyAction === "cancel" ? "正在取消…" : "取消授权";
    cancelOnly.disabled = reauthCtx.busy;
    cancelOnly.addEventListener("click", cancelReauthAction);
    acts.append(cancelOnly);
  } else {
    const doneBtn = document.createElement("button");
    doneBtn.type = "button";
    doneBtn.className = "btn-main btn-full";
    doneBtn.textContent = "完成";
    doneBtn.addEventListener("click", closeReauthSheet);
    acts.append(doneBtn);
  }

  if (status === "qr_ready") {
    const togFull = document.createElement("button");
    togFull.type = "button";
    togFull.textContent = reauthCtx.full ? "仅看二维码" : "查看完整画面";
    togFull.disabled = reauthCtx.busy;
    togFull.addEventListener("click", () => {
      reauthCtx.full = !reauthCtx.full;
      reauthCtx.lastQrKey = "";
      renderReauthSheet();
    });
    links.appendChild(togFull);
  }
  const picker = $("picker");
  if (picker && !picker.hidden && callbacks.onOpenPreview) {
    const liveLink = document.createElement("button");
    liveLink.type = "button";
    liveLink.textContent = "打开实时画面";
    liveLink.disabled = reauthCtx.busy;
    liveLink.addEventListener("click", () => {
      closeReauthSheet();
      callbacks.onOpenPreview();
    });
    links.appendChild(liveLink);
  }
  if (r.auth_expired && status !== "success") {
    const spR = document.createElement("span");
    spR.className = "sp";
    const clrBtn = document.createElement("button");
    clrBtn.type = "button";
    clrBtn.textContent =
      reauthCtx.busy && reauthCtx.busyAction === "clear"
        ? "正在恢复调度…"
        : "我已手动登录，恢复调度";
    clrBtn.disabled = reauthCtx.busy;
    clrBtn.addEventListener("click", () => clearManualAuth(r, false));
    links.append(spR, clrBtn);
  }
}

async function pollReauthStatus() {
  if (!reauthCtx.open || !reauthCtx.role || reauthCtx.polling) return;
  const r = reauthCtx.role;
  const seq = reauthCtx.reqSeq;
  reauthCtx.polling = true;
  if (reauthCtx.controller) reauthCtx.controller.abort();
  const ac = new AbortController();
  reauthCtx.controller = ac;
  try {
    const st = await api.fetchJSON(
      `/rp/${encodeURIComponent(r.id)}/reauth/status`,
      false,
      undefined,
      ac.signal,
    );
    if (!reauthCtx.open || !reauthCtx.role || reauthCtx.role.id !== r.id || reauthCtx.reqSeq !== seq) {
      return;
    }
    const prevStatus = reauthCtx.data && reauthCtx.data.status;
    reauthCtx.data = st;
    renderReauthSheet();
    if (st.status === "success" && prevStatus !== "success") {
      toast("重新授权成功，账号调度已自动恢复");
      const picker = $("picker");
      if (picker && !picker.hidden) {
        refreshAll(false).catch(() => {});
      } else if (rvState.pid === r.id) {
        api
          .fetchJSON(`/rp/${encodeURIComponent(r.id)}/info`)
          .then((fresh) => {
            if (rvState.pid === r.id) {
              rvState.role = fresh;
              if (callbacks.onRoleViewSync) callbacks.onRoleViewSync();
            }
          })
          .catch(() => {});
      }
    }
    scheduleReauthPoll(2000);
  } catch (e) {
    if (ac.signal.aborted) return;
    if (e && e.isAuthExpired) {
      stopReauthPoll();
      return;
    }
    if (reauthCtx.open && reauthCtx.role && reauthCtx.reqSeq === seq) {
      $("reauthError").textContent = e.message || "获取授权状态失败";
      $("reauthError").hidden = false;
      reauthCtx.timer = setTimeout(() => {
        if (reauthCtx.open && reauthCtx.reqSeq === seq) pollReauthStatus();
      }, 3000);
    }
  } finally {
    if (reauthCtx.controller === ac) reauthCtx.controller = null;
    reauthCtx.polling = false;
  }
}

async function startReauthAction() {
  if (!reauthCtx.open || !reauthCtx.role || reauthCtx.busy) return;
  const r = reauthCtx.role;
  const seq = ++reauthCtx.reqSeq;
  stopReauthPoll();
  reauthCtx.busy = true;
  reauthCtx.busyAction = "start";
  reauthCtx.lastQrKey = "";
  $("reauthError").hidden = true;
  $("reauthError").textContent = "";
  renderReauthSheet();
  const ac = new AbortController();
  reauthCtx.controller = ac;
  try {
    const st = await api.fetchJSON(
      `/rp/${encodeURIComponent(r.id)}/reauth/start`,
      true,
      undefined,
      ac.signal,
    );
    if (!reauthCtx.open || reauthCtx.reqSeq !== seq) return;
    reauthCtx.data = st;
    renderReauthSheet();
    scheduleReauthPoll(2000);
  } catch (e) {
    if (ac.signal.aborted) return;
    if (reauthCtx.open && reauthCtx.reqSeq === seq) {
      $("reauthError").textContent = e.message || "发起重新授权失败";
      $("reauthError").hidden = false;
    }
  } finally {
    if (reauthCtx.controller === ac) reauthCtx.controller = null;
    reauthCtx.busy = false;
    reauthCtx.busyAction = "";
    if (reauthCtx.open && reauthCtx.reqSeq === seq) renderReauthSheet();
  }
}

async function refreshReauthQr() {
  if (!reauthCtx.open || !reauthCtx.role || reauthCtx.busy) return;
  const r = reauthCtx.role;
  const seq = ++reauthCtx.reqSeq;
  stopReauthPoll();
  reauthCtx.busy = true;
  reauthCtx.busyAction = "refresh";
  $("reauthError").hidden = true;
  $("reauthError").textContent = "";
  renderReauthSheet();
  const ac = new AbortController();
  reauthCtx.controller = ac;
  try {
    await api.fetchJSON(
      `/rp/${encodeURIComponent(r.id)}/reauth/refresh`,
      true,
      undefined,
      ac.signal,
    );
    if (!reauthCtx.open || reauthCtx.reqSeq !== seq) return;
    toast("已发送刷新请求，请稍候");
    scheduleReauthPoll(1200);
  } catch (e) {
    if (ac.signal.aborted) return;
    if (reauthCtx.open && reauthCtx.reqSeq === seq) {
      $("reauthError").textContent = e.message || "刷新二维码失败";
      $("reauthError").hidden = false;
    }
  } finally {
    if (reauthCtx.controller === ac) reauthCtx.controller = null;
    reauthCtx.busy = false;
    reauthCtx.busyAction = "";
    if (reauthCtx.open && reauthCtx.reqSeq === seq) renderReauthSheet();
  }
}

async function cancelReauthAction() {
  if (!reauthCtx.open || !reauthCtx.role || reauthCtx.busy) return;
  const curStatus = reauthCtx.data && reauthCtx.data.status;
  if (ACTIVE_STATUSES.includes(curStatus)) {
    const confirmed = await confirmDialog({
      title: "取消当前重新授权？",
      message: "将中断本次扫码授权流程并释放模拟器，账号在重新授权前仍保持暂停调度。",
      confirmText: "确认取消",
      cancelText: "继续等待",
      tone: "danger",
    });
    if (!confirmed || !reauthCtx.open || !reauthCtx.role || reauthCtx.busy) return;
  }
  const r = reauthCtx.role;
  const seq = ++reauthCtx.reqSeq;
  stopReauthPoll();
  reauthCtx.busy = true;
  reauthCtx.busyAction = "cancel";
  $("reauthError").hidden = true;
  $("reauthError").textContent = "";
  renderReauthSheet();
  const ac = new AbortController();
  reauthCtx.controller = ac;
  try {
    await api.fetchJSON(
      `/rp/${encodeURIComponent(r.id)}/reauth/cancel`,
      true,
      undefined,
      ac.signal,
    );
    if (!reauthCtx.open || reauthCtx.reqSeq !== seq) return;
    reauthCtx.data = { status: "cancelled", stage_text: "已取消重新授权" };
    renderReauthSheet();
    toast("已取消重新授权");
  } catch (e) {
    if (ac.signal.aborted) return;
    if (reauthCtx.open && reauthCtx.reqSeq === seq) {
      $("reauthError").textContent = e.message || "取消授权失败";
      $("reauthError").hidden = false;
    }
  } finally {
    if (reauthCtx.controller === ac) reauthCtx.controller = null;
    reauthCtx.busy = false;
    reauthCtx.busyAction = "";
    if (reauthCtx.open && reauthCtx.reqSeq === seq) renderReauthSheet();
  }
}

export async function clearManualAuth(role, fromCheckSheet = false) {
  if (!role || reauthCtx.busy) return;
  const confirmed = await confirmDialog({
    title: `确认已为「${role.name}」手动登录？`,
    message: "确认后将清除授权过期标记并恢复该账号的自动调度。",
    detail: "若模拟器内尚未完成登录，后续任务可能再次触发授权过期。",
    confirmText: "确认恢复调度",
    cancelText: "暂不恢复",
    tone: "primary",
  });
  if (!confirmed || reauthCtx.busy) return;

  reauthCtx.busy = true;
  reauthCtx.busyAction = "clear";
  const errEl = fromCheckSheet ? $("sheetError") : $("reauthError");
  if (errEl) {
    errEl.hidden = true;
    errEl.textContent = "";
  }
  if (fromCheckSheet) {
    $all("#checkSheet button").forEach((b) => {
      b.disabled = true;
    });
  } else if (reauthCtx.open) {
    renderReauthSheet();
  }
  try {
    await api.fetchJSON(`/rp/${encodeURIComponent(role.id)}/reauth/clear`, true);
    if (fromCheckSheet) {
      if (callbacks.onCloseCheckSheet) callbacks.onCloseCheckSheet();
    } else {
      closeReauthSheet();
    }
    const picker = $("picker");
    if (picker && !picker.hidden) {
      await refreshAll(false);
    } else if (rvState.pid === role.id) {
      rvState.role = await api.fetchJSON(`/rp/${encodeURIComponent(role.id)}/info`);
      if (callbacks.onRoleViewSync) callbacks.onRoleViewSync();
    }
    toast(`已确认恢复「${role.name}」的调度`);
  } catch (e) {
    if (errEl) {
      errEl.textContent = e.message || "恢复调度失败";
      errEl.hidden = false;
    }
    if (fromCheckSheet) {
      $all("#checkSheet button").forEach((b) => {
        b.disabled = false;
      });
    }
  } finally {
    reauthCtx.busy = false;
    reauthCtx.busyAction = "";
    if (!fromCheckSheet && reauthCtx.open) renderReauthSheet();
  }
}

export async function openReauthSheet(r, autoStart = false) {
  if (!r) return;
  stopReauthPoll();
  const seq = ++reauthCtx.reqSeq;
  // Set open=true synchronously BEFORE any fetch so <32ms responses still start polling!
  reauthCtx = {
    open: true,
    role: r,
    data: { status: "idle" },
    timer: null,
    controller: null,
    polling: false,
    busy: false,
    busyAction: "",
    full: false,
    lastQrKey: "",
    reqSeq: seq,
  };
  $("reauthError").hidden = true;
  $("reauthError").textContent = "";
  renderReauthSheet();
  openOverlay("reauthSheet");

  const ac = new AbortController();
  reauthCtx.controller = ac;
  try {
    const st = await api.fetchJSON(
      `/rp/${encodeURIComponent(r.id)}/reauth/status`,
      false,
      undefined,
      ac.signal,
    );
    if (!reauthCtx.open || !reauthCtx.role || reauthCtx.reqSeq !== seq) return;
    reauthCtx.data = st;
    renderReauthSheet();
    if (ACTIVE_STATUSES.includes(st.status)) {
      scheduleReauthPoll(2000);
    } else if (autoStart && st.status !== "busy") {
      await startReauthAction();
    }
  } catch (e) {
    if (ac.signal.aborted) return;
    if (reauthCtx.open && reauthCtx.reqSeq === seq) {
      $("reauthError").textContent = e.message || "读取授权状态失败";
      $("reauthError").hidden = false;
    }
  } finally {
    if (reauthCtx.controller === ac) reauthCtx.controller = null;
  }
}

export function closeReauthSheet() {
  reauthCtx.open = false;
  reauthCtx.reqSeq += 1;
  stopReauthPoll();
  closeOverlay("reauthSheet");
}

export function initReauthSheet() {
  registerOverlay("reauthSheet", {
    onClose() {
      reauthCtx.open = false;
      reauthCtx.reqSeq += 1;
      stopReauthPoll();
    },
  });
}
