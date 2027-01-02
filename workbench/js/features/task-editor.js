import { planHistoryStep } from "../core/back-nav.js";
import { esc, shanghaiDeferTarget, shanghaiNow } from "../core/format.js";
import {
  FISH_ARGS,
  TAIKO_ARGS,
  getActivationFieldVisibility,
  resolveCardTypeFromArgs,
} from "../core/kekkai-rules.js";
import { quietTaskSummaryText } from "../core/quiet-model.js";
import { rvFmtDue } from "../core/selectors.js";
import { countActiveFields, organizeTaskGroups } from "../core/task-layout.js";
import {
  WEEKDAY_LABELS,
  WEEKDAY_PRESETS,
  formatWeekdaysCsv,
  parseWeekdaysCsv,
  toggleWeekdayCsv,
  validateRvInput,
} from "../core/validators.js";
import {
  api,
  bumpTaskDirtySeq,
  isInPortal,
  rvEnumLabel,
  rvFieldCache,
  rvHelpText,
  rvServerNowSec,
  rvState,
  rvTr,
} from "../state/store.js";
import { $, $all } from "../ui/dom.js";
import { confirmDialog } from "../ui/confirm-modal.js";
import { chevDownSvg, chevUpSvg } from "../ui/icons.js";
import { toast } from "../ui/toast.js";
import { renderRvCatalog, renderRvHeader } from "./role-catalog.js";

const callbacks = {
  openCopySheet: () => {},
  openQuietSheet: () => {},
};

export function configureTaskEditor(opts) {
  Object.assign(callbacks, opts);
}

export function hasDirtyTaskFields() {
  const rvTask = $("rvTask");
  const body = $("rvTaskBody");
  if (!rvTask || rvTask.hidden || !body) return false;
  const fields = $all(".rv-field[data-prev]", body);
  for (let i = 0; i < fields.length; i++) {
    const f = fields[i];
    const ctrl = f.querySelector("input,textarea");
    if (ctrl && ctrl.value !== (f.getAttribute("data-prev") || "")) {
      return true;
    }
  }
  return false;
}

export async function confirmLeaveDirtyTask() {
  if (!hasDirtyTaskFields()) return true;
  return confirmDialog({
    title: "放弃未保存的修改？",
    message: "当前页面有尚未保存的参数修改，离开后将丢失这些修改。",
    confirmText: "放弃并离开",
    cancelText: "继续编辑",
    tone: "danger",
  });
}

function refreshToggleableGroupBadge(group) {
  if (!group || !rvState.taskArgs || !rvState.taskArgs[group]) return;
  const badge = document.querySelector(`[data-rv-group-badge="${CSS.escape ? CSS.escape(group) : group}"]`);
  if (!badge) return;
  const fields = rvState.taskArgs[group];
  const en = fields.find((f) => f && f.name === "enable");
  const isOn = en ? !!en.value : true;
  const cnt = countActiveFields(fields);
  badge.classList.toggle("on", isOn);
  badge.textContent = isOn ? (cnt > 0 ? `已启用 · ${cnt} 项` : "已启用") : "未启用";
}

function rvFlashFieldSaved(fieldEl) {
  const tag = fieldEl && fieldEl.querySelector(".rv-field-saved");
  if (!tag) return;
  tag.classList.add("show");
  clearTimeout(tag._t);
  tag._t = setTimeout(() => tag.classList.remove("show"), 1400);
}

