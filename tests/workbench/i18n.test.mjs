import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { LOG_TASK_ZH, tr } from "../../workbench/js/core/i18n.js";

describe("core/i18n unified fallback", () => {
  it("translates all core OAS task names even when server dict is empty", () => {
    const emptyDict = {};
    assert.equal(tr(emptyDict, "DemonEncounter", "DemonEncounter"), "逢魔之时");
    assert.equal(tr(emptyDict, "KekkaiUtilize", "KekkaiUtilize"), "结界蹭卡");
    assert.equal(tr(emptyDict, "KekkaiActivation", "KekkaiActivation"), "结界挂卡");
    assert.equal(tr(emptyDict, "AreaBoss", "AreaBoss"), "地域鬼王");
    assert.equal(tr(emptyDict, "Hunt", "Hunt"), "狩猎战");
    assert.equal(tr(emptyDict, "RichMan", "RichMan"), "每周商店");
    assert.equal(tr(emptyDict, "WeeklyTrifles", "WeeklyTrifles"), "每周白嫖与摸鱼");
    assert.equal(tr(emptyDict, "ExperienceYoukai", "ExperienceYoukai"), "经验妖怪");
    assert.equal(tr(emptyDict, "Tako", "Tako"), "石距");
  });

  it("translates menu categories and common config groups when server dict is empty", () => {
    assert.equal(tr({}, "Daily Task", "Daily Task"), "日常任务");
    assert.equal(tr({}, "Guild", "Guild"), "阴阳寮");
    assert.equal(tr({}, "activation_config", "activation_config"), "挂卡设置");
    assert.equal(tr({}, "scheduler", "scheduler"), "调度计划");
    assert.equal(tr({}, "welfare_dokan_config", "welfare_dokan_config"), "鑫鑫子福利寮道馆");
    assert.equal(tr({}, "patrol_weekdays", "patrol_weekdays"), "每周运行星期");
    assert.equal(tr({}, "patrol_start_time", "patrol_start_time"), "提前进场准备时间");
    assert.equal(tr({}, "refresh_start_time", "refresh_start_time"), "准时开刷时间");
    assert.equal(tr({}, "Dokan_R1_Reward", "Dokan_R1_Reward"), "道馆1场收益");
    assert.equal(tr({}, "Dokan_R2_Rank", "Dokan_R2_Rank"), "道馆2场排名");
  });

  it("prefers server dict when present and falls back cleanly for unknown keys", () => {
    assert.equal(tr({ DemonEncounter: "自定义逢魔" }, "DemonEncounter", "DemonEncounter"), "自定义逢魔");
    assert.equal(tr({}, "UnknownCustomKey", "自定义回退"), "自定义回退");
    assert.ok(LOG_TASK_ZH.KekkaiUtilize);
  });
});
