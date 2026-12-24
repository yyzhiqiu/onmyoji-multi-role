import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  getActivationFieldVisibility,
  isActivationArgVisible,
  resolveCardTypeFromArgs,
} from "../../workbench/js/core/kekkai-rules.js";

describe("core/kekkai-rules", () => {
  it("computes visibility for all card_type modes", () => {
    assert.deepEqual(getActivationFieldVisibility("太鼓"), { showTaiko: true, showFish: false });
    assert.deepEqual(getActivationFieldVisibility("斗鱼"), { showTaiko: false, showFish: true });
    assert.deepEqual(getActivationFieldVisibility("taiko_then_fish"), {
      showTaiko: true,
      showFish: true,
    });
    assert.deepEqual(getActivationFieldVisibility("fish_then_taiko"), {
      showTaiko: true,
      showFish: true,
    });
    assert.deepEqual(getActivationFieldVisibility(""), { showTaiko: true, showFish: true });
  });

  it("checks per-argument visibility cleanly", () => {
    assert.equal(isActivationArgVisible("太鼓", "taiko_star_rule"), true);
    assert.equal(isActivationArgVisible("太鼓", "taiko_order"), true);
    assert.equal(isActivationArgVisible("太鼓", "fish_star_rule"), false);
    assert.equal(isActivationArgVisible("太鼓", "fish_order"), false);

    assert.equal(isActivationArgVisible("斗鱼", "taiko_star_rule"), false);
    assert.equal(isActivationArgVisible("斗鱼", "taiko_order"), false);
    assert.equal(isActivationArgVisible("斗鱼", "fish_star_rule"), true);
    assert.equal(isActivationArgVisible("斗鱼", "fish_order"), true);

    assert.equal(isActivationArgVisible("斗鱼", "card_type"), true);
  });

  it("resolves card_type from taskArgs payload", () => {
    assert.equal(
      resolveCardTypeFromArgs({
        activation_config: [
          { name: "other", value: 1 },
          { name: "card_type", value: "taiko_then_fish" },
        ],
      }),
      "taiko_then_fish",
    );
    assert.equal(resolveCardTypeFromArgs(null), "");
    assert.equal(resolveCardTypeFromArgs({}), "");
  });
});