function rvFieldHtml(group, f) {
  const name = f.name;
  const label = rvTr(name, rvTr(f.title, f.title || name));
  const help = rvHelpText(f);
  const longHelp = help.length > 76;
  const helpHtml = help
    ? `<div class="rv-field-help${longHelp ? " clamp" : ""}">${esc(help)}</div>` +
      (longHelp
        ? `<button type="button" class="rv-help-more" data-rv-help-more>展开说明 ${chevDownSvg(12)}</button>`
        : "")
    : "";
  const val = f.value;
  const tp = f.type || "string";
  const meta = `<div class="rv-field-meta"><div class="rv-field-lbl"><span>${esc(label)}</span><span class="rv-field-saved">✓ 已保存</span></div>${helpHtml}</div>`;

  if (tp === "boolean") {
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="boolean">` +
      `<div class="rv-field-row">${meta}` +
      `<div class="rv-ctrl-inline"><button type="button" class="switch rv-arg-sw" role="switch" aria-checked="${val ? "true" : "false"}" aria-label="${esc(label)}"><span class="pill"></span></button></div>` +
      "</div></div>"
    );
  }
  if (tp === "enum") {
    const opts = Array.isArray(f.enumEnum) ? f.enumEnum.slice() : [];
    const curStr = val == null ? "" : String(val);
    if (curStr && opts.indexOf(curStr) < 0) opts.unshift(curStr);
    const optsHtml = opts
      .map((o) => {
        const s = String(o);
        return `<option value="${esc(s)}"${s === curStr ? " selected" : ""}>${esc(rvEnumLabel(name, s))}</option>`;
      })
      .join("");
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="enum" data-prev="${esc(curStr)}">` +
      `<div class="rv-field-row">${meta}` +
      `<div class="rv-ctrl-inline"><select class="rv-select" aria-label="${esc(label)}">${optsHtml}</select></div>` +
      "</div></div>"
    );
  }
  if (tp === "integer") {
    const intStr = val == null ? "0" : String(val);
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="integer" data-prev="${esc(intStr)}">` +
      `<div class="rv-field-row">${meta}` +
      '<div class="rv-ctrl-inline"><div class="rv-stepper">' +
      '<button type="button" class="rv-step-btn" data-rv-step="-1" aria-label="减一">−</button>' +
      `<input type="number" step="1" value="${esc(intStr)}" aria-label="${esc(label)}" />` +
      '<button type="button" class="rv-step-btn" data-rv-step="1" aria-label="加一">+</button>' +
      '</div></div></div><div class="rv-err-inline" hidden></div></div>'
    );
  }
  if (tp === "number") {
    const numStr = val == null ? "" : String(val);
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="number" data-prev="${esc(numStr)}">` +
      `<div class="rv-field-row">${meta}` +
      `<div class="rv-ctrl-inline"><input class="rv-input short num" type="number" step="any" value="${esc(numStr)}" aria-label="${esc(label)}" /></div>` +
      '</div><div class="rv-err-inline" hidden></div></div>'
    );
  }
  if (tp === "multi_line") {
    const mlStr = val == null ? "" : String(val);
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="multi_line" data-prev="${esc(mlStr)}">` +
      meta +
      `<div class="rv-field-ctrl"><textarea class="rv-textarea num" rows="3" aria-label="${esc(label)}">${esc(mlStr)}</textarea></div>` +
      '<div class="rv-field-ctrl rv-field-ctrl-end"><button type="button" class="rv-save-btn primary rv-text-save" disabled>保存修改</button></div>' +
      '<div class="rv-err-inline" hidden></div></div>'
    );
  }

  const sVal = val == null ? "" : String(val);
  if (name === "synthesis_preference") {
    const curStr = sVal === "fish" ? "fish" : "taiko";
    const opts = ["taiko", "fish"];
    const optsHtml = opts
      .map(
        (o) =>
          `<option value="${o}"${o === curStr ? " selected" : ""}>${esc(rvEnumLabel(name, o))}</option>`,
      )
      .join("");
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="string" data-prev="${esc(curStr)}">` +
      `<div class="rv-field-row">${meta}` +
      `<div class="rv-ctrl-inline"><select class="rv-select" aria-label="${esc(label)}">${optsHtml}</select></div>` +
      "</div></div>"
    );
  }
  if (group === "welfare_dokan_config" && name === "patrol_weekdays") {
    const selectedDays = parseWeekdaysCsv(sVal);
    const canonical = formatWeekdaysCsv(selectedDays);
    const selectedSet = new Set(selectedDays);
    const dayBtns = WEEKDAY_LABELS.map((lbl, idx) => {
      const d = idx + 1;
      const on = selectedSet.has(d);
      return `<button type="button" class="rv-wday-btn" data-rv-wday="${d}" aria-pressed="${on ? "true" : "false"}">${esc(lbl)}</button>`;
    }).join("");
    const presetBtns = WEEKDAY_PRESETS.map((p) => {
      const on = canonical === p.value;
      return `<button type="button" class="rv-wday-preset" data-rv-wday-preset="${esc(p.value)}" aria-pressed="${on ? "true" : "false"}">${esc(p.label)}</button>`;
    }).join("");
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="string" data-prev="${esc(canonical)}">` +
      meta +
      `<div class="rv-wday-row" role="group" aria-label="${esc(label)}">${dayBtns}</div>` +
      `<div class="rv-wday-presets">${presetBtns}</div>` +
      '<div class="rv-err-inline" hidden></div></div>'
    );
  }
  let fmtHint = "";
  if (tp === "time") {
    const cleanTime = /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(sVal.trim())
      ? sVal.trim()
      : /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(sVal.trim())
        ? `${sVal.trim()}:00`
        : sVal;
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="time" data-prev="${esc(cleanTime)}">` +
      `<div class="rv-field-row">${meta}` +
      `<div class="rv-ctrl-inline"><input class="rv-input rv-time-inp num" type="time" step="1" value="${esc(cleanTime)}" aria-label="${esc(label)}" /></div>` +
      '</div><div class="rv-err-inline" hidden></div></div>'
    );
  }

  if (tp === "time_delta") {
    const mTd = sVal.trim().match(/^0?(\d)\s+([01]\d|2[0-3]):([0-5]\d):([0-5]\d)$/);
    if (mTd) {
      const dd = Number(mTd[1]);
      const hh = Number(mTd[2]);
      const mm = Number(mTd[3]);
      const ss = Number(mTd[4]);
      const canon = `0${dd} ${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
      const secSeg =
        ss > 0
          ? `<label class="rv-td-seg"><input type="number" inputmode="numeric" min="0" max="59" value="${ss}" data-rv-aux="td" data-td-part="s" aria-label="秒" /><span>秒</span></label>`
          : "";
      return (
        `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="time_delta" data-prev="${esc(canon)}" data-td-sec="${ss}">` +
        meta +
        `<input type="hidden" class="rv-td-val" value="${esc(canon)}" />` +
        '<div class="rv-td-segs">' +
        `<label class="rv-td-seg"><input type="number" inputmode="numeric" min="0" max="9" value="${dd}" data-rv-aux="td" data-td-part="d" aria-label="天" /><span>天</span></label>` +
        `<label class="rv-td-seg"><input type="number" inputmode="numeric" min="0" max="23" value="${hh}" data-rv-aux="td" data-td-part="h" aria-label="小时" /><span>时</span></label>` +
        `<label class="rv-td-seg"><input type="number" inputmode="numeric" min="0" max="59" value="${mm}" data-rv-aux="td" data-td-part="m" aria-label="分钟" /><span>分</span></label>` +
        secSeg +
        '<button type="button" class="rv-save-btn primary rv-text-save" hidden>保存</button>' +
        '</div><div class="rv-err-inline" hidden></div></div>'
      );
    }
  }

  if (tp === "date_time") {
    const dtLocal = /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(sVal.trim())
      ? sVal.trim().replace(" ", "T").slice(0, 16)
      : "";
    return (
      `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="date_time" data-prev="${esc(sVal)}">` +
      meta +
      '<div class="rv-field-ctrl">' +
      `<input class="rv-input num" type="text" value="${esc(sVal)}" aria-label="${esc(label)}" />` +
      '<button type="button" class="rv-save-btn primary rv-text-save" hidden>保存</button>' +
      "</div>" +
      '<div class="rv-dt-presets">' +
      '<button type="button" class="rv-preset-chip" data-rv-dt-preset="now">立即</button>' +
      '<button type="button" class="rv-preset-chip" data-rv-dt-preset="10">+10分</button>' +
      '<button type="button" class="rv-preset-chip" data-rv-dt-preset="60">+1小时</button>' +
      '<button type="button" class="rv-preset-chip" data-rv-dt-preset="tom09">明早9点</button>' +
      `<label class="rv-preset-chip rv-dt-pick">选时间<input type="datetime-local" class="rv-native-dt" data-rv-aux="dt" value="${esc(dtLocal)}" aria-label="选择日期时间" /></label>` +
      "</div>" +
      '<div class="rv-err-inline" hidden></div></div>'
    );
  }

  let extraBtn = "";
  if (tp === "time_delta") {
    fmtHint = "格式：天 时:分:秒（如 00 06:00:00 表示 6 小时）";
  }

  return (
    `<div class="rv-field" data-rv-group="${esc(group)}" data-rv-arg="${esc(name)}" data-rv-type="${esc(tp)}" data-prev="${esc(sVal)}">` +
    meta +
    '<div class="rv-field-ctrl">' +
    `<input class="rv-input${tp !== "string" ? " num" : ""}" type="text" value="${esc(sVal)}" aria-label="${esc(label)}" />` +
    extraBtn +
    '<button type="button" class="rv-save-btn rv-text-save" hidden>保存</button>' +
    "</div>" +
    (fmtHint ? `<div class="rv-hint-fmt">${esc(fmtHint)}</div>` : "") +
    '<div class="rv-err-inline" hidden></div></div>'
  );
}

export function syncRvFieldVisibility() {
  if (rvState.task !== "KekkaiActivation") return;
  const body = $("rvTaskBody");
  if (!body) return;
  const sel = body.querySelector(
    '.rv-field[data-rv-group="activation_config"][data-rv-arg="card_type"] select',
  );
  const ct = sel ? sel.value : resolveCardTypeFromArgs(rvState.taskArgs);
  const { showTaiko, showFish } = getActivationFieldVisibility(ct);
  TAIKO_ARGS.forEach((arg) => {
    const el = body.querySelector(
      `.rv-field[data-rv-group="activation_config"][data-rv-arg="${arg}"]`,
    );
    if (el) el.hidden = !showTaiko;
  });
  FISH_ARGS.forEach((arg) => {
    const el = body.querySelector(
      `.rv-field[data-rv-group="activation_config"][data-rv-arg="${arg}"]`,
    );
    if (el) el.hidden = !showFish;
  });
}

export function renderRvTask(anim) {
  renderRvHeader();
  $("rvCatalog").hidden = true;
  $("rvTask").hidden = false;
  const body = $("rvTaskBody");
  if (anim === "fwd") {
    body.classList.remove("rv-enter-fwd");
    void body.offsetWidth;
    body.classList.add("rv-enter-fwd");
  }
  if (rvState.loadingTask || !rvState.taskArgs) {
    body.innerHTML =
      '<div class="card rv-skel-card"><div class="rv-skel-line sk-shimmer rv-skel-w45"></div><div class="rv-skel-line sk-shimmer rv-skel-w85"></div><div class="rv-skel-line sk-shimmer rv-skel-w70"></div></div>' +
      '<div class="card rv-skel-card"><div class="rv-skel-line sk-shimmer rv-skel-w38"></div><div class="rv-skel-line sk-shimmer rv-skel-w92"></div><div class="rv-skel-line sk-shimmer rv-skel-w80"></div></div>';
    return;
  }

  const data = rvState.taskArgs;
  let html = "";
  if (data.scheduler && data.scheduler.length) {
    const byName = Object.create(null);
    data.scheduler.forEach((f) => {
      byName[f.name] = f;
    });
    const enField = byName.enable;
    const nxField = byName.next_run;
    const enabled = enField ? !!enField.value : false;
    const nxVal = nxField && nxField.value != null ? String(nxField.value) : "";
    const due = rvFmtDue(nxVal, enabled, rvServerNowSec());
    const relAttr =
      enabled && due.sec !== null
        ? ` data-rv-due="${due.sec}" data-rv-due-txt="已到点" data-rv-cls-on="nx-rel" data-rv-cls-due="nx-rel due"`
        : "";
    const others = data.scheduler.filter((f) => f.name !== "enable");
    const qTxt = quietTaskSummaryText(rvState.role, rvState.task, rvTr);
    // Bug #3 fix: escape due.text when rendering #rvSchedNextRel!
    const relLabel = enabled ? (due.cls === "due" ? "已到点" : esc(due.text)) : "已停用";

    html +=
      `<div class="card rv-sched-card${enabled ? " is-on" : ""}">` +
      (enField
        ? `<div class="rv-sched-top rv-field" data-rv-group="scheduler" data-rv-arg="enable" data-rv-type="boolean">` +
          `<div class="rv-sched-info"><span class="st-lbl">启用该任务 <span class="rv-field-saved">✓ 已保存</span></span><span class="st-sub">${enabled ? "已加入自动调度队列" : "当前已停用，不会自动运行"}</span></div>` +
          `<button type="button" class="switch rv-arg-sw" role="switch" aria-checked="${enabled ? "true" : "false"}" aria-label="启用${esc(rvTr(rvState.task, rvState.task))}"><span class="pill"></span></button></div>`
        : "") +
      (nxField
        ? '<div class="rv-sched-next">' +
          '<span class="nx-k">下次运行</span>' +
          `<button type="button" class="rv-nx-edit num" id="rvSchedNextVal" title="点击编辑下次运行时间">${esc(nxVal || "-")}</button>` +
          `<span class="nx-rel${due.cls === "due" ? " due" : ""}" id="rvSchedNextRel"${relAttr}>${relLabel}</span>` +
          '<span class="sp"></span>' +
          '<button type="button" class="rv-run-now" id="rvRunNow">立即运行</button>' +
          "</div>" +
          '<div class="rv-quick-defer" role="group" aria-label="快捷调整下次运行时间">' +
          '<span class="rv-quick-lbl">快捷延后</span>' +
          '<button type="button" class="rv-defer-chip" data-rv-defer="15">+15分</button>' +
          '<button type="button" class="rv-defer-chip" data-rv-defer="30">+30分</button>' +
          '<button type="button" class="rv-defer-chip" data-rv-defer="60">+1小时</button>' +
          '<button type="button" class="rv-defer-chip" data-rv-defer="tom09">明日 09:00</button>' +
          "</div>"
        : "") +
      '<div class="rv-sched-quiet">' +
      '<span class="sq-k">禁跑时段</span>' +
      `<span class="sq-v num">${esc(qTxt || "未设置（全天可运行）")}</span>` +
      `<button type="button" class="sq-btn" id="rvTaskQuietBtn">${qTxt ? "管理" : "设置"}</button>` +
      "</div>" +
      (others.length
        ? `<button type="button" class="rv-sched-tog" id="rvSchedTog" aria-expanded="${rvState.schedOpen ? "true" : "false"}">${
            rvState.schedOpen
              ? "收起调度细节 " + chevUpSvg(13)
              : "展开调度细节（优先级 / 间隔）" + chevDownSvg(13)
          }</button>` +
          `<div class="acc-wrap${rvState.schedOpen ? " open" : ""}" id="rvSchedAcc"><div class="acc-in">` +
          others.map((f) => rvFieldHtml("scheduler", f)).join("") +
          "</div></div>"
        : "") +
      "</div>";
  }

  const groups = organizeTaskGroups(rvState.task, data, {
    preserveOrder: rvState.groupOrder,
  });
  if (groups.length && !rvState.groupOrder) {
    rvState.groupOrder = groups.map((g) => g.group);
    groups.forEach((g) => {
      if (g.toggleable && rvState.groupOpen[g.group] === undefined) {
        rvState.groupOpen[g.group] = g.enabled;
      }
    });
  }

  const toggleableGroups = groups.filter((g) => g.toggleable);
  if (toggleableGroups.length >= 3) {
    const enabledCount = toggleableGroups.filter((g) => g.enabled).length;
    const allOpen = toggleableGroups.every((g) => !!rvState.groupOpen[g.group]);
    html +=
      '<div class="rv-groups-bar">' +
      `<span class="rv-groups-bar-stat">已启用 <strong class="num">${enabledCount}</strong> / <span class="num">${toggleableGroups.length}</span> 项子模块</span>` +
      '<span class="sp"></span>' +
      `<button type="button" class="rv-groups-bar-btn" data-rv-groups-action="${allOpen ? "collapse-off" : "expand-all"}">${
        allOpen ? "仅展开已启用" : "全部展开"
      }</button>` +
      "</div>";
  }

  let hasNonSched = false;
  groups.forEach((g) => {
    hasNonSched = true;
    const gZh = rvTr(g.group, "");
    const gTitle = gZh || g.group;
    const primaryHtml = g.primaryFields.map((f) => rvFieldHtml(g.group, f)).join("");
    let foldedHtml = "";
    if (g.foldedFields.length) {
      const fKey = `${rvState.task}:${g.group}`;
      const fOpen = !!rvState.foldOpen[fKey];
      const badgeTxt =
        g.foldedActiveCount > 0 ? `（已开启 ${g.foldedActiveCount} 项）` : `（${g.foldedFields.length} 项）`;
      foldedHtml =
        `<button type="button" class="rv-fold-tog" data-rv-fold-toggle="${esc(fKey)}" aria-expanded="${fOpen ? "true" : "false"}">` +
        `<span>${esc(g.foldLabel)}${esc(badgeTxt)}</span>` +
        `<span class="rv-fold-ico">${fOpen ? chevUpSvg(13) : chevDownSvg(13)}</span>` +
        "</button>" +
        `<div class="acc-wrap${fOpen ? " open" : ""}" data-rv-fold-body="${esc(fKey)}"><div class="acc-in">` +
        g.foldedFields.map((f) => rvFieldHtml(g.group, f)).join("") +
        "</div></div>";
    }

    if (g.toggleable) {
      const isOpen =
        rvState.groupOpen[g.group] !== undefined ? !!rvState.groupOpen[g.group] : g.enabled;
      const badgeText = g.enabled
        ? g.activeCount > 0
          ? `已启用 · ${g.activeCount} 项`
          : "已启用"
        : "未启用";
      html +=
        `<div class="card rv-group rv-group-tog${g.enabled ? " is-on" : ""}${isOpen ? " is-open" : ""}" data-rv-card-group="${esc(g.group)}">` +
        '<div class="rv-group-hd rv-group-hd-tog">' +
        `<button type="button" class="rv-group-hd-btn" data-rv-group-toggle="${esc(g.group)}" aria-expanded="${isOpen ? "true" : "false"}">` +
        `<span class="rv-group-chev" aria-hidden="true">${isOpen ? chevUpSvg(14) : chevDownSvg(14)}</span>` +
        '<span class="rv-group-title-wrap">' +
        `<span class="rv-group-title">${esc(gTitle)}</span>` +
        `<span class="rv-group-badge${g.enabled ? " on" : ""}" data-rv-group-badge="${esc(g.group)}">${esc(badgeText)}</span>` +
        "</span></button>" +
        `<div class="rv-group-sw rv-field" data-rv-group="${esc(g.group)}" data-rv-arg="enable" data-rv-type="boolean">` +
        '<span class="rv-field-saved">✓</span>' +
        `<button type="button" class="switch rv-arg-sw" role="switch" aria-checked="${g.enabled ? "true" : "false"}" aria-label="启用${esc(gTitle)}"><span class="pill"></span></button>` +
        "</div></div>" +
        `<div class="acc-wrap${isOpen ? " open" : ""}" data-rv-group-body="${esc(g.group)}"><div class="acc-in">` +
        primaryHtml +
        foldedHtml +
        "</div></div></div>";
    } else {
      html +=
        '<div class="card rv-group">' +
        `<div class="rv-group-hd"><span>${esc(gTitle)}</span></div>` +
        primaryHtml +
        foldedHtml +
        "</div>";
    }
  });

  if (hasNonSched) {
    html +=
      '<div class="card rv-copy-card">' +
      '<div class="rv-copy-meta">' +
      '<span class="rv-copy-title">批量同步配置</span>' +
      '<span class="rv-copy-sub">仅复制本页业务参数，不会改动其他角色的启用开关与下次运行时间</span>' +
      "</div>" +
      '<button type="button" class="rv-copy-btn" id="rvCopyToRoles">复制到其他角色</button>' +
      "</div>";
  }
  if (!html) {
    html = '<div class="card rv-empty">该任务暂无可配置参数</div>';
  }
  body.innerHTML = html;
  syncRvFieldVisibility();
}

export async function openTaskDetail(task, opts = {}) {
  if (!rvState.pid || !task) return;
  const seq = ++rvState.taskSeq;
  if (!opts.skipPush) rvState.catalogScrollY = window.scrollY || 0;
  const cacheKey = `${rvState.pid}:${task}`;
  const cached = rvState.argsCache[cacheKey];
  const isNewTask = rvState.task !== task;
  rvState.task = task;
  rvState.taskArgs = cached || null;
  rvState.loadingTask = !cached;
  if (!opts.silent || isNewTask) {
    rvState.schedOpen = false;
    rvState.groupOrder = null;
    rvState.groupOpen = Object.create(null);
    rvState.foldOpen = Object.create(null);
  }
  if (!opts.skipPush) {
    const step = planHistoryStep({
      inPortal: isInPortal(),
      historyDepth: rvState.historyDepth,
      action: "push",
    });
    rvState.historyDepth = step.nextDepth;
    if (step.op === "push") {
      history.pushState(
        { pid: rvState.pid, task, depth: step.nextDepth },
        "",
        `?role=${encodeURIComponent(rvState.pid)}&task=${encodeURIComponent(task)}`,
      );
    }
  }
  if (!opts.silent) {
    window.scrollTo(0, 0);
    renderRvTask("fwd");
  }

  // Bug #8 fix: snapshot mutation sequence before GET /args so background fetch NEVER reverts user edits!
  const startDirtySeq = rvState.taskDirtySeq;
  try {
    const args = await api.fetchJSON(
      `/rp/${encodeURIComponent(rvState.pid)}/oas1/${encodeURIComponent(task)}/args`,
    );
    if (seq !== rvState.taskSeq || rvState.task !== task) return;
    if (rvState.taskDirtySeq !== startDirtySeq) {
      rvState.loadingTask = false;
      return;
    }
    const freshStr = JSON.stringify(args);
    const oldStr = cached ? JSON.stringify(cached) : "";
    rvState.argsCache[cacheKey] = args;
    rvState.taskArgs = args;
    rvState.loadingTask = false;
    const bodyEl = $("rvTaskBody");
    const editingInside =
      bodyEl &&
      bodyEl.contains(document.activeElement) &&
      /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
    if (!cached || (!editingInside && !hasDirtyTaskFields() && freshStr !== oldStr)) {
      renderRvTask();
    }
  } catch (e) {
    if (seq !== rvState.taskSeq) return;
    rvState.loadingTask = false;
    if (!rvState.taskArgs) {
      $("rvTaskBody").innerHTML = `<div class="card rv-empty">${esc((e && e.message) || "读取任务参数失败")}</div>`;
    }
  }
}

export async function closeTaskDetail(opts = {}) {
  if (!opts.force && !(await confirmLeaveDirtyTask())) return false;
  if (!opts.skipPush && rvState.pid) {
    const step = planHistoryStep({
      inPortal: isInPortal(),
      historyDepth: rvState.historyDepth,
      action: "back",
    });
    if (step.op === "back") {
      history.back();
      return true;
    }
    rvState.historyDepth = step.nextDepth;
    if (step.op === "replace") {
      history.replaceState(
        { pid: rvState.pid, task: null, depth: 0 },
        "",
        `?role=${encodeURIComponent(rvState.pid)}`,
      );
    }
  }
  rvState.task = null;
  rvState.taskArgs = null;
  rvState.loadingTask = false;
  rvState.groupOrder = null;
  rvState.groupOpen = Object.create(null);
  rvState.foldOpen = Object.create(null);
  renderRvCatalog("back");
  requestAnimationFrame(() => window.scrollTo(0, rvState.catalogScrollY || 0));
  return true;
}

export function commitRvInput(fieldEl, ctrl) {
  if (!fieldEl || !ctrl || !rvState.pid || !rvState.task) return;
  // Bug #2 fix: serialize per-field PUTs with in-flight lock
  if (fieldEl.dataset.saving === "1") return;

  const group = fieldEl.getAttribute("data-rv-group");
  const arg = fieldEl.getAttribute("data-rv-arg");
  const tp = fieldEl.getAttribute("data-rv-type") || "string";
  const prev = fieldEl.getAttribute("data-prev") || "";
  const errEl = fieldEl.querySelector(".rv-err-inline");
  const stepper = fieldEl.querySelector(".rv-stepper");
  if (errEl) {
    errEl.hidden = true;
    errEl.textContent = "";
  }
  ctrl.classList.remove("err");
  if (stepper) stepper.classList.remove("err");

  const rawVal =
    tp === "time" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(ctrl.value || "").trim())
      ? `${String(ctrl.value).trim()}:00`
      : ctrl.value;
  const parsed = validateRvInput(tp, rawVal);
  if (parsed.err) {
    ctrl.classList.add("err");
    if (stepper) stepper.classList.add("err");
    if (errEl) {
      errEl.textContent = parsed.err;
      errEl.hidden = false;
    }
    return;
  }

  const val = parsed.val;
  if (ctrl.tagName !== "SELECT") ctrl.value = val;
  if (val === prev) {
    const sb0 = fieldEl.querySelector(".rv-text-save");
    if (sb0) {
      if (tp === "multi_line") sb0.disabled = true;
      else sb0.hidden = true;
    }
    return;
  }

  bumpTaskDirtySeq();
  fieldEl.dataset.saving = "1";
  const sb = fieldEl.querySelector(".rv-text-save");
  if (sb) sb.disabled = true;
  ctrl.disabled = true;

  const pid = rvState.pid;
  const task = rvState.task;
  api
    .saveTaskArg(pid, task, group, arg, tp, val)
    .then(() => {
      fieldEl.setAttribute("data-prev", val);
      const cacheVal = tp === "integer" || tp === "number" ? Number(val) : val;
      rvFieldCache(task, group, arg, cacheVal);
      if (sb) {
        if (tp === "multi_line") sb.disabled = true;
        else sb.hidden = true;
      }
      rvFlashFieldSaved(fieldEl);
      refreshToggleableGroupBadge(group);
      if (group === "scheduler" && arg === "next_run") {
        const nv = $("rvSchedNextVal");
        const nr = $("rvSchedNextRel");
        const info = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
        if (info) {
          info.effective_next_run = null;
          info.quiet_label = "";
        }
        const due = rvFmtDue(val, info ? info.enable : true, rvServerNowSec());
        if (nv) nv.textContent = val;
        if (nr) {
          nr.textContent = info && !info.enable ? "已停用" : due.cls === "due" ? "已到点" : due.text;
          nr.className = "nx-rel" + (due.cls === "due" ? " due" : "");
          if (info && info.enable && due.sec !== null) {
            nr.setAttribute("data-rv-due", String(due.sec));
          } else {
            nr.removeAttribute("data-rv-due");
          }
        }
      }
      syncRvFieldVisibility();
    })
    .catch((err) => {
      ctrl.value = prev;
      if (tp === "time_delta") {
        const mPrev = String(prev || "").match(/^0?(\d)\s+([01]\d|2[0-3]):([0-5]\d):([0-5]\d)$/);
        if (mPrev) {
          const setPart = (part, v) => {
            const el = fieldEl.querySelector(`[data-td-part="${part}"]`);
            if (el) el.value = String(Number(v));
          };
          setPart("d", mPrev[1]);
          setPart("h", mPrev[2]);
          setPart("m", mPrev[3]);
          setPart("s", mPrev[4]);
        }
      }
      syncRvFieldVisibility();
      ctrl.classList.add("err");
      if (stepper) stepper.classList.add("err");
      const msg = (err && err.message) || "保存失败";
      if (errEl) {
        errEl.textContent = msg;
        errEl.hidden = false;
      }
      toast("保存失败：" + msg);
    })
    .finally(() => {
      delete fieldEl.dataset.saving;
      ctrl.disabled = false;
      if (sb && tp !== "multi_line") sb.disabled = false;
    });
}

export function initTaskEditor() {
  $("rvTaskRefresh").addEventListener("click", async () => {
    if (!rvState.pid || !rvState.task) return;
    if (!(await confirmLeaveDirtyTask())) return;
    const b = $("rvTaskRefresh");
    b.classList.add("spinning");
    b.disabled = true;
    delete rvState.argsCache[`${rvState.pid}:${rvState.task}`];
    openTaskDetail(rvState.task, { skipPush: true, silent: true })
      .then(() => {
        renderRvTask();
        toast("已同步最新参数");
      })
      .finally(() => {
        b.classList.remove("spinning");
        b.disabled = false;
      });
  });

  const body = $("rvTaskBody");

  body.addEventListener("click", async (e) => {
    const qBtn = e.target.closest("#rvTaskQuietBtn");
    if (qBtn) {
      callbacks.openQuietSheet(rvState.task);
      return;
    }
    const copyBtn = e.target.closest("#rvCopyToRoles");
    if (copyBtn) {
      callbacks.openCopySheet();
      return;
    }
    const nxBtn = e.target.closest("#rvSchedNextVal");
    if (nxBtn) {
      if (!rvState.schedOpen) {
        rvState.schedOpen = true;
        const tog0 = $("rvSchedTog");
        const acc0 = $("rvSchedAcc");
        if (tog0) {
          tog0.setAttribute("aria-expanded", "true");
          tog0.innerHTML = "收起调度细节 " + chevUpSvg(13);
        }
        if (acc0) acc0.classList.add("open");
      }
      const nxInp = document.querySelector('#rvSchedAcc [data-rv-arg="next_run"] input');
      if (nxInp) {
        setTimeout(() => {
          nxInp.focus();
          nxInp.select();
        }, 160);
      }
      return;
    }
    const tog = e.target.closest("#rvSchedTog");
    if (tog) {
      rvState.schedOpen = !rvState.schedOpen;
      tog.setAttribute("aria-expanded", rvState.schedOpen ? "true" : "false");
      tog.innerHTML = rvState.schedOpen
        ? "收起调度细节 " + chevUpSvg(13)
        : "展开调度细节（优先级 / 间隔）" + chevDownSvg(13);
      const acc = $("rvSchedAcc");
      if (acc) acc.classList.toggle("open", rvState.schedOpen);
      return;
    }
    const deferBtn = e.target.closest("[data-rv-defer]");
    if (deferBtn && rvState.pid && rvState.task && !deferBtn.disabled) {
      bumpTaskDirtySeq();
      const mode = deferBtn.getAttribute("data-rv-defer");
      const lbl = deferBtn.textContent.trim();
      const targetStr = shanghaiDeferTarget(mode);
      const pid = rvState.pid;
      const task = rvState.task;
      const info = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
      const sched = rvState.taskArgs && rvState.taskArgs.scheduler;
      const nxF = Array.isArray(sched) ? sched.find((f) => f && f.name === "next_run") : null;
      const prevNext =
        (nxF && nxF.value != null ? String(nxF.value) : "") ||
        (info && info.next_run ? String(info.next_run) : "");
      const prevEff = info ? info.effective_next_run : null;
      const prevQLbl = info ? info.quiet_label : "";
      const allDefer = $all("#rvTaskBody [data-rv-defer]");
      allDefer.forEach((b) => {
        b.disabled = true;
      });
      api
        .saveTaskArg(pid, task, "scheduler", "next_run", "date_time", targetStr)
        .then(() => {
          const curInfo = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
          if (curInfo) {
            curInfo.effective_next_run = null;
            curInfo.quiet_label = "";
          }
          rvFieldCache(task, "scheduler", "next_run", targetStr);
          if (rvState.pid === pid && rvState.task === task) renderRvTask();
          toast(
            `已将下次运行设为 ${targetStr.slice(11, 16)}（${lbl}）`,
            prevNext ? "撤销" : undefined,
            prevNext
              ? () => {
                  bumpTaskDirtySeq();
                  api
                    .saveTaskArg(pid, task, "scheduler", "next_run", "date_time", prevNext)
                    .then(() => {
                      const latestInfo =
                        rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
                      if (latestInfo) {
                        latestInfo.next_run = prevNext;
                        latestInfo.effective_next_run = prevEff;
                        latestInfo.quiet_label = prevQLbl;
                      }
                      rvFieldCache(task, "scheduler", "next_run", prevNext);
                      if (rvState.pid === pid && rvState.task === task) renderRvTask();
                      toast("已恢复原计划时间");
                    })
                    .catch((err) => {
                      toast("撤销失败：" + ((err && err.message) || "请重试"));
                    });
                }
              : undefined,
          );
        })
        .catch((err) => {
          toast("调整失败：" + ((err && err.message) || "请重试"));
        })
        .finally(() => {
          $all("#rvTaskBody [data-rv-defer]").forEach((b) => {
            b.disabled = false;
          });
        });
      return;
    }
    const runNow = e.target.closest("#rvRunNow");
    if (runNow && rvState.pid && rvState.task) {
      const pid = rvState.pid;
      const task = rvState.task;
      const taskName = rvTr(task, task);
      const preInfo = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
      const confirmed = await confirmDialog({
        title: `立即运行「${taskName}」？`,
        message:
          preInfo && !preInfo.enable
            ? "将把下次运行时间设为现在（注意：该任务当前尚未启用）。"
            : "确认后将把该任务排入当前就绪队列。",
        detail: "将把该任务下次运行时间设为现在并排入就绪队列",
        confirmText: "立即运行",
        cancelText: "取消",
        tone: "primary",
      });
      if (!confirmed || rvState.pid !== pid || rvState.task !== task) return;
      bumpTaskDirtySeq();
      const curBtn = $("rvRunNow");
      if (curBtn) curBtn.disabled = true;
      const nowStr = shanghaiNow();
      api
        .saveTaskArg(pid, task, "scheduler", "next_run", "date_time", nowStr)
        .then(() => {
          const info = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
          if (info) {
            info.effective_next_run = null;
            info.quiet_label = "";
          }
          rvFieldCache(task, "scheduler", "next_run", nowStr);
          renderRvTask();
          if (info && !info.enable) {
            toast("时间已设为现在，该任务尚未启用", "立即启用", () => {
              const sw = document.querySelector(
                '#rvTaskBody [data-rv-group="scheduler"][data-rv-arg="enable"] .rv-arg-sw',
              );
              if (sw) sw.click();
            });
          } else {
            toast(`已安排「${taskName}」立即加入就绪队列`);
          }
        })
        .catch((err) => {
          toast("设置失败：" + ((err && err.message) || "请重试"));
        })
        .finally(() => {
          const b = $("rvRunNow");
          if (b) b.disabled = false;
        });
      return;
    }
    const stepBtn = e.target.closest("[data-rv-step]");
    if (stepBtn && !stepBtn.disabled) {
      const fElS = stepBtn.closest(".rv-field");
      const inpS = fElS && fElS.querySelector("input");
      if (inpS && !inpS.disabled && fElS.dataset.saving !== "1") {
        bumpTaskDirtySeq();
        let curN = parseInt((inpS.value || "0").trim(), 10);
        if (!Number.isFinite(curN)) curN = 0;
        inpS.value = String(curN + Number(stepBtn.getAttribute("data-rv-step")));
        commitRvInput(fElS, inpS);
      }
      return;
    }
    const hmBtn = e.target.closest("[data-rv-help-more]");
    if (hmBtn) {
      const hEl = hmBtn.previousElementSibling;
      if (hEl) {
        const clamped = hEl.classList.toggle("clamp");
        hmBtn.innerHTML = clamped
          ? "展开说明 " + chevDownSvg(12)
          : "收起说明 " + chevUpSvg(12);
      }
      return;
    }
    const gActBtn = e.target.closest("[data-rv-groups-action]");
    if (gActBtn && rvState.taskArgs) {
      const act = gActBtn.getAttribute("data-rv-groups-action");
      const groups = organizeTaskGroups(rvState.task, rvState.taskArgs, {
        preserveOrder: rvState.groupOrder,
      });
      groups.forEach((g) => {
        if (!g.toggleable) return;
        rvState.groupOpen[g.group] = act === "expand-all" ? true : g.enabled;
      });
      renderRvTask();
      return;
    }
    const gTogBtn = e.target.closest("[data-rv-group-toggle]");
    if (gTogBtn) {
      const grp = gTogBtn.getAttribute("data-rv-group-toggle");
      const nextOpen = !rvState.groupOpen[grp];
      rvState.groupOpen[grp] = nextOpen;
      gTogBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      const card = gTogBtn.closest(".rv-group-tog");
      if (card) card.classList.toggle("is-open", nextOpen);
      const chev = gTogBtn.querySelector(".rv-group-chev");
      if (chev) chev.innerHTML = nextOpen ? chevUpSvg(14) : chevDownSvg(14);
      const gBody = card && card.querySelector("[data-rv-group-body]");
      if (gBody) gBody.classList.toggle("open", nextOpen);
      return;
    }
    const fTogBtn = e.target.closest("[data-rv-fold-toggle]");
    if (fTogBtn) {
      const fKey = fTogBtn.getAttribute("data-rv-fold-toggle");
      const nextOpen = !rvState.foldOpen[fKey];
      rvState.foldOpen[fKey] = nextOpen;
      fTogBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      const ico = fTogBtn.querySelector(".rv-fold-ico");
      if (ico) ico.innerHTML = nextOpen ? chevUpSvg(13) : chevDownSvg(13);
      const fBody = fTogBtn.nextElementSibling;
      if (fBody && fBody.hasAttribute("data-rv-fold-body")) {
        fBody.classList.toggle("open", nextOpen);
      }
      return;
    }
    const wdayBtn = e.target.closest("[data-rv-wday], [data-rv-wday-preset]");
    if (wdayBtn && rvState.pid && rvState.task) {
      const fieldEl = wdayBtn.closest(".rv-field");
      if (!fieldEl || fieldEl.dataset.saving === "1") return;
      const prev = fieldEl.getAttribute("data-prev") || "1,2,3,4,5,6,7";
      let nextVal = prev;
      if (wdayBtn.hasAttribute("data-rv-wday-preset")) {
        nextVal = formatWeekdaysCsv(parseWeekdaysCsv(wdayBtn.getAttribute("data-rv-wday-preset")));
      } else {
        const res = toggleWeekdayCsv(prev, wdayBtn.getAttribute("data-rv-wday"));
        if (!res.ok) {
          toast(res.err || "至少保留一天");
          return;
        }
        nextVal = res.value;
      }
      if (nextVal === prev) return;
      bumpTaskDirtySeq();
      const group = fieldEl.getAttribute("data-rv-group");
      const arg = fieldEl.getAttribute("data-rv-arg");
      const pid = rvState.pid;
      const task = rvState.task;
      const syncWdayButtons = (csv) => {
        const set = new Set(parseWeekdaysCsv(csv));
        const canon = formatWeekdaysCsv(Array.from(set));
        $all("[data-rv-wday]", fieldEl).forEach((b) => {
          b.setAttribute("aria-pressed", set.has(Number(b.getAttribute("data-rv-wday"))) ? "true" : "false");
        });
        $all("[data-rv-wday-preset]", fieldEl).forEach((b) => {
          b.setAttribute("aria-pressed", b.getAttribute("data-rv-wday-preset") === canon ? "true" : "false");
        });
      };
      fieldEl.dataset.saving = "1";
      const allBtns = $all("[data-rv-wday], [data-rv-wday-preset]", fieldEl);
      allBtns.forEach((b) => {
        b.disabled = true;
      });
      syncWdayButtons(nextVal);
      api
        .saveTaskArg(pid, task, group, arg, "string", nextVal)
        .then(() => {
          fieldEl.setAttribute("data-prev", nextVal);
          rvFieldCache(task, group, arg, nextVal);
          rvFlashFieldSaved(fieldEl);
          // Reload task args quietly so backend-realigned Dokan next_run reflects immediately.
          delete rvState.argsCache[`${pid}:${task}`];
          return openTaskDetail(task, { skipPush: true, silent: true }).then(() => {
            if (rvState.pid === pid && rvState.task === task) {
              const sched = rvState.taskArgs && rvState.taskArgs.scheduler;
              const nxF = Array.isArray(sched) ? sched.find((f) => f && f.name === "next_run") : null;
              const info = rvState.summary && rvState.summary.tasks && rvState.summary.tasks[task];
              if (nxF && nxF.value != null && info) {
                info.next_run = String(nxF.value);
                info.effective_next_run = null;
              }
              renderRvTask();
            }
          });
        })
        .catch((err) => {
          syncWdayButtons(prev);
          toast("保存失败：" + ((err && err.message) || "请重试"));
        })
        .finally(() => {
          delete fieldEl.dataset.saving;
          allBtns.forEach((b) => {
            b.disabled = false;
          });
        });
      return;
    }
    const argSw = e.target.closest(".rv-arg-sw");
    if (argSw && rvState.pid && rvState.task) {
      const fieldEl = argSw.closest(".rv-field");
      if (!fieldEl || argSw.disabled) return;
      bumpTaskDirtySeq();
      const group = fieldEl.getAttribute("data-rv-group");
      const arg = fieldEl.getAttribute("data-rv-arg");
      const prev = argSw.getAttribute("aria-checked") === "true";
      const want = !prev;
      const task = rvState.task;
      const isGroupEnable = group !== "scheduler" && arg === "enable" && fieldEl.classList.contains("rv-group-sw");
      const prevGroupOpen = rvState.groupOpen[group];
      argSw.setAttribute("aria-checked", want ? "true" : "false");
      argSw.classList.add("pending");
      argSw.disabled = true;
      rvFieldCache(task, group, arg, want);
      if (isGroupEnable) {
        rvState.groupOpen[group] = want;
      }
      api
        .saveTaskArg(rvState.pid, task, group, arg, "boolean", want)
        .then(() => {
          rvFlashFieldSaved(fieldEl);
          refreshToggleableGroupBadge(group);
          if ((group === "scheduler" && arg === "enable") || isGroupEnable) {
            renderRvTask();
          }
        })
        .catch((err) => {
          argSw.setAttribute("aria-checked", prev ? "true" : "false");
          rvFieldCache(task, group, arg, prev);
          if (isGroupEnable) {
            rvState.groupOpen[group] = prevGroupOpen;
            renderRvTask();
          }
          toast("保存失败：" + ((err && err.message) || "请重试"));
        })
        .finally(() => {
          argSw.classList.remove("pending");
          argSw.disabled = false;
        });
      return;
    }
    const dtPreset = e.target.closest("[data-rv-dt-preset]");
    if (dtPreset) {
      const fEl = dtPreset.closest(".rv-field");
      const inp = fEl && fEl.querySelector("input.rv-input");
      if (inp) {
        const mode = dtPreset.getAttribute("data-rv-dt-preset");
        if (mode === "now") {
          const taskName = rvTr(rvState.task, rvState.task);
          const confirmed = await confirmDialog({
            title: `将「${taskName}」时间设为立即？`,
            message: "将把该时间设为当前时刻并立即保存。",
            detail:
              fEl.getAttribute("data-rv-group") === "scheduler" &&
              fEl.getAttribute("data-rv-arg") === "next_run"
                ? "保存后该任务将进入当前就绪队列。"
                : "",
            confirmText: "设为现在",
            cancelText: "取消",
            tone: "primary",
          });
          if (!confirmed) return;
        }
        const nextVal = mode === "now" ? shanghaiNow() : shanghaiDeferTarget(mode);
        bumpTaskDirtySeq();
        inp.value = nextVal;
        const proxy = fEl.querySelector('input[data-rv-aux="dt"]');
        if (proxy) proxy.value = nextVal.replace(" ", "T").slice(0, 16);
        commitRvInput(fEl, inp);
      }
      return;
    }
    const dtNow = e.target.closest(".rv-dt-now");
    if (dtNow) {
      const fEl = dtNow.closest(".rv-field");
      const inp = fEl && fEl.querySelector("input");
      if (inp) {
        const taskName = rvTr(rvState.task, rvState.task);
        const confirmed = await confirmDialog({
          title: `将「${taskName}」时间设为立即？`,
          message: "将把该时间设为当前时刻并立即保存。",
          confirmText: "设为现在",
          cancelText: "取消",
          tone: "primary",
        });
        if (!confirmed) return;
        bumpTaskDirtySeq();
        inp.value = shanghaiNow();
        commitRvInput(fEl, inp);
      }
      return;
    }
    const saveBtn = e.target.closest(".rv-text-save");
    if (saveBtn) {
      const fEl2 = saveBtn.closest(".rv-field");
      const ctrl = fEl2 && fEl2.querySelector("input:not([data-rv-aux]),textarea");
      if (ctrl) commitRvInput(fEl2, ctrl);
    }
  });

  function syncTimeDeltaFromSegs(fieldEl) {
    const hidden = fieldEl && fieldEl.querySelector("input.rv-td-val");
    if (!hidden) return null;
    const clamp = (sel, max, fb) => {
      const el = fieldEl.querySelector(sel);
      if (!el) return fb;
      const n = parseInt(el.value, 10);
      if (!Number.isFinite(n)) return 0;
      return Math.max(0, Math.min(max, n));
    };
    const d = clamp('[data-td-part="d"]', 9, 0);
    const h = clamp('[data-td-part="h"]', 23, 0);
    const m = clamp('[data-td-part="m"]', 59, 0);
    const fallbackSec = Math.max(0, Math.min(59, Number(fieldEl.getAttribute("data-td-sec")) || 0));
    const s = clamp('[data-td-part="s"]', 59, fallbackSec);
    const canon = `0${d} ${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    hidden.value = canon;
    return hidden;
  }

  body.addEventListener("input", (e) => {
    const ctrl = e.target.closest("input,textarea");
    if (!ctrl) return;
    const fieldEl = ctrl.closest(".rv-field");
    if (!fieldEl) return;
    if (ctrl.getAttribute("data-rv-aux") === "td") {
      bumpTaskDirtySeq();
      const hidden = syncTimeDeltaFromSegs(fieldEl);
      const sb = fieldEl.querySelector(".rv-text-save");
      if (sb && hidden) {
        const dirty = hidden.value !== (fieldEl.getAttribute("data-prev") || "");
        sb.hidden = !dirty;
        sb.disabled = false;
      }
      return;
    }
    if (ctrl.hasAttribute("data-rv-aux")) return;
    delete ctrl.dataset.committedOnEnter;
    bumpTaskDirtySeq();
    const tp = fieldEl.getAttribute("data-rv-type") || "string";
    const sb = fieldEl.querySelector(".rv-text-save");
    const dirty = ctrl.value !== (fieldEl.getAttribute("data-prev") || "");
    if (sb) {
      if (tp === "multi_line") sb.disabled = !dirty;
      else {
        sb.hidden = !dirty;
        sb.disabled = false;
      }
    }
  });

  body.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const inp = e.target.closest("input");
    if (!inp) return;
    e.preventDefault();
    const fieldEl = inp.closest(".rv-field");
    if (fieldEl) {
      if (inp.getAttribute("data-rv-aux") === "td") {
        const hidden = syncTimeDeltaFromSegs(fieldEl);
        if (hidden) {
          inp.dataset.committedOnEnter = "1";
          commitRvInput(fieldEl, hidden);
        }
        inp.blur();
        return;
      }
      if (inp.hasAttribute("data-rv-aux")) return;
      // Bug #2 fix: mark committedOnEnter so the blur-triggered change event skips duplicate PUT!
      inp.dataset.committedOnEnter = "1";
      commitRvInput(fieldEl, inp);
    }
    inp.blur();
  });

  body.addEventListener("change", (e) => {
    const ctrl = e.target.closest("select,input");
    if (!ctrl) return;
    if (ctrl.dataset.committedOnEnter === "1") {
      delete ctrl.dataset.committedOnEnter;
      return;
    }
    const fieldEl = ctrl.closest(".rv-field");
    if (!fieldEl) return;
    const aux = ctrl.getAttribute("data-rv-aux");
    if (aux === "dt") {
      const v = String(ctrl.value || "").trim();
      const m = v.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::(\d{2}))?$/);
      const textInp = fieldEl.querySelector("input.rv-input");
      if (m && textInp) {
        bumpTaskDirtySeq();
        textInp.value = `${m[1]} ${m[2]}:${m[3] || "00"}`;
        commitRvInput(fieldEl, textInp);
      }
      return;
    }
    if (aux === "td") {
      const hidden = syncTimeDeltaFromSegs(fieldEl);
      if (hidden) commitRvInput(fieldEl, hidden);
      return;
    }
    if (ctrl.tagName === "SELECT") {
      bumpTaskDirtySeq();
      syncRvFieldVisibility();
    }
    commitRvInput(fieldEl, ctrl);
  });
}
