/**
 * Pure presentation helpers for Dokan Battle Report & 4-Role Daily Yield Summary.
 * Kept 100% DOM-free so Node.js unit tests run directly.
 */
import {
  RESOURCE_METRICS,
  formatResourceDelta,
  formatResourceValue,
} from "./resource-trend-model.js";

function parseOptionalNum(val) {
  if (val === null || val === undefined || val === "") return null;
  const n = Number(val);
  return Number.isFinite(n) ? n : null;
}

function cardResourceUnit(cardType, cardTypeCn) {
  const t = String(cardType || "").toLowerCase();
  const cn = String(cardTypeCn || "");
  if (t === "taiko" || cn.includes("太鼓")) return "勾";
  if (t === "fish" || cn.includes("斗鱼")) return "体";
  return "";
}

function formatRemainingShort(statusText, act = null) {
  const remSec = act ? parseOptionalNum(act.remaining_seconds) : null;
  if (remSec !== null && remSec > 0) {
    const totalMin = Math.floor(remSec / 60);
    const hh = Math.floor(totalMin / 60);
    const mm = totalMin % 60;
    if (hh > 0 && mm > 0) return `余 ${hh}小时${mm}分`;
    if (hh > 0) return `余 ${hh}小时`;
    if (mm > 0) return `余 ${mm}分钟`;
    return "余 <1分钟";
  }
  const s = String(statusText || "").trim();
  const m = s.match(/剩余\s*(\d{1,2}):(\d{2})/);
  if (m) {
    const hh = Number(m[1]);
    const mm = Number(m[2]);
    if (hh > 0 && mm > 0) return `余 ${hh}小时${mm}分`;
    if (hh > 0) return `余 ${hh}小时`;
    if (mm > 0) return `余 ${mm}分钟`;
  }
  return "";
}

function formatRemainingActivationStatus(statusText, act = null) {
  const s = String(statusText || "").trim();
  const aStar = act && Number.isFinite(Number(act.star)) && Number(act.star) > 0 ? Number(act.star) : null;
  const aType = act ? String(act.card_type || "") : "";
  const aTypeCn = act
    ? String(act.card_type_cn || (aType === "taiko" ? "太鼓" : aType === "fish" ? "斗鱼" : "")).trim()
    : "";
  const aRate = act && Number.isFinite(Number(act.hourly_rate)) && Number(act.hourly_rate) > 0 ? Number(act.hourly_rate) : null;
  const aUnit = cardResourceUnit(aType, aTypeCn);
  const remShort = formatRemainingShort(s, act);

  if (aTypeCn && aRate && aTypeCn !== "未知") {
    return `${aStar ? `${aStar}★` : ""}${aTypeCn} · ${aRate}${aUnit}/h`;
  }

  const prefix = aStar && aTypeCn && aTypeCn !== "未知" ? `${aStar}★${aTypeCn}` : "生效中";
  if (remShort) {
    return `${prefix} · ${remShort}`;
  }

  if (!s) return "";
  if (s.toLowerCase() === "active") return aStar && aTypeCn && aTypeCn !== "未知" ? `${aStar}★${aTypeCn}生效中` : "结界卡生效中";
  if (/生效|激活|上卡成功/.test(s)) return aStar && aTypeCn && aTypeCn !== "未知" ? `${aStar}★${aTypeCn}生效中` : "结界卡生效中";
  if (s === "待续卡") return "待续卡";
  return s.length > 16 ? s.slice(0, 16) + "…" : s;
}

