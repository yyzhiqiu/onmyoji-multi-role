import assert from "node:assert/strict";
import test from "node:test";

import { createApiClient } from "../../workbench/js/core/api-client.js";
import {
  buildDailyYieldView,
  buildDokanReportView,
  compareDokanDays,
  formatCompactGold,
  formatForceCloseBadge,
  formatSignedDelta,
  translateDokanOutcome,
  translateDokanStage,
} from "../../workbench/js/core/dokan-report-model.js";

const PID_A = "r000000000000000000000001";
const PID_B = "r000000000000000000000002";
const PID_C = "r000000000000000000000003";
const PID_D = "r000000000000000000000004";

test("api-client dokanShotUrl respects API base for both FastAPI and Caddy mounts", () => {
  const direct = createApiClient({ base: "", loginUrl: "/login" });
  assert.equal(
    direct.dokanShotUrl("2026-12-28_203501_r1_R1_rank.jpg"),
    "/role-catalog/dokan-shot/2026-12-28_203501_r1_R1_rank.jpg",
  );

  const caddy = createApiClient({ base: "/android/task-api", loginUrl: "/android/login?next=tasks" });
  assert.equal(
    caddy.dokanShotUrl("2026-12-28_203501_r1_R1_rank.jpg"),
    "/android/task-api/role-catalog/dokan-shot/2026-12-28_203501_r1_R1_rank.jpg",
  );
});

test("buildDailyYieldView formats 4-role Taiko/Fish yields, card stock alerts, and Dokan rounds", () => {
  const digest = {
    date: "2026-12-28",
    generated_at: "2026-12-28 21:00:00",
    roles: [
      {
        pid: PID_A,
        role_name: "role_A",
        zone: "一区",
        utilize: { card_type: "taiko", card_type_cn: "太鼓", star: 6, hourly_rate: 84 },
        activation: { high_star_taiko: 3, high_star_fish: 2, high_star_total: 5, low_stock: false, depleted: false },
        dokan_today: {
          rounds: [
            { round: 1, guild_name: "福利一寮", bounty_wan: 320, force_close_status: "hit" },
            { round: 2, guild_name: "福利二寮", bounty_wan: 350, force_close_status: "missed" },
          ],
          total_bounty_wan: 670,
          total_medals: 180,
          total_gold: 270000,
          hit_rate: 50,
        },
      },
      {
        pid: PID_B,
        role_name: "role_B",
        zone: "一区",
        utilize: { card_type: "fish", card_type_cn: "斗鱼", star: 5, hourly_rate: 135 },
        activation: { high_star_taiko: 1, high_star_fish: 0, high_star_total: 1, low_stock: true, depleted: false, alert_message: "库存偏低" },
        dokan_today: { rounds: [], total_bounty_wan: 0, total_medals: 0, total_gold: 0, hit_rate: null },
      },
      {
        pid: PID_C,
        role_name: "role_C",
        zone: "二区",
        utilize: { card_type: "", status: "" },
        activation: { depleted: true, low_stock: true, alert_message: "结界卡耗尽" },
        dokan_today: { rounds: [], total_bounty_wan: 0, total_medals: 0, total_gold: 0, hit_rate: null },
      },
      {
        pid: PID_D,
        role_name: "role_D",
        zone: "二区",
        utilize: { card_type: "taiko", card_type_cn: "太鼓", star: 6, hourly_rate: 76 },
        activation: { high_star_taiko: 2, high_star_fish: 2, high_star_total: 4, low_stock: false, depleted: false },
        dokan_today: { rounds: [], total_bounty_wan: 0, total_medals: 0, total_gold: 0, hit_rate: null },
      },
    ],
    alerts: [
      { pid: PID_B, role_name: "role_B", kind: "low_stock", message: "库存偏低" },
      { pid: PID_C, role_name: "role_C", kind: "card_depleted", message: "结界卡耗尽" },
    ],
    totals: {
      role_count: 4,
      taiko_roles: 2,
      fish_roles: 1,
      card_alert_count: 2,
      dokan_rounds_today: 2,
      dokan_hit_count_today: 1,
      dokan_miss_count_today: 1,
      force_close_hit_rate_today: 50,
      total_bounty_wan_today: 670,
      total_medals_today: 180,
      total_gold_today: 270000,
    },
  };

  const view = buildDailyYieldView(digest, [
    { id: PID_B, name: "role_B" },
    { id: PID_A, name: "role_A" },
    { id: PID_C, name: "role_C" },
    { id: PID_D, name: "role_D" },
  ]);
  assert.equal(view.shortDate, "12-28");
  assert.equal(view.roles.length, 4);
  assert.equal(view.roles[0].pid, PID_B);
  assert.equal(view.roles[0].stockTone, "warn");
  assert.equal(view.roles[1].utilizeLabel, "6★太鼓 · 84勾/次");
  assert.equal(view.roles[1].roundChips.length, 2);
  assert.equal(view.roles[2].stockTone, "err");
  assert.equal(view.totals.hitRateText, "50%");
  assert.equal(view.alerts.length, 2);
  assert.equal(view.alerts[0].roleName, "role_B");
  assert.equal(view.alerts[1].roleName, "role_C");
});

