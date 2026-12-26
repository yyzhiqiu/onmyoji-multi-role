import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  cssEscape,
  esc,
  fmtCountdown,
  fmtElapsed,
  fmtOverdue,
  fmtPlanTime,
  hm,
  parseShanghaiSec,
  shanghaiDeferTarget,
  shanghaiFormat,
  shanghaiNow,
} from "../../workbench/js/core/format.js";

describe("core/format", () => {
  it("escapes HTML special characters and nullish inputs safely", () => {
    assert.equal(esc(`<img src="x" onerror='alert(1)'>&`), "&lt;img src=&quot;x&quot; onerror=&#39;alert(1)&#39;&gt;&amp;");
    assert.equal(esc(null), "");
    assert.equal(esc(undefined), "");
    assert.equal(esc(42), "42");
  });

  it("escapes arbitrary identifiers for CSS attribute selectors", () => {
    const escaped = cssEscape('foo"bar]baz\\qux');
    assert.ok(escaped.includes('\\"'));
    assert.ok(escaped.includes("\\]"));
    assert.ok(escaped.includes("\\\\"));
    assert.equal(cssEscape("r1234abcd"), "r1234abcd");
    assert.equal(cssEscape("9abc"), "\\39 abc");
  });

  it("formats elapsed durations as MM:SS", () => {
    assert.equal(fmtElapsed(0), "00:00");
    assert.equal(fmtElapsed(-5), "00:00");
    assert.equal(fmtElapsed(9), "00:09");
    assert.equal(fmtElapsed(65), "01:05");
    assert.equal(fmtElapsed(3661), "61:01");
  });

  it("formats countdown and overdue labels cleanly", () => {
    assert.equal(fmtCountdown(1030, 1000), "<1分钟");
    assert.equal(fmtCountdown(1120, 1000), "2分钟后");
    assert.equal(fmtCountdown(4600, 1000), "1小时后");
    assert.equal(fmtCountdown(6400, 1000), "1小时30分后");
    assert.equal(fmtCountdown(900, 1000), "");
    assert.equal(fmtCountdown(1000 + 90000, 1000), "");

    assert.equal(fmtOverdue(1000, 1030), "");
    assert.equal(fmtOverdue(1000, 1300), "逾期 5分钟");
    assert.equal(fmtOverdue(1000, 1000 + 3600), "逾期 1小时");
    assert.equal(fmtOverdue(1000, 1000 + 5400), "逾期 1小时30分");
  });

  it("parses and formats Asia/Shanghai timestamps accurately", () => {
    const sec = parseShanghaiSec("2026-12-17 08:30:00");
    assert.equal(sec, Math.floor(Date.parse("2026-12-17T08:30:00+08:00") / 1000));
    assert.equal(hm(sec), "08:30");
    assert.equal(parseShanghaiSec(""), null);
    assert.equal(parseShanghaiSec("not-a-date"), null);

    const sameDayNow = parseShanghaiSec("2026-12-17 07:00:00");
    assert.equal(fmtPlanTime(sec, sameDayNow), "08:30");

    const tomorrowTarget = parseShanghaiSec("2026-12-18 09:00:00");
    assert.equal(fmtPlanTime(tomorrowTarget, sameDayNow), "次日 09:00");

    const laterTarget = parseShanghaiSec("2026-12-20 14:15:00");
    assert.match(fmtPlanTime(laterTarget, sameDayNow), /12.20 14:15/);
  });

  it("computes Shanghai now and defer targets", () => {
    const fixedMs = Date.parse("2026-12-17T10:00:00+08:00");
    assert.equal(shanghaiFormat(new Date(fixedMs)), "2026-12-17 10:00:00");
    assert.equal(shanghaiNow(fixedMs), "2026-12-17 10:00:00");
    assert.equal(shanghaiDeferTarget("15", fixedMs), "2026-12-17 10:15:00");
    assert.equal(shanghaiDeferTarget("60", fixedMs), "2026-12-17 11:00:00");
    assert.equal(shanghaiDeferTarget("tom09", fixedMs), "2026-12-18 09:00:00");
  });
});
