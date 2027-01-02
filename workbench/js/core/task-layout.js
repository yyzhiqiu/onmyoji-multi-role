/**
 * Pure presentation layout helpers for Workbench task catalog and task detail editor.
 * Zero DOM dependencies — unit tested directly with Node's native test runner.
 */

export const TASK_SUBTITLES = Object.freeze({
  KekkaiUtilize: "结界蹭卡 + 每日庭院事务 + 礼包屋免费每日礼包",
  KekkaiActivation: "自动挂太鼓 / 斗鱼结界卡",
  RichMan: "魅力 / 千物 / 功勋 / 神龛 / 杂货铺采购",
  Secret: "每周秘闻副本（通关 10 层后自动领周分享）",
  WeeklyTrifles: "图鉴分享 / 惠比寿摸鱼 / 破票（地鬼·秘闻分享已内联）",
  DailyTrifles: "礼包屋签到(已整合入蹭卡) / 买体力 / 每日单抽",
  DemonEncounter: "逢魔之时（含宝箱买蓝票与达摩）",
  AreaBoss: "地域鬼王每日挑战",
  Delegation: "式神委派自动接取与收菜",
  Hunt: "阴界之门 / 麒麟狩猎战",
  Dokan: "鑫鑫子福利寮道馆（20:30-21:00 巡检，只打成员跳过馆主）",
  RealmRaid: "个人结界突破",
  RyouToppa: "阴阳寮结界突破",
});

export const CORE_TASKS = Object.freeze([
  "KekkaiUtilize",
  "KekkaiActivation",
  "RichMan",
  "WeeklyTrifles",
  "AreaBoss",
  "DemonEncounter",
  "Delegation",
  "Hunt",
]);

const CORE_TASK_RANK = new Map(CORE_TASKS.map((t, i) => [t, i]));

export const GROUP_ORDER = Object.freeze({
  RichMan: [
    "guild_store",
    "charisma",
    "thousand_things",
    "shrine",
    "medal_room",
    "honor_room",
    "special_room",
    "friendship_points",
    "scales",
    "bondlings",
    "consignment",
  ],
  Dokan: [
    "welfare_dokan_config",
    "dokan_config",
    "attack_count_config",
    "general_battle_config",
    "switch_soul_config",
  ],
});

export const FOLDED_FIELD_RULES = Object.freeze({
  KekkaiUtilize: {
    utilize_config: {
      primary: [
        "utilize_enable",
        "daily_mail_claim",
        "gift_room_daily_free",
        "utilize_rule",
        "select_friend_list",
        "shikigami_class",
        "shikigami_order",
      ],
      folded: [
        "min_run_interval",
        "harvest_guild_max_times",
        "guild_ap_enable",
        "guild_assets_enable",
        "box_ap_enable",
        "box_exp_enable",
        "box_exp_waste",
        "role_priority",
        "reserve_top_for_priority",
        "reserve_window_minutes",
      ],
      foldLabel: "结界收取细节与高级参数",
    },
  },
  Dokan: {
    dokan_config: {
      primary: [
        "dokan_attack_priority",
        "try_start_dokan",
        "monday_to_thursday",
      ],
      folded: [
        "find_dokan_score",
        "min_people_num",
        "min_bounty",
        "find_dokan_refresh_count",
        "dokan_auto_cheering_while_cd",
        "random_delay",
        "anti_detect_click_fixed_random_area",
        "switch_preset_enable",
        "preset_group_1",
        "preset_group_2",
        "green_mark_shikigami_name",
      ],
      foldLabel: "传统道馆筛选与高级参数",
    },
  },
});

export function getTaskSubtitle(task) {
  return (task && TASK_SUBTITLES[task]) || "";
}

export function isFieldActive(field) {
  if (!field) return false;
  const tp = field.type || "string";
  const val = field.value;
  if (tp === "boolean") return !!val;
  if (tp === "integer" || tp === "number") return Number(val) > 0;
  return false;
}

export function countActiveFields(fields) {
  let count = 0;
  for (let i = 0; i < (fields || []).length; i++) {
    const f = fields[i];
    if (f && f.name !== "enable" && isFieldActive(f)) count++;
  }
  return count;
}