test("buildDokanReportView and compareDokanDays compute filters, timeline, and deltas", () => {
  const report = {
    dates: ["2026-12-28", "2026-12-27"],
    roles: [
      { id: PID_A, name: "role_A", zone: "一区" },
      { id: PID_B, name: "role_B", zone: "一区" },
    ],
    by_day: [
      {
        date: "2026-12-28",
        roles: [
          {
            pid: PID_A,
            role_name: "role_A",
            zone: "一区",
            rounds: [
              {
                round: 1,
                at: "2026-12-28 20:35:00",
                guild_name: "一寮",
                bounty_wan: 300,
                defense_people: 140,
                challenge_cost_wan: 40,
                medals: 80,
                gold: 100000,
                force_close_status: "hit",
                timeline: [{ stage: "Rank", label: "战绩排名", archive_file: "2026-12-28_203500_r1.jpg", mode: "archive" }],
              },
              {
                round: 2,
                at: "2026-12-28 20:50:00",
                guild_name: "二寮",
                bounty_wan: 340,
                defense_people: 155,
                challenge_cost_wan: 45,
                medals: 95,
                gold: 150000,
                force_close_status: "hit",
                timeline: [],
              },
            ],
            day_totals: { round_count: 2, bounty_wan: 640, medals: 175, gold: 250000, hit_rate: 100 },
            round_diff: { bounty_delta_wan: 40, medals_delta: 15, gold_delta: 50000 },
          },
        ],
      },
      {
        date: "2026-12-27",
        roles: [
          {
            pid: PID_B,
            role_name: "role_B",
            zone: "一区",
            rounds: [
              {
                round: 1,
                at: "2026-12-27 20:35:00",
                guild_name: "三寮",
                bounty_wan: 260,
                defense_people: 120,
                challenge_cost_wan: 30,
                medals: 60,
                gold: 80000,
                force_close_status: "missed",
                timeline: [],
              },
            ],
            day_totals: { round_count: 1, bounty_wan: 260, medals: 60, gold: 80000, hit_rate: 0 },
            round_diff: null,
          },
        ],
      },
    ],
  };

  const full = buildDokanReportView(report);
  assert.equal(full.summary.totalRounds, 3);
  assert.equal(full.summary.hitRateText, "66.7%");
  assert.equal(full.summary.avgBountyWan, 300);

  const onlyA = buildDokanReportView(report, { pid: PID_A });
  assert.equal(onlyA.days.length, 1);
  assert.equal(onlyA.summary.hitRateText, "100%");

  const cmp = compareDokanDays(report, "2026-12-28", "2026-12-27");
  assert.equal(cmp.roundsDelta, 1);
  assert.equal(cmp.medalsDelta, 115);
  assert.equal(cmp.goldDelta, 170000);
  assert.equal(cmp.avgBountyDeltaWan, 60);

  assert.equal(formatCompactGold(150000), "15万");
  assert.equal(formatSignedDelta(40, "万"), "+40万");
  assert.equal(formatForceCloseBadge("hit").tone, "ok");
});