export const STAGE_LABELS_ZH = Object.freeze({
  EntryMap: "进图巡检",
  PreStageEnd: "准点开刷",
  WaveNoTarget: "本波未刷到",
  Target: "选定目标寮",
  CdNotice: "冷却提示",
  OpenConfirm: "开馆确认",
  Gather: "道馆集结",
  BattleStart: "开始进攻",
  ForceCloseM2Prep: "第2人准备",
  ForceCloseTrigger: "触发大退",
  ForceClose: "触发大退",
  ForceCloseResumeModal: "续打弹窗",
  ForceCloseResumed: "续打接回",
  ForceCloseMaster: "大退后馆主",
  ForceCloseYard: "重进庭院",
  MemberEnd: "成员清空",
  Master: "馆主阶段",
  Abandon: "放弃突破",
  AbandonModal: "放弃弹窗",
  VoteBefore: "投票界面",
  VoteClick1: "点击再战",
  VoteClick2: "再次点击再战",
  VoteConfirmModal: "投票确认弹窗",
  VoteAfter: "投票生效",
  VoteSettled: "投票返图",
  LobbyExitBefore: "退厅前",
  LobbyExitAfter: "退厅后",
  Daruma: "达摩奖励",
  Rank: "战绩排名",
  Reward: "战利品结算",
});

export const KEY_DOKAN_STAGES = new Set([
  "Target",
  "ForceCloseTrigger",
  "ForceClose",
  "ForceCloseResumeModal",
  "ForceCloseYard",
  "Master",
  "VoteAfter",
  "Daruma",
  "Rank",
  "Reward",
]);

export const OUTCOME_LABELS_ZH = Object.freeze({
  returned_map: "已放弃并投再战",
  force_closed_final: "末场大退交后台",
  won: "已攻破",
  finished: "已结束",
  timeout: "流程超时",
  no_permission: "无放弃权限",
  cooldown: "冷却跳过",
  no_medals: "勋章不足",
  not_found: "未刷到目标",
  failed: "挑战失败",
  fatal_today: "今日已终止",
  master: "停在馆主",
  force_close_ready: "大退就绪",
  resumed_battle: "续打完成",
  in_dokan: "仍在道馆内",
  lobby: "停在道馆大厅",
  yard: "已返庭院",
  started: "已开战",
});

const HAS_CJK_RE = /[\u4e00-\u9fff]/;

export function translateDokanStage(stage, rawLabel = "") {
  const s = String(stage || "").trim();
  const l = String(rawLabel || "").trim();
  if (l && HAS_CJK_RE.test(l)) return l;
  if (s && STAGE_LABELS_ZH[s]) return STAGE_LABELS_ZH[s];
  if (l && STAGE_LABELS_ZH[l]) return STAGE_LABELS_ZH[l];
  if (s && HAS_CJK_RE.test(s)) return s;
  return "过程截图";
}

export function translateDokanOutcome(outcome, rawLabel = "") {
  const o = String(outcome || "").trim();
  const l = String(rawLabel || "").trim();
  if (l && HAS_CJK_RE.test(l)) return l;
  if (o && OUTCOME_LABELS_ZH[o]) return OUTCOME_LABELS_ZH[o];
  if (l && OUTCOME_LABELS_ZH[l]) return OUTCOME_LABELS_ZH[l];
  if (o && HAS_CJK_RE.test(o)) return o;
  return "";
}

export function formatCompactGold(val) {
  const n = Number(val);
  if (!Number.isFinite(n) || n <= 0) return "0";
  if (n >= 10000) {
    const wan = n / 10000;
    return `${Number.isInteger(wan) ? wan : wan.toFixed(1)}万`;
  }
  return String(Math.round(n));
}

export function formatSignedDelta(delta, unit = "") {
  if (delta === null || delta === undefined || !Number.isFinite(Number(delta))) return "—";
  const n = Number(delta);
  if (n === 0) return `0${unit}`;
  const sign = n > 0 ? "+" : "";
  return `${sign}${n}${unit}`;
}

export function formatForceCloseBadge(status, note = "") {
  if (status === "hit") {
    return {
      text: "大退命中",
      tone: "ok",
      detail: note || "10分钟大退重进已打完",
    };
  }
  if (status === "missed") {
    return {
      text: "续打补清",
      tone: "warn",
      detail: note || "10分钟大退未打完，已续打",
    };
  }
  if (status === "handoff") {
    return {
      text: "大退托管",
      tone: "ok",
      detail: note || "末场大退交后台收尾",
    };
  }
  return {
    text: "常规结算",
    tone: "muted",
    detail: note || "未触发大退等待",
  };
}

