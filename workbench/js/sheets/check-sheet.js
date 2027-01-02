import { esc, hm, mdHm } from "../core/format.js";
import { refreshAll } from "../services/poller.js";
import { api, rvState } from "../state/store.js";
import { $, $all } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { chevRightSvg, imagePlaceholderSvg, logIconSvg } from "../ui/icons.js";
import { closeOverlay, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

let sheetCtx = { role: null, items: [], idx: 0, reloadOnDone: false, busy: false };
let shotGallery = { items: [], idx: 0 };

const callbacks = {
  openReauth: null,
  clearManualAuth: null,
  openLogSheet: null,
  onRoleViewSync: null,
};

export function configureCheckSheet(opts) {
  Object.assign(callbacks, opts);
}

function renderShotGalleryFrame() {
  const items = shotGallery.items;
  if (!items.length) return;
  const idx = Math.max(0, Math.min(shotGallery.idx, items.length - 1));
  shotGallery.idx = idx;
  const cur = items[idx];

  const img = $("shotFullImg");
  const raw = $("shotFullRaw");
  const head = $("shotFullHead");
  const titleEl = $("shotFullTitle");
  const countEl = $("shotFullCount");
  const strip = $("shotFullStrip");
  const prevBtn = $("shotFullPrev");
  const nextBtn = $("shotFullNext");

  if (img) {
    img.src = cur.url;
    img.alt = cur.label || "现场截图";
  }
  if (raw) raw.href = cur.url;

  const hasTitle = !!(cur.label || cur.stamp);
  if (head) head.hidden = !hasTitle && items.length <= 1;
  if (titleEl) {
    titleEl.textContent = cur.label
      ? cur.stamp
        ? `${cur.label} · ${cur.stamp}`
        : cur.label
      : cur.stamp || "";
  }
  if (countEl) countEl.textContent = items.length > 1 ? `${idx + 1} / ${items.length}` : "";

  const multi = items.length > 1;
  if (prevBtn) prevBtn.hidden = !multi;
  if (nextBtn) nextBtn.hidden = !multi;
  if (strip) {
    if (!multi) {
      strip.hidden = true;
      strip.replaceChildren();
    } else {
      strip.hidden = false;
      strip.innerHTML = items
        .map(
          (it, i) =>
            `<button type="button" class="sf-chip${i === idx ? " on" : ""}" data-sf-idx="${i}">${esc(it.label || `截图 ${i + 1}`)}</button>`,
        )
        .join("");
    }
  }
}

export function openShotGallery(shots, startIndex = 0) {
  const list = Array.isArray(shots) ? shots.filter((s) => s && s.url) : [];
  if (!list.length) return;
  shotGallery.items = list;
  shotGallery.idx = Math.max(0, Math.min(Number(startIndex) || 0, list.length - 1));
  renderShotGalleryFrame();
  openOverlay("shotFull", { initialFocusEl: $("shotFullClose") });
}

export function openShotFull(url, title = "") {
  if (!url) return;
  openShotGallery([{ url, label: title || "", stamp: "" }], 0);
}

export function closeShotFull() {
  shotGallery = { items: [], idx: 0 };
  closeOverlay("shotFull");
}

function bindDiagnosticImage(container) {
  const img = container.querySelector(".shot-img");
  if (!img) return;
  const shimmer = container.querySelector(".sh-shimmer");
  const empty = container.querySelector(".sh-empty");
  const cap = container.querySelector(".sh-cap");
  const onLoad = () => {
    img.classList.add("loaded");
    if (cap) cap.hidden = false;
  };
  const onError = () => {
    img.hidden = true;
    if (shimmer) shimmer.hidden = true;
    if (cap) cap.hidden = true;
    if (empty) empty.hidden = false;
  };
  img.addEventListener("load", onLoad, { once: true });
  img.addEventListener("error", onError, { once: true });
  if (img.complete) {
    if (img.naturalWidth > 0) onLoad();
    else onError();
  }
}

function renderSheetContent() {
  const r = sheetCtx.role;
  const items = sheetCtx.items;
  const cur = items[sheetCtx.idx] || null;
  if (!r) return;

  const isAuthItem = !!(r && r.auth_expired) || (cur && cur.kind === "auth_expired");
  const hard = isAuthItem || !!(r && r.problem);
  const isCardDepleted = !hard && cur && cur.kind === "card_depleted";

  $("sheetWho").textContent =
    (r.zone ? r.zone + " · " : "") + r.name + (r.label ? "（" + r.label + "）" : "");
  const banner = $("sheetBanner");
  banner.className = "sheet-banner " + (hard ? "err" : "warn");
  banner.textContent = isAuthItem
    ? "该账号登录授权已过期，同账号角色已暂停调度；扫码授权成功后将自动恢复。"
    : hard
      ? "已触发账号安全保护并暂停调度，请核对现场后恢复。"
      : isCardDepleted
        ? "该角色暂无符合条件的结界卡，结界挂卡已顺延 24 小时；补卡后点下方重试可立即上卡，其余任务正常运行。"
        : "异常任务已自动跳过，该角色其余任务仍正常运行。";

  const tabs = $("sheetTabs");
  if (items.length > 1) {
    tabs.hidden = false;
    tabs.innerHTML = items
      .map(
        (n, i) =>
          `<button type="button" data-sheet-idx="${i}" class="${i === sheetCtx.idx ? "on" : ""}">${esc(n.task_name || n.task || "提醒 " + (i + 1))}</button>`,
      )
      .join("");
  } else {
    tabs.hidden = true;
    tabs.replaceChildren();
  }

  const body = $("sheetBody");
  if (!cur) {
    body.innerHTML = '<p class="sheet-note-empty">当前没有待核对的记录。</p>';
  } else {
    const isHardItem = cur.kind === "hard_stop" || hard;
    const kvRows = [
      { k: "任务", v: cur.task_name || cur.task || "角色运行核对" },
      { k: "异常原因", v: cur.reason || "详见最近日志", cls: isHardItem ? "err" : "warn" },
      { k: "发生时间", v: cur.at ? mdHm(cur.at) : "刚刚", num: true },
    ];
    if (cur.next_run) kvRows.push({ k: "下次计划", v: cur.next_run, num: true });
    kvRows.push({
      k: "影响",
      v: isHardItem
        ? "角色已停用调度，确认或补跑后恢复"
        : isCardDepleted
          ? "其余任务正常运行，补卡后点「立即重试」即可重新上卡"
          : "仅跳过本轮任务，其余任务继续调度",
    });

    let html = kvRows
      .map(
        (x) =>
          `<div class="kv"><span class="k">${esc(x.k)}</span><span class="v${x.cls ? " " + x.cls : ""}${x.num ? " num" : ""}">${esc(x.v)}</span></div>`,
      )
      .join("");

    if (cur.task) {
      const shotUrl = api.diagShotUrl(r.id, cur.task, cur.at);
      const capTime = cur.at ? hm(cur.at) + " 现场帧" : "最近异常截图";
      html +=
        `<button type="button" class="shot" id="shotBtn" data-shot-url="${esc(shotUrl)}">` +
        (cur.has_screenshot !== false
          ? `<img class="shot-img" src="${esc(shotUrl)}" alt="异常现场截图" loading="eager" />` +
            '<div class="sh-shimmer"></div>' +
            `<div class="sh-empty" hidden>${imagePlaceholderSvg()}<span class="sh-t">暂无异常现场截图</span><span class="sh-s">本次异常未保留画面帧，可查看最近日志</span></div>` +
            `<div class="sh-cap"><span>${esc(capTime)}</span><span class="sh-cap-go">点击放大${chevRightSvg(12)}</span></div>`
          : `<div class="sh-empty">${imagePlaceholderSvg()}<span class="sh-t">暂无异常现场截图</span><span class="sh-s">可点击下方查看最近日志</span></div>`) +
        "</button>";
    }
    body.innerHTML = html;
    bindDiagnosticImage(body);
  }

  const acts = $("sheetActions");
  const links = $("sheetLinks");
  acts.replaceChildren();
  links.replaceChildren();

  const logBtn = document.createElement("button");
  logBtn.type = "button";
  logBtn.innerHTML = logIconSvg(13) + "<span>最近日志</span>";
  logBtn.addEventListener("click", () => {
    const pid = r.id;
    closeCheckSheet();
    if (callbacks.openLogSheet) callbacks.openLogSheet(pid);
  });
  links.appendChild(logBtn);

  if (isAuthItem) {
    const reauthMain = document.createElement("button");
    reauthMain.type = "button";
    reauthMain.className = "btn-main";
    reauthMain.textContent = "扫码重新授权";
    reauthMain.addEventListener("click", () => {
      closeCheckSheet();
      if (callbacks.openReauth) callbacks.openReauth(r, false);
    });
    const manualSub = document.createElement("button");
    manualSub.type = "button";
    manualSub.className = "btn-sub";
    manualSub.textContent = "暂不处理";
    manualSub.addEventListener("click", closeCheckSheet);
    acts.append(reauthMain, manualSub);

    const clearAuthLink = document.createElement("button");
    clearAuthLink.type = "button";
    clearAuthLink.textContent = "我已手动登录，恢复调度";
    clearAuthLink.addEventListener("click", () => {
      if (callbacks.clearManualAuth) callbacks.clearManualAuth(r, true);
    });
    const spAuth = document.createElement("span");
    spAuth.className = "sp";
    links.append(spAuth, clearAuthLink);
  } else if (hard) {
    const mainBtn = document.createElement("button");
    mainBtn.type = "button";
    mainBtn.className = "btn-main";
    mainBtn.textContent = "确认并恢复调度";
    mainBtn.addEventListener("click", () =>
      submitSheetAck({ action: "ack", resume: true }, `${r.name} 已确认并恢复调度`, mainBtn),
    );
    const subBtn = document.createElement("button");
    subBtn.type = "button";
    subBtn.className = "btn-sub";
    subBtn.textContent = "暂不处理";
    subBtn.addEventListener("click", closeCheckSheet);
    acts.append(mainBtn, subBtn);

    if (cur && cur.task) {
      const rerunLink = document.createElement("button");
      rerunLink.type = "button";
      rerunLink.textContent = `补跑「${cur.task_name || cur.task}」并恢复`;
      rerunLink.addEventListener("click", () =>
        submitSheetAck(
          { action: "retry", task: cur.task, resume: true, notice_id: cur.id || null },
          "已安排补跑并恢复调度",
          rerunLink,
        ),
      );
      links.appendChild(rerunLink);
    }
    const clearLink = document.createElement("button");
    clearLink.type = "button";
    clearLink.textContent = "仅清除标记";
    clearLink.addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: `仅清除「${r.name}」的异常标记？`,
        message: "将清除异常熔断标记，但该角色调度仍保持暂停状态，需手动开启后才会恢复运行。",
        confirmText: "仅清除标记",
        cancelText: "取消",
        tone: "danger",
      });
      if (!ok) return;
      submitSheetAck({ action: "ack", resume: false }, `${r.name} 已清除异常标记`, clearLink);
    });
    const sp = document.createElement("span");
    sp.className = "sp";
    links.append(sp, clearLink);
  } else if (cur && cur.task) {
    const rerunMain = document.createElement("button");
    rerunMain.type = "button";
    rerunMain.className = "btn-main";
    rerunMain.textContent = "一键补跑";
    rerunMain.addEventListener("click", () =>
      submitSheetAck(
        { action: "retry", task: cur.task, notice_id: cur.id || null },
        `已安排补跑：${r.name} · ${cur.task_name || cur.task}`,
        rerunMain,
      ),
    );
    const ackSub = document.createElement("button");
    ackSub.type = "button";
    ackSub.className = "btn-sub";
    ackSub.textContent = "我知道了";
    ackSub.addEventListener("click", () =>
      submitSheetAck(
        { action: "ack", resume: false, notice_id: cur.id || null },
        `${r.name} 已核对`,
        ackSub,
      ),
    );
    acts.append(rerunMain, ackSub);

    if (items.length > 1) {
      const allAck = document.createElement("button");
      allAck.type = "button";
      allAck.textContent = "全部已读";
      allAck.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: `将「${r.name}」的 ${items.length} 条提醒全部标记已读？`,
          message: "将一次性清除该角色全部未读提醒，不会自动补跑已跳过的任务。",
          confirmText: "全部已读",
          cancelText: "取消",
          tone: "danger",
        });
        if (!ok) return;
        submitSheetAck({ action: "ack", resume: false }, `${r.name} 已全部核对`, allAck);
      });
      links.appendChild(allAck);
    }
    const sp2 = document.createElement("span");
    sp2.className = "sp";
    const later = document.createElement("button");
    later.type = "button";
    later.textContent = "暂不处理";
    later.addEventListener("click", closeCheckSheet);
    links.append(sp2, later);
  } else {
    const okBtn = document.createElement("button");
    okBtn.type = "button";
    okBtn.className = "btn-main";
    okBtn.textContent = "我知道了";
    okBtn.addEventListener("click", () =>
      submitSheetAck({ action: "ack", resume: false }, `${r.name} 已核对`, okBtn),
    );
    const laterBtn = document.createElement("button");
    laterBtn.type = "button";
    laterBtn.className = "btn-sub";
    laterBtn.textContent = "暂不处理";
    laterBtn.addEventListener("click", closeCheckSheet);
    acts.append(okBtn, laterBtn);
  }
}

