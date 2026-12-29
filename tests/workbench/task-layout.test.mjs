import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
  CORE_TASKS,
  getTaskSubtitle,
  organizeTaskGroups,
  partitionCatalogAllView,
  partitionGroupFields,
} from "../../workbench/js/core/task-layout.js";

describe("core/task-layout", () => {
  it("provides concise Chinese subtitles for key consolidated tasks", () => {
    assert.match(getTaskSubtitle("RichMan"), /魅力.*千物.*功勋.*神龛/);
    assert.match(getTaskSubtitle("WeeklyTrifles"), /摸鱼/);
    assert.match(getTaskSubtitle("KekkaiUtilize"), /礼包屋免费每日礼包/);
    assert.match(getTaskSubtitle("Dokan"), /鑫鑫子福利寮道馆/);
    assert.equal(getTaskSubtitle("UnknownTask"), "");
  });

  it("sorts RichMan toggleable shop cards with enabled-first curated order and preserves order on toggle", () => {
    const data = {
      scheduler: [{ name: "enable", type: "boolean", value: true }],
      special_room: [
        { name: "enable", type: "boolean", value: true },
        { name: "totem_pass", type: "boolean", value: true },
      ],
      scales: [
        { name: "enable", type: "boolean", value: false },
        { name: "orochi_scales", type: "integer", value: 40 },
      ],
      guild_store: [
        { name: "enable", type: "boolean", value: true },
        { name: "random_six_star_soul", type: "boolean", value: true },
        { name: "white_daruma", type: "boolean", value: true },
        { name: "sakura_cake", type: "integer", value: 0 },
      ],
      charisma: [
        { name: "enable", type: "boolean", value: false },
        { name: "gift_seimei_fan", type: "boolean", value: false },
      ],
    };

    const initial = organizeTaskGroups("RichMan", data);
    assert.deepEqual(
      initial.map((g) => g.group),
      ["guild_store", "special_room", "charisma", "scales"],
    );
    assert.equal(initial[0].toggleable, true);
    assert.equal(initial[0].enabled, true);
    assert.equal(initial[0].activeCount, 2);
    assert.equal(initial[0].primaryFields.some((f) => f.name === "enable"), false);
    assert.equal(initial[2].enabled, false);

    // Turning charisma ON with preserveOrder must NOT jump cards around
    data.charisma[0].value = true;
    const stable = organizeTaskGroups("RichMan", data, {
      preserveOrder: initial.map((g) => g.group),
    });
    assert.deepEqual(
      stable.map((g) => g.group),
      ["guild_store", "special_room", "charisma", "scales"],
    );
    assert.equal(stable[2].enabled, true);
  });

  it("folds KekkaiUtilize harvest details cleanly while leaving non-folded groups untouched", () => {
    const dtFields = [
      { name: "store_sign", type: "boolean", value: true },
      { name: "buy_sushi_count", type: "integer", value: -1 },
      { name: "one_summon", type: "boolean", value: false },
    ];
    const dtPart = partitionGroupFields("DailyTrifles", "trifles_config", dtFields);
    assert.deepEqual(
      dtPart.primaryFields.map((f) => f.name),
      ["store_sign", "buy_sushi_count", "one_summon"],
    );
    assert.deepEqual(dtPart.foldedFields, []);
    assert.equal(dtPart.foldedActiveCount, 0);

    const kuFields = [
      { name: "utilize_rule", type: "enum", value: "default" },
      { name: "utilize_enable", type: "boolean", value: true },
      { name: "gift_room_daily_free", type: "boolean", value: true },
      { name: "box_ap_enable", type: "boolean", value: true },
      { name: "guild_ap_enable", type: "boolean", value: true },
    ];
    const kuPart = partitionGroupFields("KekkaiUtilize", "utilize_config", kuFields);
    assert.deepEqual(
      kuPart.primaryFields.map((f) => f.name),
      ["utilize_enable", "gift_room_daily_free", "utilize_rule"],
    );
    assert.deepEqual(
      kuPart.foldedFields.map((f) => f.name),
      ["guild_ap_enable", "box_ap_enable"],
    );
    assert.equal(kuPart.foldedActiveCount, 2);
  });

  it("streamlines the catalog all-view into universal reliable core recommendations and collapsed categories", () => {
    const menu = {
      "Daily Task": ["DailyTrifles", "AreaBoss", "GoldYoukai", "SoulsTidy"],
      Guild: ["KekkaiUtilize", "KekkaiActivation", "RealmRaid", "Hunt"],
      "Weekly Task": ["RichMan", "WeeklyTrifles", "Duel"],
    };
    const tasks = {
      KekkaiUtilize: { has_scheduler: true, enable: true },
      AreaBoss: { has_scheduler: true, enable: true },
      RichMan: { has_scheduler: true, enable: false },
      WeeklyTrifles: { has_scheduler: true, enable: false },
      DailyTrifles: { has_scheduler: true, enable: false },
      KekkaiActivation: { has_scheduler: true, enable: false },
      RealmRaid: { has_scheduler: true, enable: false },
      Hunt: { has_scheduler: true, enable: false },
      GoldYoukai: { has_scheduler: true, enable: false },
      SoulsTidy: { has_scheduler: true, enable: false },
      Duel: { has_scheduler: true, enable: false },
    };

    const res = partitionCatalogAllView(menu, tasks);
    // Only universal rock-solid tasks (not RealmRaid, DailyTrifles, Duel) appear in coreQuick
    assert.deepEqual(res.coreQuick, [
      "KekkaiActivation",
      "RichMan",
      "WeeklyTrifles",
      "Hunt",
    ]);
    assert.equal(res.moreCount, 5);
    assert.deepEqual(
      res.moreCategories.map((c) => c.cat),
      ["Daily Task", "Guild", "Weekly Task"],
    );
    assert.deepEqual(CORE_TASKS, [
      "KekkaiUtilize",
      "KekkaiActivation",
      "RichMan",
      "WeeklyTrifles",
      "AreaBoss",
      "DemonEncounter",
      "Delegation",
      "Hunt",
    ]);
  });
});
