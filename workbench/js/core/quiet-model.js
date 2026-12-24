import { validateQuietWindow } from "./validators.js";

export const MAX_QUIET_WINDOWS = 20;

export const QUIET_COMMON_TASKS = [
  "KekkaiUtilize",
  "KekkaiActivation",
  "Delegation",
  "AreaBoss",
  "Hunt",
  "DemonEncounter",
  "DailyTrifles",
];

export const QUIET_TASK_SHORT = {
  KekkaiUtilize: "蹭卡",
  KekkaiActivation: "挂卡",
  Delegation: "委派",
  AreaBoss: "鬼王",
  Hunt: "狩猎",
  DemonEncounter: "逢魔",
  DailyTrifles: "琐事",
};

const identityTr = (k, fb) => (fb !== undefined ? fb : k);

export function roleQuietWindows(role) {
  return role && Array.isArray(role.quiet_windows) ? role.quiet_windows : [];
}

export function roleQuietInherited(role) {
  return role && Array.isArray(role.quiet_inherited) ? role.quiet_inherited : [];
}

export function quietFormatOne(w, translateFn = identityTr) {
  const scope = w.scope === "task" ? translateFn(w.task, w.task) : "整个角色";
  const cross = w.start && w.end && w.start > w.end ? "(次日)" : "";
  return `${scope} ${w.start}–${w.end}${cross}`;
}

export function quietTaskSummaryText(role, task, translateFn = identityTr) {
  const all = roleQuietWindows(role)
    .concat(roleQuietInherited(role))
    .filter((w) => {
      if (w.enabled === false) return false;
      return w.scope === "role" || (w.scope === "task" && w.task === task);
    });
  if (!all.length) return "";
  return all
    .map((w) => {
      const range = `${w.start}–${w.end}`;
      if (w.scope === "role") return `角色免打扰 ${range}`;
      return range + (w.label ? `（${w.label}）` : "");
    })
    .join(" · ");
}

export function quietTaskOwnText(role, task) {
  const own = roleQuietWindows(role).filter(
    (w) => w.enabled !== false && w.scope === "task" && w.task === task,
  );
  if (!own.length) return "";
  return own.map((w) => `${w.start}–${w.end}`).join(" / ");
}

export function roleQuietHomeHint(role, translateFn = identityTr) {
  const own = roleQuietWindows(role).filter((w) => w.enabled !== false);
  const inh = roleQuietInherited(role);
  const all = own.concat(inh);
  if (!all.length) return null;
  const first = all[0];
  const range = `${first.start}–${first.end}`;
  const prefix =
    first.scope === "task"
      ? `${QUIET_TASK_SHORT[first.task] || translateFn(first.task, first.task)} `
      : "";
  const text = prefix + range + (all.length > 1 ? ` +${all.length - 1}` : "");
  const title =
    "已设免打扰 / 禁跑时段：" +
    all
      .map((w) => {
        const sc =
          w.scope === "task"
            ? QUIET_TASK_SHORT[w.task] || translateFn(w.task, w.task)
            : w.inherited_from
              ? `同号(${w.inherited_from})`
              : "角色";
        return `${sc} ${w.start}–${w.end}${w.label ? ` ${w.label}` : ""}`;
      })
      .join("；");
  return { text, title };
}

export function isDuplicateQuietRule(windows, rule) {
  return (windows || []).some(
    (w) =>
      w.scope === rule.scope &&
      (w.task || "") === (rule.task || "") &&
      w.start === rule.start &&
      w.end === rule.end,
  );
}

export function addQuietRule(windows, rule, opts = {}) {
  const list = Array.isArray(windows) ? windows : [];
  const check = validateQuietWindow(rule);
  if (!check.ok) return { ok: false, windows: list, error: check.err };
  if (isDuplicateQuietRule(list, rule)) {
    return { ok: false, windows: list, error: "已有相同的时段规则" };
  }
  if (list.length >= MAX_QUIET_WINDOWS) {
    return { ok: false, windows: list, error: `单个角色最多配置 ${MAX_QUIET_WINDOWS} 条时段` };
  }
  const idGen =
    typeof opts.idGen === "function"
      ? opts.idGen
      : () => "qw_" + Math.random().toString(16).slice(2, 10);
  const next = list.concat([
    {
      id: idGen(),
      enabled: true,
      scope: rule.scope === "task" ? "task" : "role",
      task: rule.scope === "task" ? String(rule.task || "") : "",
      start: String(rule.start).trim(),
      end: String(rule.end).trim(),
      same_account: rule.scope === "role" ? !!rule.same_account : false,
      label: String(rule.label || "").trim().slice(0, 24),
    },
  ]);
  return { ok: true, windows: next, error: "" };
}

export function buildQuietRuleFromDraft({
  draftScope,
  draftStart,
  draftEnd,
  draftSameAcct,
  draftLabel,
}) {
  const isTask = typeof draftScope === "string" && draftScope.startsWith("task:");
  const rule = {
    scope: isTask ? "task" : "role",
    task: isTask ? draftScope.slice(5) : "",
    start: String(draftStart || "").trim(),
    end: String(draftEnd || "").trim(),
    same_account: !isTask && !!draftSameAcct,
    label: String(draftLabel || "").trim().slice(0, 24),
  };
  const check = validateQuietWindow(rule);
  if (!check.ok) return { ok: false, rule: null, error: check.err };
  return { ok: true, rule, error: "" };
}

/**
 * Initial draft state when opening #quietSheet.
 * Never sets draftDirty=true on open so untouched defaults are NEVER silently
 * injected when the user only deletes or toggles existing rules.
 */
export function createInitialQuietDraft(preselectTask) {
  if (preselectTask) {
    return {
      draftScope: "task:" + preselectTask,
      draftStart: "01:00",
      draftEnd: "07:00",
      draftSameAcct: false,
      draftLabel: preselectTask === "KekkaiUtilize" ? "后半夜不寄养" : "",
      draftDirty: false,
    };
  }
  return {
    draftScope: "role",
    draftStart: "20:00",
    draftEnd: "23:00",
    draftSameAcct: true,
    draftLabel: "",
    draftDirty: false,
  };
}
