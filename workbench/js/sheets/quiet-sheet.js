import { esc } from "../core/format.js";
import {
  QUIET_COMMON_TASKS,
  addQuietRule,
  buildQuietRuleFromDraft,
  createInitialQuietDraft,
  roleQuietInherited,
  roleQuietWindows,
} from "../core/quiet-model.js";
import { loadBoard, loadCatalog } from "../services/poller.js";
import { api, data, roleById, rvState, rvTr } from "../state/store.js";
import { $, $all } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { chevDownSvg, chevUpSvg, closeSvg } from "../ui/icons.js";
import { closeOverlay, openOverlay, registerOverlay, requestCloseOverlay } from "../ui/overlay.js";
import { toast } from "../ui/toast.js";

const quietCtx = {
  pid: null,
  windows: [],
  initialSnapshot: "[]",
  inherited: [],
  busy: false,
  draftScope: "role",
  draftStart: "20:00",
  draftEnd: "23:00",
  draftSameAcct: true,
  draftLabel: "",
  draftDirty: false,
  syncOpen: false,
  syncTargets: Object.create(null),
};

function isQuietDirty() {
  if (quietCtx.draftDirty) return true;
  if (JSON.stringify(quietCtx.windows) !== quietCtx.initialSnapshot) return true;
  return Object.values(quietCtx.syncTargets).some(Boolean);
}

function syncQuietDirtyUi() {
  const badge = $("quietDirtyBadge");
  if (badge) badge.hidden = !isQuietDirty();
}

const callbacks = {
  closeRvRoleMenu: null,
  onQuietSaved: null,
};

export function configureQuietSheet(opts) {
  Object.assign(callbacks, opts);
}

function quietAvailableTasks() {
  const seen = Object.create(null);
  const out = [];
  QUIET_COMMON_TASKS.forEach((t) => {
    seen[t] = true;
    out.push(t);
  });
  const menu = (rvState.summary && rvState.summary.menu) || {};
  const tasks = (rvState.summary && rvState.summary.tasks) || {};
  Object.keys(menu).forEach((cat) => {
    (menu[cat] || []).forEach((t) => {
      if (!seen[t] && tasks[t] && tasks[t].has_scheduler) {
        seen[t] = true;
        out.push(t);
      }
    });
  });
  return out;
}

export function openQuietSheet(preselectTask = null, targetPid = null) {
  const pid = targetPid || rvState.pid;
  const r = roleById(pid);
  if (!r) {
    toast("未找到当前角色");
    return;
  }
  if (callbacks.closeRvRoleMenu) callbacks.closeRvRoleMenu();

  quietCtx.pid = r.id;
  quietCtx.windows = roleQuietWindows(r).map((w) => ({ ...w }));
  quietCtx.initialSnapshot = JSON.stringify(quietCtx.windows);
  quietCtx.inherited = roleQuietInherited(r).map((w) => ({ ...w }));
  quietCtx.busy = false;

  // draftDirty ALWAYS starts false; only becomes true if user edits the draft form!
  const draft = createInitialQuietDraft(preselectTask);
  quietCtx.draftScope = draft.draftScope;
  quietCtx.draftStart = draft.draftStart;
  quietCtx.draftEnd = draft.draftEnd;
  quietCtx.draftSameAcct = draft.draftSameAcct;
  quietCtx.draftLabel = draft.draftLabel;
  quietCtx.draftDirty = draft.draftDirty;

  quietCtx.syncOpen = false;
  quietCtx.syncTargets = Object.create(null);

  renderQuietSheet();
  openOverlay("quietSheet");
}

export function closeQuietSheet() {
  closeOverlay("quietSheet");
}

function requestCloseQuietSheet() {
  requestCloseOverlay("quietSheet");
}

function tryAddRule(rule) {
  const res = addQuietRule(quietCtx.windows, rule);
  if (!res.ok) {
    toast(res.error);
    return false;
  }
  quietCtx.windows = res.windows;
  return true;
}

