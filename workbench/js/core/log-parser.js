import { LOG_TASK_ZH } from "./i18n.js";

const HISTORY_LINE_RE = /^(\d{2,4}-\d{2}(?:-\d{2})?\s+\d{2}:\d{2}(?::\d{2})?)\s{2,}(\S+(?:\s\S+)*)\s{2,}(.+)$/;
const STRUCTURED_LOG_RE =
  /^(?:(\d{4}-\d{2}-\d{2})\s+)?(\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:\s*\|\s*[^|]+\|\s*|\s*\|\s*|\s{2,})(信息|警告|提醒|错误|异常|严重错误|严重|调试|INFO|WARNING|WARN|ERROR|CRITICAL|DEBUG)(?:\s*\|\s*|\s+)(.*)$/i;
const ERR_TONE_RE = /待核对|异常|失败|停止|熔断|授权已过期|ERROR|CRITICAL|Traceback|Exception/i;
const WARN_TONE_RE = /已跳过|延后|待复查|未完成|冷却|中断|超时|无进攻次数|WARNING|WARN\b|提醒|False battle|Lose battle|Battle failed/i;
const OK_TONE_RE = /战斗胜利|已领取战斗奖励|100%\s*攻破|身份核对通过|上卡成功|寄养成功|已激活|已攻破|Win battle|Get all reward/i;

const ZH_TO_TASK_CODE = (() => {
  const map = Object.create(null);
  const aliases = {
    结界寄养: "KekkaiUtilize",
    结界养卡: "KekkaiActivation",
    道馆: "Dokan",
    逢魔: "DemonEncounter",
    个突: "RealmRaid",
    寮突: "RyouToppa",
    结界突破: "RealmRaid",
    阴阳寮突破: "RyouToppa",
    每周白嫖: "WeeklyTrifles",
    大富翁: "RichMan",
  };
  Object.keys(aliases).forEach((zh) => {
    map[zh] = aliases[zh];
  });
  Object.entries(LOG_TASK_ZH).forEach(([code, zh]) => {
    // Only map PascalCase task codes (skip lowercase config groups and category titles with spaces)
    if (/^[A-Z][A-Za-z0-9_]*$/.test(code) && !/^Dokan_R\d+_/.test(code) && typeof zh === "string" && zh) {
      if (!map[zh]) map[zh] = code;
    }
  });
  return map;
})();

export function resolveTaskCode(nameOrCode) {
  const raw = String(nameOrCode || "").trim();
  if (!raw) return "";
  if (LOG_TASK_ZH[raw] && /^[A-Z][A-Za-z0-9_]*$/.test(raw)) return raw;
  return ZH_TO_TASK_CODE[raw] || raw;
}

function parseShanghaiLogSec(dateStr, timeStr) {
  if (!dateStr || !timeStr) return 0;
  const dm = String(dateStr).match(/^(\d{4})-(\d{2})-(\d{2})$/);
  const tm = String(timeStr).match(/^(\d{2}):(\d{2}):(\d{2})$/);
  if (!dm || !tm) return 0;
  const utcMs = Date.UTC(
    Number(dm[1]),
    Number(dm[2]) - 1,
    Number(dm[3]),
    Number(tm[1]) - 8,
    Number(tm[2]),
    Number(tm[3]),
  );
  return Number.isFinite(utcMs) ? Math.floor(utcMs / 1000) : 0;
}

const PAGE_LABELS_ZH = Object.freeze({
  page_main: "庭院",
  page_exploration: "探索",
  page_guild: "阴阳寮",
  page_own_realm: "我的结界",
  page_own_growth: "式神育成",
  page_realm_raid: "结界突破",
  page_kekkai_toppa: "寮突破",
  page_shikigami_records: "式神录",
  page_delegation: "式神委派",
  page_summon: "召唤屋",
  page_mall: "商店",
  page_area_boss: "地域鬼王",
  page_secret_zones: "秘闻副本",
  page_demon_encounter: "逢魔之时",
  page_hunt: "狩猎战",
  page_dokan: "道馆",
  page_town: "町中",
  page_soul_zones: "御魂副本",
  page_awake_zones: "觉醒副本",
  page_goryou_realm: "御灵",
  page_daily: "花合战",
  page_friends: "好友",
});