export function buildDailyYieldView(digest, roles = []) {
  if (!digest || typeof digest !== "object") return null;

  const rawRoles = Array.isArray(digest.roles) ? digest.roles : [];
  const rawByPid = new Map();
  for (const r of rawRoles) {
    if (r && r.pid) rawByPid.set(r.pid, r);
  }

  const orderedPids = [];
  const roleMetaByPid = new Map();
  for (const r of Array.isArray(roles) ? roles : []) {
    if (!r || !r.id) continue;
    roleMetaByPid.set(r.id, r);
    if (rawByPid.has(r.id)) orderedPids.push(r.id);
  }
  for (const r of rawRoles) {
    if (r && r.pid && !roleMetaByPid.has(r.pid)) {
      orderedPids.push(r.pid);
    }
  }

  const items = orderedPids.map((pid) => {
    const row = rawByPid.get(pid) || {};
    const meta = roleMetaByPid.get(pid) || null;
    const roleName = (meta && (meta.manual_name || meta.name)) || row.role_name || pid.slice(0, 6);
    const zone = (meta && meta.zone) || row.zone || "";

    const u = row.utilize && typeof row.utilize === "object" ? row.utilize : {};
    const uType = String(u.card_type || "");
    const uTypeCn = String(u.card_type_cn || (uType === "taiko" ? "太鼓" : uType === "fish" ? "斗鱼" : ""));
    const uUnit = cardResourceUnit(uType, uTypeCn);
    const uStar = Number.isFinite(Number(u.star)) && Number(u.star) > 0 ? Number(u.star) : null;
    const uRate = Number.isFinite(Number(u.hourly_rate)) && Number(u.hourly_rate) > 0 ? Number(u.hourly_rate) : null;
    let utilizeLabel = "暂无蹭卡记录";
    if (uTypeCn) {
      utilizeLabel = `${uStar ? `${uStar}★` : ""}${uTypeCn}${uRate ? ` · ${uRate}${uUnit}/次` : ""}`;
    } else if (u.status) {
      utilizeLabel = String(u.status);
    }

    const act = row.activation && typeof row.activation === "object" ? row.activation : {};
    const depleted = Boolean(act.depleted);
    const lowStock = Boolean(act.low_stock);
    const hsTaiko = parseOptionalNum(act.high_star_taiko);
    const hsFish = parseOptionalNum(act.high_star_fish);
    const hsTotal = parseOptionalNum(act.high_star_total);
    const conciseAct = formatRemainingActivationStatus(act.status, act);
    let stockLabel = "待盘点";
    let stockTone = "muted";
    if (depleted) {
      stockLabel = "结界卡耗尽";
      stockTone = "err";
    } else if (lowStock) {
      if (hsTaiko !== null && hsFish !== null) {
        stockLabel = `高星鼓${hsTaiko} / 鱼${hsFish} (偏低)`;
      } else if (hsTaiko !== null) {
        stockLabel = `高星鼓 ${hsTaiko} 张 (偏低)`;
      } else if (hsFish !== null) {
        stockLabel = `高星鱼 ${hsFish} 张 (偏低)`;
      } else if (hsTotal !== null) {
        stockLabel = `高星余 ${hsTotal} 张 (偏低)`;
      } else {
        stockLabel = "高星库存偏低";
      }
      stockTone = "warn";
    } else if (conciseAct) {
      stockLabel = conciseAct;
      stockTone = conciseAct === "待续卡" ? "muted" : "ok";
    } else if (hsTaiko !== null && hsFish !== null) {
      stockLabel = `高星鼓${hsTaiko} / 鱼${hsFish}`;
      stockTone = "ok";
    } else if (hsTaiko !== null) {
      stockLabel = `高星鼓 ${hsTaiko} 张`;
      stockTone = "ok";
    } else if (hsFish !== null) {
      stockLabel = `高星鱼 ${hsFish} 张`;
      stockTone = "ok";
    } else if (hsTotal !== null) {
      stockLabel = `高星余 ${hsTotal} 张`;
      stockTone = "ok";
    } else if (act.enabled === false) {
      stockLabel = "未开启";
      stockTone = "muted";
    }

    const remShort = formatRemainingShort(act.status, act);
    const stockDetail =
      remShort && !stockLabel.includes(remShort)
        ? `${stockLabel}（${remShort}）`
        : stockLabel;

    const resRaw = row.resources && typeof row.resources === "object" ? row.resources : null;
    const resDelta = resRaw && resRaw.delta_1d && typeof resRaw.delta_1d === "object" ? resRaw.delta_1d : {};
    const resMetrics = RESOURCE_METRICS.map((m) => {
      const val = resRaw ? parseOptionalNum(resRaw[m.key]) : null;
      const d1 = resRaw ? parseOptionalNum(resDelta[m.key]) : null;
      return {
        key: m.key,
        label: m.label,
        tone: m.tone,
        value: val,
        formattedValue: formatResourceValue(m.key, val),
        delta1d: d1,
        formattedDelta1d: d1 !== null && d1 !== 0 ? formatResourceDelta(m.key, d1) : "",
        deltaTone: d1 === null || d1 === 0 ? "muted" : d1 > 0 ? "up" : "down",
      };
    });
    const hasResources = resMetrics.some((m) => m.value !== null);
    const resDate = resRaw ? String(resRaw.date || "") : "";
    const resources = {
      hasResources,
      date: resDate,
      shortDate: /^\d{4}-\d{2}-\d{2}$/.test(resDate) ? resDate.slice(5) : resDate,
      isToday: Boolean(resRaw && resRaw.is_today),
      metrics: resMetrics,
    };

    const dk = row.dokan_today && typeof row.dokan_today === "object" ? row.dokan_today : {};
    const rounds = Array.isArray(dk.rounds) ? dk.rounds : [];
    const dkHitRate =
      typeof dk.hit_rate === "number" && Number.isFinite(dk.hit_rate)
        ? `${dk.hit_rate}%`
        : "—";

    const roundChips = rounds.map((rd) => {
      const fc = formatForceCloseBadge(rd.force_close_status, rd.force_close_note);
      return {
        round: Number(rd.round) || 1,
        guildName: String(rd.guild_name || `第${rd.round || 1}场`),
        bountyWan: rd.bounty_wan,
        fcText: fc.text,
        fcTone: fc.tone,
      };
    });

    return {
      pid,
      roleName,
      zone,
      utilizeTone: uType === "taiko" || uType === "fish" ? uType : "none",
      utilizeLabel,
      star: uStar,
      hourlyRate: uRate,
      stockLabel,
      stockDetail,
      stockTone,
      stockAlert: depleted || lowStock,
      alertMessage: String(act.alert_message || ""),
      synthesisRecommendations: Array.isArray(act.synthesis_recommendations)
        ? act.synthesis_recommendations
        : [],
      resources,
      roundCount: rounds.length,
      roundChips,
      dokanBountyWan: Number(dk.total_bounty_wan) || 0,
      dokanMedals: Number(dk.total_medals) || 0,
      dokanGold: Number(dk.total_gold) || 0,
      hitRateText: dkHitRate,
    };
  });

  const t = digest.totals && typeof digest.totals === "object" ? digest.totals : {};
  const alerts = (Array.isArray(digest.alerts) ? digest.alerts : [])
    .filter((a) => a && typeof a === "object")
    .map((a) => {
      const pid = String(a.pid || "");
      const meta = pid ? roleMetaByPid.get(pid) : null;
      const roleName = String(
        a.roleName ||
          a.role_name ||
          (meta && (meta.manual_name || meta.name)) ||
          (pid ? pid.slice(0, 6) : ""),
      );
      return {
        ...a,
        pid,
        roleName,
        kind: String(a.kind || ""),
        message: String(a.message || ""),
      };
    });
  const fcRate =
    typeof t.force_close_hit_rate_today === "number" && Number.isFinite(t.force_close_hit_rate_today)
      ? `${t.force_close_hit_rate_today}%`
      : "—";

  const dateStr = String(digest.date || "");
  const shortDate = /^\d{4}-\d{2}-\d{2}$/.test(dateStr) ? dateStr.slice(5) : dateStr;

  return {
    date: dateStr,
    shortDate,
    generatedAt: String(digest.generated_at || ""),
    roles: items,
    alerts,
    totals: {
      roleCount: Number(t.role_count ?? items.length) || 0,
      taikoRoles: Number(t.taiko_roles) || 0,
      fishRoles: Number(t.fish_roles) || 0,
      cardAlertCount: Number(t.card_alert_count ?? alerts.length) || 0,
      dokanRoundsToday: Number(t.dokan_rounds_today) || 0,
      dokanHitCountToday: Number(t.dokan_hit_count_today) || 0,
      dokanMissCountToday: Number(t.dokan_miss_count_today) || 0,
      hitRateText: fcRate,
      totalBountyWanToday: Number(t.total_bounty_wan_today) || 0,
      totalMedalsToday: Number(t.total_medals_today) || 0,
      totalGoldToday: Number(t.total_gold_today) || 0,
    },
  };
}

