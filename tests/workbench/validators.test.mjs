import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  formatWeekdaysCsv,
  parseWeekdaysCsv,
  toggleWeekdayCsv,
  validateQuietWindow,
  validateRoleName,
  validateRvInput,
} from "../../workbench/js/core/validators.js";

describe("core/validators", () => {
  it("validates integer and float inputs", () => {
    assert.deepEqual(validateRvInput("integer", " 42 "), { val: "42" });
    assert.deepEqual(validateRvInput("integer", "-7"), { val: "-7" });
    assert.ok(validateRvInput("integer", "3.14").err);
    assert.ok(validateRvInput("integer", "").err);

    assert.deepEqual(validateRvInput("number", " 1.25 "), { val: "1.25" });
    assert.ok(validateRvInput("number", "").err);
    assert.ok(validateRvInput("number", "abc").err);
  });

  it("validates date_time including real calendar dates", () => {
    assert.deepEqual(validateRvInput("date_time", "2026-12-17 09:30:00"), {
      val: "2026-12-17 09:30:00",
    });
    assert.deepEqual(validateRvInput("date_time", "2024-02-29 23:59:59"), {
      val: "2024-02-29 23:59:59",
    });
    assert.ok(validateRvInput("date_time", "2026-02-31 09:30:00").err);
    assert.ok(validateRvInput("date_time", "2025-02-29 09:30:00").err);
    assert.ok(validateRvInput("date_time", "2026-12-17 25:00:00").err);
    assert.ok(validateRvInput("date_time", "2026/12/17 09:00:00").err);
  });

  it("validates time and time_delta with single-digit day padding", () => {
    assert.deepEqual(validateRvInput("time", "09:05:00"), { val: "09:05:00" });
    assert.ok(validateRvInput("time", "24:00:00").err);

    assert.deepEqual(validateRvInput("time_delta", "0 06:00:00"), { val: "00 06:00:00" });
    assert.deepEqual(validateRvInput("time_delta", "09 23:59:59"), { val: "09 23:59:59" });
    assert.ok(validateRvInput("time_delta", "10 00:00:00").err);
    assert.ok(validateRvInput("time_delta", "bad").err);
  });

  it("validates role names by Unicode code-point count", () => {
    assert.deepEqual(validateRoleName("  晴明大号  "), { ok: true, value: "晴明大号" });
    assert.deepEqual(validateRoleName(""), { ok: true, value: "" });
    assert.equal(validateRoleName("a".repeat(32)).ok, true);
    assert.equal(validateRoleName("a".repeat(33)).ok, false);
    assert.equal(validateRoleName("🌸".repeat(32)).ok, true);
    assert.equal(validateRoleName("🌸".repeat(33)).ok, false);
  });

  it("validates quiet window rules", () => {
    assert.equal(validateQuietWindow({ scope: "role", start: "20:00", end: "23:00" }).ok, true);
    assert.equal(
      validateQuietWindow({ scope: "task", task: "KekkaiUtilize", start: "01:00", end: "07:00" }).ok,
      true,
    );
    assert.equal(validateQuietWindow({ scope: "role", start: "08:00", end: "08:00" }).ok, false);
    assert.equal(validateQuietWindow({ scope: "role", start: "", end: "08:00" }).ok, false);
    assert.equal(validateQuietWindow({ scope: "role", start: "25:00", end: "08:00" }).ok, false);
    assert.equal(validateQuietWindow({ scope: "task", task: "", start: "01:00", end: "07:00" }).ok, false);
  });

  it("parses, formats, and toggles weekday CSV values safely", () => {
    assert.deepEqual(parseWeekdaysCsv(""), [1, 2, 3, 4, 5, 6, 7]);
    assert.deepEqual(parseWeekdaysCsv("1,3,5"), [1, 3, 5]);
    assert.deepEqual(parseWeekdaysCsv("246"), [2, 4, 6]);
    assert.deepEqual(parseWeekdaysCsv("周一、周三、周五"), [1, 3, 5]);
    assert.deepEqual(parseWeekdaysCsv("周日"), [7]);
    assert.equal(formatWeekdaysCsv([5, 1, 3, 3]), "1,3,5");
    assert.deepEqual(toggleWeekdayCsv("1,3,5", 7), { ok: true, value: "1,3,5,7" });
    assert.deepEqual(toggleWeekdayCsv("1,3,5", 3), { ok: true, value: "1,5" });
    assert.equal(toggleWeekdayCsv("5", 5).ok, false);
  });
});