function renderQuietSheet() {
  // Always resolve by pid first so stale rvState.role never shows the wrong role name
  const r = roleById(quietCtx.pid) || { name: "" };
  $("quietTitle").textContent = "免打扰 / 禁跑时段";
  $("quietWho").textContent = `${r.name || quietCtx.pid} · 命中时段自动顺延，不触发受限告警`;
  $("quietError").hidden = true;
  syncQuietDirtyUi();

  let html =
    '<div class="copy-quick">' +
    '<button type="button" id="qtPresetFoster">+ 后半夜不寄养 (01:00–07:00)</button>' +
    '<button type="button" id="qtPresetEvening">+ 晚间手动玩 (20:00–23:00)</button>' +
    "</div>";

  if (quietCtx.inherited.length) {
    const inhTxt = quietCtx.inherited
      .map(
        (w) =>
          `${w.inherited_from || "同账号角色"}（${w.start}–${w.end}${w.label ? " · " + w.label : ""}）`,
      )
      .join("、");
    html += `<div class="quiet-inh">同账号联动生效中：${esc(inhTxt)}</div>`;
  }

  if (quietCtx.windows.length) {
    html +=
      '<div class="quiet-list">' +
      quietCtx.windows
        .map((w, idx) => {
          const scopeTxt = w.scope === "task" ? rvTr(w.task, w.task) : "整个角色";
          const cross = w.start > w.end ? " (次日)" : "";
          const subParts = [];
          if (w.label) subParts.push(w.label);
          if (w.scope === "role" && w.same_account) subParts.push("同时暂停同账号其他角色");
          if (w.enabled === false) subParts.push("已停用");
          return (
            `<div class="quiet-item${w.enabled === false ? " off" : ""}" data-q-idx="${idx}">` +
            '<div class="quiet-item-main">' +
            `<div class="quiet-item-top"><span class="quiet-scope">${esc(scopeTxt)}</span><span class="quiet-time num">${esc(w.start + " – " + w.end + cross)}</span></div>` +
            (subParts.length
              ? `<div class="quiet-item-sub">${esc(subParts.join(" · "))}</div>`
              : "") +
            "</div>" +
            `<button type="button" class="switch" role="switch" aria-checked="${w.enabled === false ? "false" : "true"}" aria-label="启用该时段" data-q-toggle="${idx}"><span class="pill"></span></button>` +
            `<button type="button" class="quiet-del" data-q-del="${idx}" aria-label="删除时段" title="删除">${closeSvg(15)}</button>` +
            "</div>"
          );
        })
        .join("") +
      "</div>";
  } else {
    html +=
      '<div class="quiet-empty">尚未设置免打扰时段，可点上方快捷模板或下方自定义添加</div>';
  }

  const taskOpts = quietAvailableTasks()
    .map((t) => {
      const val = "task:" + t;
      return `<option value="${esc(val)}"${quietCtx.draftScope === val ? " selected" : ""}>仅任务：${esc(rvTr(t, t))}</option>`;
    })
    .join("");
  const isRoleScope = quietCtx.draftScope === "role";

  html +=
    '<div class="quiet-form">' +
    '<div class="quiet-form-hd">添加自定义时段（支持跨午夜，如 23:30 至 07:00）</div>' +
    '<div class="quiet-row">' +
    `<select id="qtScopeSel" aria-label="限制范围"><option value="role"${isRoleScope ? " selected" : ""}>整个角色（防手动游玩顶号）</option>${taskOpts}</select>` +
    "</div>" +
    '<div class="quiet-row">' +
    `<input type="time" id="qtStart" value="${esc(quietCtx.draftStart)}" aria-label="开始时间" />` +
    '<span class="quiet-sep">至</span>' +
    `<input type="time" id="qtEnd" value="${esc(quietCtx.draftEnd)}" aria-label="结束时间" />` +
    "</div>" +
    '<div class="quiet-row">' +
    `<input type="text" id="qtLabel" maxlength="24" value="${esc(quietCtx.draftLabel)}" placeholder="备注（可选，如：晚间手动玩 / 后半夜不寄养）" />` +
    '<button type="button" class="quiet-add-btn" id="qtAddBtn">添加</button>' +
    "</div>" +
    (isRoleScope
      ? `<label class="quiet-check"><input type="checkbox" id="qtSameAcct"${quietCtx.draftSameAcct ? " checked" : ""} /><span>同时暂停同账号下其他角色（防止同通行证顶号）</span></label>`
      : "") +
    "</div>";

  const others = data.lastRoles.filter((x) => x.id !== quietCtx.pid);
  if (others.length) {
    const selCnt = Object.keys(quietCtx.syncTargets).filter((k) => quietCtx.syncTargets[k]).length;
    html +=
      '<div class="quiet-sync-box">' +
      `<button type="button" class="quiet-sync-tog" id="qtSyncTog" aria-expanded="${quietCtx.syncOpen ? "true" : "false"}">` +
      `<span>${quietCtx.syncOpen ? "收起同步选项" : "保存时追加同步到其他角色（不覆盖对方已有规则）"}${selCnt ? `（已选 ${selCnt}）` : ""}</span>` +
      `<span class="qt-sync-chev" aria-hidden="true">${quietCtx.syncOpen ? chevUpSvg(13) : chevDownSvg(13)}</span>` +
      "</button>" +
      (quietCtx.syncOpen
        ? '<div class="quiet-sync-list">' +
          others
            .map((o) => {
              const ck = !!quietCtx.syncTargets[o.id];
              return `<label class="quiet-sync-chip${ck ? " checked" : ""}"><input type="checkbox" data-q-sync="${esc(o.id)}"${ck ? " checked" : ""} /><span>${esc(o.name)}</span></label>`;
            })
            .join("") +
          "</div>"
        : "") +
      "</div>";
  }

  $("quietBody").innerHTML = html;

  const acts = $("quietActions");
  acts.replaceChildren();
  const saveBtn = document.createElement("button");
  saveBtn.type = "button";
  saveBtn.className = "btn-main";
  const syncCnt = Object.keys(quietCtx.syncTargets).filter((k) => quietCtx.syncTargets[k]).length;
  saveBtn.textContent = quietCtx.busy
    ? "正在保存…"
    : syncCnt
      ? `保存并同步给 ${syncCnt} 个角色`
      : "保存设置";
  saveBtn.disabled = quietCtx.busy;
  saveBtn.addEventListener("click", submitQuietSheet);

  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "btn-sub";
  cancelBtn.textContent = "取消";
  cancelBtn.disabled = quietCtx.busy;
  cancelBtn.addEventListener("click", requestCloseQuietSheet);
  acts.append(saveBtn, cancelBtn);

  $("qtPresetFoster").addEventListener("click", () => {
    if (
      tryAddRule({
        scope: "task",
        task: "KekkaiUtilize",
        start: "01:00",
        end: "07:00",
        same_account: false,
        label: "后半夜不寄养",
      })
    ) {
      quietCtx.draftDirty = false;
      renderQuietSheet();
    }
  });
  $("qtPresetEvening").addEventListener("click", () => {
    if (
      tryAddRule({
        scope: "role",
        task: "",
        start: "20:00",
        end: "23:00",
        same_account: true,
        label: "晚间手动玩",
      })
    ) {
      quietCtx.draftDirty = false;
      renderQuietSheet();
    }
  });
  $("qtScopeSel").addEventListener("change", (ev) => {
    quietCtx.draftScope = ev.target.value;
    quietCtx.draftSameAcct = ev.target.value === "role";
    quietCtx.draftDirty = true;
    renderQuietSheet();
  });
  $("qtStart").addEventListener("change", (ev) => {
    quietCtx.draftStart = ev.target.value;
    quietCtx.draftDirty = true;
    syncQuietDirtyUi();
  });
  $("qtEnd").addEventListener("change", (ev) => {
    quietCtx.draftEnd = ev.target.value;
    quietCtx.draftDirty = true;
    syncQuietDirtyUi();
  });
  $("qtLabel").addEventListener("input", (ev) => {
    quietCtx.draftLabel = ev.target.value;
    quietCtx.draftDirty = true;
    syncQuietDirtyUi();
  });
  $("qtLabel").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      const addBtn = $("qtAddBtn");
      if (addBtn) addBtn.click();
    }
  });
  const sameCb = $("qtSameAcct");
  if (sameCb) {
    sameCb.addEventListener("change", (ev) => {
      quietCtx.draftSameAcct = ev.target.checked;
      quietCtx.draftDirty = true;
      syncQuietDirtyUi();
    });
  }
  $("qtAddBtn").addEventListener("click", () => {
    const built = buildQuietRuleFromDraft({
      draftScope: quietCtx.draftScope,
      draftStart: ($("qtStart") && $("qtStart").value) || "",
      draftEnd: ($("qtEnd") && $("qtEnd").value) || "",
      draftSameAcct: quietCtx.draftSameAcct,
      draftLabel: ($("qtLabel") && $("qtLabel").value) || "",
    });
    if (!built.ok) {
      $("quietError").textContent = built.error;
      $("quietError").hidden = false;
      return;
    }
    if (tryAddRule(built.rule)) {
      quietCtx.draftLabel = "";
      quietCtx.draftDirty = false;
      renderQuietSheet();
    }
  });

  $all("#quietBody [data-q-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = Number(btn.getAttribute("data-q-toggle"));
      if (quietCtx.windows[i]) {
        quietCtx.windows[i].enabled = quietCtx.windows[i].enabled === false;
        renderQuietSheet();
      }
    });
  });

  $all("#quietBody [data-q-del]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = Number(btn.getAttribute("data-q-del"));
      quietCtx.windows.splice(i, 1);
      renderQuietSheet();
    });
  });

  const syncTog = $("qtSyncTog");
  if (syncTog) {
    syncTog.addEventListener("click", () => {
      quietCtx.syncOpen = !quietCtx.syncOpen;
      renderQuietSheet();
    });
  }

  $all("#quietBody [data-q-sync]").forEach((cb) => {
    cb.addEventListener("change", () => {
      quietCtx.syncTargets[cb.getAttribute("data-q-sync")] = cb.checked;
      renderQuietSheet();
    });
  });
}