export function buildDokanReportView(report, filters = {}) {
  if (!report || typeof report !== "object") {
    return {
      dates: [],
      roles: [],
      days: [],
      summary: {
        totalRounds: 0,
        totalDays: 0,
        hitCount: 0,
        missCount: 0,
        handoffCount: 0,
        hitRateText: "—",
        avgBountyWan: 0,
        totalBountyWan: 0,
        avgDefensePeople: 0,
        totalMedals: 0,
        totalGold: 0,
      },
    };
  }

  const filterDate = String(filters.date || "").trim();
  const filterPid = String(filters.pid || "").trim();
  const rawDays = Array.isArray(report.by_day) ? report.by_day : [];

  let totalRounds = 0;
  let hitCount = 0;
  let missCount = 0;
  let handoffCount = 0;
  let bountySum = 0;
  let bountyCount = 0;
  let defSum = 0;
  let defCount = 0;
  let totalMedals = 0;
  let totalGold = 0;

  const days = [];
  for (const dayEntry of rawDays) {
    if (!dayEntry || !dayEntry.date) continue;
    if (filterDate && dayEntry.date !== filterDate) continue;
    const rawDayRoles = Array.isArray(dayEntry.roles) ? dayEntry.roles : [];
    const filteredRoles = filterPid
      ? rawDayRoles.filter((r) => r && r.pid === filterPid)
      : rawDayRoles;
    if (!filteredRoles.length) continue;

    const rolesView = filteredRoles.map((r) => {
      const rounds = Array.isArray(r.rounds) ? r.rounds : [];
      const roundCards = rounds.map((rd) => {
        totalRounds += 1;
        if (rd.force_close_status === "hit") hitCount += 1;
        else if (rd.force_close_status === "missed") missCount += 1;
        else if (rd.force_close_status === "handoff") handoffCount += 1;
        if (rd.bounty_wan !== null && rd.bounty_wan !== undefined && Number.isFinite(Number(rd.bounty_wan))) {
          bountySum += Number(rd.bounty_wan);
          bountyCount += 1;
        }
        if (rd.defense_people !== null && rd.defense_people !== undefined && Number.isFinite(Number(rd.defense_people))) {
          defSum += Number(rd.defense_people);
          defCount += 1;
        }
        totalMedals += Number(rd.medals) || 0;
        totalGold += Number(rd.gold) || 0;

        const fcBadge = formatForceCloseBadge(rd.force_close_status, rd.force_close_note);
        const timeline = (Array.isArray(rd.timeline) ? rd.timeline : []).map((shot, idx) => {
          const stage = String(shot.stage || "");
          return {
            index: idx,
            stage,
            label: translateDokanStage(stage, shot.label),
            isKey: typeof shot.is_key === "boolean" ? shot.is_key : KEY_DOKAN_STAGES.has(stage),
            archiveFile: String(shot.archive_file || ""),
            diagTask: String(shot.diag_task || ""),
            mode: String(shot.mode || "none"),
            urlHint: String(shot.url_hint || ""),
          };
        });
        const matchedKey = timeline.filter((shot) => shot.isKey);
        const keyTimeline =
          matchedKey.length > 0
            ? matchedKey
            : timeline.length <= 3
              ? timeline
              : [timeline[0], timeline[timeline.length - 1]];
        const outcome = String(rd.outcome || "");
        const outcomeLabel = translateDokanOutcome(outcome, rd.outcome_label);

        return {
          round: Number(rd.round) || 1,
          at: String(rd.at || ""),
          guildName: String(rd.guild_name || "未识别寮名"),
          bountyWan: rd.bounty_wan,
          defensePeople: rd.defense_people,
          challengeCostWan: rd.challenge_cost_wan,
          outcome,
          outcomeLabel,
          medals: Number(rd.medals) || 0,
          gold: Number(rd.gold) || 0,
          highlights: Array.isArray(rd.highlights) ? rd.highlights : [],
          forceCloseStatus: String(rd.force_close_status || "none"),
          fcBadge,
          timeline,
          keyTimeline,
          extraShotCount: Math.max(0, timeline.length - keyTimeline.length),
        };
      });

      const dt = r.day_totals && typeof r.day_totals === "object" ? r.day_totals : {};
      return {
        pid: String(r.pid || ""),
        roleName: String(r.role_name || (r.pid ? r.pid.slice(0, 6) : "")),
        zone: String(r.zone || ""),
        rounds: roundCards,
        dayTotals: {
          roundCount: Number(dt.round_count ?? roundCards.length) || 0,
          bountyWan: Number(dt.bounty_wan) || 0,
          medals: Number(dt.medals) || 0,
          gold: Number(dt.gold) || 0,
          hitCount: Number(dt.hit_count) || 0,
          missCount: Number(dt.miss_count) || 0,
          hitRateText:
            typeof dt.hit_rate === "number" && Number.isFinite(dt.hit_rate)
              ? `${dt.hit_rate}%`
              : "—",
        },
        roundDiff: r.round_diff || null,
      };
    });

    days.push({
      date: dayEntry.date,
      shortDate: /^\d{4}-\d{2}-\d{2}$/.test(dayEntry.date) ? dayEntry.date.slice(5) : dayEntry.date,
      roles: rolesView,
    });
  }

  const fcSamples = hitCount + missCount;
  const hitRateText = fcSamples > 0 ? `${((hitCount * 100) / fcSamples).toFixed(1).replace(/\.0$/, "")}%` : "—";

  return {
    dates: Array.isArray(report.dates) ? report.dates : [],
    roles: Array.isArray(report.roles) ? report.roles : [],
    days,
    summary: {
      totalRounds,
      totalDays: days.length,
      hitCount,
      missCount,
      handoffCount,
      forceCloseSamples: fcSamples,
      hitRateText,
      avgBountyWan: bountyCount > 0 ? Math.round((bountySum / bountyCount) * 10) / 10 : 0,
      totalBountyWan: Math.round(bountySum),
      avgDefensePeople: defCount > 0 ? Math.round(defSum / defCount) : 0,
      totalMedals,
      totalGold,
    },
  };
}

export function compareDokanDays(report, dateA, dateB, pid = "") {
  if (!report || !dateA || !dateB) return null;
  const viewA = buildDokanReportView(report, { date: dateA, pid });
  const viewB = buildDokanReportView(report, { date: dateB, pid });
  const sA = viewA.summary;
  const sB = viewB.summary;
  return {
    dateA,
    dateB,
    summaryA: sA,
    summaryB: sB,
    roundsDelta: sA.totalRounds - sB.totalRounds,
    medalsDelta: sA.totalMedals - sB.totalMedals,
    goldDelta: sA.totalGold - sB.totalGold,
    avgBountyDeltaWan: Math.round((sA.avgBountyWan - sB.avgBountyWan) * 10) / 10,
  };
}