test("translateDokanStage, translateDokanOutcome, and keyTimeline hide raw English codes", () => {
  assert.equal(translateDokanStage("EntryMap", "EntryMap"), "进图巡检");
  assert.equal(translateDokanStage("ForceCloseTrigger", "ForceCloseTrigger"), "触发大退");
  assert.equal(translateDokanStage("VoteSettled", ""), "投票返图");
  assert.equal(translateDokanStage("FutureUnknownCode", "FutureUnknownCode"), "过程截图");
  assert.equal(translateDokanStage("Rank", "结算排行"), "结算排行");
  assert.equal(translateDokanOutcome("returned_map"), "已放弃并投再战");
  assert.equal(translateDokanOutcome("force_closed_final"), "末场大退交后台");
  assert.equal(translateDokanOutcome("unknown_ascii_code"), "");

  const view = buildDokanReportView({
    dates: ["2026-12-28"],
    roles: [{ id: PID_A, name: "role_A", zone: "一区" }],
    by_day: [
      {
        date: "2026-12-28",
        roles: [
          {
            pid: PID_A,
            role_name: "role_A",
            zone: "一区",
            rounds: [
              {
                round: 1,
                guild_name: "测试寮",
                outcome: "returned_map",
                force_close_status: "hit",
                timeline: [
                  { stage: "EntryMap", label: "EntryMap", mode: "diag", diag_task: "Dokan_R1_EntryMap" },
                  { stage: "Target", label: "Target", mode: "diag", diag_task: "Dokan_R1_Target" },
                  { stage: "OpenConfirm", label: "OpenConfirm", mode: "diag", diag_task: "Dokan_R1_OpenConfirm" },
                  { stage: "ForceCloseTrigger", label: "ForceCloseTrigger", mode: "diag", diag_task: "Dokan_R1_ForceCloseTrigger" },
                  { stage: "VoteSettled", label: "VoteSettled", mode: "diag", diag_task: "Dokan_R1_VoteSettled" },
                ],
              },
            ],
            day_totals: { round_count: 1, bounty_wan: 300, medals: 0, gold: 0, hit_rate: 100 },
          },
        ],
      },
    ],
  });

  const rd = view.days[0].roles[0].rounds[0];
  assert.equal(rd.outcomeLabel, "已放弃并投再战");
  assert.deepEqual(
    rd.timeline.map((x) => x.label),
    ["进图巡检", "选定目标寮", "开馆确认", "触发大退", "投票返图"],
  );
  assert.deepEqual(
    rd.keyTimeline.map((x) => x.label),
    ["选定目标寮", "触发大退"],
  );
  assert.equal(rd.extraShotCount, 3);
});

test("buildDailyYieldView avoids null->0 bug on activation stock and formats per-role resources", () => {
  const view = buildDailyYieldView({
    date: "2027-01-02",
    roles: [
      {
        pid: PID_A,
        role_name: "role_A",
        zone: "一区",
        utilize: { card_type: "fish", card_type_cn: "斗鱼", star: 6, hourly_rate: 151 },
        activation: {
          high_star_taiko: null,
          high_star_fish: null,
          high_star_total: null,
          low_stock: false,
          depleted: false,
          status: "上卡成功，游戏已确认激活，剩余 17:00:00",
        },
        resources: {
          date: "2027-01-02",
          is_today: true,
          jade: 10251,
          ap: 20367,
          blue_tickets: 43,
          gold: 52_130_000,
          delta_1d: { jade: 180, ap: 420, blue_tickets: 2, gold: 1_200_000 },
        },
        dokan_today: { rounds: [] },
      },
      {
        pid: PID_B,
        role_name: "role_B",
        zone: "二区",
        utilize: {},
        activation: {
          high_star_taiko: null,
          high_star_fish: null,
          high_star_total: null,
          low_stock: false,
          depleted: false,
          status: "",
        },
        resources: null,
        dokan_today: { rounds: [] },
      },
    ],
    alerts: [],
    totals: { role_count: 2, taiko_roles: 0, fish_roles: 1, card_alert_count: 0, dokan_rounds_today: 0 },
  });

  assert.equal(view.roles[0].stockLabel, "生效中 · 余 17小时");
  assert.equal(view.roles[0].stockTone, "ok");
  assert.equal(view.roles[0].resources.hasResources, true);
  assert.equal(view.roles[0].resources.metrics[0].formattedValue, "10,251");
  assert.equal(view.roles[0].resources.metrics[0].formattedDelta1d, "+180");
  assert.equal(view.roles[0].resources.metrics[3].formattedValue, "5213万");

  assert.equal(view.roles[1].stockLabel, "待盘点");
  assert.equal(view.roles[1].stockTone, "muted");
  assert.equal(view.roles[1].resources.hasResources, false);
});