export function partitionGroupFields(task, group, fields) {
  const list = Array.isArray(fields) ? fields.slice() : [];
  const taskRules = FOLDED_FIELD_RULES[task];
  const rule = taskRules && taskRules[group];
  if (!rule) {
    return {
      primaryFields: list,
      foldedFields: [],
      foldLabel: "",
      foldedActiveCount: 0,
    };
  }

  const foldedSet = new Set(rule.folded || []);
  const primaryRank = new Map((rule.primary || []).map((name, idx) => [name, idx]));
  const foldedRank = new Map((rule.folded || []).map((name, idx) => [name, idx]));

  const primaryFields = [];
  const foldedFields = [];
  for (let i = 0; i < list.length; i++) {
    const f = list[i];
    if (f && foldedSet.has(f.name)) foldedFields.push(f);
    else primaryFields.push(f);
  }

  primaryFields.sort((a, b) => {
    const ra = primaryRank.has(a.name) ? primaryRank.get(a.name) : 999;
    const rb = primaryRank.has(b.name) ? primaryRank.get(b.name) : 999;
    return ra - rb;
  });
  foldedFields.sort((a, b) => {
    const ra = foldedRank.has(a.name) ? foldedRank.get(a.name) : 999;
    const rb = foldedRank.has(b.name) ? foldedRank.get(b.name) : 999;
    return ra - rb;
  });

  return {
    primaryFields,
    foldedFields,
    foldLabel: rule.foldLabel || "展开更多参数",
    foldedActiveCount: countActiveFields(foldedFields),
  };
}

/**
 * Organize non-scheduler groups for task detail rendering:
 * - Groups with a boolean `enable` field become toggleable sub-cards (enable switch in header).
 * - On initial open (when preserveOrder is omitted), enabled toggleable groups sort first,
 *   then disabled groups, respecting curated GROUP_ORDER priority.
 * - When preserveOrder is supplied (e.g. after toggling in place), keeps visual card positions stable.
 */
export function organizeTaskGroups(task, data, opts = {}) {
  if (!data || typeof data !== "object") return [];
  const keys = Object.keys(data).filter(
    (g) => g !== "scheduler" && Array.isArray(data[g]) && data[g].length > 0,
  );
  if (!keys.length) return [];

  const curated = GROUP_ORDER[task] || [];
  const curatedRank = new Map(curated.map((g, idx) => [g, idx]));
  const origRank = new Map(keys.map((g, idx) => [g, idx]));

  const descriptors = keys.map((group) => {
    const rawFields = data[group] || [];
    const enableField =
      rawFields.find((f) => f && f.name === "enable" && (f.type || "boolean") === "boolean") ||
      null;
    const toggleable = !!enableField;
    const enabled = toggleable ? !!enableField.value : true;
    const bodyFields = toggleable ? rawFields.filter((f) => f !== enableField) : rawFields;
    const partitioned = partitionGroupFields(task, group, bodyFields);

    return {
      group,
      toggleable,
      enableField,
      enabled,
      activeCount: countActiveFields(bodyFields),
      primaryFields: partitioned.primaryFields,
      foldedFields: partitioned.foldedFields,
      foldLabel: partitioned.foldLabel,
      foldedActiveCount: partitioned.foldedActiveCount,
    };
  });

  const preserveOrder = Array.isArray(opts.preserveOrder) && opts.preserveOrder.length
    ? new Map(opts.preserveOrder.map((g, idx) => [g, idx]))
    : null;

  const hasMultipleToggleable = descriptors.filter((d) => d.toggleable).length >= 2;

  descriptors.sort((a, b) => {
    if (preserveOrder) {
      const pa = preserveOrder.has(a.group) ? preserveOrder.get(a.group) : 999;
      const pb = preserveOrder.has(b.group) ? preserveOrder.get(b.group) : 999;
      if (pa !== pb) return pa - pb;
    } else if (hasMultipleToggleable && a.toggleable && b.toggleable) {
      if (a.enabled !== b.enabled) return a.enabled ? -1 : 1;
    }
    const ca = curatedRank.has(a.group) ? curatedRank.get(a.group) : 999;
    const cb = curatedRank.has(b.group) ? curatedRank.get(b.group) : 999;
    if (ca !== cb) return ca - cb;
    return (origRank.get(a.group) || 0) - (origRank.get(b.group) || 0);
  });

  return descriptors;
}

/**
 * Streamline the "all" catalog view when not searching / filtering:
 * - Returns coreQuick (un-enabled high-frequency core tasks for 1-tap activation)
 * - Returns moreCategories (remaining categories tucked inside a collapsible drawer)
 */
export function partitionCatalogAllView(menu, tasks) {
  const cats = Object.keys(menu || {});
  const coreQuick = [];
  const seenCore = new Set();
  const moreCategories = [];
  let moreCount = 0;

  cats.forEach((cat) => {
    const items = menu[cat] || [];
    const rest = [];
    items.forEach((t) => {
      const info = (tasks && tasks[t]) || {};
      const isEnabledSched = !!(info.has_scheduler && info.enable);
      if (CORE_TASK_RANK.has(t)) {
        if (!isEnabledSched && !seenCore.has(t)) {
          seenCore.add(t);
          coreQuick.push(t);
        }
        return;
      }
      if (!isEnabledSched) {
        rest.push(t);
      }
    });
    if (rest.length) {
      moreCategories.push({ cat, items: rest });
      moreCount += rest.length;
    }
  });

  coreQuick.sort((a, b) => (CORE_TASK_RANK.get(a) ?? 999) - (CORE_TASK_RANK.get(b) ?? 999));

  return { coreQuick, moreCategories, moreCount };
}
