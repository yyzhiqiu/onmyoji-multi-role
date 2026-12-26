import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  classifyLogLine,
  filterLogLines,
  formatDisplayLogLine,
  parseRecentLogPayload,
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
});
