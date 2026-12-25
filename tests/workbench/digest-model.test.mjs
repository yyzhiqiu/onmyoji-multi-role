import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { buildDigestView, normalizeDigestState } from "../../workbench/js/core/digest-model.js";

describe("digest-model", () => {
  it("returns null on empty or missing digest", () => {
    assert.equal(buildDigestView(null, []), null);
    assert.equal(buildDigestView({ rows: [] }, []), null);
    assert.equal(normalizeDigestState("weird"), "pending");
    assert.equal(normalizeDigestState("done"), "done");
  });

  it("orders rows by role catalog, computes daily/weekly counters excluding off cells", () => {
    const roles = [
      { id: "r2", name: "角色乙", enabled: true },
      { id: "r1", name: "角色甲", enabled: true },
      { id: "r3", name: "角色丙", enabled: false },
    ];
    const digest = {
      date: "2026-12-25",
      week_start: "2026-12-21",
      rows: [
        {
          pid: "r1",
          enabled: true,
          items: {
            checkin: { state: "done", task: "KekkaiUtilize", detail: "今日已签到" },
            gift: { state: "done", task: "KekkaiUtilize", detail: "今日已领免费礼包" },
            area_boss: { state: "warn", task: "AreaBoss", detail: "已跳过：超时" },
            demon: { state: "pending", task: "DemonEncounter", detail: "待执行" },
            rich_man: { state: "done", task: "RichMan", detail: "每周商店完成" },
            weekly: { state: "pending", task: "WeeklyTrifles", detail: "待执行" },
          },
        },
        {
          pid: "r2",
          enabled: true,
          items: {
            checkin: { state: "done", task: "KekkaiUtilize", detail: "今日已签到" },
            gift: { state: "done", task: "KekkaiUtilize", detail: "今日已领免费礼包" },
            area_boss: { state: "done", task: "AreaBoss", detail: "胜利" },
            demon: { state: "done", task: "DemonEncounter", detail: "完成" },
            rich_man: { state: "done", task: "RichMan", detail: "完成" },
            weekly: { state: "done", task: "WeeklyTrifles", detail: "完成" },
          },
        },
        {
          pid: "r3",
          enabled: false,
          items: {
            checkin: { state: "off", task: "KekkaiUtilize", detail: "未启用" },
            gift: { state: "off", task: "KekkaiUtilize", detail: "未启用" },
            area_boss: { state: "off", task: "AreaBoss", detail: "未启用" },
            demon: { state: "off", task: "DemonEncounter", detail: "未启用" },
            rich_man: { state: "off", task: "RichMan", detail: "未启用" },
            weekly: { state: "off", task: "WeeklyTrifles", detail: "未启用" },
          },
        },
      ],
    };

    const view = buildDigestView(digest, roles);
    assert.ok(view);
    assert.equal(view.shortDate, "12-25");
    assert.deepEqual(
      view.rows.map((r) => r.name),
      ["角色乙", "角色甲", "角色丙"],
    );
    assert.equal(view.rows[0].dayCells.length, 4);
    assert.equal(view.rows[0].weekCells.length, 2);
    assert.equal(view.rows[0].dayCells[0].symbol, "✓");
    assert.equal(view.rows[1].dayCells[2].symbol, "!");
    assert.equal(view.rows[1].dayCells[3].symbol, "·");
    assert.equal(view.rows[2].dayCells[0].symbol, "—");
    assert.equal(view.rows[1].dayCells[2].task, "AreaBoss");
    assert.match(view.rows[1].dayCells[2].title, /角色甲 · 今日地鬼：已跳过：超时/);

    // r3 has all 'off' cells so denominators count only r1 + r2
    assert.deepEqual(view.summary, {
      dayDone: 6,
      dayTotal: 8,
      weekDone: 3,
      weekTotal: 4,
      warnCount: 1,
      allDayDone: false,
      allWeekDone: false,
    });
  });

  it("sets allDayDone and allWeekDone when every active cell is done", () => {
    const digest = {
      date: "2026-12-25",
      week_start: "2026-12-21",
      rows: [
        {
          pid: "r1",
          enabled: true,
          items: {
            checkin: { state: "done", task: "KekkaiUtilize", detail: "ok" },
            gift: { state: "off", task: "KekkaiUtilize", detail: "未启用" },
            area_boss: { state: "done", task: "AreaBoss", detail: "ok" },
            demon: { state: "done", task: "DemonEncounter", detail: "ok" },
            rich_man: { state: "done", task: "RichMan", detail: "ok" },
            weekly: { state: "done", task: "WeeklyTrifles", detail: "ok" },
          },
        },
      ],
    };
    const view = buildDigestView(digest, [{ id: "r1", name: "角1", enabled: true }]);
    assert.equal(view.summary.dayDone, 3);
    assert.equal(view.summary.dayTotal, 3);
    assert.equal(view.summary.allDayDone, true);
    assert.equal(view.summary.allWeekDone, true);
    assert.equal(view.summary.warnCount, 0);
    assert.deepEqual(view.warns, []);
  });

  it("highlights actively running harvest cell and collects warns for alert strip", () => {
    const digest = {
      date: "2026-12-25",
      week_start: "2026-12-21",
      rows: [
        {
          pid: "r1",
          enabled: true,
          items: {
            checkin: { state: "done", task: "KekkaiUtilize", detail: "今日已签到" },
            gift: { state: "done", task: "KekkaiUtilize", detail: "今日已领免费礼包" },
            area_boss: { state: "done", task: "AreaBoss", detail: "胜利" },
            demon: { state: "pending", task: "DemonEncounter", detail: "待执行" },
            rich_man: { state: "warn", task: "RichMan", detail: "杂货铺反复下滑" },
            weekly: { state: "pending", task: "WeeklyTrifles", detail: "待执行" },
          },
        },
        {
          pid: "r2",
          enabled: true,
          items: {
            checkin: { state: "done", task: "KekkaiUtilize", detail: "今日已签到" },
            gift: { state: "done", task: "KekkaiUtilize", detail: "今日已领免费礼包" },
            area_boss: { state: "done", task: "AreaBoss", detail: "胜利" },
            demon: { state: "pending", task: "DemonEncounter", detail: "待执行" },
            rich_man: { state: "warn", task: "RichMan", detail: "连点保护" },
            weekly: { state: "pending", task: "WeeklyTrifles", detail: "待执行" },
          },
        },
      ],
    };
    const roles = [
      { id: "r1", name: "角色甲", enabled: true },
      { id: "r2", name: "角色乙", enabled: true },
    ];
    // r1 is currently re-running RichMan live -> r1's rich_man shows running=true and does not count in warns
    const view = buildDigestView(digest, roles, { pid: "r1", task: "RichMan" });
    assert.equal(view.rows[0].weekCells[0].running, true);
    assert.equal(view.rows[0].weekCells[0].detail, "执行中");
    assert.equal(view.rows[1].weekCells[0].running, false);
    assert.equal(view.summary.warnCount, 1);
    assert.equal(view.warns.length, 1);
    assert.equal(view.warns[0].roleName, "角色乙");
    assert.equal(view.warns[0].task, "RichMan");
  });
});