export function openCheckSheet(r, reloadOnDone = false) {
  if (!r) return;
  const list =
    r.notices && r.notices.length
      ? r.notices.slice()
      : r.problem
        ? [
            {
              id: null,
              task: "",
              task_name: "角色核对",
              at: 0,
              kind: "hard_stop",
              reason: r.problem,
              next_run: "",
              has_screenshot: false,
            },
          ]
        : [];
  sheetCtx = { role: r, items: list, idx: 0, reloadOnDone: !!reloadOnDone, busy: false };
  $("sheetError").hidden = true;
  $("sheetError").textContent = "";
  renderSheetContent();
  openOverlay("checkSheet");
}

export function closeCheckSheet() {
  closeOverlay("checkSheet");
}

async function submitSheetAck(payload, okMsg, triggerBtn = null) {
  if (!sheetCtx.role || sheetCtx.busy) return;
  sheetCtx.busy = true;
  $("sheetError").hidden = true;
  $("sheetError").textContent = "";
  const origLabel = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) triggerBtn.textContent = "处理中…";
  $all("#checkSheet button").forEach((b) => {
    b.disabled = true;
  });
  try {
    await api.fetchJSON(
      `/rp/${encodeURIComponent(sheetCtx.role.id)}/acknowledge`,
      true,
      payload,
    );
    closeCheckSheet();
    const picker = $("picker");
    if (picker && !picker.hidden) {
      await refreshAll(false);
    } else if (rvState.pid) {
      rvState.role = await api.fetchJSON(`/rp/${encodeURIComponent(rvState.pid)}/info`);
      if (callbacks.onRoleViewSync) callbacks.onRoleViewSync();
    }
    toast(okMsg || "操作已完成");
  } catch (e) {
    $("sheetError").textContent = e.message || "操作失败，请重试";
    $("sheetError").hidden = false;
    if (triggerBtn) triggerBtn.textContent = origLabel;
    $all("#checkSheet button").forEach((b) => {
      b.disabled = false;
    });
  } finally {
    sheetCtx.busy = false;
  }
}