test("buildDailyYieldView shows active card hourly rate, per-session utilize yield, and disabled activation", () => {
  const view = buildDailyYieldView({
    date: "2027-01-02",
    roles: [
      {
        pid: PID_A,
        role_name: "role_A",
        zone: "一区",
        utilize: { card_type: "fish", card_type_cn: "斗鱼", star: 6, hourly_rate: 151 },
        activation: {
          enabled: true,
          card_type: "taiko",
          card_type_cn: "太鼓",
          star: 5,
          hourly_rate: 8,
          remaining_seconds: 64800,
          status: "已有结界卡生效，剩余 18:00:00",
          high_star_taiko: 11,
          high_star_fish: null,
          high_star_total: 11,
          low_stock: false,
          depleted: false,
        },
        dokan_today: { rounds: [] },
      },
      {
        pid: PID_B,
        role_name: "role_B",
        zone: "一区",
        utilize: { card_type: "taiko", card_type_cn: "太鼓", star: 6, hourly_rate: 67 },
        activation: {
          enabled: true,
          star: 0,
          remaining_seconds: 9420,
          status: "已有结界卡生效，剩余 2:37:00",
          high_star_taiko: null,
          high_star_fish: null,
          low_stock: false,
          depleted: false,
        },
        dokan_today: { rounds: [] },
      },
      {
        pid: PID_C,
        role_name: "role_C",
        zone: "二区",
        utilize: {},
        activation: {
          enabled: false,
          high_star_taiko: null,
          high_star_fish: null,
          low_stock: false,
          depleted: false,
          status: "",
        },
        dokan_today: { rounds: [] },
      },
      {
        pid: PID_D,
        role_name: "role_D",
        zone: "二区",
        utilize: {},
        activation: {
          enabled: true,
          card_type: "fish",
          card_type_cn: "斗鱼",
          star: 6,
          hourly_rate: 18,
          high_star_taiko: 1,
          high_star_fish: null,
          high_star_total: 1,
          low_stock: true,
          depleted: false,
        },
        dokan_today: { rounds: [] },
      },
    ],
    alerts: [{ pid: PID_D, role_name: "role_D", kind: "low_stock", message: "高星太鼓库存不足" }],
    totals: { role_count: 4, taiko_roles: 1, fish_roles: 1, card_alert_count: 1, dokan_rounds_today: 0 },
  });

  assert.equal(view.roles[0].utilizeLabel, "6★斗鱼 · 151体/次");
  assert.equal(view.roles[0].stockLabel, "5★太鼓 · 8勾/h");
  assert.equal(view.roles[0].stockTone, "ok");
  assert.equal(view.roles[0].stockDetail, "5★太鼓 · 8勾/h（余 18小时）");

  assert.equal(view.roles[1].utilizeLabel, "6★太鼓 · 67勾/次");
  assert.equal(view.roles[1].stockLabel, "生效中 · 余 2小时37分");
  assert.equal(view.roles[1].stockTone, "ok");

  assert.equal(view.roles[2].stockLabel, "未开启");
  assert.equal(view.roles[2].stockTone, "muted");

  assert.equal(view.roles[3].stockLabel, "高星鼓 1 张 (偏低)");
  assert.equal(view.roles[3].stockTone, "warn");
});

test("dokan-report-model handles handoff status cleanly and formats Chinese remaining time", () => {
  const handoffBadge = formatForceCloseBadge("handoff");
  assert.equal(handoffBadge.text, "大退托管");
  assert.equal(handoffBadge.tone, "ok");
  assert.ok(handoffBadge.detail.includes("后台"));

  const reportView = buildDokanReportView({
    dates: ["2027-01-02"],
    roles: [{ id: PID_A, name: "role_A", zone: "一区" }],
    by_day: [
      {
        date: "2027-01-02",
        roles: [
          {
            pid: PID_A,
            role_name: "role_A",
            zone: "一区",
            rounds: [
              { round: 1, guild_name: "甲寮", bounty_wan: 310, force_close_status: "hit", timeline: [] },
              { round: 2, guild_name: "乙寮", bounty_wan: 340, force_close_status: "handoff", timeline: [] },
            ],
            day_totals: { round_count: 2, bounty_wan: 650, hit_rate: 100 },
          },
        ],
      },
    ],
  });

  assert.equal(reportView.summary.hitCount, 1);
  assert.equal(reportView.summary.missCount, 0);
  assert.equal(reportView.summary.handoffCount, 1);
  assert.equal(reportView.summary.hitRateText, "100%");
  assert.equal(reportView.days[0].roles[0].rounds[1].fcBadge.text, "大退托管");
  assert.equal(reportView.days[0].roles[0].rounds[1].fcBadge.tone, "ok");

  const yieldView = buildDailyYieldView({
    date: "2027-01-02",
    roles: [
      {
        pid: PID_A,
        role_name: "role_A",
        utilize: {},
        activation: { enabled: true, remaining_seconds: 11700, status: "active" },
        dokan_today: {
          rounds: [{ round: 2, guild_name: "乙寮", bounty_wan: 340, force_close_status: "handoff" }],
        },
      },
      {
        pid: PID_B,
        role_name: "role_B",
        utilize: {},
        activation: { enabled: true, remaining_seconds: 30, status: "active" },
        dokan_today: { rounds: [] },
      },
    ],
    alerts: [],
    totals: { role_count: 2 },
  });

  assert.equal(yieldView.roles[0].stockLabel, "生效中 · 余 3小时15分");
  assert.equal(yieldView.roles[0].roundChips[0].fcText, "大退托管");
  assert.equal(yieldView.roles[0].roundChips[0].fcTone, "ok");
  assert.equal(yieldView.roles[1].stockLabel, "生效中 · 余 <1分钟");
});