const CLICK_TARGET_ZH = Object.freeze({
  GB_WIN: "战斗胜利，点击结算",
  GB_FALSE: "战斗失败，确认退出",
  GB_LOSE: "战斗失败，确认退出",
  GB_PREPARE_HIGHLIGHT: "点击准备开战",
  GB_PREPARE: "点击准备开战",
  RES_FIRE: "点击进攻",
  GI_FIRE: "点击进攻",
  RES_RYOU_TOPPA: "切换到阴阳寮突破",
  DEV_TOPPA_UNLOCK_TEAM: "锁定突破阵容",
  DEV_TOPPA_LOCK_TEAM: "解锁突破阵容",
  PAGE_MAIN_GOTO_EXPLORATION: "从庭院进入探索",
  PAGE_EXPLORATION_GOTO_REALM_RAID: "从探索进入结界突破",
  PAGE_MAIN_GOTO_GUILD: "进入阴阳寮",
  KU_GUILD_REALM: "进入寮结界",
  REALM_SHI_GROWN: "进入式神育成",
  UI_UI_BACK_RED: "点击返回",
  UI_UI_BACK_YELLOW: "点击返回",
  UI_UI_BACK_BLUE: "点击返回",
  UI_UI_CONFIRM: "点击确定",
  UI_UI_CANCEL: "点击取消",
  UTILIZE_UTILIZE_ZONES_GROUP: "切换跨区好友",
  UTILIZE_UTILIZE_FRIEND_GROUP: "切换同区好友",
  UTILIZE_UTILIZE_ADD: "打开好友寄养列表",
  UTILIZE_U_ENTER_REALM: "进入好友结界",
  select_card: "查看好友结界卡",
  shikigami_switch_1: "切换式神筛选",
  A_A_ACTIVATE_YELLOW: "激活结界卡",
  A_A_CARD_KAIKO: "筛选太鼓卡",
  A_A_CARD_FISH: "筛选斗鱼卡",
  tmpclick: "选中目标卡片",
});

const NOISE_CLICK_TARGETS = new Set([
  "reward_exclude_click_1",
  "reward_exclude_click_2",
  "GB_REWARD",
  "UI_UI_REWARD",
  "C_UI_REWARD",
  "safe_area",
]);

const NOISE_LINE_PATTERNS = [
  /^[═─=\-*•]{4,}$/,
  /^─+\s*[\w\s\u4e00-\u9fff]+\s*─+$/,
  /^(?:START|DEVICE|GENERAL BATTLE START|Start battle process|Battle completion process|Preset is disable|开始战斗|进入战斗流程|战斗结算完成)$/i,
  /^<<<\s*(?:DETECT DEVICE|UI GOTO\s+[A-Z0-9_]+)\s*>>>$/i,
  /^\[(?:AdbBinary|AdbClient|AdbDevice|安卓设备|Screen_size|画面大小|Package_name|PackageName|游戏包名|Device Orientation|屏幕方向|UI)\]/i,
  /^(?:Here are the available devices|Alas\.Emulator\.Serial|already connected to|已发现可用安卓设备|已连接模拟器|Screenshot interval set to|截图间隔为)/i,
  /^(?:Current page:|当前页面：|Page switch:|切换页面：|page_[a-z_]+\s*->\s*page_|前往\s*page_)/i,
  /^(?:Page arrived\s+page_|已到达\s*page_|已到达(?:庭院|探索|阴阳寮|结界突破|寮突破|式神录|我的结界|式神育成|式神委派))/i,
  /^(?:ryou_toppa_start_flag|ryou_toppa_success_penetration)\b/i,
  /^(?:libpng warning:|.*onnxruntime:|.*pthread_setaffinity_np)/i,
];