export function initCheckSheet() {
  registerOverlay("checkSheet", {
    onClose() {
      sheetCtx.busy = false;
    },
  });
  registerOverlay("shotFull", { isFullscreen: true });

  $("checkSheet").addEventListener("click", (e) => {
    const si = e.target.closest("[data-sheet-idx]");
    if (si) {
      sheetCtx.idx = Number(si.getAttribute("data-sheet-idx")) || 0;
      renderSheetContent();
      return;
    }
    const shotBtn = e.target.closest("#shotBtn");
    if (shotBtn) {
      const img = shotBtn.querySelector("img");
      if (img && !img.hidden && img.complete && img.naturalWidth > 0) {
        const u = shotBtn.getAttribute("data-shot-url");
        if (u) openShotFull(u);
      } else {
        toast("暂无可放大的异常截图，可点击最近日志查看详情");
      }
    }
  });

  const sfClose = $("shotFullClose");
  if (sfClose) sfClose.addEventListener("click", closeShotFull);
  const sfPrev = $("shotFullPrev");
  if (sfPrev) {
    sfPrev.addEventListener("click", () => {
      if (shotGallery.items.length > 1) {
        shotGallery.idx = (shotGallery.idx - 1 + shotGallery.items.length) % shotGallery.items.length;
        renderShotGalleryFrame();
      }
    });
  }
  const sfNext = $("shotFullNext");
  if (sfNext) {
    sfNext.addEventListener("click", () => {
      if (shotGallery.items.length > 1) {
        shotGallery.idx = (shotGallery.idx + 1) % shotGallery.items.length;
        renderShotGalleryFrame();
      }
    });
  }
  const sf = $("shotFull");
  const sfImg = $("shotFullImg");
  if (sfImg) {
    sfImg.addEventListener("error", () => {
      if (sf && sf.classList.contains("show")) {
        toast("截图加载失败或已被清理");
      }
    });
  }
  if (sf) {
    sf.addEventListener("click", (e) => {
      const chip = e.target.closest("[data-sf-idx]");
      if (chip) {
        shotGallery.idx = Number(chip.getAttribute("data-sf-idx")) || 0;
        renderShotGalleryFrame();
        return;
      }
      if (e.target === sf) closeShotFull();
    });
    sf.addEventListener("keydown", (e) => {
      if (shotGallery.items.length <= 1) return;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        shotGallery.idx = (shotGallery.idx - 1 + shotGallery.items.length) % shotGallery.items.length;
        renderShotGalleryFrame();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        shotGallery.idx = (shotGallery.idx + 1) % shotGallery.items.length;
        renderShotGalleryFrame();
      }
    });

    // Mobile touch swipe left/right on #shotFull lightbox
    let swipeStart = null;
    sf.addEventListener(
      "touchstart",
      (e) => {
        if (shotGallery.items.length <= 1 || e.touches.length !== 1) {
          swipeStart = null;
          return;
        }
        if (e.target.closest(".sf-strip, button, a")) {
          swipeStart = null;
          return;
        }
        swipeStart = {
          x: e.touches[0].clientX,
          y: e.touches[0].clientY,
        };
      },
      { passive: true },
    );
    sf.addEventListener(
      "touchend",
      (e) => {
        if (!swipeStart || shotGallery.items.length <= 1 || !e.changedTouches.length) {
          swipeStart = null;
          return;
        }
        const dx = e.changedTouches[0].clientX - swipeStart.x;
        const dy = e.changedTouches[0].clientY - swipeStart.y;
        swipeStart = null;
        if (Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.25) {
          if (dx < 0) {
            shotGallery.idx = (shotGallery.idx + 1) % shotGallery.items.length;
          } else {
            shotGallery.idx = (shotGallery.idx - 1 + shotGallery.items.length) % shotGallery.items.length;
          }
          renderShotGalleryFrame();
        }
      },
      { passive: true },
    );
    sf.addEventListener(
      "touchcancel",
      () => {
        swipeStart = null;
      },
      { passive: true },
    );
  }
}
