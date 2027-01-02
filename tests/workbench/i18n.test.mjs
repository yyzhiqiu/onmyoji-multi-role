import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { LOG_TASK_ZH, enumLabel, tr } from "../../workbench/js/core/i18n.js";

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

  it("translates Dokan master modes, best_demon_* fields, common task enums, and synthesis_preference", () => {
    assert.equal(enumLabel({}, "attack_dokan_master", "ATTACK_ZERO_ZERO"), "不打馆主（两场均跳过）");
    assert.equal(enumLabel({}, "attack_dokan_master", "ATTACK_ONE_ONE"), "两场各打馆主1次");
    assert.equal(enumLabel({}, "attack_dokan_master", "ATTACK_TWO_TWO"), "第1场打满馆主（不打第2场）");

    assert.equal(tr({}, "best_demon_kiryou_utahime_select"), "极·鬼灵歌姬");
    assert.equal(tr({}, "best_demon_tsuchigumo_select"), "极·土蜘蛛");
    assert.equal(tr({}, "best_demon_shinkirou"), "极·蜃气楼");
    assert.equal(tr({}, "best_demon_soul_config"), "极逢魔御魂切换");
    assert.equal(tr({}, "best_demon_battle_config"), "极逢魔战内预设");

    assert.equal(enumLabel({}, "raid_mode", "retreat_four_attack_nine"), "退四打九");
    assert.equal(enumLabel({}, "raid_mode", "attack_all"), "全部进攻");
    assert.equal(enumLabel({}, "attack_number", "nine"), "打满九个");
    assert.equal(enumLabel({}, "user_status", "leader"), "队长");
    assert.equal(enumLabel({}, "user_status", "member"), "队员");
    assert.equal(enumLabel({}, "user_status", "alone"), "单刷");
    assert.equal(tr({}, "left_1"), "左一");
    assert.equal(tr({}, "left_6"), "左六");
    assert.equal(enumLabel({}, "when_network_abnormal", "wait_10s"), "等待 10 秒");
    assert.equal(enumLabel({}, "when_network_abnormal", "restart"), "重启游戏");

    assert.equal(enumLabel({}, "synthesis_preference", "taiko"), "太鼓");
    assert.equal(enumLabel({}, "synthesis_preference", "fish"), "斗鱼");
    // Scoped synthesis_preference must not overwrite utilize_rule fish label
    assert.equal(enumLabel({}, "utilize_rule", "fish"), "仅限斗鱼（5~6★）");
  });
});
