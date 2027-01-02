import assert from "node:assert/strict";
import test from "node:test";

import {
  DEFAULT_BODY_PREFIX,
  DEFAULT_EVENT_CATALOG,
  createDraftFromServer,
  parseEmailInput,
  resolveRoleRouting,
  validateAndBuildNotifyPayload,
} from "../../workbench/js/core/notify-model.js";

const PID_A = "r111111111111111111111111";
const PID_B = "r222222222222222222222222";
const PID_C = "r333333333333333333333333";

test("parseEmailInput handles multiple delimiters, dedupes case-insensitively, and separates invalids", () => {
  const res = parseEmailInput("a@example.com, B@example.com；a@example.com\nnot-an-email c@sub.example.org");
  assert.deepEqual(res.valid, ["a@example.com", "B@example.com", "c@sub.example.org"]);
  assert.deepEqual(res.invalid, ["not-an-email"]);
});

test("resolveRoleRouting resolves inherit, append, override, and mute modes", () => {
  const globalRecips = ["main@example.com", "backup@example.com"];

  const inh = resolveRoleRouting(globalRecips, { mode: "inherit" });
  assert.deepEqual(inh.effective, globalRecips);
  assert.equal(inh.tone, "ok");

  const app = resolveRoleRouting(globalRecips, {
    mode: "append",
    recipients: ["MAIN@example.com", "friend@example.com"],
  });
  assert.deepEqual(app.effective, ["main@example.com", "backup@example.com", "friend@example.com"]);
  assert.equal(app.tone, "custom");

  const ov = resolveRoleRouting(globalRecips, {
    mode: "override",
    recipients: ["solo1@example.com", "solo2@example.com"],
  });
  assert.deepEqual(ov.effective, ["solo1@example.com", "solo2@example.com"]);
  assert.equal(ov.tone, "custom");

  const muted = resolveRoleRouting(globalRecips, { mode: "mute", recipients: ["ignored@example.com"] });
  assert.deepEqual(muted.effective, []);
  assert.equal(muted.tone, "muted");
});

test("createDraftFromServer and validateAndBuildNotifyPayload preserve saved password and enforce rules", () => {
  const draft = createDraftFromServer({
    enabled: true,
    smtp_host: "smtp.example.test",
    smtp_port: 465,
    use_ssl: true,
    username: "sender@example.test",
    password_set: true,
    cooldown_seconds: 1800,
    recipients: ["global@example.test"],
    role_overrides: {
      [PID_A]: { mode: "override", recipients: ["only-a@example.test", "extra-a@example.test"] },
      [PID_B]: { mode: "mute", recipients: [] },
    },
  });

  assert.equal(draft.password, "");
  assert.equal(draft.password_set, true);
  assert.equal(draft.cooldown_minutes, 30);
  assert.equal(draft.daily_digest_enabled, false);
  assert.equal(draft.daily_digest_time, "21:30");
  assert.equal(draft.body_prefix, DEFAULT_BODY_PREFIX);
  assert.ok(DEFAULT_EVENT_CATALOG.some((ev) => ev.key === "card_depleted"));
  assert.ok(DEFAULT_EVENT_CATALOG.some((ev) => ev.key === "daily_digest"));
  assert.equal(draft.events.card_depleted, true);
  assert.equal(draft.events.daily_digest, true);

  const built = validateAndBuildNotifyPayload(draft, [
    { id: PID_A, name: "角色A" },
    { id: PID_B, name: "角色B" },
    { id: PID_C, name: "角色C" },
  ]);
  assert.equal(built.ok, true);
  assert.equal("password" in built.payload, false);
  assert.equal(built.payload.daily_digest_enabled, false);
  assert.equal(built.payload.daily_digest_time, "21:30");
  assert.deepEqual(built.payload.recipients, ["global@example.test"]);
  assert.deepEqual(built.payload.role_overrides, {
    [PID_A]: { mode: "override", recipients: ["only-a@example.test", "extra-a@example.test"] },
    [PID_B]: { mode: "mute", recipients: [] },
  });

  // Invalid daily digest time fails cleanly
  draft.daily_digest_enabled = true;
  draft.daily_digest_time = "25:99";
  const badTime = validateAndBuildNotifyPayload(draft, [{ id: PID_A, name: "角色A" }]);
  assert.equal(badTime.ok, false);
  assert.match(badTime.error, /HH:MM/);

  draft.daily_digest_time = "21:30";
  // Empty override fails validation with helpful message
  draft.role_overrides[PID_C] = { mode: "override", recipients: [] };
  const bad = validateAndBuildNotifyPayload(draft, [{ id: PID_C, name: "角色C" }]);
  assert.equal(bad.ok, false);
  assert.match(bad.error, /角色C/);

  // Daily digest requires at least one global recipient when enabled
  delete draft.role_overrides[PID_C];
  draft.recipients = [];
  const missingGlobalForDigest = validateAndBuildNotifyPayload(draft, [{ id: PID_A, name: "角色A" }]);
  assert.equal(missingGlobalForDigest.ok, false);
  assert.match(missingGlobalForDigest.error, /全局收件邮箱/);

  // Global recipients can be empty when daily_digest_enabled is false and at least one role override has recipients
  draft.daily_digest_enabled = false;
  const roleOnly = validateAndBuildNotifyPayload(draft, [{ id: PID_A, name: "角色A" }]);
  assert.equal(roleOnly.ok, true);
  assert.deepEqual(roleOnly.payload.recipients, []);
});
