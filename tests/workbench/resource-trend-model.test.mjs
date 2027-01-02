import assert from "node:assert/strict";
import test from "node:test";

import {
  buildResourceChartModel,
  formatAxisTick,
  formatResourceDelta,
  formatResourceValue,
} from "../../workbench/js/core/resource-trend-model.js";

const PID_A = "r000000000000000000000001";
const PID_B = "r000000000000000000000002";

test("formatResourceValue & formatResourceDelta handle exact ints, 万, and 亿 gold", () => {
  assert.equal(formatResourceValue("jade", 10251), "10,251");
  assert.equal(formatResourceValue("ap", 20367), "20,367");
  assert.equal(formatResourceValue("blue_tickets", 43), "43");
  assert.equal(formatResourceValue("gold", 52_130_000), "5213万");
  assert.equal(formatResourceValue("gold", 125_000_000), "1.25亿");
  assert.equal(formatResourceValue("gold", 8500), "8,500");
  assert.equal(formatResourceValue("jade", null), "—");

  assert.equal(formatResourceDelta("jade", 251), "+251");
  assert.equal(formatResourceDelta("ap", -120), "-120");
  assert.equal(formatResourceDelta("blue_tickets", 0), "持平");
  assert.equal(formatResourceDelta("gold", 1_200_000), "+120万");
  assert.equal(formatResourceDelta("gold", -105_000_000), "-1.05亿");
  assert.equal(formatAxisTick("gold", 125_000_000), "1.25亿");
  assert.equal(formatAxisTick("ap", 20367), "2万");
});

test("buildResourceChartModel builds KPIs, SVG path, and 7d/30d filtering cleanly", () => {
  const payload = {
    days: 30,
    dates: ["2026-12-20", "2026-12-29", "2026-12-30", "2027-01-01", "2027-01-02"],
    roles: [
      { id: PID_A, name: "role_A", zone: "一区" },
      { id: PID_B, name: "role_B", zone: "二区" },
    ],
    by_role: {
      [PID_A]: {
        pid: PID_A,
        role_name: "role_A",
        series: [
          { date: "2026-12-20", jade: 9000, ap: 18000, blue_tickets: 30, gold: 45_000_000 },
          { date: "2026-12-29", jade: 9800, ap: 19500, blue_tickets: 38, gold: 50_000_000 },
          { date: "2027-01-02", jade: 10251, ap: 20367, blue_tickets: 43, gold: 52_130_000 },
        ],
      },
      [PID_B]: {
        pid: PID_B,
        role_name: "role_B",
        series: [
          { date: "2027-01-02", jade: 4200, ap: 9500, blue_tickets: 12, gold: 125_000_000 },
        ],
      },
    },
    aggregate: {
      series: [
        { date: "2026-12-20", jade: 13000, ap: 27000, blue_tickets: 40, gold: 165_000_000, role_count: 2 },
        { date: "2026-12-29", jade: 13900, ap: 28800, blue_tickets: 49, gold: 172_000_000, role_count: 2 },
        { date: "2027-01-02", jade: 14451, ap: 29867, blue_tickets: 55, gold: 177_130_000, role_count: 2 },
      ],
    },
  };

  // 7-day window cuts off 2026-12-20
  const m7 = buildResourceChartModel(payload, { pid: PID_A, metric: "jade", days: 7 });
  assert.equal(m7.hasData, true);
  assert.equal(m7.points.length, 2);
  assert.equal(m7.points[0].date, "2026-12-29");
  assert.equal(m7.points[1].value, 10251);
  assert.equal(m7.points[1].deltaPrev, 451);
  assert.ok(m7.linePath.startsWith("M"));
  assert.ok(m7.areaPath.endsWith("Z"));
  const jadeKpi = m7.kpis.find((k) => k.key === "jade");
  assert.equal(jadeKpi.formattedLatest, "10,251");
  assert.equal(jadeKpi.formattedDelta, "+451");

  // 30-day window includes all 3 points
  const m30 = buildResourceChartModel(payload, { pid: PID_A, metric: "blue_tickets", days: 30 });
  assert.equal(m30.points.length, 3);
  assert.equal(m30.kpis.find((k) => k.key === "blue_tickets").formattedDelta, "+13");

  // Single-point role renders cleanly without linePath crash
  const single = buildResourceChartModel(payload, { pid: PID_B, metric: "gold", days: 7 });
  assert.equal(single.mode, "single");
  assert.equal(single.hasData, true);
  assert.equal(single.points.length, 1);
  assert.equal(single.linePath, "");
  assert.equal(single.kpis.find((k) => k.key === "gold").formattedLatest, "1.25亿");

  // Default "all" mode renders separate per-role comparison series (NOT summed into one line)
  const cmp = buildResourceChartModel(payload, { pid: "all", metric: "jade", days: 30 });
  assert.equal(cmp.mode, "compare");
  assert.equal(cmp.hasData, true);
  assert.equal(cmp.seriesList.length, 2);
  assert.equal(cmp.seriesList[0].pid, PID_A);
  assert.equal(cmp.seriesList[0].colorIndex, 0);
  assert.equal(cmp.seriesList[0].points.length, 3);
  assert.ok(cmp.seriesList[0].linePath.startsWith("M"));
  assert.equal(cmp.seriesList[1].pid, PID_B);
  assert.equal(cmp.seriesList[1].colorIndex, 1);
  assert.equal(cmp.seriesList[1].points.length, 1);
  assert.equal(cmp.seriesList[1].latestValue, 4200);
  // Shared dates axis has 3 dates, with both roles present on 2027-01-02 at identical x
  assert.equal(cmp.dates.length, 3);
  assert.equal(cmp.dates[2].date, "2027-01-02");
  assert.equal(cmp.dates[2].entries.length, 2);
  assert.equal(cmp.seriesList[0].points[2].x, cmp.seriesList[1].points[0].x);
  assert.notEqual(cmp.seriesList[0].points[2].y, cmp.seriesList[1].points[0].y);
  // 3+ point paths use smooth monotone cubic Bezier curves and 4 crisp Y ticks
  assert.ok(cmp.seriesList[0].linePath.includes(" C"));
  assert.equal(cmp.yTicks.length, 4);
  // End-node role labels exist for every series with non-overlapping Y coordinates
  assert.equal(cmp.endLabels.length, 2);
  assert.equal(cmp.viewBox.padRight, 64);

  // Close values (e.g. 35,817 vs 34,882) are automatically separated vertically without overlapping
  const tightPayload = {
    days: 7,
    dates: ["2027-01-01", "2027-01-02"],
    roles: [
      { id: PID_A, name: "角色甲", zone: "一区" },
      { id: PID_B, name: "角色乙名字超长", zone: "一区" },
    ],
    by_role: {
      [PID_A]: {
        pid: PID_A,
        role_name: "角色甲",
        series: [
          { date: "2027-01-01", ap: 20000 },
          { date: "2027-01-02", ap: 35817 },
        ],
      },
      [PID_B]: {
        pid: PID_B,
        role_name: "角色乙名字超长",
        series: [
          { date: "2027-01-01", ap: 20000 },
          { date: "2027-01-02", ap: 35700 },
        ],
      },
    },
  };
  const tight = buildResourceChartModel(tightPayload, { pid: "all", metric: "ap", days: 7 });
  assert.equal(tight.endLabels.length, 2);
  assert.ok(Math.abs(tight.endLabels[1].y - tight.endLabels[0].y) >= 13);
  assert.equal(tight.endLabels.find((l) => l.pid === PID_B).label, "角色乙名字…");
});
