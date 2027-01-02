import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  buildHealthView,
  buildMatrixView,
  buildSystemHealthView,
  findDiagnosticShot,
  findDiagnosticShots,
  formatDurationCompact,
  formatShortNextRun,
  getRoleDiagnostics,
} from "../../workbench/js/core/ops-model.js";

describe("core/ops-model", () => {
  it("formats compact durations and next-run labels", () => {
    assert.equal(formatDurationCompact(0), "-");
    assert.equal(formatDurationCompact(45), "45秒");
    assert.equal(formatDurationCompact(120), "2分");
    assert.equal(formatDurationCompact(455), "7分35秒");
    assert.equal(formatShortNextRun("2026-12-25 17:00:00"), "12-25 17:00");
    assert.equal(formatShortNextRun(""), "");
  });

  it("builds cross-role batch matrix ordered by roles with column counts and running state", () => {
    const matrix = {
      tasks: [
        { task: "DemonEncounter", label: "逢魔之时" },
        { task: "Hunt", label: "狩猎战" },
      ],
      rows: [
        {
          pid: "p2",
          enabled: true,
          tasks: {
            DemonEncounter: { enable: true, next_run: "2026-12-25 17:00:00", summary: "进战大退" },
            Hunt: { enable: false, next_run: "2026-12-25 19:00:00", summary: "" },
          },
        },
        {
          pid: "p1",
          enabled: true,
          tasks: {
            DemonEncounter: { enable: true, next_run: "2026-12-25 17:00:00", summary: "" },
            Hunt: { enable: true, next_run: "2026-12-25 19:00:00", summary: "阴界大退" },
          },
        },
      ],
    };
    const roles = [
      { id: "p1", name: "甲" },
      { id: "p2", name: "乙" },
    ];
    const view = buildMatrixView(matrix, roles, { pid: "p1", task: "DemonEncounter" });
    assert.ok(view);
    assert.deepEqual(
      view.rows.map((r) => r.pid),
      ["p1", "p2"],
    );
    assert.equal(view.tasks[0].onCount, 2);
    assert.equal(view.tasks[0].allOn, true);
    assert.equal(view.tasks[1].onCount, 1);
    assert.equal(view.tasks[1].allOn, false);
    assert.equal(view.rows[0].cells[0].running, true);
    assert.equal(view.rows[0].cells[0].nextShort, "12-25 17:00");
    assert.equal(view.rows[1].cells[1].enable, false);
  });

  it("normalizes 7-day health view with tones, bar percentages, and diagnostic size", () => {
    const hv = buildHealthView({
      window_days: 7,
      total_runs: 50,
      ok_runs: 46,
      warn_runs: 4,
      success_rate: 92.0,
      avg_switch_sec: 103,
      diag_count: 5,
      diag_kb: 2048,
      tasks: [
        { task: "KekkaiUtilize", task_name: "结界蹭卡", runs: 20, ok: 19, warn: 1, avg_sec: 300, total_min: 100 },
        { task: "AreaBoss", task_name: "地域鬼王", runs: 10, ok: 10, warn: 0, avg_sec: 180, total_min: 30 },
      ],
      hotspots: [{ task: "RichMan", task_name: "每周商店", count: 2, detail: "超时" }],
    });
    assert.equal(hv.rateTone, "ok");
    assert.equal(hv.avgSwitchLabel, "1分43秒");
    assert.equal(hv.diagLabel, "5 张 · 2.0MB");
    assert.equal(hv.tasks[0].pct, 100);
    assert.equal(hv.tasks[1].pct, 30);
    assert.equal(hv.hotspots[0].count, 2);
  });

  it("lists and finds per-role diagnostic screenshots cleanly", () => {
    const diagMap = {
      p1: [
        { task: "AreaBoss", at: 100, size: 150000 },
        { task: "RichMan", at: 200, size: 220000 },
      ],
    };
    const list = getRoleDiagnostics(diagMap, "p1");
    assert.deepEqual(
      list.map((x) => x.task),
      ["RichMan", "AreaBoss"],
    );
    assert.equal(list[0].kb, 215);
    assert.equal(findDiagnosticShot(diagMap, "p1", "AreaBoss").at, 100);
    assert.equal(findDiagnosticShot(diagMap, "p1", "Hunt"), null);

    const dokanDiag = {
      p1: [
        { task: "Dokan_R1_Reward", at: 350, size: 130000 },
        { task: "Dokan_R1_Target", at: 300, size: 120000 },
        { task: "Dokan_Debug", at: 600, size: 110000 },
        { task: "Dokan_R1_VoteAfter", at: 340, size: 125000 },
        { task: "Dokan_R1_VoteBefore", at: 335, size: 125000 },
        { task: "Dokan_R2_Reward", at: 500, size: 140000 },
      ],
    };
    assert.equal(findDiagnosticShot(dokanDiag, "p1", "Dokan").task, "Dokan_Debug");
    assert.deepEqual(
      findDiagnosticShots(dokanDiag, "p1", "Dokan").map((x) => x.task),
      [
        "Dokan_R1_Target",
        "Dokan_R1_VoteBefore",
        "Dokan_R1_VoteAfter",
        "Dokan_R1_Reward",
        "Dokan_R2_Reward",
        "Dokan_Debug",
      ],
    );
  });

  it("formats compact system health strip across nested, flat, and partial payloads", () => {
    assert.equal(buildSystemHealthView(null), null);
    assert.equal(buildSystemHealthView({}), null);

    const backendExact = buildSystemHealthView({
      ok: true,
      ocr: { enabled: true, alive: true, mode: "rpc", cloud_enabled: false, cloud_month: "", cloud_count: 0, cloud_limit: 900 },
      memory: { rss_mb: 310.4, container_mb: 1240.6, limit_mb: 4096.0 },
      disk: { free_gb: 28.45, total_gb: 50.0, used_pct: 43.1 },
      db: { size_mb: 1.2 },
      maintenance: { last_day: "2027-01-02", summary: null },
    });
    assert.ok(backendExact);
    assert.deepEqual(
      backendExact.items.map((x) => [x.key, x.value, x.tone]),
      [
        ["ocr", "常驻共享", "ok"],
        ["mem", "1241/4096M", "ok"],
        ["disk", "28G", "ok"],
        ["backup", "01-02", "ok"],
      ],
    );

    const nested = buildSystemHealthView({
      ocr: { mode: "shared", connected: true },
      memory: { used_mb: 820.4, limit_mb: 4096 },
      disk: { free_gb: 28.4 },
      backup: { last_day: "2027-01-02" },
    });
    assert.ok(nested);
    assert.deepEqual(
      nested.items.map((x) => [x.key, x.value, x.tone]),
      [
        ["ocr", "常驻共享", "ok"],
        ["mem", "820/4096M", "ok"],
        ["disk", "28G", "ok"],
        ["backup", "01-02", "ok"],
      ],
    );
    assert.equal(nested.summaryText, "OCR 常驻共享 · 内存 820/4096M · 磁盘剩余 28G · 最近热备 01-02");

    const flatWarn = buildSystemHealthView({
      ocr_mode: "in_process",
      mem_used_mb: 3700,
      mem_limit_mb: 4096,
      disk_free_gb: 0.6,
      last_backup: "accounts-2027-01-01.sqlite",
    });
    assert.deepEqual(
      flatWarn.items.map((x) => [x.key, x.value, x.tone]),
      [
        ["ocr", "进程内", "muted"],
        ["mem", "3700/4096M", "err"],
        ["disk", "614M", "err"],
        ["backup", "01-01", "ok"],
      ],
    );

    const fallbackAndBytes = buildSystemHealthView({
      ocr: { enabled: true, connected: false },
      memory: { used_bytes: 512 * 1048576, limit_bytes: 9e15 },
      disk: { free_bytes: 2.5 * 1024 * 1024 * 1024 },
      backup: { last_day: "" },
    });
    assert.deepEqual(
      fallbackAndBytes.items.map((x) => [x.key, x.value, x.tone]),
      [
        ["ocr", "进程内(回退)", "warn"],
        ["mem", "512M", "muted"],
        ["disk", "2.5G", "warn"],
        ["backup", "未备份", "muted"],
      ],
    );
  });
});