function taskLabel(code) {
  const key = String(code || "").trim();
  if (!key) return "";
  if (LOG_TASK_ZH[key]) return LOG_TASK_ZH[key];
  const camel = key.replace(/(^|_)([a-z])/g, (_, __, ch) => ch.toUpperCase());
  return LOG_TASK_ZH[camel] || key;
}

function pageLabel(slug) {
  const raw = String(slug || "").trim();
  if (!raw) return "";
  const lower = raw.toLowerCase();
  return PAGE_LABELS_ZH[lower] || raw;
}

function translateClickTarget(rawTarget) {
  const t = String(rawTarget || "").trim();
  if (!t) return null;
  if (NOISE_CLICK_TARGETS.has(t)) return "";
  if (CLICK_TARGET_ZH[t]) return CLICK_TARGET_ZH[t];
  const areaM = t.match(/^area_(\d+)$/i);
  if (areaM) return `选择第 ${areaM[1]} 号结界`;
  if (/^(?:返回按钮|红色返回按钮|育成页返回)$/.test(t)) return "点击返回";
  if (/^确定按钮$/.test(t)) return "点击确定";
  if (/^战斗胜利结算$/.test(t)) return "战斗胜利，点击结算";
  if (/^准备开战$/.test(t)) return "点击准备开战";
  if (/^进攻$/.test(t)) return "点击进攻";
  if (/^阴阳寮突破$/.test(t)) return "切换到阴阳寮突破";
  if (/^选择结界卡$/.test(t)) return "查看好友结界卡";
  if (/^式神稀有度筛选$/.test(t)) return "切换式神筛选";
  if (/[\u4e00-\u9fff]/.test(t)) return `点击「${t}」`;
  if (/^[A-Z0-9_]+$/.test(t)) return "";
  return `点击 ${t}`;
}

/**
 * Translate a raw message body (without timestamp/level prefix) into clean Chinese.
 * Returns `""` if the line is low-level noise that should be omitted in concise mode.
 */
