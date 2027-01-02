/**
 * Pure presentation helpers for Dokan Battle Report & 4-Role Daily Yield Summary.
 * Kept 100% DOM-free so Node.js unit tests run directly.
 */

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
    const uStar = Number.isFinite(Number(u.star)) && Number(u.star) > 0 ? Number(u.star) : null;
    const uRate = Number.isFinite(Number(u.hourly_rate)) && Number(u.hourly_rate) > 0 ? Number(u.hourly_rate) : null;
    let utilizeLabel = "暂无蹭卡记录";
    if (uTypeCn) {
      utilizeLabel = `${uStar ? `${uStar}★` : ""}${uTypeCn}${uRate ? ` · ${uRate}/h` : ""}`;
    } else if (u.status) {
      utilizeLabel = String(u.status);
    }

    const act = row.activation && typeof row.activation === "object" ? row.activation : {};
    const depleted = Boolean(act.depleted);
    const lowStock = Boolean(act.low_stock);
    const hsTaiko = Number.isFinite(Number(act.high_star_taiko)) ? Number(act.high_star_taiko) : null;
    const hsFish = Number.isFinite(Number(act.high_star_fish)) ? Number(act.high_star_fish) : null;
    const hsTotal = Number.isFinite(Number(act.high_star_total)) ? Number(act.high_star_total) : null;
    let stockLabel = "库存正常";
    if (depleted) {
      stockLabel = "结界卡耗尽";
    } else if (hsTaiko !== null || hsFish !== null) {
      stockLabel = `高星鼓${hsTaiko ?? 0} / 鱼${hsFish ?? 0}`;
      if (lowStock) stockLabel += " (偏低)";
    } else if (hsTotal !== null) {
      stockLabel = `高星余 ${hsTotal} 张${lowStock ? " (偏低)" : ""}`;
    } else if (lowStock) {
      stockLabel = "高星库存偏低";
    }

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
      stockTone: depleted ? "err" : lowStock ? "warn" : "ok",
      stockAlert: depleted || lowStock,
      alertMessage: String(act.alert_message || ""),
      synthesisRecommendations: Array.isArray(act.synthesis_recommendations)
        ? act.synthesis_recommendations
        : [],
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
        hitRateText: "—",
        avgBountyWan: 0,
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
  let bountySum = 0;
  let bountyCount = 0;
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
        if (rd.bounty_wan !== null && rd.bounty_wan !== undefined && Number.isFinite(Number(rd.bounty_wan))) {
          bountySum += Number(rd.bounty_wan);
          bountyCount += 1;
        }
        totalMedals += Number(rd.medals) || 0;
        totalGold += Number(rd.gold) || 0;

        const fcBadge = formatForceCloseBadge(rd.force_close_status, rd.force_close_note);
        const timeline = (Array.isArray(rd.timeline) ? rd.timeline : []).map((shot) => ({
          stage: String(shot.stage || ""),
          label: String(shot.label || shot.stage || "截图"),
          archiveFile: String(shot.archive_file || ""),
          diagTask: String(shot.diag_task || ""),
          mode: String(shot.mode || "none"),
          urlHint: String(shot.url_hint || ""),
        }));

        return {
          round: Number(rd.round) || 1,
          at: String(rd.at || ""),
          guildName: String(rd.guild_name || "未识别寮名"),
          bountyWan: rd.bounty_wan,
          defensePeople: rd.defense_people,
          challengeCostWan: rd.challenge_cost_wan,
          outcome: String(rd.outcome || ""),
          medals: Number(rd.medals) || 0,
          gold: Number(rd.gold) || 0,
          highlights: Array.isArray(rd.highlights) ? rd.highlights : [],
          fcBadge,
          timeline,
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
      forceCloseSamples: fcSamples,
      hitRateText,
      avgBountyWan: bountyCount > 0 ? Math.round((bountySum / bountyCount) * 10) / 10 : 0,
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
