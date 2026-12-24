import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  MAX_QUIET_WINDOWS,
  addQuietRule,
  buildQuietRuleFromDraft,
  createInitialQuietDraft,
  quietFormatOne,
  quietTaskOwnText,
  quietTaskSummaryText,
  roleQuietHomeHint,
} from "../../workbench/js/core/quiet-model.js";

describe("core/quiet-model", () => {
  it("never sets draftDirty=true on initial sheet open (P1 silent injection fix)", () => {
    const roleDraft = createInitialQuietDraft(null);
    assert.equal(roleDraft.draftScope, "role");
    assert.equal(roleDraft.draftDirty, false);

    const taskDraft = createInitialQuietDraft("KekkaiUtilize");
    assert.equal(taskDraft.draftScope, "task:KekkaiUtilize");
    assert.equal(taskDraft.draftStart, "01:00");
    assert.equal(taskDraft.draftEnd, "07:00");
    assert.equal(taskDraft.draftDirty, false);
  });

  it("adds valid rules immutably and rejects duplicates or overflow", () => {
    const r1 = addQuietRule(
      [],
      { scope: "task", task: "KekkaiUtilize", start: "01:00", end: "07:00", label: "后半夜不寄养" },
      { idGen: () => "qw_1" },
    );
    assert.equal(r1.ok, true);
    assert.equal(r1.windows.length, 1);
    assert.equal(r1.windows[0].id, "qw_1");
    assert.equal(r1.windows[0].same_account, false);

    const dup = addQuietRule(r1.windows, {
      scope: "task",
      task: "KekkaiUtilize",
      start: "01:00",
      end: "07:00",
    });
    assert.equal(dup.ok, false);
    assert.match(dup.error, /相同/);

    const full = Array.from({ length: MAX_QUIET_WINDOWS }, (_, i) => ({
      id: `qw_${i}`,
      scope: "role",
      task: "",
      start: `${String(i).padStart(2, "0")}:00`,
      end: `${String(i).padStart(2, "0")}:30`,
      enabled: true,
    }));
    const overflow = addQuietRule(full, { scope: "role", start: "22:00", end: "23:00" });
    assert.equal(overflow.ok, false);
    assert.match(overflow.error, /20/);
  });

  it("builds draft rules and formats overnight windows", () => {
    const built = buildQuietRuleFromDraft({
      draftScope: "task:Delegation",
      draftStart: "23:30",
      draftEnd: "07:00",
      draftSameAcct: true,
      draftLabel: "  夜休委派  ",
    });
    assert.equal(built.ok, true);
    assert.equal(built.rule.scope, "task");
    assert.equal(built.rule.task, "Delegation");
    assert.equal(built.rule.same_account, false);
    assert.equal(built.rule.label, "夜休委派");

    assert.equal(
      quietFormatOne(built.rule, (k) => (k === "Delegation" ? "式神委派" : k)),
      "式神委派 23:30–07:00(次日)",
    );
  });

  it("computes task summary, own text, and home hints properly", () => {
    const role = {
      quiet_windows: [
        { scope: "task", task: "KekkaiUtilize", start: "01:00", end: "07:00", label: "后半夜", enabled: true },
        { scope: "task", task: "Delegation", start: "02:00", end: "05:00", enabled: true },
        { scope: "role", start: "12:00", end: "13:00", enabled: false },
      ],
      quiet_inherited: [
        { scope: "role", start: "20:00", end: "23:00", inherited_from: "大号", label: "手动玩" },
      ],
    };

    assert.equal(quietTaskOwnText(role, "KekkaiUtilize"), "01:00–07:00");
    assert.equal(quietTaskOwnText(role, "AreaBoss"), "");
    assert.equal(
      quietTaskSummaryText(role, "KekkaiUtilize"),
      "01:00–07:00（后半夜） · 角色免打扰 20:00–23:00",
    );

    const hint = roleQuietHomeHint(role);
    assert.ok(hint);
    assert.equal(hint.text, "蹭卡 01:00–07:00 +2");
    assert.ok(hint.title.includes("同号(大号)"));
  });
});