export function humanizeLogMessage(rawMsg, { concise = true } = {}) {
  const msg = String(rawMsg || "").replace(/\s{2,}/g, " ").trim();
  if (!msg) return "";

  if (concise && NOISE_LINE_PATTERNS.some((re) => re.test(msg))) {
    return "";
  }

  // Click lines (both raw `Click (x, y) @ TARGET` and backend `点击 (x, y) · TARGET`)
  let m = msg.match(/^(?:Click\s*\(\s*\d+\s*,\s*\d+\s*\)\s*@\s*|点击\s*\(\s*\d+\s*,\s*\d+\s*\)\s*·\s*)(.+)$/i);
  if (m) {
    const translated = translateClickTarget(m[1]);
    if (translated === "") return concise ? "" : msg;
    return translated || msg;
  }

  // Swipe lines
  if (/^(?:Swipe\s+\(|滑动\s*\()/i.test(msg)) {
    return "滑动列表翻页";
  }

  // RyouToppa & GeneralBattle phrases
  m = msg.match(/^Start atta(?:ch|ck) area \[(\d+)\]$/i);
  if (m) return `进攻第 ${m[1]} 号结界`;

  m = msg.match(/^Current count:\s*(\d+)$/i);
  if (m) return `开始第 ${m[1]} 场战斗`;

  if (/^Prepare stage finish$/i.test(msg)) return "已进入战斗";
  if (/^Win battle$/i.test(msg)) return "战斗胜利";
  if (/^(?:Lose battle|Battle failed|False battle)$/i.test(msg)) return "战斗失败";
  if (/^Get all reward$/i.test(msg)) return "已领取战斗奖励";
  if (/^Lock team\.?$/i.test(msg)) return "已锁定阵容";
  if (/^Unlock team\.?$/i.test(msg)) return "已解锁阵容";

  m = msg.match(/^Area \[(\d+)\] is futile attack, skip\.?$/i);
  if (m) return `第 ${m[1]} 号结界已失败，跳过`;

  m = msg.match(/^Area \[(\d+)\] is already finished, skip\.?$/i);
  if (m) return `第 ${m[1]} 号结界已攻破，跳过`;

  if (/^All areas are not available/i.test(msg)) return "本屏无可用结界，下滑刷新列表";
  if (/^We have no chance to attack/i.test(msg)) return "当前无进攻次数，1 小时后重试";
  if (/^We have attacked the limit count\.?$/i.test(msg)) return "已达到本轮进攻次数上限";
  if (/^We have attacked the limit time\.?$/i.test(msg)) return "已达到本轮最长耗时上限";
  if (/^RyouToppa (?:is 100%|reached 100%)/i.test(msg)) return "今日寮突破已 100% 攻破";
  if (/^As the manager of the ryou/i.test(msg)) return "尝试开启今日寮突破";
  if (/^The ryou toppa is not open/i.test(msg)) return "今日寮突破尚未开启";
  if (/^Click failure,/i.test(msg)) return "未能进入战斗，跳过该结界";
  if (/^Execute round failed, no ticket$/i.test(msg)) return "进攻次数已用尽";

  // Page arrival with duration
  m = msg.match(/^\[([\d.]+)s\]\s*(?:Page arrived|已到达)\s*([A-Za-z0-9_\u4e00-\u9fff]+)$/i);
  if (m) return `进入「${pageLabel(m[2])}」（耗时 ${m[1]} 秒）`;

  // App start
  if (/^App start:\s*com\.netease\.onmyoji/i.test(msg)) return "启动阴阳师客户端";

  // Current task / role dispatcher lines
  m = msg.match(/^(?:Current task:|当前任务：)\s*([A-Za-z0-9_]+)$/i);
  if (m) return `开始执行「${taskLabel(m[1])}」`;

  m = msg.match(/^角色任务\s*\|\s*身份核对成功，开始\s*([A-Za-z0-9_]+)$/);
  if (m) return `身份核对通过，开始执行「${taskLabel(m[1])}」`;

  m = msg.match(/^角色任务\s*\|\s*([^|]+?)\s*\|\s*([A-Za-z0-9_]+)\s*\|\s*(.+)$/);
  if (m) return `${m[1]} · ${taskLabel(m[2])}：${m[3]}`;

  // Scheduler next_run / delay
  m = msg.match(/^\[([a-z_]+)\.scheduler\.next_run\]\s*(.+)$/i);
  if (m) return `已预约「${taskLabel(m[1])}」下次执行：${m[2]}`;

  m = msg.match(/^(?:Delay task `([^`]+)` to|已安排\s*([A-Za-z0-9_]+)\s*下次执行时间：)\s*([\d: -]+)$/i);
  if (m) return `已预约「${taskLabel(m[1] || m[2])}」下次执行：${m[3]}`;

  // Common OCR diagnostic lines
  m = msg.match(/^\[NUMBER[^\]]*\]\s*\[([^\]]+)\]$/i);
  if (m) return `剩余进攻次数：${m[1]}`;

  m = msg.match(/^\[(?:CARD_NUM|结界卡收益)[^\]]*\]\s*\[([^\]]+)\]$/i);
  if (m) return `识别好友结界卡：${m[1]}`;

  m = msg.match(/^\[(?:CARD_ALL_TIME|结界卡剩余时长)[^\]]*\]\s*\[([^\]]+)\]$/i);
  if (m) return `结界卡剩余时长：${m[1]}`;

  m = msg.match(/^\[DE_COUNTER[^\]]*\]\s*\[([^\]]+)\]$/i);
  if (m) return `逢魔探索进度：${m[1]}`;

  m = msg.match(/^\[DE_CHALLENGE_COUNT[^\]]*\]\s*\[([^\]]+)\]$/i);
  if (m) return `逢魔首领次数：${m[1]}`;

  m = msg.match(/^\[BOX_EXP[^\]]*\]\s*\[([^\]]+)\]$/i);
  if (m) return `经验盒进度：${m[1]}`;

  // Replace stray page_* slugs inline
  const replacedPages = msg.replace(/\bpage_[a-z_]+\b/gi, (slug) => pageLabel(slug));
  return replacedPages;
}

export function formatDisplayLogLine(line) {
  if (!line || typeof line !== "string") return "";
  const trimmed = line.trim();
  if (!trimmed) return "";
  const m = trimmed.match(STRUCTURED_LOG_RE);
  if (m) {
    const time = m[2];
    const lvlRaw = m[3].toUpperCase();
    const msg = humanizeLogMessage(m[4], { concise: false });
    if (lvlRaw === "ERROR" || lvlRaw === "CRITICAL" || lvlRaw === "错误" || lvlRaw === "异常" || lvlRaw === "严重" || lvlRaw === "严重错误") {
      return `${time} · [异常] ${msg}`;
    }
    if (lvlRaw === "WARNING" || lvlRaw === "WARN" || lvlRaw === "警告" || lvlRaw === "提醒") {
      return `${time} · [警告] ${msg}`;
    }
    return msg ? `${time} · ${msg}` : time;
  }
  return trimmed.replace(/\s{3,}/g, " ");
}

export function parseRecentLogPayload(txt, translateFn) {
  if (!txt || typeof txt !== "string") return { items: [], raw: "", header: "" };
  const normalized = txt.replace(/\r\n/g, "\n");
  const sep = normalized.indexOf("\n\n");
  if (sep < 0) return { items: [], raw: normalized, header: "" };

  const headLines = normalized
    .slice(0, sep)
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);

  if (!headLines.length || headLines[0].indexOf("·") < 0) {
    return { items: [], raw: normalized, header: "" };
  }

  const trFn =
    typeof translateFn === "function"
      ? translateFn
      : (k, fb) => fb || k;

  const items = [];
  const strayLines = [];
  for (let i = 1; i < headLines.length; i++) {
    const line = headLines[i];
    const m = line.match(HISTORY_LINE_RE);
    if (!m) {
      strayLines.push(line);
      continue;
    }
    const rawTask = m[2].trim();
    const taskCode = resolveTaskCode(rawTask);
    const st = m[3].trim();
    const tone = /待核对|异常|失败|停止/.test(st)
      ? "err"
      : /已跳过|延后|待复查|未完成|冷却|中断/.test(st)
        ? "warn"
        : "";
    const taskZh =
      taskCode !== rawTask
        ? trFn(taskCode, rawTask)
        : trFn(rawTask, LOG_TASK_ZH[rawTask] || rawTask);
    items.push({
      stamp: m[1],
      task: taskCode,
      taskZh,
      status: st,
      tone,
    });
  }

  const rawBody = normalized.slice(sep + 2).replace(/^\n+/, "");
  if (!items.length && strayLines.length) {
    return { items: [], raw: normalized, header: "" };
  }
  const combinedRaw = strayLines.length
    ? (strayLines.join("\n") + (rawBody ? "\n" + rawBody : ""))
    : rawBody;
  return { items, raw: combinedRaw, header: headLines[0] };
}

export function classifyLogLine(line) {
  if (!line) return "info";
  if (ERR_TONE_RE.test(line)) return "err";
  if (WARN_TONE_RE.test(line)) return "warn";
  return "info";
}

export function filterLogLines(raw, { query = "", onlyProblems = false } = {}) {
  if (!raw || typeof raw !== "string") return [];
  const q = String(query || "").trim().toLowerCase();
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const text = lines[i];
    if (!text.trim()) continue;
    const tone = classifyLogLine(text);
    if (onlyProblems && tone === "info") continue;
    const displayText = formatDisplayLogLine(text);
    if (q && text.toLowerCase().indexOf(q) < 0 && displayText.toLowerCase().indexOf(q) < 0) continue;
    out.push({ text, displayText, tone });
  }
  return out;
}

/**
 * Build human-readable, deduplicated log entries for the Workbench log modal.
 * Translates raw OAS English/code messages into plain Chinese, filters low-level
 * device/navigation/click boilerplate in concise mode, and collapses consecutive
 * identical actions with a `count` badge (×N).
 */
export function buildReadableLogEntries(raw, { query = "", onlyProblems = false, concise = true } = {}) {
  if (!raw || typeof raw !== "string") return [];
  const q = String(query || "").trim().toLowerCase();
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const entries = [];

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();
    if (!trimmed) continue;

    let time = "";
    let tsSec = 0;
    let body = trimmed;
    let levelTone = "info";

    const m = trimmed.match(STRUCTURED_LOG_RE);
    if (m) {
      time = m[2];
      tsSec = parseShanghaiLogSec(m[1], m[2]);
      const lvlRaw = m[3].toUpperCase();
      body = m[4].trim();
      if (lvlRaw === "ERROR" || lvlRaw === "CRITICAL" || lvlRaw === "错误" || lvlRaw === "异常" || lvlRaw === "严重" || lvlRaw === "严重错误") {
        levelTone = "err";
      } else if (lvlRaw === "WARNING" || lvlRaw === "WARN" || lvlRaw === "警告" || lvlRaw === "提醒") {
        levelTone = "warn";
      }
    } else {
      levelTone = classifyLogLine(trimmed);
    }

    const baseTone = levelTone !== "info" ? levelTone : classifyLogLine(body);
    const keepForProblem = baseTone === "err" || baseTone === "warn";
    if (onlyProblems && !keepForProblem) continue;

    const message = humanizeLogMessage(body, { concise: concise && !keepForProblem });
    if (!message) continue;

    let tone = baseTone;
    if (tone === "info" && OK_TONE_RE.test(message)) {
      tone = "ok";
    }

    if (q) {
      const hay = `${time} ${message} ${rawLine}`.toLowerCase();
      if (hay.indexOf(q) < 0) continue;
    }

    const prev = entries.length ? entries[entries.length - 1] : null;
    if (prev && prev.message === message && prev.tone === tone) {
      prev.count += 1;
      if (time) prev.time = time;
      if (tsSec) prev.tsSec = tsSec;
      continue;
    }

    entries.push({
      time,
      tsSec,
      message,
      tone,
      count: 1,
      raw: rawLine,
    });
  }

  return entries;
}

const BATTLE_SUBSTEP_RE =
  /^(?:已进入战斗|战斗胜利|战斗胜利，点击结算|已领取战斗奖励|点击准备开战|战斗失败|战斗失败，确认退出|点击进攻)$/;

/**
 * Extract a concise real-time single-line progress summary for the currently running task
 * (e.g. "第 18 场 · 已进入战斗", "第 18 场 · 战斗胜利") suitable for the Home hero banner.
 * Ignores stale lines logged before `sinceSec - 15` (from earlier finished runs).
 */
export function extractLiveProgressSummary(raw, { sinceSec = 0 } = {}) {
  const entries = buildReadableLogEntries(raw, { concise: true });
  if (!entries.length) return null;

  const cutoff = Number.isFinite(Number(sinceSec)) && Number(sinceSec) > 0 ? Number(sinceSec) - 15 : 0;
  const fresh = cutoff
    ? entries.filter((e) => !e.tsSec || e.tsSec >= cutoff)
    : entries;
  if (!fresh.length) return null;

  const last = fresh[fresh.length - 1];
  let text = last.message;
  let battleRound = null;

  const selfCount = text.match(/开始第\s*(\d+)\s*场战斗/);
  if (selfCount) {
    battleRound = Number(selfCount[1]);
  } else if (BATTLE_SUBSTEP_RE.test(text)) {
    for (let i = fresh.length - 2; i >= Math.max(0, fresh.length - 7); i--) {
      const cm = fresh[i].message.match(/开始第\s*(\d+)\s*场战斗/);
      if (cm) {
        battleRound = Number(cm[1]);
        text = `第 ${battleRound} 场 · ${text}`;
        break;
      }
    }
  }

  return {
    time: last.time || "",
    text,
    tone: last.tone || "info",
    battleRound,
  };
}
