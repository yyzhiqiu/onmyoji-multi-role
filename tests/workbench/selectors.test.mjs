import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  alertRoles,
  filterRoles,
  isBoardFresh,
  nextItem,
  nextUrgency,
  resolveRoleById,
  restrictedCount,
  roleDotCls,
  roleNextHint,
  rvEffectiveDue,
  rvSummaryStats,
  sortRolesByOrder,
} from "../../workbench/js/core/selectors.js";

describe("core/selectors", () => {
  it("sorts roles according to saved order while keeping unknown roles appended", () => {
    const roles = [{ id: "r1" }, { id: "r2" }, { id: "r3" }];
    const sorted = sortRolesByOrder(roles, ["r3", "r1"]);
    assert.deepEqual(
      sorted.map((r) => r.id),
      ["r3", "r1", "r2"],
    );
  });

  it("resolves role by pid strictly without leaking stale activeRole (P0 fix)", () => {
    const roles = [
      { id: "r1", name: "角色一" },
      { id: "r2", name: "角色二" },
    ];
    const staleRoleView = { id: "r1", name: "旧角色一" };

    // Catalog takes priority over staleRoleView
    assert.equal(resolveRoleById("r1", roles, staleRoleView).name, "角色一");
    // Requesting r2 NEVER returns stale r1!
    assert.equal(resolveRoleById("r2", roles, staleRoleView).name, "角色二");
    // Requesting unknown pid NEVER falls back to mismatched staleRoleView
    assert.equal(resolveRoleById("r999", roles, staleRoleView), null);
    // Falls back to activeRole ONLY when activeRole.id === pid and catalog doesn't have it yet
    assert.equal(resolveRoleById("r1", [], staleRoleView).name, "旧角色一");
  });

  it("prioritizes hard alerts over soft notices and computes restricted count", () => {
    const roles = [
      { id: "r1", name: "A", notice_count: 1 },
      { id: "r2", name: "B", problem: "熔断" },
      { id: "r3", name: "C", auth_expired: true },
      { id: "r4", name: "D", enabled: true },
    ];
    const alerts = alertRoles(roles);
    assert.deepEqual(
      alerts.map((r) => r.id),
      ["r2", "r3", "r1"],
    );
    assert.equal(restrictedCount(roles, { blocked: [{ pid: "r4" }, { pid: "r2" }] }), 4);
    assert.equal(roleDotCls(roles[2]), "role-dot err");
    assert.equal(roleDotCls(roles[0]), "role-dot warn");
    assert.equal(roleDotCls(roles[3]), "role-dot on");
  });

  it("computes nextItem, urgency, roleNextHint, freshness, and role filters", () => {
    const board = {
      at: 1000,
      ready: [
        { pid: "r1", task_name: "蹭卡", due: 950, behind: true },
        { pid: "r2", task_name: "鬼王", due: 980, behind: false },
      ],
      waiting: [{ pid: "r3", task_name: "委派", due: 1200 }],
      quiet: [{ pid: "r4", until: 1800 }],
      blocked: [{ pid: "r5" }],
    };

    assert.equal(nextItem(board).pid, "r2");
    assert.equal(nextUrgency(board, nextItem(board), 1000), "due");
    assert.equal(nextUrgency({ ready: [] }, { due: 1200 }, 1000), "soon");
    assert.equal(isBoardFresh(board, 1020, ""), true);
    assert.equal(isBoardFresh(board, 1030, ""), false);
    assert.equal(isBoardFresh(board, 1010, "offline"), false);

    assert.equal(roleNextHint("r4", board).due, false);
    assert.match(roleNextHint("r4", board).text, /免打扰至/);
    assert.equal(roleNextHint("r2", board).due, true);
    assert.match(roleNextHint("r3", board).text, /委派/);

    const list = [
      { id: "r1", enabled: true, running: false },
      { id: "r2", enabled: false, running: false },
      { id: "r5", enabled: true, running: false },
    ];
    assert.deepEqual(
      filterRoles(list, { roleFilter: "paused", board }).map((r) => r.id),
      ["r2"],
    );
    assert.deepEqual(
      filterRoles(list, { roleFilter: "restricted", board }).map((r) => r.id),
      ["r5"],
    );
  });

  it("respects effective_next_run quiet deferral in rvEffectiveDue & rvSummaryStats (P1 fix)", () => {
    const nowSec = Math.floor(Date.parse("2026-12-17T02:30:00+08:00") / 1000);
    const info = {
      has_scheduler: true,
      enable: true,
      next_run: "2026-12-17 02:00:00",
      effective_next_run: "2026-12-17 07:00:00",
      quiet_label: "后半夜不寄养",
    };

    const res = rvEffectiveDue(info, nowSec);
    assert.equal(res.isQuietDeferred, true);
    assert.equal(res.stateCls, "is-on");
    assert.ok(res.subText.includes("07:00"));
    assert.ok(res.subText.includes("禁跑顺延(后半夜不寄养)"));

    // After Run Now clears effective_next_run, task becomes due immediately
    const afterRunNow = rvEffectiveDue(
      { ...info, next_run: "2026-12-17 02:30:00", effective_next_run: null, quiet_label: "" },
      nowSec,
    );
    assert.equal(afterRunNow.isQuietDeferred, false);
    assert.equal(afterRunNow.stateCls, "is-due");

    const stats = rvSummaryStats({
      menu: { Daily: ["KekkaiUtilize", "AreaBoss"] },
      tasks: {
        KekkaiUtilize: info,
        AreaBoss: { has_scheduler: true, enable: true, next_run: "2026-12-17 05:00:00" },
      },
    });
    assert.equal(stats.schedOn, 2);
    assert.equal(stats.nextTask, "AreaBoss");
  });
});
