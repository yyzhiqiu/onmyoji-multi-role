import { esc, roleMetaText } from "../core/format.js";
import { loadCatalog } from "../services/poller.js";
import { api, data, roleById, rvState, rvTr } from "../state/store.js";
import { $, $all } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { closeOverlay, openOverlay, registerOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

let copyCtx = { pid: null, task: null, selected: Object.create(null), busy: false };

export async function openCopySheet() {
  if (!rvState.pid || !rvState.task) return;
  if (data.lastRoles.length <= 1) {
    try {
      await loadCatalog(false);
    } catch (_) {}
  }
  const others = data.lastRoles.filter((r) => r.id !== rvState.pid);
  if (!others.length) {
    toast("没有其他可复制的角色");
    return;
  }
  copyCtx = {
    pid: rvState.pid,
    task: rvState.task,
    selected: Object.create(null),
    busy: false,
  };
  renderCopySheet();
  openOverlay("copySheet");
}

export function closeCopySheet() {
  closeOverlay("copySheet");
}

function renderCopySheet() {
  // Always resolve by pid first (never fall back to a stale rvState.role of another pid)
  const srcRole = roleById(copyCtx.pid) || { name: "" };
  const tZh = rvTr(copyCtx.task, copyCtx.task);
  $("copyTitle").textContent = `复制「${tZh}」参数`;
  $("copyWho").textContent =
    `来源：${srcRole.name || copyCtx.pid}（仅复制参数，不动目标角色的启用开关与计划时间）`;
  $("copyError").hidden = true;

  const others = data.lastRoles.filter((r) => r.id !== copyCtx.pid);
  const selCount = Object.keys(copyCtx.selected).filter((k) => copyCtx.selected[k]).length;
  const body = $("copyBody");
  body.innerHTML =
    '<div class="copy-quick">' +
    `<button type="button" id="copySelAll">全选 (${others.length})</button>` +
    '<button type="button" id="copySelOn">仅选已开启</button>' +
    '<button type="button" id="copySelNone">清空</button>' +
    "</div>" +
    '<div class="copy-list">' +
    others
      .map((r) => {
        const checked = !!copyCtx.selected[r.id];
        const tagLine =
          Array.isArray(r.rule_tags) && r.rule_tags.length ? r.rule_tags.join(" · ") : "";
        return (
          `<label class="copy-item${checked ? " checked" : ""}" data-copy-pid="${esc(r.id)}">` +
          `<input type="checkbox"${checked ? " checked" : ""} value="${esc(r.id)}" />` +
          '<span class="copy-item-main">' +
          `<span class="copy-item-top"><span class="copy-item-nm">${esc(r.name)}</span>` +
          `<span class="copy-item-st${r.enabled ? " on" : ""}">${r.enabled ? "已开启" : "已暂停"}</span></span>` +
          `<span class="copy-item-sub">${esc(roleMetaText(r))}${tagLine ? " · " + esc(tagLine) : ""}</span>` +
          "</span></label>"
        );
      })
      .join("") +
    "</div>";

  const acts = $("copyActions");
  acts.replaceChildren();
  const okBtn = document.createElement("button");
  okBtn.type = "button";
  okBtn.className = "btn-main";
  okBtn.textContent = copyCtx.busy ? "正在复制…" : `复制到已选 ${selCount} 个角色`;
  okBtn.disabled = copyCtx.busy || selCount === 0;
  okBtn.addEventListener("click", submitCopySheet);
  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "btn-sub";
  cancelBtn.textContent = "取消";
  cancelBtn.disabled = copyCtx.busy;
  cancelBtn.addEventListener("click", closeCopySheet);
  acts.append(okBtn, cancelBtn);

  $("copySelAll").addEventListener("click", () => {
    others.forEach((r) => {
      copyCtx.selected[r.id] = true;
    });
    renderCopySheet();
  });
  $("copySelOn").addEventListener("click", () => {
    copyCtx.selected = Object.create(null);
    others.forEach((r) => {
      if (r.enabled) copyCtx.selected[r.id] = true;
    });
    renderCopySheet();
  });
  $("copySelNone").addEventListener("click", () => {
    copyCtx.selected = Object.create(null);
    renderCopySheet();
  });
  $all("#copyBody input[type=checkbox]").forEach((cb) => {
    cb.addEventListener("change", () => {
      copyCtx.selected[cb.value] = cb.checked;
      renderCopySheet();
    });
  });
}

async function submitCopySheet() {
  if (copyCtx.busy) return;
  const targets = Object.keys(copyCtx.selected).filter((k) => copyCtx.selected[k]);
  if (!targets.length) return;
  const tZh = rvTr(copyCtx.task, copyCtx.task);
  const targetNames = targets.map((id) => {
    const r = roleById(id);
    return (r && r.name) || id;
  });
  const isDokan = copyCtx.task === "Dokan";
  const confirmed = await confirmDialog({
    title: `覆盖 ${targets.length} 个角色的「${tZh}」参数？`,
    message: `目标角色：${targetNames.join("、")}`,
    detail: isDokan
      ? "将覆盖目标角色本页全部业务参数（含福利寮道馆的每周运行星期设置，多号错峰排班请留意）；不会改动启用开关与计划时间。"
      : "将覆盖目标角色本页全部业务参数，不会改动目标角色的启用开关与计划时间。",
    confirmText: "确认覆盖",
    cancelText: "取消",
    tone: "danger",
  });
  if (!confirmed || copyCtx.busy) return;

  copyCtx.busy = true;
  renderCopySheet();
  try {
    const d = await api.fetchJSON(
      `/rp/${encodeURIComponent(copyCtx.pid)}/oas1/${encodeURIComponent(copyCtx.task)}/copy_to`,
      true,
      { targets },
    );
    const copied = Array.isArray(d.copied) ? d.copied : [];
    copied.forEach((tp) => {
      delete rvState.argsCache[`${tp}:${copyCtx.task}`];
      if (rvState.summaryPid === tp) rvState.summaryPid = null;
    });
    closeCopySheet();
    toast(`已将「${rvTr(copyCtx.task, copyCtx.task)}」参数复制到 ${copied.length} 个角色`);
    loadCatalog(false).catch(() => {});
  } catch (err) {
    copyCtx.busy = false;
    renderCopySheet();
    $("copyError").textContent = err.message || "复制失败";
    $("copyError").hidden = false;
  }
}

export function initCopySheet() {
  registerOverlay("copySheet", {
    onClose() {
      copyCtx.busy = false;
    },
  });
}
