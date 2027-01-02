import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  buildReadableLogEntries,
  classifyLogLine,
  extractLiveProgressSummary,
  filterLogLines,
  formatDisplayLogLine,
  humanizeLogMessage,
  parseRecentLogPayload,
  resolveTaskCode,
} from "../../workbench/js/core/log-parser.js";

describe("core/log-parser", () => {
  it("parses well-formed history header and raw terminal log", () => {
    const payload = [
      "春之樱 · 晴明",
      "12-17 08:00:05  KekkaiUtilize  完成",
      "12-17 07:30:10  Delegation  已跳过（式神不足）",
      "12-17 07:00:00  AreaBoss  待核对：识别失败",
      "",
      "INFO 08:00:01 started",
      "WARNING 08:00:02 retrying",
    ].join("\n");

    const res = parseRecentLogPayload(payload);
    assert.equal(res.items.length, 3);
    assert.equal(res.items[0].taskZh, "结界蹭卡");
    assert.equal(res.items[0].tone, "");
    assert.equal(res.items[1].taskZh, "式神委派");
    assert.equal(res.items[1].tone, "warn");
    assert.equal(res.items[2].taskZh, "地域鬼王");
    assert.equal(res.items[2].tone, "err");
    assert.equal(res.raw, "INFO 08:00:01 started\nWARNING 08:00:02 retrying");
  });

  it("resiliently parses valid history lines even when 1 odd line is present (P1 fix)", () => {
    const payload = [
      "春之樱 · 晴明",
      "12-17 08:00:05  KekkaiUtilize  完成",
      "--- odd stray line without timestamp ---",
      "12-17 07:00:00  AreaBoss  异常退出",
      "",
      "INFO tail line",
    ].join("\n");

    const res = parseRecentLogPayload(payload);
    assert.equal(res.items.length, 2);
    assert.equal(res.items[0].task, "KekkaiUtilize");
    assert.equal(res.items[1].task, "AreaBoss");
    assert.ok(res.raw.includes("--- odd stray line without timestamp ---"));
    assert.ok(res.raw.includes("INFO tail line"));
  });

  it("handles empty, CRLF, and non-structured raw text gracefully", () => {
    assert.deepEqual(parseRecentLogPayload(""), { items: [], raw: "", header: "" });
    const rawOnly = "plain log line 1\nplain log line 2";
    const r1 = parseRecentLogPayload(rawOnly);
    assert.equal(r1.items.length, 0);
    assert.equal(r1.raw, rawOnly);

    const crlf = "春之樱 · 晴明\r\n12-17 08:00  Hunt  完成\r\n\r\nLINE1\r\nLINE2";
    const r2 = parseRecentLogPayload(crlf);
    assert.equal(r2.items.length, 1);
    assert.equal(r2.items[0].taskZh, "狩猎战");
    assert.equal(r2.raw, "LINE1\nLINE2");
  });

  it("classifies and filters log lines by search text and problem level", () => {
    assert.equal(classifyLogLine("2026-12-17 ERROR timeout"), "err");
    assert.equal(classifyLogLine("Traceback (most recent call last):"), "err");
    assert.equal(classifyLogLine("WARNING: skipped round"), "warn");
    assert.equal(classifyLogLine("任务已跳过，延后重试"), "warn");
    assert.equal(classifyLogLine("INFO normal heartbeat"), "info");

    const raw = [
      "INFO start task KekkaiUtilize",
      "WARNING card not found",
      "ERROR screenshot failed",
      "INFO done",
    ].join("\n");

    const onlyErrWarn = filterLogLines(raw, { onlyProblems: true });
    assert.equal(onlyErrWarn.length, 2);
    assert.equal(onlyErrWarn[0].tone, "warn");
    assert.equal(onlyErrWarn[1].tone, "err");

    const searched = filterLogLines(raw, { query: "KEKKAI" });
    assert.equal(searched.length, 1);
    assert.equal(searched[0].text, "INFO start task KekkaiUtilize");

    const both = filterLogLines(raw, { query: "screenshot", onlyProblems: true });
    assert.equal(both.length, 1);
    assert.equal(both[0].tone, "err");
  });

  it("formats raw terminal log lines into compact human-readable Chinese lines", () => {
    assert.equal(
      formatDisplayLogLine("2026-12-26 09:50:38.215   信息       打开角色设置，第 1 次点击"),
      "09:50:38 · 打开角色设置，第 1 次点击",
    );
    assert.equal(
      formatDisplayLogLine("2026-12-26 09:51:00.100 | WARNING | 结界卡不足，顺延处理"),
      "09:51:00 · [警告] 结界卡不足，顺延处理",
    );
    assert.equal(
      formatDisplayLogLine("2026-12-26 09:52:10.000   ERROR     识别失败"),
      "09:52:10 · [异常] 识别失败",
    );
    assert.equal(formatDisplayLogLine("   "), "");
  });

  it("translates RyouToppa/battle English logs, strips boilerplate/coords, and collapses duplicates", () => {
    const raw = [
      "════════════════════════════════════════════════════════",
      "2027-01-02 22:57:50.100 | INFO | DEVICE",
      "2027-01-02 22:57:50.200 | INFO | [AdbBinary] adb",
      "2027-01-02 22:57:58.100 | 信息 | Start attach area [1]",
      "2027-01-02 22:57:58.150 | 信息 | GENERAL BATTLE START",
      "2027-01-02 22:57:58.200 | 信息 | Current count: 4",
      "2027-01-02 22:58:03.000 | 信息 | Start battle process",
      "2027-01-02 22:58:05.000 | 信息 | Prepare stage finish",
      "2027-01-02 22:58:47.100 | 信息 | 点击 (444, 154) · GB_WIN",
      "2027-01-02 22:58:47.200 | 信息 | 点击 (212, 516) · reward_exclude_click_1",
      "2027-01-02 22:58:48.100 | 信息 | 点击 (455, 217) · GB_WIN",
      "2027-01-02 22:58:48.200 | 信息 | 点击 (100, 652) · reward_exclude_click_1",
      "2027-01-02 22:58:50.000 | 信息 | Win battle",
      "2027-01-02 22:58:52.000 | 信息 | Get all reward",
      "2027-01-02 22:58:52.100 | 信息 | Battle completion process",
    ].join("\n");

    const entries = buildReadableLogEntries(raw);
    assert.deepEqual(
      entries.map((e) => [e.message, e.tone, e.count]),
      [
        ["进攻第 1 号结界", "info", 1],
        ["开始第 4 场战斗", "info", 1],
        ["已进入战斗", "info", 1],
        ["战斗胜利，点击结算", "ok", 2],
        ["战斗胜利", "ok", 1],
        ["已领取战斗奖励", "ok", 1],
      ],
    );
    assert.equal(humanizeLogMessage("[11.2s] Page arrived page_kekkai_toppa"), "进入「寮突破」（耗时 11.2 秒）");
    assert.equal(humanizeLogMessage("Click (1051, 371) @ RES_FIRE"), "点击进攻");
    assert.equal(humanizeLogMessage("[NUMBER 0.022s] [6/6]"), "剩余进攻次数：6/6");
  });

  it("extracts concise live progress summary with battle count and filters stale prior-run lines", () => {
    const raw = [
      "2027-01-02 21:54:28.000 | 信息 | 已有结界卡生效，剩余 2:37:00",
      "2027-01-02 22:57:58.100 | 信息 | Start attach area [1]",
      "2027-01-02 22:57:58.200 | 信息 | Current count: 18",
      "2027-01-02 22:58:05.000 | 信息 | Prepare stage finish",
    ].join("\n");

    const cur = extractLiveProgressSummary(raw);
    assert.deepEqual(cur, {
      time: "22:58:05",
      text: "第 18 场 · 已进入战斗",
      tone: "info",
      battleRound: 18,
    });

    // When a new task started at 23:00:00 Shanghai, older 22:58 lines are ignored
    const since2300 = Math.floor(Date.UTC(2027, 0, 2, 23 - 8, 0, 0) / 1000);
    assert.equal(extractLiveProgressSummary(raw, { sinceSec: since2300 }), null);

    const winRaw = raw + "\n2027-01-02 22:58:47.100 | 信息 | Win battle";
    const win = extractLiveProgressSummary(winRaw);
    assert.equal(win.text, "第 18 场 · 战斗胜利");
    assert.equal(win.tone, "ok");
    assert.equal(win.battleRound, 18);
  });

  it("parses Chinese task names in history header and maps them back to canonical task codes", () => {
    const payload = [
      "春之樱 · 晴明",
      "2027-01-02 22:57:50  寮突破  待核对：识别失败",
      "2027-01-02 22:10:05  结界蹭卡  完成",
      "2027-01-02 21:00:00  真·八岐大蛇  已跳过",
      "2027-01-02 20:30:00  道馆突破  完成",
      "",
      "2027-01-02 22:58:00.000 | 信息 | False battle",
    ].join("\n");

    const res = parseRecentLogPayload(payload);
    assert.equal(res.items.length, 4);
    assert.equal(res.items[0].task, "RyouToppa");
    assert.equal(res.items[0].taskZh, "寮突破");
    assert.equal(res.items[0].tone, "err");
    assert.equal(res.items[1].task, "KekkaiUtilize");
    assert.equal(res.items[1].taskZh, "结界蹭卡");
    assert.equal(res.items[2].task, "TrueOrochi");
    assert.equal(res.items[2].taskZh, "真·八岐大蛇");
    assert.equal(res.items[2].tone, "warn");
    assert.equal(res.items[3].task, "Dokan");
    assert.equal(res.items[3].taskZh, "道馆突破");

    assert.equal(resolveTaskCode("结界蹭卡"), "KekkaiUtilize");
    assert.equal(resolveTaskCode("道馆"), "Dokan");
    assert.equal(resolveTaskCode("KekkaiUtilize"), "KekkaiUtilize");
  });

  it("translates False battle into Chinese across humanizer, readable entries, and live progress", () => {
    assert.equal(humanizeLogMessage("False battle"), "战斗失败");
    const raw = [
      "2027-01-02 22:57:58.200 | 信息 | Current count: 7",
      "2027-01-02 22:58:15.000 | 信息 | False battle",
    ].join("\n");
    const entries = buildReadableLogEntries(raw);
    assert.equal(entries[1].message, "战斗失败");
    assert.equal(entries[1].tone, "warn");

    const live = extractLiveProgressSummary(raw);
    assert.deepEqual(live, {
      time: "22:58:15",
      text: "第 7 场 · 战斗失败",
      tone: "warn",
      battleRound: 7,
    });
  });
});