async function submitQuietSheet() {
  if (quietCtx.busy) return;
  if (quietCtx.draftDirty) {
    const built = buildQuietRuleFromDraft({
      draftScope: quietCtx.draftScope,
      draftStart: ($("qtStart") && $("qtStart").value) || quietCtx.draftStart,
      draftEnd: ($("qtEnd") && $("qtEnd").value) || quietCtx.draftEnd,
      draftSameAcct: quietCtx.draftSameAcct,
      draftLabel: ($("qtLabel") && $("qtLabel").value) || quietCtx.draftLabel,
    });
    if (!built.ok) {
      $("quietError").textContent = built.error;
      $("quietError").hidden = false;
      return;
    }
    const added = addQuietRule(quietCtx.windows, built.rule);
    if (!added.ok && added.error !== "已有相同的时段规则") {
      $("quietError").textContent = added.error;
      $("quietError").hidden = false;
      return;
    }
    if (added.ok) quietCtx.windows = added.windows;
    quietCtx.draftDirty = false;
  }

  const targets = Object.keys(quietCtx.syncTargets).filter((k) => quietCtx.syncTargets[k]);
  quietCtx.busy = true;
  renderQuietSheet();
  try {
    await api.fetchJSON(
      `/role-catalog/${encodeURIComponent(quietCtx.pid)}/manage`,
      true,
      {
        action: "set_quiet",
        quiet_windows: quietCtx.windows,
        copy_to_pids: targets,
      },
    );
    quietCtx.initialSnapshot = JSON.stringify(quietCtx.windows);
    quietCtx.draftDirty = false;
    quietCtx.syncTargets = Object.create(null);
    closeQuietSheet();
    toast(
      targets.length
        ? `已保存并追加同步免打扰时段给 ${targets.length} 个角色`
        : "已保存免打扰时段",
    );

    const refreshList = [loadCatalog(false), loadBoard()];
    const rvOpenPid = rvState.pid;
    if (rvOpenPid) {
      refreshList.push(
        api
          .fetchJSON(`/rp/${encodeURIComponent(rvOpenPid)}/tasks_summary`)
          .then((sum) => {
            if (rvState.pid === rvOpenPid) {
              rvState.summary = sum;
              rvState.summaryPid = rvOpenPid;
              rvState.summaryFetchedAt = Date.now();
            }
          })
          .catch(() => {}),
      );
    }
    await Promise.all(refreshList);
    if (rvState.pid) {
      rvState.role = roleById(rvState.pid) || rvState.role;
      if (callbacks.onQuietSaved) callbacks.onQuietSaved();
    }
  } catch (err) {
    quietCtx.busy = false;
    renderQuietSheet();
    $("quietError").textContent = err.message || "保存失败";
    $("quietError").hidden = false;
  }
}

export function initQuietSheet() {
  registerOverlay("quietSheet", {
    beforeClose() {
      if (quietCtx.busy || !isQuietDirty()) return true;
      return confirmDialog({
        title: "放弃未保存的免打扰设置？",
        message: "当前对免打扰时段的修改尚未保存，关闭后将丢失这些更改。",
        confirmText: "放弃修改",
        cancelText: "继续编辑",
        tone: "danger",
      });
    },
    onClose() {
      quietCtx.busy = false;
      quietCtx.draftDirty = false;
      quietCtx.syncTargets = Object.create(null);
      syncQuietDirtyUi();
    },
  });
}
