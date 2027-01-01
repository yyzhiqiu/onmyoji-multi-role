# This Python file uses the following encoding: utf-8
# @brief    Ryou Dokan Toppa (阴阳竂道馆突破功能)
# @author   jackyhwei
# @note     draft version without full test
# github    https://github.com/roarhill/oas
import random
import re
import time
from datetime import datetime, timedelta
from time import sleep

import cv2
import numpy as np
from cached_property import cached_property

from module.atom.click import RuleClick
from module.atom.gif import RuleGif
from module.atom.image import RuleImage
from module.atom.image_grid import ImageGrid
from module.atom.ocr import RuleOcr
from module.base.timer import Timer
from module.exception import TaskEnd
from module.logger import logger
from module.role_clock import now_naive_shanghai
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.Component.config_base import Time
from tasks.Dokan.config import Dokan
from tasks.Dokan.dokan_scene import DokanScene, DokanSceneDetector
from tasks.Dokan.ex_green_mark import ExtendGreenMark
from tasks.Dokan.utils import detect_safe_area2
from tasks.Dokan.welfare_logic import (
    DokanDetailInfo,
    WelfareCandidate,
    build_dokan_record_entry,
    classify_dokan_notice,
    collect_same_role_tasks_to_defer_after_force_close,
    compute_welfare_patrol_next_run,
    compute_welfare_wave_wait,
    find_create_dokan_anchor,
    find_defense_people_anchor,
    find_unfinished_battle_confirm_point,
    find_vote_button_ocr_center,
    format_force_close_timing_note,
    format_next_patrol_day_label,
    format_patrol_weekdays_cn,
    format_weekday_cn,
    has_my_vote_registered,
    has_opened_daruma_basket_colors,
    is_create_dokan_button_active,
    is_dokan_daruma_basket_screen,
    is_dokan_vote_box_active,
    is_finding_dokan_map_by_ocr,
    is_master_phase_text,
    is_own_dokan_info_panel_by_ocr,
    is_strict_xin_welfare_dokan,
    is_unfinished_battle_prompt,
    is_vote_already_cast_text,
    match_right_panel_card,
    parse_cooldown_seconds,
    parse_card_crop_tokens,
    parse_detail_card,
    parse_dokan_settlement_summary,
    parse_dokan_vote_tallies,
    parse_guild_funds_wan,
    parse_hm,
    parse_patrol_weekdays,
    parse_remain_attack_count,
    parse_right_panel_bounty_cards,
    prune_dokan_record_files,
    rank_welfare_candidates,
    should_vote_battle_again,
    tokens_from_ocr_words,
    viewport_signature,
)
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_shikigami_records, page_guild, page_shirin, page_main, random_click
from tasks.Hyakkiyakou.utils.fast_device import FastDevice


class ScriptTask(ExtendGreenMark, GameUi, SwitchSoul, DokanSceneDetector):
    medal_grid: ImageGrid = None
    attack_priority_selected: bool = False
    team_switched: bool = False
    green_mark_done: bool = False
    switch_soul_done: bool = False

    @cached_property
    def _attack_priorities(self) -> list:
        return [self.I_RYOU_DOKAN_ATTACK_PRIORITY_0,
                self.I_RYOU_DOKAN_ATTACK_PRIORITY_1,
                self.I_RYOU_DOKAN_ATTACK_PRIORITY_2,
                self.I_RYOU_DOKAN_ATTACK_PRIORITY_3,
                self.I_RYOU_DOKAN_ATTACK_PRIORITY_4]

    def run(self):
        """ 道馆主函数

        :return:
        """
        cfg: Dokan = self.config.dokan

        # 鑫鑫子福利寮道馆模式：严格校验福利寮，只打成员不打馆主，永不随机乱开
        wcfg = getattr(cfg, 'welfare_dokan_config', None)
        if wcfg is not None and getattr(wcfg, 'enable', False):
            self._run_welfare_dokan(cfg)
            return

        # 攻击优先顺序
        attack_priority: int = cfg.dokan_config.dokan_attack_priority

        # 周几检测
        if cfg.dokan_config.monday_to_thursday:
            if datetime.now().weekday() >= 4:
                logger.warning("weekend, exit")
                self.next_run(True)
                return

        # # 自动换御魂
        # if cfg.switch_soul_config.enable:
        #     self.ui_get_current_page()
        #     self.ui_goto(page_shikigami_records)
        #     self.run_switch_soul(cfg.switch_soul_config.switch_group_team)
        # if cfg.switch_soul_config.enable_switch_by_name:
        #     self.ui_get_current_page()
        #     self.ui_goto(page_shikigami_records)
        #     self.run_switch_soul_by_name(cfg.switch_soul_config.group_name, cfg.switch_soul_config.team_name)

        # 初始化相关动态参数,从配置文件读取相关记录,如果没有当天的记录则设置为默认值
        cfg.attack_count_config.init_attack_count(callback=self.config.save)

        # 道馆是否已开启
        is_dokan_activated = True

        # 进入道馆相关场景
        in_dokan, current_scene = self.get_current_scene(True)
        # 检测不在道馆场景时间
        out_dokan_timer = Timer(60)
        if not in_dokan:
            out_dokan_timer.start()
            self.goto_dokan_scene()
            in_dokan, current_scene = self.get_current_scene(True)

        # 进入道馆寻找界面后，在主循环前仅尝试一次开启道馆
        if (in_dokan and
                current_scene == DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN and
                cfg.dokan_config.try_start_dokan):
            count = self.update_remain_attack_count()
            if count > 0:
                self.creat_dokan()

        # 是否已击败馆主第一阵容
        first_master_killed = False
        # 开始道馆流程
        while is_dokan_activated:
            self.screenshot()

            # 检测当前界面的场景（时间关系，暂时没有做庭院、町中等主界面的场景检测, 应考虑在GameUI.game_ui.ui_get_current_page()里实现）
            in_dokan, current_scene = self.get_current_scene(True)
            logger.info(f"in_dokan={in_dokan}, current_scene={current_scene}")

            # 检测到不在道馆场景, 则等待2秒再继续循环
            if not in_dokan:
                if not out_dokan_timer.started():
                    out_dokan_timer.start()
                if out_dokan_timer.reached():
                    logger.warning("long hours away from dokan,exit")
                    break
                logger.info("out of dokan scene,wait for 2 seconds")
                sleep(2)
                continue
            out_dokan_timer.clear()

            # 战斗结束
            if (current_scene == DokanScene.RYOU_DOKAN_SCENE_BATTLE_OVER or
                    current_scene == DokanScene.RYOU_DOKAN_SCENE_WIN):
                # 随便点击个地方退出奖励界面
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=2)
                sleep(2)
                continue
            # 道馆结束弹窗 突破排名
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_TOPPA_RANK:
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=2)
                continue

            # 场景状态：寻找合适道馆中
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:

                # 更新可挑战次数 可挑战次数为<=0,当作道馆成功完成
                count = self.update_remain_attack_count()
                if count <= 0:
                    is_dokan_activated = True
                    break

                # 如果没有权限，道馆还未开启
                try_start_dokan = self.config.dokan.dokan_config.try_start_dokan
                if not try_start_dokan:
                    is_dokan_activated = False
                    break
                # 寻找合适道馆,找不到直接退出
                if not self.find_dokan(self.config.dokan.dokan_config.find_dokan_score):
                    is_dokan_activated = False
                    break
                # 寻找到道馆后等一会页面刷新
                self.wait_until_appear(self.I_RYOU_DOKAN_CENTER_TOP, True, 5)
                continue
            # 场景状态：已找到道馆
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_FOUND_DOKAN:
                self.enter_dokan()
                continue
            # 场景状态：道馆集结中
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_GATHERING:
                logger.debug(f"Ryou DOKAN gathering...")
                # 如果还未选择优先攻击，选一下
                if not self.attack_priority_selected:
                    self.dokan_choose_attack_priority(attack_priority=attack_priority)
                    self.attack_priority_selected = True
                    continue
                self.switch_soul_in_dokan()

                self.device.click_record_clear()
                self.device.stuck_record_clear()
                sleep(2)
                continue
            # 场景状态：等待馆主战开始
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_BOSS_WAITING:
                logger.debug(f"Ryou DOKAN boss battle waiting...")
                self.switch_soul_in_dokan()

                self.device.stuck_record_clear()
                if cfg.dokan_config.try_start_dokan and cfg.attack_count_config.attack_dokan_master_count() == 0:
                    # 有权限且当前道馆突破 不再打馆主,直接放弃突破
                    self.abandoned_toppa()
                # 等待馆主战开启
                sleep(2)
                continue
            # 场景状态：在寮境,馆主战进行中,且右下角有挑战
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_MASTER_BATTLING:
                count = cfg.attack_count_config.attack_dokan_master_count()
                logger.info(f"{current_scene} dokan_master_count:{count},first_master_killed:{first_master_killed}")
                if (count - (1 if first_master_killed else 0)) > 0:
                    logger.info("start Master_first")
                    self.click(self.I_RYOU_DOKAN_START_CHALLENGE, interval=2)
                    continue
                # 放弃突破
                if cfg.dokan_config.try_start_dokan:
                    # 有权限且当前道馆突破 不再打馆主,直接放弃突破
                    self.abandoned_toppa()
                continue
            # 场景状态：检查右下角有没有挑战？通常是失败了，并退出来到集结界面，可重新开始点击右下角挑战进入战斗
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_START_CHALLENGE:
                self.switch_soul_in_dokan()
                self.click(self.I_RYOU_DOKAN_START_CHALLENGE, interval=1)
                continue
            # 场景状态：馆主第一阵容 且战斗未开始
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_BATTLE_MASTER_FIRST:
                count = cfg.attack_count_config.attack_dokan_master_count()
                logger.info(f"{current_scene} dokan_master_count:{count}")
                if count <= 0:
                    self.quit_battle()
                # 切换预设阵容
                group, team = cfg.dokan_config.parse_preset_group(cfg.dokan_config.preset_group_2)
                if cfg.dokan_config.switch_preset_enable and group:
                    logger.info(f"Master_First:switch_preset_team{group},{team}")
                    self.switch_preset_team(cfg.dokan_config.switch_preset_enable, group, team)
                    self.wait_until_appear(self.I_PRESET, False, 3)

                battle_success = self.dokan_battle(cfg, count)
                if count == 1 and battle_success:
                    # TEST 只打一次 应该是还在战斗界面 处于未准备界面(RYOU_DOKAN_SCENE_BATTLE_MASTER_SECOND)
                    first_master_killed = True
                    continue
                # 战斗失败的话 需要点击几次,退出战场界面(NOTE 此为猜测,具体情况不确定)
                # count = 0 时,正常不应进入此分支,可直接退出
                # count =2 时,dokan_battle 中 会打第一 第二 阵容,
                #          成功打掉第二阵容,应该有奖励图片,可 尝试退出
                #          攻打过程中失败,可尝试退出
                #          攻打过程中,其他人打完了,可尝试退出
                # 直接尝试退出
                self.quit_battle()
                continue
            # 场景状态：馆主第二阵容,且 战斗未开始
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_BATTLE_MASTER_SECOND:
                logger.warning("Second Master Battle")
                first_master_killed = True
                if cfg.attack_count_config.attack_dokan_master_count() < 2:
                    # 退出战斗界面
                    self.quit_battle()
                    continue
                # 切换预设阵容
                group, team = cfg.dokan_config.parse_preset_group(cfg.dokan_config.preset_group_2)
                if cfg.dokan_config.switch_preset_enable and group:
                    logger.info(f"Master_Second:switch_preset_team{group},{team}")
                    self.switch_preset_team(cfg.dokan_config.switch_preset_enable, group, team)

                self.dokan_battle(cfg)
                self.quit_battle()
                self.green_mark_done = False
                continue
            # 场景状态：进入战斗，待开始
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_IN_FIELD:
                group, team = cfg.dokan_config.parse_preset_group(cfg.dokan_config.preset_group_1)
                if cfg.dokan_config.switch_preset_enable and group:
                    logger.info(f"Normal Battle:switch_preset_team{group},{team}")
                    self.switch_preset_team(cfg.dokan_config.switch_preset_enable, group, team)
                # 战斗
                self.dokan_battle(cfg)
                # 战斗结束,尝试退出战斗界面
                self.quit_battle()
                # 每次战斗结束都重置绿标
                self.green_mark_done = False
                continue
            # 场景状态：如果CD中，开始加油
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_CD:
                self.switch_soul_in_dokan()

                self.device.stuck_record_clear()
                logger.info(f"Fail CD: start cheering={cfg.dokan_config.dokan_auto_cheering_while_cd}..")
                if cfg.dokan_config.dokan_auto_cheering_while_cd:
                    self.start_cheering()
                sleep(2)
                continue
            # 场景状态：战斗中，左上角的加油图标
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_FIGHTING:
                logger.info("Battle undergoing")
                continue
            # 投票 是否放弃突破   放弃/继续
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_ABANDON_VOTE:
                # 一般来说,都是点放弃
                self.click(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
                continue
            # 投票 再战道馆/保留赏金
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_FAILED_VOTE:
                # 每天打一次的直接 选择 保留赏金,
                # 打两次的,第一次选择 再战道馆,第二次没有再战选项则选 保留赏金
                if (cfg.attack_count_config.daily_attack_count == 2
                        and self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)):
                    self.ui_click_until_disappear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)
                elif self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY):
                    logger.info("Dokan challenge failed: vote for keep the awards")
                    self.ui_click_until_disappear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
                continue
            # 场景状态：道馆已经结束
            if current_scene == DokanScene.RYOU_DOKAN_SCENE_FINISHED:
                logger.info("Dokan challenge finished, exit Dokan")
                # 更新配置
                self.update_remain_attack_count()

                break

            logger.info(f"scene Without handler, skipped")

            # 防封，随机移动，随机点击（安全点击），随机时延
            # if not self.anti_detect(True, True, True):
            #     time.sleep(1)

            continue

        # 保持好习惯，一个任务结束了就返回到庭院，方便下一任务的开始
        self.goto_main()

        self.next_run(skip_today=False, is_dokan_activated=is_dokan_activated)
        raise TaskEnd

    def dokan_battle_1(self, cfg: Dokan, count=None):
        """ 道馆战斗
        道馆集结结束后会自动进入战斗，打完一个也会自动进入下一个，因此直接点击右下角的开始

        :return: 战斗成功(True) or 战斗失败(False) or 区域不可用（False）
        @type count: int 战斗次数限制
        """
        battle_config: GeneralBattleConfig = cfg.general_battle_config
        if not count:
            count = 999
        # 正式进攻会设定 2s - 10s 的随机延迟，避免攻击间隔及其相近被检测为脚本。
        if cfg.dokan_config.random_delay:
            self.anti_detect(False, False, True)
            self.device.stuck_record_add("BATTLE_STATUS_S")

        # 上面可能睡了一觉，重新截图
        self.screenshot()
        win = False

        # # 更换队伍
        # if not self.team_switched:
        #     logger.info(f"switch team preset: enable={battle_config.preset_enable},"
        #                 f" preset_group={battle_config.preset_group}, preset_team={battle_config.preset_team}")
        #     self.switch_preset_team(battle_config.preset_enable, battle_config.preset_group, battle_config.preset_team)
        #     self.team_switched = True
        #     # 切完队伍后有时候会卡顿，先睡一觉，防止快速跳到绿标流程，导致未能成功绿标
        #     time.sleep(3)

        # 等待准备按钮的出现
        self.wait_until_appear(self.I_PREPARE_HIGHLIGHT)

        while count >= 0:
            self.screenshot()

            # 击败馆主后出现的 带成功失败的 突破排名 列表
            if self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                logger.info("Dokan challenge success / failed")
                # 只是点击尝试关闭改弹窗
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=2)
                continue

            # 如果出现赢 就点击
            if self.appear(GeneralBattle.I_WIN):
                logger.info("Dokan guards eliminated, boss is on the way")
                win = True
                break

            # 如果出现打败馆主的赢，就点击
            if self.appear(self.I_RYOU_DOKAN_WIN):
                logger.info("We've defeated the boss, and win the final game.")
                win = True
                break

            # 如果出现失败 就点击，返回False。 TODO 不知道挑战馆主失败是不是同一个画面？
            if self.appear(GeneralBattle.I_FALSE):
                logger.info("Battle failed")
                win = False
                break

            # 如果领奖励
            if self.appear(self.I_RYOU_DOKAN_BATTLE_OVER, threshold=0.6):
                logger.info("Battle over")
                win = True
                break

            # 如果领奖励出现金币
            if self.appear(GeneralBattle.I_REWARD_GOLD):
                win = True
                break

            # 如果开启战斗过程随机滑动
            if battle_config.random_click_swipt_enable:
                logger.info("random swipt ...")
                self.random_click_swipt()
                self.device.stuck_record_add('BATTLE_STATUS_S')

            # 打完一个小朋友，自动进入下一个小朋友
            if self.appear(self.I_RYOU_DOKAN_IN_FIELD):
                self.device.click_record_clear()
                self.device.stuck_record_clear()
                if count > 0:
                    logger.info("--------New battle starts---------")
                    # 长延时防止过快点击
                    self.ui_click_until_disappear(self.I_RYOU_DOKAN_IN_FIELD, interval=1.3)
                    self.device.stuck_record_add('BATTLE_STATUS_S')
                    count -= 1
                    # 绿标式神, should we check there's a green marked role?
                    # 原代码: if not self.green_mark_done and self.is_in_battle(False):
                    # 不判断是否在战斗中了,遇到过因为这,没执行绿标的情况
                    if not self.green_mark_done:
                        logger.info(
                            f"green mark: enable={battle_config.green_enable}, green_mark={battle_config.green_mark}")
                        self.ex_green_mark_3_retry(battle_config.green_enable, battle_config.green_mark)
                        self.green_mark_done = True
                        self.device.stuck_record_add('BATTLE_STATUS_S')

                    continue
                if count <= 0:
                    win = True
                    break

            sleep(0.2)
            continue

        logger.info(f"Win: {win}")
        return win

    def dokan_choose_attack_priority(self, attack_priority: int) -> bool:
        """ 选择优先攻击
        : return
        """
        logger.hr('Try to choose attack priority')
        max_try = 5

        if not self.appear_then_click(self.I_RYOU_DOKAN_ATTACK_PRIORITY, interval=2):
            logger.error(f"can not find dokan priority option button, choose attack priority process skipped")
            return False

        logger.info(f"start select attack priority: {attack_priority}, remain try: {max_try}")
        try:
            target_attack = self._attack_priorities[attack_priority]
        except:
            target_attack = self._attack_priorities[0]

        while 1:
            self.screenshot()
            if max_try <= 0:
                logger.warn("give up priority selection!")
                break

            if self.appear_then_click(target_attack, interval=1.8):
                self.attack_priority_selected = True
                logger.info(f"selected attack priority: {attack_priority}")
                break

            max_try -= 1

        return True

    def anti_detect(self, random_move: bool = True, random_click: bool = True, random_delay: bool = True):
        """额外的防封测试

        准备找个号做做爬楼活动的每天300次试试
        """
        result = False
        # 三个行为中，任何一个生效了都返回True, 否则返回False
        if random_move:
            self.random_click_swipt()
            result = True
        if random_click:
            # 0到2秒之间的随机浮点数
            sleep_time = random.uniform(0, 2)
            # 只保留2位小数
            sleep_time = round(sleep_time, 2)
            if not self.config.dokan.dokan_config.anti_detect_click_fixed_random_area:
                # 多搞几个安全点击区域
                num = random.randint(0, 5)
                if num == 0:
                    self.click(click=self.C_DOKAN_RANDOM_CLICK_AREA, interval=sleep_time)
                elif num == 1:
                    self.click(click=self.C_DOKAN_RANDOM_CLICK_AREA2, interval=sleep_time)
                elif num == 2:
                    self.click(click=self.C_DOKAN_RANDOM_CLICK_AREA3, interval=sleep_time)
                elif num == 3:
                    self.click(click=self.C_DOKAN_RANDOM_CLICK_AREA, interval=sleep_time)
                else:
                    self.click(click=self.C_DOKAN_RANDOM_CLICK_AREA2, interval=sleep_time)
            else:
                # 假设安全区域是绿色的
                safe_color_lower = np.array([45, 25, 25])  # HSV颜色空间的绿色下界
                safe_color_upper = np.array([90, 255, 255])  # HSV颜色空间的绿色上界
                pos = detect_safe_area2(self.device.image, safe_color_lower, safe_color_upper, 3, True)
                logger.info(f"random click area: {pos}, delay: {sleep_time}")
                self.click(pos)

            result = True
        if random_delay:
            # 0到2秒之间的随机浮点数
            sleep_time = random.uniform(0, 5)
            # 只保留2位小数
            sleep_time = round(sleep_time, 2)
            time.sleep(sleep_time)
            result = True
        return result

    def goto_main(self):
        """ 保持好习惯，一个任务结束了就返回庭院，方便下一任务的开始或者是出错重启

            任意庭院->道馆的界面返回庭院
        """
        self._goto_main_safe(timeout=45.0)

    def goto_dokan_scene(self):
        in_dokan, _ = self._goto_dokan_scene_safe(timeout=75.0)
        return in_dokan

    def enter_dokan(self):
        """
            如果道馆已经开启,进入寮境
        """
        try_count = 0
        while try_count < 5:
            self.screenshot()
            _, cur_scene = self.get_current_scene()
            if cur_scene != DokanScene.RYOU_DOKAN_SCENE_FOUND_DOKAN:
                return False
            pos = self.O_DOKAN_MAP.ocr_full(self.device.image)
            if pos == (0, 0, 0, 0):
                logger.info(f"failed to find {self.O_DOKAN_MAP.keyword}, try RapidOCR fallback")
                map_tokens = self._ocr_region_tokens(roi=(220, 110, 1040, 560), min_score=0.55, offset_global=True)
                target_tok = next(
                    (t for t in map_tokens if any(k in t.text for k in ('前往', '进入', '万'))),
                    None,
                )
                if target_tok is not None:
                    y_off = 0 if any(k in target_tok.text for k in ('前往', '进入')) else -28
                    self.device.click(
                        x=int(round(target_tok.cx)),
                        y=max(40, int(round(target_tok.cy + y_off))),
                        control_name='道馆_进入已开启道馆',
                    )
            else:
                # 取中间
                x = pos[0] + pos[2] / 2
                # 往上偏移20
                y = pos[1] - 20

                logger.info(f"ocr detect result pos={pos}, try click pos, x={x}, y={y}")
                self.device.click(x=int(round(x)), y=int(round(y)))
            try_count += 1
            time.sleep(1)
        return True

    def find_dokan(self, score=4.6):
        """
        寻找符合条件的道馆进行挑战。
    
        参数:
        score (float): 赏金与人数比值的阈值，默认为4.6。
    
        返回:
        bool: 是否找到了符合条件的道馆并进行挑战。
        """

        #
        is_indokan, cur_scene = self.get_current_scene()
        if not is_indokan:
            return False
        if cur_scene != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
            return True

        # 刷新按钮点击次数
        num_fresh = 0
        # 备份一些重要的ROI区域，以便在循环中恢复
        backup = {'i_point_bounty': self.I_RIGHTPAD_POINT_BOUNTY.roi_back,
                  # 'o_dokan_rightpad_bounty':self.O_DOKAN_RIGHTPAD_BOUNTY.roi,
                  'i_point_people_num': self.I_CENTER_POINT_PEOPLE_NUMBER.roi_back}

        def restore_roi():
            self.I_RIGHTPAD_POINT_BOUNTY.roi_back = backup['i_point_bounty']
            self.I_CENTER_POINT_PEOPLE_NUMBER.roi_back = backup['i_point_people_num']

        def find_challengeable(ignore_score=False):
            """
                查找当前列表状态(一般为4个)中符合条件的道馆,并点击使其显示挑战按钮
            @param ignore_score: 是否忽略道馆系数限制, - True:   那么选择当前列表状态系数最低的那个,点击显示挑战按钮
                                                   - False:  如果存在系数符合条件的,点击并显示挑战按钮
                                                            如果全部不符合条件,不进行任何操作,返回时,不显示挑战按钮
            @type ignore_score: float
            @return:
            @rtype:
            """
            restore_roi()
            self.screenshot()
            bounty_list = self.find_all_element(self.I_RIGHTPAD_POINT_BOUNTY, (0, 0, 0, 50))
            logger.info(f'find elements list:{bounty_list}')
            # 默认最小分数
            min_score = 10
            idx_selected = -1
            for idx, item in enumerate(bounty_list):
                self.device.click_record_clear()
                logger.info(f"------start no.{idx} =={item}-----------")

                # 点击使挑战按钮消失的区域(C_DOKAN_CANCEL_SELECT_DOKAN), 点击可能点击到其他寮,
                # 因此需要在此处多点几次,直到挑战按钮消失,
                # 又因为出现挑战按钮动画时长较长,因此需要耗时
                self.screenshot()
                while self.appear(self.I_CENTER_CHALLENGE):
                    self.click(self.C_DOKAN_CANCEL_SELECT_DOKAN, interval=1.5)
                    self.wait_animate_stable(self.C_DOKAN_CANCEL_SELECT_DOKAN_CHECK_ANIMATE, interval=0.5, timeout=1.5)

                # 获取赏金金额
                self.O_DOKAN_RIGHTPAD_BOUNTY.roi = self.position_offset(item, (0, 0, 100, 0))
                bounty = self.O_DOKAN_RIGHTPAD_BOUNTY.ocr(self.device.image)
                tmp = re.search(r'(\d+)', bounty)
                if not tmp:
                    logger.warning(f"can't find bounty,item = {item},ocr bounty={bounty}")
                    continue
                bounty = float(tmp.group())
                # 扩大搜索区域,防止找不到
                self.I_RIGHTPAD_POINT_BOUNTY.roi_back = self.position_offset(item, (-10, -10, 20, 20))
                # Note: 道馆不可挑战时(被别的寮打了),8秒后跳过
                if not self.ui_click_until_appear_or_timeout(self.I_RIGHTPAD_POINT_BOUNTY, self.I_CENTER_CHALLENGE,
                                                             interval=1.5, timeout=8):
                    logger.info(f"can't find challenge button,idx={idx} item={item}")
                    # 道馆不可挑战,挑战按钮不会弹出 ,直接进行下一个
                    continue
                # 获取防守人数
                self.screenshot()
                if not self.appear(self.I_CENTER_POINT_PEOPLE_NUMBER):
                    logger.warning(f"can't find point people number image, item={item}")
                    continue
                self.O_DOKAN_CENTER_PEOPLE_NUMBER.roi = self.position_offset(
                    self.I_CENTER_POINT_PEOPLE_NUMBER.roi_front,
                    (0, 0, 0, 30))
                p_num = self.O_DOKAN_CENTER_PEOPLE_NUMBER.detect_text(self.device.image)
                tmp = re.search(r"(\d+)", p_num)
                if not tmp:
                    logger.warning(f"can't find people number in ocr result,item={item}, p_num={p_num}")
                    continue
                p_num = float(tmp.group())

                logger.info(f"==================="
                            f"bounty:{bounty},people_num:{p_num},score:{bounty / p_num}"
                            f"===================")

                item_score = bounty / p_num
                if item_score < min_score:
                    min_score = item_score
                    idx_selected = idx
                # 大于系数 或者 系数过小(文字识别错误导致)
                if item_score > score or item_score < 1.5:
                    logger.info("click to making challenge disappear")
                    continue
                if p_num < self.config.dokan.dokan_config.min_people_num:
                    logger.info("people num too small")
                    continue
                if bounty < self.config.dokan.dokan_config.min_bounty:
                    logger.info("bounty too small")
                    continue
                # 馆主不是修习等级的
                if not self.appear(self.I_CENTER_GUANZHU_XIUXI):
                    continue
                logger.info(f"find_dokan: bounty:{bounty},people_num:{p_num},score:{bounty / p_num}")
                return True
            # 在所有列表中都没有符合的,且忽略系数限制,那么就选择最低分数的那个,点击显示挑战按钮
            if ignore_score:
                x, y, w, h = bounty_list[idx_selected]
                while 1:
                    self.screenshot()
                    if self.appear(self.I_CENTER_CHALLENGE):
                        return True
                    self.device.click(x, y)
                    sleep(0.5)
            return False

        while num_fresh < self.config.dokan.dokan_config.find_dokan_refresh_count:
            for i in range(3):
                sleep(3)
                if find_challengeable():
                    logger.info("find challengeable dokan")
                    self.ui_click(self.I_CENTER_CHALLENGE, self.I_CHALLENGE_ENSURE, interval=1)
                    self.ui_click_until_disappear(self.I_CHALLENGE_ENSURE, interval=1)
                    # 更新可挑战次数
                    self.config.dokan.attack_count_config.del_attack_count(1, self.config.save)
                    # 恢复初始位置信息,防止下次使用出错
                    restore_roi()
                    return True
                # 滑动道馆列表
                self.swipe(self.S_DOKAN_LIST_UP)

            # 恢复初始位置信息,防止下次使用出错
            restore_roi()
            logger.info("=========refresh dokan list=========")
            self.ui_click(self.C_DOKAN_REFRESH, self.I_REFRESH_ENSURE, interval=1)
            self.ui_click_until_disappear(self.I_REFRESH_ENSURE, interval=1)

            logger.info("Refresh Done")
            num_fresh += 1

        # 刷新次数用完,仍未找到符合条件的道馆,选择当前列表(约4个)中系数最低的
        if find_challengeable(ignore_score=True):
            logger.warning("can't find challengeable dokan,select random one")
            self.ui_click(self.I_CENTER_CHALLENGE, self.I_CHALLENGE_ENSURE, interval=1)
            self.ui_click_until_disappear(self.I_CHALLENGE_ENSURE, interval=1)
            # 更新可挑战次数
            self.config.dokan.attack_count_config.del_attack_count(1, self.config.save)
            return True
        return False

    def creat_dokan(self):
        # 点击创建道馆（带 25 秒上限，防止灰态按钮无限循环）
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE):
                self.ui_click_until_disappear(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE)
                logger.info("Create Dokan Success")
                break
            if self.appear(self.I_RYOU_DOKAN_CREATE_DOKAN_ENSURE):
                self.ui_click_until_appear_or_timeout(self.I_RYOU_DOKAN_CREATE_DOKAN_ENSURE,
                                                      stop=self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE, interval=2, timeout=10)
                continue
            if self.ui_click_until_appear_or_timeout(self.I_RYOU_DOKAN_CREATE_DOKAN,
                                                     self.I_RYOU_DOKAN_CREATE_DOKAN_ENSURE, 2, 10):
                continue
            break

    def find_all_element(self, item, offset: tuple) -> list[tuple[int, int, int, int]]:
        """
        NOTE: 仅适配查找道馆列表
       在当前对象中查找所有匹配的项目，并返回它们的信息列表。

       此函数的目的是通过循环搜索和匹配给定的项目，并将匹配的项目信息存储到一个列表中。
       如果项目出现，则将其添加到列表中，并根据预定义的规则调整项目的位置。

       参数:
       - item: 需要查找的项目。
       - offset: 如果当前区域查找不到,扩大查找区域的大小

       返回值:
       返回一个包含所有匹配项目信息的列表。
       """
        res_list = []
        while 1:
            if (item.roi_back[0] + item.roi_back[2] > (1280 + offset[2])) or (
                    item.roi_back[1] + item.roi_back[3] > (720 + offset[3])):
                break
            if self.appear(item):
                res_list.append(item.roi_front.copy())
                # 刷新搜索区域,使用上个搜索结果的Y坐标作为起始点的Y坐标,搜索结果的高度作为起始搜索高度
                item.roi_back = self.position_offset(item.roi_back, (
                    0, item.roi_front[1] + item.roi_front[3] - item.roi_back[1], 0,
                    item.roi_front[3] - item.roi_back[3]),
                                                     )
            item.roi_back = self.position_offset(item.roi_back, offset)
        return res_list

    def start_cheering(self):
        cd_text = self.O_DOKEN_FAIL_CD.detect_text(self.device.image)
        match = re.search(r'\d+', cd_text)
        remain_seconds = int(match.group()) if match else None
        if not remain_seconds:
            logger.info(f'No remain seconds, exit cheering, cd_text[{cd_text}]')
            return
        cheering_timer = Timer(remain_seconds).start()
        logger.info(f"start cheering, remain seconds:{remain_seconds}s")
        while not cheering_timer.reached():
            self.screenshot()
            # 出现观战标志点击观战
            if self.appear_then_click(self.I_RYOU_DOKAN_CD, interval=2.5):
                sleep(1)  # 等待一下寮排名展示动画
                continue
            # 寻找前往按钮并点击
            if self.list_appear_click(self.L_GOTO_CHEERING, interval=3, max_swipe=3):
                break
            # 没有找到前往(全军覆没or没人上)则随机点击其他位置关闭弹窗
            self.click(random_click(), interval=5)
        logger.info('Enter battle to cheer')
        cheer_cnt = 0
        self.device.stuck_record_add('PAUSE')
        while not cheering_timer.reached():
            self.screenshot()
            # 道馆成员战斗成功或失败或馆主战结束出现排名, 交给上层处理
            if self.appear(self.I_RYOU_DOKAN_WIN, interval=1) or self.appear(self.I_FALSE) or self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                self.click(random_click(), interval=1)
                logger.info(f'Cheer finish, count[{cheer_cnt}]')
                self.device.stuck_record_clear()
                return
            # 灰色助威
            if self.is_in_battle(False) and self.appear(self.I_RYOU_DOKAN_CHEERING_GRAY, interval=1):
                continue
            # 亮色助威
            if self.is_in_battle(False) and self.appear_then_click(self.I_RYOU_DOKAN_CHEERING, interval=1.5):
                cheer_cnt += 1
                logger.attr(cheer_cnt, f'cheer, count time[{cheering_timer.current():.1f}s]')
                self.device.stuck_record_clear()
                self.device.click_record_clear()
                self.device.stuck_record_add('PAUSE')
                continue
            sleep(random.uniform(0.8, 1.6))
        # 助威时间到了且道馆还未结束, 则退出观战交给上层重新挑战
        self.exit_battle()
        self.device.stuck_record_clear()
        return

    def update_remain_attack_count(self) -> int:
        """
        根据道馆地图界面 或 打完道馆后 的寮境界面,更新配置信息
        @return:
        @rtype:
        """
        self.screenshot()
        count = -1
        if self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ZERO) or self.appear(
                self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_DONE):
            logger.info("I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ZERO/DONE found")
            count = 0
        elif self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ONE):
            logger.info("I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ONE found")
            count = 1
        elif self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_TWO):
            logger.info("I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_TWO found")
            count = 2
        else:
            logger.info("dont find REMAIN_ATTACK_COUNT PIC")
            count = -1
        self.config.dokan.attack_count_config.set_attack_count(count, self.config.save)
        return count

    def quit_battle(self):
        """退出道馆战斗界面（带超时上限）"""
        self._quit_battle_safe(timeout=30.0)

    def abandoned_toppa(self):
        if self.appear(self.I_DOKAN_ABANDONED_TOPPA):
            self.ui_click(self.I_DOKAN_ABANDONED_TOPPA, stop=self.I_DOKAN_ABANDONED_TOPPA_ENSURE)
            # 点击确认按钮后,会出现突破排名弹窗,需要点击空白区域关闭
            self.ui_click(self.I_DOKAN_ABANDONED_TOPPA_ENSURE, stop=self.I_RYOU_DOKAN_TOPPA_RANK)
            self.click_until_smt_disappear(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, stop=self.I_DOKAN_ABANDONED_TOPPA_TITLE,
                                           interval=2)

        # 动画延时
        self.wait_until_appear(self.I_DOKAN_ABANDONED_TOPPA_TITLE, True, 5)

        # 投票放弃突破,一般来说,都主动放弃突破了,基本上点放弃没有错(虽然项目中做了继续的按钮图)
        if self.appear(self.I_DOKAN_ABANDONED_TOPPA_TITLE):
            if self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED):
                self.ui_click_until_disappear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)

        #
        # 再战道馆
        else:
            # 保留赏金
            if self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY):
                self.ui_click_until_disappear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)

    def switch_soul_in_dokan(self):
        if self.switch_soul_done:
            return
        logger.info("start switch soul...")
        self.ui_click_until_disappear(self.I_RYOU_DOKAN_SHIKIGAMI, interval=2)

        if self.config.dokan.switch_soul_config.enable:
            self.run_switch_soul(self.config.dokan.switch_soul_config.switch_group_team)
        if self.config.dokan.switch_soul_config.enable_switch_by_name:
            self.run_switch_soul_by_name(self.config.dokan.switch_soul_config.group_name,
                                         self.config.dokan.switch_soul_config.team_name)

        self.switch_soul_done = True
        # back to dokan
        from tasks.GameUi.assets import GameUiAssets as gua
        self.ui_click_until_disappear(gua.I_BACK_Y, interval=2)

    def next_run(self, skip_today=False, is_dokan_activated=False):
        """
            设置下次运行时间
            该函数假定道馆时间设置为:每天固定时间尝试开启(例如:19:00),成功后设置为明天固定时间(例如19:00)
                                失败则在短时间(例如:2分钟)内再次尝试开启道馆任务
            此假定应该符合绝大多数人需求,如果存在其他需求,,,help yourself

        @param skip_today: 是否跳过今天,True->当作当天的道馆已成功打掉,False->无效
                            为了跳过周五->周天
        @type skip_today: bool
        @param is_dokan_activated:
        @type is_dokan_activated: bool
        @return:
        @rtype:
        """
        if skip_today:
            self.set_next_run(task="Dokan", finish=False, success=True, server=True)
            return
        # 道馆没有开启
        now = datetime.now()
        ser_time: Time = self.config.dokan.scheduler.server_update
        ser_time = datetime.combine(now.date(), ser_time)
        if not is_dokan_activated:
            # 在服务器时间之前,设置为服务器时间
            if now < ser_time:
                self.set_next_run(task="Dokan", target=now.replace(hour=ser_time.hour, minute=ser_time.minute))
                return
            # 在服务器时间之后,如超过两小时,则直接当作成功;未超过则当作失败
            if now - ser_time > timedelta(hours=2):
                self.set_next_run(task="Dokan", finish=False, success=True, server=True)
                return
            # 时间在道馆开启时间附近，3分钟后执行

            self.set_next_run(task="Dokan", target=now + self.config.dokan.scheduler.failure_interval)
        # 道馆已开启
        if is_dokan_activated:
            # 如果打两次,当前是第一次,设置为3分钟后运行
            #   # 本来以为server为False(finish=True,success=False,server=False)就不会变成明天，谁知道还是变成明天
            #   # 逻辑太复杂,不如直接target，简单点
            if self.config.dokan.attack_count_config.remain_attack_count == 1 and self.config.dokan.attack_count_config.daily_attack_count == 2:
                self.set_next_run(task="Dokan", target=now + self.config.dokan.scheduler.failure_interval, server=False)
                return
            # 其余情况当作成功
            self.set_next_run(task="Dokan", finish=False, success=True, server=True)

    def position_offset(self, src, offset: tuple):
        return (src[0] + offset[0], src[1] + offset[1]
                , src[2] + offset[2], src[3] + offset[3])

    def click_until_smt_disappear(self, click, stop, interval: float = 1, timeout: float = 25.0):
        if stop is None and (isinstance(click, RuleImage) or isinstance(click, RuleGif)):
            stop = click
        deadline = time.monotonic() + max(1.0, float(timeout))
        while time.monotonic() < deadline:
            self.screenshot()
            if not self.appear(stop):
                break
            if isinstance(click, RuleImage) or isinstance(click, RuleGif):
                self.appear_then_click(click, interval=interval)
                continue
            if isinstance(click, RuleClick):
                self.click(click, interval)
                continue
            if isinstance(click, RuleOcr):
                self.click(click)
                continue

    # =========================================================================
    # 鑫鑫子福利寮道馆模式（严格四面具全0 + 防守成功0次 + 「鑫」寮徽 + 只打成员不打馆主）
    # =========================================================================

    def _ocr_region_tokens(
        self,
        roi: tuple[int, int, int, int] | None = None,
        *,
        scale: float = 1.0,
        min_score: float = 0.45,
        offset_global: bool = False,
    ):
        """Run RapidOCR on the current screenshot or a clamped ROI."""
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import clamp_roi, prepare_bgr_crop

        img = getattr(self.device, 'image', None)
        if img is None:
            return []
        ox, oy = 0.0, 0.0
        if roi is not None:
            clamped = clamp_roi(getattr(img, 'shape', None), *roi)
            if clamped is None:
                return []
            if offset_global:
                ox, oy = float(clamped[0]), float(clamped[1])
            bgr = prepare_bgr_crop(img, roi=clamped, color='rgb')
        else:
            bgr = prepare_bgr_crop(img, color='rgb')
        if bgr is None:
            return []
        if scale and abs(float(scale) - 1.0) > 1e-3:
            bgr = cv2.resize(bgr, None, fx=float(scale), fy=float(scale), interpolation=cv2.INTER_CUBIC)
        words = get_ocr_model().detect_and_ocr(bgr) or []
        if offset_global and scale and abs(float(scale) - 1.0) > 1e-3:
            inv = 1.0 / float(scale)
            raw = tokens_from_ocr_words(words, min_score=min_score)
            from module.ocr.vision_ocr import OcrToken
            return [
                OcrToken(
                    text=t.text,
                    score=t.score,
                    cx=t.cx * inv + ox,
                    cy=t.cy * inv + oy,
                    left=t.left * inv + ox,
                    top=t.top * inv + oy,
                    right=t.right * inv + ox,
                    bottom=t.bottom * inv + oy,
                )
                for t in raw
            ]
        return tokens_from_ocr_words(words, min_score=min_score, offset=(ox, oy))

    def _click_ocr_keyword(
        self,
        keywords: tuple[str, ...],
        *,
        roi: tuple[int, int, int, int] | None = None,
        min_score: float = 0.60,
        control_name: str = 'OCR_CLICK',
    ) -> bool:
        tokens = self._ocr_region_tokens(roi=roi, min_score=min_score, offset_global=True)
        for kw in keywords:
            for tok in tokens:
                if kw in tok.text:
                    self.device.click(x=int(round(tok.cx)), y=int(round(tok.cy)), control_name=control_name)
                    return True
        return False

    def _read_welfare_remain_attack_count(self, full_tokens=None) -> int | None:
        """Read remaining daily dokan attack attempts via OCR first, template fallback."""
        img = getattr(self.device, 'image', None)
        img_h = int(img.shape[0]) if img is not None and hasattr(img, 'shape') else 720
        tokens = full_tokens if full_tokens is not None else self._ocr_region_tokens(
            roi=(240, max(0, img_h - 140), 1060, img_h), min_score=0.50, offset_global=True
        )
        ocr_count = parse_remain_attack_count(tokens, img_height=img_h)
        if ocr_count is not None:
            logger.info(f'[WelfareDokan] OCR 今日可挑战机会={ocr_count}')
            return ocr_count
        if self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ZERO) or self.appear(
            self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_DONE
        ):
            return 0
        if self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ONE):
            return 1
        if self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_TWO):
            return 2
        return None

    def _compute_roi_colorfulness(self, roi: tuple[int, int, int, int]) -> tuple[float, float]:
        """Compute ``(mean_sat, colorful_ratio)`` in [0, 1] for an RGB ROI."""
        from module.ocr.vision_ocr import clamp_roi

        img = getattr(self.device, 'image', None)
        if img is None or not hasattr(img, 'shape'):
            return 0.0, 0.0
        clamped = clamp_roi(img.shape, *roi)
        if clamped is None:
            return 0.0, 0.0
        x1, y1, x2, y2 = clamped
        crop = img[y1:y2, x1:x2]
        if crop is None or getattr(crop, 'size', 0) == 0:
            return 0.0, 0.0
        hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
        sat = hsv[:, :, 1].astype(np.float32) / 255.0
        val = hsv[:, :, 2].astype(np.float32) / 255.0
        mean_sat = float(np.mean(sat))
        colorful_ratio = float(np.mean((sat > 0.25) & (val > 0.20)))
        return mean_sat, colorful_ratio

    def _is_create_dokan_active(self, full_tokens=None) -> tuple[bool, tuple[int, int] | None]:
        """Detect whether bottom-left 「建立道馆」 is colored (guild has NOT built a dokan yet).

        Greyed-out icon (already established) has mean_sat ~ 0.10, colorful_ratio ~ 0.006.
        Colored icon (not established) has mean_sat >= 0.30, colorful_ratio >= 0.38.
        """
        img = getattr(self.device, 'image', None)
        if img is None or not hasattr(img, 'shape'):
            return False, None
        img_h = int(img.shape[0])
        tokens = full_tokens if full_tokens is not None else self._ocr_region_tokens(
            roi=(0, max(0, img_h - 150), 640, img_h), min_score=0.50, offset_global=True
        )
        anchor = find_create_dokan_anchor(tokens, img_height=img_h)
        if anchor is not None:
            ax, ay = anchor
            # 48x48 inner circle core directly above 「建立道馆」 label, excluding map corners
            icon_roi = (int(round(ax - 24)), int(round(ay - 72)), int(round(ax + 24)), int(round(ay - 24)))
            click_pt = (int(round(ax)), max(20, int(round(ay - 48))))
        elif self.appear(self.I_RYOU_DOKAN_CREATE_DOKAN):
            rx, ry, rw, rh = self.I_RYOU_DOKAN_CREATE_DOKAN.roi_front
            cx, cy = rx + rw // 2, ry + rh // 2 - 6
            icon_roi = (cx - 24, cy - 24, cx + 24, cy + 24)
            click_pt = (cx, cy)
        else:
            return False, None

        mean_sat, colorful_ratio = self._compute_roi_colorfulness(icon_roi)
        active = is_create_dokan_button_active(mean_sat, colorful_ratio)
        logger.info(
            f'[WelfareDokan] 「建立道馆」按钮状态: active={active} '
            f'(mean_sat={mean_sat:.3f}, colorful_ratio={colorful_ratio:.3f}, pt={click_pt})'
        )
        return active, click_pt

    def _close_own_dokan_info_panel_if_visible(self, center_tokens=None) -> bool:
        """Detect & close the post-creation own-dokan info panel (已建立 / 道馆管理 / 阵容配置).

        In 2026 Onmyoji UI the red (X) close button sits around (1085, 126) on 1280x720,
        slightly left of upstream I_RYOU_DOKAN_DOKAN_INFO_CLOSE roi_back=(1150, 80, 100, 90).
        """
        img = getattr(self.device, 'image', None)
        img_h, img_w = (int(img.shape[0]), int(img.shape[1])) if img is not None and hasattr(img, 'shape') else (720, 1280)
        orig_roi_back = self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE.roi_back
        matched_close = False
        close_pt = (int(round(img_w * 0.848)), int(round(img_h * 0.175)))
        try:
            self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE.roi_back = (980, 60, 280, 130)
            if self.appear(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE):
                matched_close = True
                cx, cy = self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE.front_center()
                close_pt = (int(round(cx)), int(round(cy)))
        finally:
            self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE.roi_back = orig_roi_back

        panel_by_ocr = bool(center_tokens and is_own_dokan_info_panel_by_ocr(center_tokens))
        if not matched_close and not panel_by_ocr:
            return False

        logger.info(f'[WelfareDokan] 检测到本寮「已建立」道馆信息窗，点击关闭 {close_pt}')
        for _ in range(3):
            self.device.click_record_clear()
            self.device.click(x=close_pt[0], y=close_pt[1], control_name='道馆_关闭已建立信息窗')
            sleep(1.0)
            self.screenshot()
            check_toks = self._ocr_region_tokens(roi=(160, 120, 980, 620), min_score=0.50, offset_global=True)
            if not is_own_dokan_info_panel_by_ocr(check_toks):
                break
        return True

    def _ensure_own_dokan_created(
        self,
        full_tokens=None,
        *,
        force_click: bool = False,
        timeout: float = 35.0,
    ) -> tuple[bool, str, bool]:
        """Ensure our guild has established its own dokan before challenging others.

        Returns ``(ready_to_challenge, note, fatal_today)``.
        """
        active, click_pt = self._is_create_dokan_active(full_tokens)
        if not active and not force_click:
            return True, 'already_created', False
        if click_pt is None:
            return False, '未找到「建立道馆」按钮', False

        logger.info('[WelfareDokan] 检测到本寮尚未建立道馆，尝试自动建立道馆...')
        self._dismiss_dokan_detail_popup(timeout=2.5)
        deadline = time.monotonic() + max(10.0, float(timeout))
        confirm_clicks = 0
        last_open_click = 0.0

        while time.monotonic() < deadline:
            self.screenshot()
            if self._close_own_dokan_info_panel_if_visible():
                logger.info('[WelfareDokan] 已成功建立本寮道馆并关闭信息窗')
                return True, 'created_dokan', False

            has_create_ensure = self.appear(self.I_RYOU_DOKAN_CREATE_DOKAN_ENSURE)
            has_exit_ensure = self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE)
            if has_create_ensure or has_exit_ensure:
                if confirm_clicks >= 2:
                    self._capture_dokan_debug_shot('create_dokan_blocked')
                    self._click_ocr_keyword(
                        ('返回', '取消'), roi=(380, 360, 660, 520), control_name='道馆_取消建馆弹窗'
                    )
                    logger.warning('[WelfareDokan] 连续点击「建立」未生效（可能处于被破重建冷却中），稍后重试')
                    return False, '重建道馆暂受阻（可能处于重建冷却中）', False
                btn = self.I_RYOU_DOKAN_CREATE_DOKAN_ENSURE if has_create_ensure else self.I_RYOU_DOKAN_EXIT_ENSURE
                self.device.click_record_clear()
                self.click(btn, interval=1.0)
                confirm_clicks += 1
                deadline = max(deadline, time.monotonic() + 12.0)
                sleep(0.7)
                self.screenshot()
                toast_toks = self._ocr_region_tokens(roi=(200, 120, 1100, 580), min_score=0.50, offset_global=True)
                if self._close_own_dokan_info_panel_if_visible(toast_toks):
                    logger.info('[WelfareDokan] 已成功建立本寮道馆并关闭信息窗')
                    return True, 'created_dokan', False
                t_cat, t_txt = classify_dokan_notice(toast_toks)
                if t_cat == 'cooldown':
                    cd_sec = parse_cooldown_seconds(toast_toks)
                    if cd_sec is not None:
                        self._last_cooldown_seconds = cd_sec
                    self._capture_dokan_debug_shot('create_dokan_cd')
                    self._click_ocr_keyword(
                        ('返回', '取消'), roi=(380, 360, 660, 520), control_name='道馆_关闭建馆冷却弹窗'
                    )
                    logger.warning(f'[WelfareDokan] 重建道馆冷却中: {t_txt} (cd={cd_sec}s)')
                    return False, f'重建道馆冷却中（{t_txt}）', False
                if t_cat in ('no_permission', 'insufficient_funds', 'insufficient_medals'):
                    self._capture_dokan_debug_shot(f'create_dokan_{t_cat}')
                    self._click_ocr_keyword(
                        ('返回', '取消', '确定', '确认'), roi=(380, 340, 960, 560), control_name='道馆_关闭建馆受阻'
                    )
                    label_map = {
                        'no_permission': '本寮未建立道馆且当前账号无建馆权限',
                        'insufficient_funds': '本寮未建立道馆且寮资金不足',
                        'insufficient_medals': '本寮未建立道馆且寮勋章不足',
                    }
                    return False, label_map[t_cat], True
                sleep(0.8)
                continue

            center_tokens = self._ocr_region_tokens(
                roi=(160, 120, 1080, 620), min_score=0.50, offset_global=True
            )
            if self._close_own_dokan_info_panel_if_visible(center_tokens):
                logger.info('[WelfareDokan] OCR 确认已成功建立本寮道馆并关闭信息窗')
                return True, 'created_dokan', False

            notice_cat, notice_txt = classify_dokan_notice(center_tokens)
            if notice_cat == 'cooldown':
                cd_sec = parse_cooldown_seconds(center_tokens)
                if cd_sec is not None:
                    self._last_cooldown_seconds = cd_sec
                self._capture_dokan_debug_shot('create_dokan_cd')
                self._click_ocr_keyword(
                    ('返回', '取消', '确定', '确认'), roi=(380, 340, 960, 560), control_name='道馆_关闭建馆冷却'
                )
                logger.warning(f'[WelfareDokan] 重建道馆冷却中: {notice_txt} (cd={cd_sec}s)')
                return False, f'重建道馆冷却中（{notice_txt}）', False
            if notice_cat in ('no_permission', 'insufficient_funds', 'insufficient_medals'):
                logger.warning(f'[WelfareDokan] 自动建立道馆被阻止: {notice_cat} ({notice_txt})')
                self._capture_dokan_debug_shot(f'create_dokan_{notice_cat}')
                self._click_ocr_keyword(
                    ('确定', '确认', '取消', '知道了'),
                    roi=(420, 340, 960, 580),
                    control_name='道馆_关闭建馆提示',
                )
                label_map = {
                    'no_permission': '本寮未建立道馆且当前账号无建馆权限',
                    'insufficient_funds': '本寮未建立道馆且寮资金不足',
                    'insufficient_medals': '本寮未建立道馆且寮勋章不足',
                }
                return False, label_map[notice_cat], True

            if confirm_clicks < 2 and self._click_ocr_keyword(
                ('建立', '确定', '确认'),
                roi=(640, 360, 960, 520),
                control_name='道馆_确认建立道馆',
            ):
                confirm_clicks += 1
                deadline = max(deadline, time.monotonic() + 12.0)
                sleep(0.8)
                continue

            if confirm_clicks > 0:
                still_active, still_pt = self._is_create_dokan_active()
                if still_pt is not None and not still_active:
                    logger.info('[WelfareDokan] 「建立道馆」按钮已变灰，确认建馆成功')
                    return True, 'created_dokan', False

            open_cd = 6.0 if confirm_clicks > 0 else 2.2
            if time.monotonic() - last_open_click >= open_cd:
                last_open_click = time.monotonic()
                self.device.click_record_clear()
                self.device.click(x=click_pt[0], y=click_pt[1], control_name='道馆_点建立道馆')
            sleep(0.8)

        self.screenshot()
        if self._close_own_dokan_info_panel_if_visible(
            self._ocr_region_tokens(roi=(160, 120, 1080, 620), min_score=0.50, offset_global=True)
        ):
            return True, 'created_dokan', False
        still_active, still_pt = self._is_create_dokan_active()
        if still_pt is not None and not still_active:
            logger.info('[WelfareDokan] 「建立道馆」按钮已变灰，确认建馆成功')
            return True, 'created_dokan', False
        self._capture_dokan_debug_shot('create_dokan_timeout')
        logger.warning('[WelfareDokan] 自动建立道馆超时（可能处于重建冷却或权限不足）')
        return False, '自动建立道馆超时（可能处于重建冷却），稍后重试', False

    def _detect_welfare_scene(self, allow_ocr: bool = False) -> tuple[bool, DokanScene]:
        """Enhanced scene detector that fixes upstream gathering/fighting/lobby/finished blind spots."""
        # CRITICAL #1: Active vote boxes take absolute precedence over FINISHED!
        # In 2026 Onmyoji UI, 「今日可挑战机会：1次」 appears at the bottom bar WHILE
        # the right-side post-abandon vote box (保留赏金 / 再战道馆) is still counting down.
        if (
            self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)
            or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
        ):
            return True, DokanScene.RYOU_DOKAN_SCENE_FAILED_VOTE
        if (
            self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
            or self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_CONTINUE)
        ):
            return True, DokanScene.RYOU_DOKAN_SCENE_ABANDON_VOTE

        # CRITICAL #2: Check FINISHED before upstream get_current_scene() once no vote box is active!
        # After abandoning at BOSS_WAITING and finishing the vote countdown, I_DOKAN_BOSS_WAITING
        # can remain visible alongside I_RYOU_DOKAN_TODAY_ATTACK_COUNT in the settled lobby.
        if (
            self.appear(self.I_RYOU_DOKAN_CENTER_TOP)
            and (
                self.appear(self.I_RYOU_DOKAN_TODAY_ATTACK_COUNT, threshold=0.78)
                or self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_DONE, threshold=0.80)
            )
        ):
            if allow_ocr:
                vote_toks = self._ocr_region_tokens(
                    roi=(920, 140, 1280, 420), min_score=0.50, offset_global=True
                )
                if is_dokan_vote_box_active(vote_toks):
                    return True, DokanScene.RYOU_DOKAN_SCENE_FAILED_VOTE
            return True, DokanScene.RYOU_DOKAN_SCENE_FINISHED

        in_dokan, scene = self.get_current_scene(True)
        if in_dokan:
            return True, scene

        if self.appear(self.I_RYOU_DOKAN_GATHERING, threshold=0.80):
            return True, DokanScene.RYOU_DOKAN_SCENE_GATHERING

        if self.appear(self.I_RYOU_DOKAN_FIGHTING, threshold=0.75) or self.is_in_battle(False):
            return True, DokanScene.RYOU_DOKAN_SCENE_FIGHTING

        if self.appear(self.I_RYOU_DOKAN_CENTER_TOP) or self.appear(self.I_DOKAN_ABANDONED_TOPPA):
            # First check if this dokan round already ended (won or abandoned)
            if (
                self.appear(self.I_RYOU_DOKAN_TODAY_ATTACK_COUNT, threshold=0.78)
                or self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_DONE, threshold=0.80)
            ):
                if allow_ocr:
                    vote_toks = self._ocr_region_tokens(
                        roi=(920, 140, 1280, 420), min_score=0.50, offset_global=True
                    )
                    if is_dokan_vote_box_active(vote_toks):
                        return True, DokanScene.RYOU_DOKAN_SCENE_FAILED_VOTE
                return True, DokanScene.RYOU_DOKAN_SCENE_FINISHED
            if self.appear(self.I_DOKAN_BOSS_WAITING) or self.appear(self.I_RYOU_DOKAN_MASTER_BATTLE):
                return True, DokanScene.RYOU_DOKAN_SCENE_BOSS_WAITING
            if allow_ocr:
                vote_toks = self._ocr_region_tokens(
                    roi=(920, 140, 1280, 420), min_score=0.50, offset_global=True
                )
                if is_dokan_vote_box_active(vote_toks):
                    return True, DokanScene.RYOU_DOKAN_SCENE_FAILED_VOTE
                img = getattr(self.device, 'image', None)
                img_h = int(img.shape[0]) if img is not None and hasattr(img, 'shape') else 720
                bottom_tokens = self._ocr_region_tokens(
                    roi=(240, max(0, img_h - 140), 1060, img_h), min_score=0.50, offset_global=True
                )
                if parse_remain_attack_count(bottom_tokens, img_height=img_h) is not None:
                    return True, DokanScene.RYOU_DOKAN_SCENE_FINISHED
                top_tokens = self._ocr_region_tokens(roi=(360, 0, 1180, 230), min_score=0.50)
                if is_master_phase_text(top_tokens):
                    return True, DokanScene.RYOU_DOKAN_SCENE_BOSS_WAITING
                is_gathering_top = any(('开战' in t.text or '集结' in t.text) for t in top_tokens)
                if is_gathering_top:
                    return True, DokanScene.RYOU_DOKAN_SCENE_GATHERING
                # Not gathering and not master: check bottom-right for CD first, then 「挑战/进攻」
                br_tokens = self._ocr_region_tokens(roi=(1020, 510, 1280, 690), min_score=0.55, offset_global=True)
                if any(k in t.text for t in br_tokens for k in ('观战', '恢复', '冷却')):
                    return True, DokanScene.RYOU_DOKAN_SCENE_CD
                if any(('挑战' in t.text or '进攻' in t.text) for t in br_tokens):
                    return True, DokanScene.RYOU_DOKAN_SCENE_START_CHALLENGE
            # Stay anchored inside active dokan lobby rather than timing out as out_of_dokan
            return True, DokanScene.RYOU_DOKAN_SCENE_GATHERING

        if allow_ocr:
            full_tokens = self._ocr_region_tokens(min_score=0.50)
            if is_finding_dokan_map_by_ocr(full_tokens):
                return True, DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN

        return False, scene

    def _capture_dokan_debug_shot(self, tag: str) -> None:
        """Save a diagnostic snapshot on unexpected timeout/stall (max once per tag per run)."""
        import os
        from pathlib import Path

        seen = getattr(self, '_dokan_debug_tags', None)
        if seen is None:
            seen = set()
            self._dokan_debug_tags = seen
        clean_tag = re.sub(r'[^A-Za-z0-9_]+', '_', str(tag or 'debug')).strip('_') or 'debug'
        if clean_tag in seen:
            return
        seen.add(clean_tag)

        img = getattr(self.device, 'image', None)
        pid = str(getattr(self.config, 'config_name', '') or '').strip()
        if img is None or not hasattr(img, 'shape') or not pid:
            return
        try:
            from module import role_profiles as profiles
            base_dir = Path(profiles.D)
        except Exception:
            base_dir = Path('config') / 'rotation'
        try:
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
            ok_enc, buf = cv2.imencode('.jpg', bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok_enc:
                return
            jpg_bytes = buf.tobytes()
            now_sh = now_naive_shanghai()
            rec_dir = base_dir / 'dokan_records'
            rec_dir.mkdir(parents=True, exist_ok=True)
            arch = rec_dir / f'{now_sh.strftime("%Y-%m-%d_%H%M%S")}_{pid}_debug_{clean_tag}.jpg'
            tmp_a = arch.with_suffix('.jpg.tmp')
            tmp_a.write_bytes(jpg_bytes)
            os.replace(tmp_a, arch)
            prune_dokan_record_files(rec_dir, max_files=300)

            diag_dir = base_dir / 'diagnostics'
            diag_dir.mkdir(parents=True, exist_ok=True)
            diag_p = diag_dir / f'{pid}-Dokan_Debug.jpg'
            tmp_d = diag_p.with_suffix('.jpg.tmp')
            tmp_d.write_bytes(jpg_bytes)
            os.replace(tmp_d, diag_p)
            logger.info(f'[WelfareDokan] 已保存排障快照: {arch.name} (工作台标签=Dokan_Debug)')
        except Exception as exc:
            logger.warning(f'[WelfareDokan] 保存排障快照失败: {exc}')

    def _goto_dokan_scene_safe(
        self,
        timeout: float = 75.0,
        *,
        round_num: int = 1,
        recorder: dict | None = None,
    ) -> tuple[bool, DokanScene]:
        """Bounded navigation from yard/anywhere into Dokan scene via battle-tested page_shirin."""
        self.device.screenshot_interval_set(0.35)
        deadline = time.monotonic() + max(15.0, float(timeout))
        last_shirin_goto = 0.0
        last_ocr_check = 0.0
        try:
            while time.monotonic() < deadline:
                self.screenshot()
                # Capture opened Daruma / reward popup BEFORE dismissing so rewards are never lost
                if self._capture_opened_daruma_if_visible(
                    round_num=round_num, recorder=recorder, check_ocr=False
                ):
                    continue
                if self.appear(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE):
                    self.click(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE, interval=1.5)
                    sleep(0.6)
                    continue
                if self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='Rank', recorder=recorder)
                    self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.5)
                    sleep(0.6)
                    continue
                if self.appear(self.I_RYOU_DOKAN_SPOILS_OF_DOKAN):
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='Reward', recorder=recorder)
                    self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.5)
                    sleep(0.6)
                    continue

                do_ocr = (time.monotonic() - last_ocr_check) >= 3.0
                if do_ocr:
                    last_ocr_check = time.monotonic()
                in_dokan, cur_scene = self._detect_welfare_scene(allow_ocr=do_ocr)
                if in_dokan:
                    return True, cur_scene

                in_shirin = (cur_scene == DokanScene.RYOU_DOKAN_SHENSHE) or self.appear(self.I_CHECK_SHRIN)
                if in_shirin:
                    last_shirin_goto = time.monotonic()
                    if do_ocr:
                        notice_toks = self._ocr_region_tokens(
                            roi=(220, 140, 1080, 560), min_score=0.55, offset_global=True
                        )
                        cat, _ = classify_dokan_notice(notice_toks)
                        if cat == 'not_open_time':
                            logger.info('[WelfareDokan] 神社入口提示今日道馆已打过或不可进入')
                            return True, DokanScene.RYOU_DOKAN_SCENE_FINISHED
                    if not self.appear_then_click(self.I_RYOU_DOKAN, interval=1.8):
                        self._click_ocr_keyword(
                            ('道馆',), roi=(220, 90, 1060, 520), control_name='道馆_点道馆入口'
                        )
                    # Give Dokan map transition full 12s to finish loading before ever retrying goto_page(page_shirin)
                    last_shirin_goto = time.monotonic()
                    sleep(1.5)
                    continue

                if cur_scene == DokanScene.RYOU_DOKAN_RYOU or self.appear(self.I_CHECK_GUILD):
                    last_shirin_goto = time.monotonic()
                    if not self.appear_then_click(self.I_GUILD_TO_SHRIN, interval=1.8):
                        if not self.appear_then_click(self.I_RYOU_SHENSHE, interval=1.8):
                            self._click_ocr_keyword(
                                ('神社',), roi=(600, 580, 1180, 720), control_name='道馆_点神社'
                            )
                    sleep(1.0)
                    continue

                if time.monotonic() - last_shirin_goto >= 12.0:
                    self.goto_page(page_shirin)
                    last_shirin_goto = time.monotonic()
                else:
                    sleep(0.8)
            self.screenshot()
            in_dokan, sc = self._detect_welfare_scene(allow_ocr=True)
            if not in_dokan:
                self._capture_dokan_debug_shot('goto_dokan_timeout')
            return in_dokan, sc
        finally:
            self.device.screenshot_interval_set()

    def _goto_main_safe(self, timeout: float = 45.0) -> bool:
        """Bounded return to yard (supports night courtyard skin + battle-prepare + page_shirin/page_guild)."""
        deadline = time.monotonic() + max(10.0, float(timeout))
        clicked_dokan_quit = False
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_CHECK_MAIN) or self.match_page_once(page_main):
                return True
            if self.appear(self.I_CHECK_SHRIN) or self.appear(self.I_CHECK_GUILD):
                try:
                    self.goto_page(page_main)
                    self.screenshot()
                    if self.appear(self.I_CHECK_MAIN) or self.match_page_once(page_main):
                        return True
                except Exception as exc:
                    logger.warning(f'[WelfareDokan] goto_page(page_main) 异常，退回逐步返回: {exc}')
            # If we timed out mid-battle / battle-prepare, exit battle cleanly first so
            # we never spam I_RYOU_DOKAN_DOKAN_QUIT on the battle back arrow!
            if (
                self.appear(self.I_RYOU_DOKAN_IN_FIELD)
                or self.appear(self.I_PREPARE_HIGHLIGHT)
                or self.appear(self.I_RYOU_DOKAN_FIGHTING, threshold=0.75)
            ):
                self._quit_battle_safe(timeout=min(20.0, max(8.0, deadline - time.monotonic())))
                clicked_dokan_quit = False
                continue
            if self.ui_reward_appear_click():
                sleep(0.5)
                continue
            if self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE):
                self.click(self.I_RYOU_DOKAN_EXIT_ENSURE, interval=1.8)
                clicked_dokan_quit = False
                continue
            if self.appear(self.I_RYOU_DOKAN_QUIT_BATTLE_ENSURE):
                self.click(self.I_RYOU_DOKAN_QUIT_BATTLE_ENSURE, interval=1.8)
                clicked_dokan_quit = False
                continue
            if clicked_dokan_quit:
                center_toks = self._ocr_region_tokens(
                    roi=(260, 180, 1020, 560), min_score=0.50, offset_global=True
                )
                if any('退出' in t.text for t in center_toks) and self._click_ocr_keyword(
                    ('确定', '确认'), roi=(480, 340, 960, 560), control_name='道馆_确认退出回庭院'
                ):
                    clicked_dokan_quit = False
                    sleep(0.8)
                    continue
            if self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.5)
                continue
            if self.appear(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE):
                self.click(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE, interval=1.8)
                continue
            if self.appear(self.I_RYOU_DOKAN_DOKAN_QUIT):
                self.click(self.I_RYOU_DOKAN_DOKAN_QUIT, interval=2.2)
                clicked_dokan_quit = True
                sleep(0.6)
                continue
            if self.appear(self.I_UI_BACK_YELLOW):
                self.click(self.I_UI_BACK_YELLOW, interval=2.2)
                continue
            if self.appear(self.I_UI_BACK_BLUE):
                self.click(self.I_UI_BACK_BLUE, interval=2.2)
                continue
            if self.appear(self.I_BACK_Y):
                self.click(self.I_BACK_Y, interval=2.2)
                continue
            sleep(0.6)
        self._capture_dokan_debug_shot('goto_main_timeout')
        logger.warning(f'[WelfareDokan] goto_main_safe timed out after {timeout:.1f}s')
        return False

    def _dismiss_dokan_detail_popup(self, timeout: float = 4.5) -> None:
        """Click safe ocean area to close any currently open guild detail popup."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.screenshot()
            if not self.appear(self.I_CENTER_CHALLENGE) and not self.appear(self.I_CENTER_POINT_PEOPLE_NUMBER):
                return
            img = self.device.image
            img_h, img_w = img.shape[:2]
            safe_x = max(760, img_w - 360)
            safe_y = int(img_h * 0.89)
            self.device.click_record_clear()
            self.device.click(x=safe_x, y=safe_y, control_name='道馆_关闭详情卡片')
            sleep(0.7)

    def _swipe_dokan_right_panel(self, direction: str = 'up') -> None:
        """Scroll right-hand dokan drawer: ``'up'`` shows lower cards, ``'down'`` scrolls back to top."""
        img = self.device.image
        img_h, img_w = img.shape[:2]
        cx = max(200, img_w - 115)
        if direction == 'down':
            p1, p2, cname = (cx - 3, int(img_h * 0.24)), (cx + 3, int(img_h * 0.72)), '道馆_上滑回看推荐列表'
        else:
            p1, p2, cname = (cx - 3, int(img_h * 0.72)), (cx + 3, int(img_h * 0.24)), '道馆_下滑推荐列表'
        # Clear click_record/stuck_record before bounded drawer swipes so 3-refresh multi-page
        # waves (12-20 swipes) NEVER trip Device.click_record_check's 10-click limit!
        self.device.click_record_clear()
        self.device.stuck_record_clear()
        self.device.swipe(p1, p2, duration=(0.25, 0.45), control_name=cname)
        sleep(1.1)

    def _locate_right_panel_card(self, target_name: str, target_bounty: int):
        """Find a previously verified card on the right drawer by scrolling up then down."""
        last_seen_cards = []

        def _match_visible():
            nonlocal last_seen_cards
            self.screenshot()
            img = self.device.image
            img_h, img_w = img.shape[:2]
            drawer_roi = (max(0, img_w - 260), 40, img_w, min(img_h, 635))
            toks = self._ocr_region_tokens(roi=drawer_roi, min_score=0.45, offset_global=True)
            cards = parse_right_panel_bounty_cards(toks, img_width=img_w)
            last_seen_cards = [(c.guild_name, c.bounty_wan) for c in cards]
            matched = match_right_panel_card(cards, target_name, target_bounty)
            return matched, viewport_signature(cards)

        found, prev_sig = _match_visible()
        if found is not None:
            return found

        self._dismiss_dokan_detail_popup(timeout=2.5)
        for direction in ('down', 'up'):
            for _ in range(8):
                self._swipe_dokan_right_panel(direction=direction)
                found, sig = _match_visible()
                if found is not None:
                    return found
                if sig == prev_sig:
                    break
                prev_sig = sig
        logger.info(
            f'[WelfareDokan] 回溯未匹配到 {target_name}({target_bounty}万)，末屏可见={last_seen_cards}'
        )
        return None

    def _click_refresh_dokan_list(self) -> tuple[bool, str | None]:
        """Click guild-medal refresh (30 medals) once and confirm modal.

        Returns ``(refreshed_ok, notice_category)``.
        """
        self._dismiss_dokan_detail_popup(timeout=3.0)
        self.screenshot()
        img = self.device.image
        img_h, img_w = img.shape[:2]
        # Restrict strictly to the bottom of the right drawer so map-edge digits never hijack the click
        refresh_x_min = max(0, img_w - 190)
        bottom_tokens = self._ocr_region_tokens(
            roi=(refresh_x_min, max(0, img_h - 60), img_w, img_h), min_score=0.50, offset_global=True
        )
        click_pt = (img_w - 115, int(img_h * 0.89))
        digit_toks = [t for t in bottom_tokens if t.text.isdigit()]
        if digit_toks:
            best_tok = min(digit_toks, key=lambda t: abs(t.cx - (img_w - 110)))
            click_pt = (int(round(best_tok.cx)), max(10, int(round(best_tok.cy - 36))))

        # Click the green refresh circle first, then confirm modal (supports 2026 yellow 「确定」)
        self.device.click_record_clear()
        self.device.stuck_record_clear()
        self.device.click(x=click_pt[0], y=click_pt[1], control_name='道馆_点刷新列表')
        sleep(1.0)
        confirm_deadline = time.monotonic() + 12.0
        confirmed = False
        notice_cat = None
        last_refresh_click = time.monotonic()
        while time.monotonic() < confirm_deadline:
            self.screenshot()
            if self.appear(self.I_REFRESH_ENSURE):
                self.click(self.I_REFRESH_ENSURE, interval=1.0)
                confirmed = True
                break
            if self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE):
                self.click(self.I_RYOU_DOKAN_EXIT_ENSURE, interval=1.0)
                confirmed = True
                break
            modal_tokens = self._ocr_region_tokens(
                roi=(260, 140, 1040, 560), min_score=0.45, offset_global=True
            )
            cat, txt = classify_dokan_notice(modal_tokens)
            if cat in ('insufficient_medals', 'no_permission', 'cooldown'):
                logger.warning(f'[WelfareDokan] 刷新推荐列表受阻: {cat} ({txt})')
                self._capture_dokan_debug_shot(f'refresh_blocked_{cat}')
                notice_cat = cat
                self._click_ocr_keyword(
                    ('确定', '确认', '取消'), roi=(480, 340, 960, 560), control_name='道馆_关闭刷新提示'
                )
                break
            confirm_tok = next(
                (t for t in modal_tokens if t.cx >= 520 and t.cy >= 340 and any(k in t.text for k in ('确定', '确认'))),
                None,
            )
            if confirm_tok is not None:
                self.device.click(
                    x=int(round(confirm_tok.cx)),
                    y=int(round(confirm_tok.cy)),
                    control_name='道馆_确认刷新',
                )
                confirmed = True
                break
            if time.monotonic() - last_refresh_click >= 5.0:
                last_refresh_click = time.monotonic()
                self.device.click_record_clear()
                self.device.click(x=click_pt[0], y=click_pt[1], control_name='道馆_点刷新列表')
            sleep(0.8)
        if confirmed:
            sleep(1.0)
            self.screenshot()
            toast_tokens = self._ocr_region_tokens(
                roi=(220, 140, 1080, 560), min_score=0.50, offset_global=True
            )
            post_cat, post_txt = classify_dokan_notice(toast_tokens)
            if post_cat in ('insufficient_medals', 'no_permission', 'cooldown'):
                logger.warning(f'[WelfareDokan] 确认刷新后提示受阻: {post_cat} ({post_txt})')
                self._capture_dokan_debug_shot(f'refresh_post_{post_cat}')
                return False, post_cat
            sleep(1.2)
            logger.info('[WelfareDokan] 已使用寮勋章刷新道馆推荐列表')
        elif not notice_cat:
            self._capture_dokan_debug_shot('refresh_modal_miss')
            logger.warning('[WelfareDokan] 刷新弹窗未出现（可能勋章不足或刷新冷却）')
        return confirmed, notice_cat

    def _inspect_and_verify_welfare_card(
        self,
        card,
        *,
        badge_keyword: str,
        min_people: int,
        guild_funds_wan: int | None,
    ) -> tuple[bool, str, DokanDetailInfo | None]:
        """Verify right-panel crest badge first, then click and strictly verify detail popup."""
        img = self.device.image
        img_h, img_w = img.shape[:2]
        panel_x_min = max(0, img_w - 260)
        crop_roi = (
            panel_x_min,
            max(0, int(card.cy) - 105),
            img_w,
            min(img_h, int(card.cy) + 52),
        )
        card_tokens = self._ocr_region_tokens(roi=crop_roi, scale=1.0, min_score=0.45)
        card_has_xin, _, crop_name = parse_card_crop_tokens(
            card_tokens, badge_keyword=badge_keyword, min_badge_score=0.70
        )
        badge_hint = [t.text for t in card_tokens if not t.text.endswith('万') and t.text != (card.guild_name or crop_name)][:2]
        if not card_has_xin and (not badge_hint or any(c in ''.join(badge_hint) for c in ('金', '全', '鑫'))):
            # Retry at 2x scale ONLY when 1x missed the crest or saw a lookalike (e.g. 金/全/low-score 鑫)
            card_tokens_2x = self._ocr_region_tokens(roi=crop_roi, scale=2.0, min_score=0.45)
            card_has_xin, _, crop_name_2x = parse_card_crop_tokens(
                card_tokens_2x, badge_keyword=badge_keyword, min_badge_score=0.65
            )
            if not crop_name and crop_name_2x:
                crop_name = crop_name_2x
            if card_has_xin:
                card_tokens = card_tokens_2x
        display_name = card.guild_name or crop_name or '未知寮'
        if not card_has_xin:
            logger.info(
                f'[WelfareDokan] 跳过非「{badge_keyword}」寮徽：{display_name} ({card.bounty_wan}万) 徽={badge_hint}'
            )
            return False, 'badge_mismatch', None

        logger.info(
            f'[WelfareDokan] 发现「{badge_keyword}」寮徽候选：{display_name} ({card.bounty_wan}万)，点击核验详情'
        )
        self._dismiss_dokan_detail_popup(timeout=3.5)
        self.device.click_record_clear()

        # Click the candidate card and wait up to 5.5s for detail popup + challenge button
        popup_deadline = time.monotonic() + 5.5
        anchor = None
        last_click = 0.0
        while time.monotonic() < popup_deadline:
            self.screenshot()
            if self.appear(self.I_CENTER_CHALLENGE) or self.appear(self.I_CENTER_POINT_PEOPLE_NUMBER):
                if self.appear(self.I_CENTER_POINT_PEOPLE_NUMBER):
                    rx, ry, rw, rh = self.I_CENTER_POINT_PEOPLE_NUMBER.roi_front
                    anchor = (rx + rw / 2.0, ry + rh / 2.0)
                else:
                    full_toks = self._ocr_region_tokens(min_score=0.50)
                    anchor = find_defense_people_anchor(full_toks)
                if anchor is not None and self.appear(self.I_CENTER_CHALLENGE):
                    break
            if time.monotonic() - last_click >= 1.6:
                last_click = time.monotonic()
                self.device.click(
                    x=int(round(card.cx)),
                    y=max(20, int(round(card.cy - 8))),
                    control_name=f'道馆_选中候选_{display_name}',
                )
            sleep(0.5)

        if anchor is None or not self.appear(self.I_CENTER_CHALLENGE):
            logger.info(f'[WelfareDokan] 候选 {display_name} 不可挑战或详情未弹出，跳过')
            return False, 'unavailable_or_no_popup', None

        ax, ay = anchor
        # 1. Full detail card (2x upscaled for crisp digits & 42万 cost)
        detail_roi = (
            int(round(ax - 235)),
            int(round(ay - 22)),
            int(round(ax + 155)),
            int(round(ay + 165)),
        )
        full_detail_tokens = self._ocr_region_tokens(roi=detail_roi, scale=2.0, min_score=0.45)

        # 2. Mask 2x2 area (both 1x raw and 2x upscaled, union fail-closed;
        # right bound ax-45 keeps 「防守人数/防守成功」 strictly outside the crop)
        mask_roi = (
            int(round(ax - 235)),
            int(round(ay + 25)),
            int(round(ax - 45)),
            int(round(ay + 135)),
        )
        from module.ocr.vision_ocr import clamp_roi
        clamped_mask = clamp_roi(self.device.image.shape, *mask_roi)
        mask_w = float(clamped_mask[2] - clamped_mask[0]) if clamped_mask else 190.0
        mask_h = float(clamped_mask[3] - clamped_mask[1]) if clamped_mask else 110.0
        mask_raw_tokens = self._ocr_region_tokens(roi=mask_roi, scale=1.0, min_score=0.40)
        mask_up2_tokens = self._ocr_region_tokens(roi=mask_roi, scale=2.0, min_score=0.40)

        detail = parse_detail_card(
            full_detail_tokens,
            mask_raw_tokens,
            mask_up2_tokens,
            anchor_x=ax,
            anchor_y=ay,
            full_scale=0.5,
            mask_crop_size=(mask_w, mask_h),
        )
        # If any of the 4 mask quadrants was unread (None) and known total is still within limit (<= 4),
        # re-read missing quadrant(s) individually at 3x upscale on the digit-right sub-box!
        known_mask_total = sum(int(v) for v in detail.mask_slots if v is not None)
        if clamped_mask and any(v is None for v in detail.mask_slots) and known_mask_total <= 4:
            mx1, my1, mx2, my2 = clamped_mask
            mw_i = max(2, mx2 - mx1)
            mh_i = max(2, my2 - my1)
            extra_raw = list(mask_raw_tokens)
            from module.ocr.vision_ocr import OcrToken
            for q_idx, slot_val in enumerate(detail.mask_slots):
                if slot_val is not None:
                    continue
                qx1 = mx1 + (mw_i // 2 if (q_idx % 2 == 1) else 0)
                qx2 = mx2 if (q_idx % 2 == 1) else (mx1 + mw_i // 2 + 6)
                qy1 = my1 + (mh_i // 2 if (q_idx >= 2) else 0)
                qy2 = my2 if (q_idx >= 2) else (my1 + mh_i // 2 + 6)
                # Shift onto the right 65% of the quadrant where the count digit sits beside the mask icon
                q_digit_x1 = qx1 + int((qx2 - qx1) * 0.30)
                q_toks = self._ocr_region_tokens(roi=(q_digit_x1, qy1, qx2, qy2), scale=3.0, min_score=0.35)
                if not q_toks:
                    q_toks = self._ocr_region_tokens(roi=(qx1, qy1, qx2, qy2), scale=3.0, min_score=0.35)
                q_cx = (mw_i * 0.75) if (q_idx % 2 == 1) else (mw_i * 0.25)
                q_cy = (mh_i * 0.75) if (q_idx >= 2) else (mh_i * 0.25)
                for qt in q_toks:
                    extra_raw.append(
                        OcrToken(
                            text=qt.text,
                            score=qt.score,
                            cx=q_cx,
                            cy=q_cy,
                            left=q_cx - 5.0,
                            top=q_cy - 5.0,
                            right=q_cx + 5.0,
                            bottom=q_cy + 5.0,
                        )
                    )
            detail = parse_detail_card(
                full_detail_tokens,
                extra_raw,
                mask_up2_tokens,
                anchor_x=ax,
                anchor_y=ay,
                full_scale=0.5,
                mask_crop_size=(mask_w, mask_h),
            )
        ok, reason = is_strict_xin_welfare_dokan(
            card_has_xin=True,
            detail=detail,
            min_people=min_people,
            guild_funds_wan=guild_funds_wan,
        )
        logger.info(
            f'[WelfareDokan] 详情核验 {display_name}({card.bounty_wan}万): '
            f'ok={ok} reason={reason} 人数={detail.defense_people} '
            f'防守成功={detail.defense_wins} 面具={detail.mask_slots} '
            f'馆主={detail.master_title} 消耗={detail.challenge_cost_wan}万 寮资金={guild_funds_wan}万'
        )
        return ok, reason, detail

    def _capture_dokan_settlement_shot(
        self,
        *,
        round_num: int,
        stage: str,
        recorder: dict | None = None,
        overwrite: bool = False,
        with_ocr: bool | None = None,
    ) -> None:
        """Save current RGB frame for Dokan settlement/checkpoint review (once per round+stage unless overwrite=True).

        Writes timestamped archive JPEG under ``config/rotation/dokan_records/`` (auto-pruned, 300 max).
        Key settlement stages (``Target``, ``Daruma``, ``Master``, ``VoteBefore``, ``VoteAfter``,
        ``Rank``, ``Reward``) are also mirrored to ``diagnostics/{pid}-Dokan_R{n}_{stage}.jpg``
        for 1-tap Workbench viewing. Fast transition checkpoints default to ``with_ocr=False`` (~12ms).
        """
        import os
        from pathlib import Path

        _STAGE_MAP = {
            'target': 'Target',
            'daruma': 'Daruma',
            'master': 'Master',
            'votebefore': 'VoteBefore',
            'vote_before': 'VoteBefore',
            'voteafter': 'VoteAfter',
            'vote_after': 'VoteAfter',
            'rank': 'Rank',
            'reward': 'Reward',
            'entrymap': 'EntryMap',
            'entry_map': 'EntryMap',
            'prestageend': 'PreStageEnd',
            'prestage_end': 'PreStageEnd',
            'wavenotarget': 'WaveNoTarget',
            'wave_no_target': 'WaveNoTarget',
            'openconfirm': 'OpenConfirm',
            'open_confirm': 'OpenConfirm',
            'cdnotice': 'CdNotice',
            'cd_notice': 'CdNotice',
            'gather': 'Gather',
            'battlestart': 'BattleStart',
            'battle_start': 'BattleStart',
            'memberend': 'MemberEnd',
            'member_end': 'MemberEnd',
            'abandonmodal': 'AbandonModal',
            'abandon_modal': 'AbandonModal',
            'voteclick1': 'VoteClick1',
            'vote_click1': 'VoteClick1',
            'voteconfirmmodal': 'VoteConfirmModal',
            'vote_confirm_modal': 'VoteConfirmModal',
            'votesettled': 'VoteSettled',
            'vote_settled': 'VoteSettled',
            'lobbyexitbefore': 'LobbyExitBefore',
            'lobby_exit_before': 'LobbyExitBefore',
            'lobbyexitafter': 'LobbyExitAfter',
            'lobby_exit_after': 'LobbyExitAfter',
            'forceclosem2prep': 'ForceCloseM2Prep',
            'forceclosetrigger': 'ForceCloseTrigger',
            'forcecloseresumemodal': 'ForceCloseResumeModal',
            'forcecloseresumed': 'ForceCloseResumed',
            'forceclosemaster': 'ForceCloseMaster',
            'forcecloseyard': 'ForceCloseYard',
        }
        _DIAG_STAGES = frozenset({'Target', 'Daruma', 'Master', 'VoteBefore', 'VoteAfter', 'Rank', 'Reward'})
        raw_stage = str(stage or 'Reward').strip().lower()
        stage_key = _STAGE_MAP.get(raw_stage, 'Rank' if raw_stage.startswith('rank') else 'Reward')
        if recorder is not None:
            captured = recorder.setdefault('captured_stages', set())
            if not overwrite and stage_key in captured:
                return
            captured.add(stage_key)

        img = getattr(self.device, 'image', None)
        if img is None or not hasattr(img, 'shape'):
            return

        pid = str(getattr(self.config, 'config_name', '') or '').strip()
        if not pid:
            return
        try:
            from module import role_profiles as profiles
            base_dir = Path(profiles.D)
        except Exception:
            base_dir = Path('config') / 'rotation'

        now_sh = now_naive_shanghai()
        records_dir = base_dir / 'dokan_records'
        diag_dir = base_dir / 'diagnostics'
        diag_task = f'Dokan_R{max(1, int(round_num))}_{stage_key}'
        archive_name = f'{now_sh.strftime("%Y-%m-%d_%H%M%S")}_{pid}_R{max(1, int(round_num))}_{stage_key.lower()}.jpg'
        mirror_diag = stage_key in _DIAG_STAGES
        run_ocr = mirror_diag if with_ocr is None else bool(with_ocr)

        try:
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
            ok_enc, buf = cv2.imencode('.jpg', bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if not ok_enc:
                return
            jpg_bytes = buf.tobytes()

            records_dir.mkdir(parents=True, exist_ok=True)
            archive_path = records_dir / archive_name
            tmp_arch = archive_path.with_suffix('.jpg.tmp')
            tmp_arch.write_bytes(jpg_bytes)
            os.replace(tmp_arch, archive_path)
            prune_dokan_record_files(records_dir, max_files=300)

            if mirror_diag:
                diag_dir.mkdir(parents=True, exist_ok=True)
                diag_path = diag_dir / f'{pid}-{diag_task}.jpg'
                tmp_diag = diag_path.with_suffix('.jpg.tmp')
                tmp_diag.write_bytes(jpg_bytes)
                os.replace(tmp_diag, diag_path)

            summary = {}
            if run_ocr:
                try:
                    toks = self._ocr_region_tokens(min_score=0.50)
                    summary = parse_dokan_settlement_summary(toks)
                except Exception:
                    summary = {}

            if recorder is not None:
                recorder.setdefault('shots', []).append({
                    'stage': stage_key,
                    'archive_file': archive_name,
                    'diag_task': diag_task if mirror_diag else '',
                })
                if summary:
                    recorder.setdefault('ocr_extracts', {})[stage_key] = summary
            logger.info(
                f'[WelfareDokan] 已保存第 {round_num} 场{stage_key}埋点截图: '
                f'{archive_name}'
                + (f' (工作台标签={diag_task}, 摘录={summary.get("highlights", [])[:6]})' if mirror_diag else '')
            )
        except Exception as exc:
            logger.warning(f'[WelfareDokan] 保存收益截图失败（不影响主流程）: {exc}')

    def _append_dokan_round_record(
        self,
        *,
        round_num: int,
        target_meta: dict,
        outcome: str,
        recorder: dict,
    ) -> None:
        """Append one structured JSONL record to ``config/rotation/dokan_records/records.jsonl``."""
        import json
        from pathlib import Path

        try:
            from module import role_profiles as profiles
            records_dir = Path(profiles.D) / 'dokan_records'
        except Exception:
            records_dir = Path('config') / 'rotation' / 'dokan_records'

        pid = str(getattr(self.config, 'config_name', '') or '').strip()
        entry = build_dokan_record_entry(
            now_dt=now_naive_shanghai(),
            pid=pid,
            round_num=round_num,
            guild_name=target_meta.get('guild_name', ''),
            bounty_wan=target_meta.get('bounty_wan'),
            defense_people=target_meta.get('defense_people'),
            challenge_cost_wan=target_meta.get('challenge_cost_wan'),
            outcome=outcome,
            shots=recorder.get('shots', []),
            ocr_extracts=recorder.get('ocr_extracts', {}),
            force_close_report=recorder.get('force_close_report') if isinstance(recorder, dict) else None,
        )
        try:
            records_dir.mkdir(parents=True, exist_ok=True)
            rec_file = records_dir / 'records.jsonl'
            with rec_file.open('a', encoding='utf-8') as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n')
        except Exception as exc:
            logger.warning(f'[WelfareDokan] 写入道馆收益记录失败（不影响主流程）: {exc}')

    def _find_and_start_welfare_dokan(
        self,
        wcfg,
        *,
        round_num: int = 1,
        recorder: dict | None = None,
        start_with_refresh: bool = False,
        own_dokan_ready: bool = False,
    ) -> tuple[str, str]:
        """Scan ALL pages of the current list, compare every strict 「鑫」 guild,
        and challenge the one with the MOST defense members (falling back to #2/#3 if sniped).

        When ``start_with_refresh=True`` (e.g. waking up at 20:30:00 sharp after pre-staging
        or after a 2-minute between-wave pause), refreshes IMMEDIATELY first so zero seconds
        are wasted scanning a stale pre-drop list, performing exactly ``refresh_per_patrol``
        fresh refreshes in this wave. NEVER opens a random non-welfare guild.
        """
        badge_keyword = str(getattr(wcfg, 'badge_keyword', '鑫') or '鑫').strip() or '鑫'
        min_people = int(getattr(wcfg, 'min_people_num', 0) or 0)
        max_refreshes = max(0, int(getattr(wcfg, 'refresh_per_patrol', 5) or 0))
        refreshes_done = 0
        total_candidates = 0
        total_xin_seen = 0
        last_reject = ''
        own_dokan_checked = bool(own_dokan_ready)
        own_dokan_retry_done = False
        short_cd_waited = False
        self._last_cooldown_seconds = None

        if start_with_refresh and max_refreshes > 0:
            refreshed, ref_cat = self._click_refresh_dokan_list()
            if ref_cat == 'no_permission':
                return 'fatal_today', '当前账号无刷新/开启道馆权限'
            if ref_cat == 'insufficient_medals':
                return 'no_medals', '寮勋章不足，停止刷新'
            if refreshed:
                refreshes_done = 1
            elif ref_cat == 'cooldown':
                return 'cooldown', '刷新冷却中'

        while True:
            seen_keys: set[tuple[str, int]] = set()
            prev_sig = None
            pass_approved: list[WelfareCandidate] = []
            last_opened_key: tuple[str, int] | None = None
            guild_funds: int | None = None

            # Phase 1: Scan all pages of this recommendation pass (auto-stops at drawer bottom via sig==prev_sig)
            for swipe_idx in range(8):
                self.device.stuck_record_clear()
                self.screenshot()
                in_dokan, cur_scene = self._detect_welfare_scene(allow_ocr=True)
                if not in_dokan or cur_scene != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                    return 'not_found', '已离开道馆地图界面'

                img = self.device.image
                img_h, img_w = img.shape[:2]
                drawer_roi = (max(0, img_w - 260), 40, img_w, min(img_h, 635))
                if swipe_idx == 0 and (not own_dokan_checked or guild_funds is None):
                    full_tokens = self._ocr_region_tokens(min_score=0.45)
                    cards = parse_right_panel_bounty_cards(full_tokens, img_width=img_w)
                else:
                    full_tokens = None
                    drawer_tokens = self._ocr_region_tokens(roi=drawer_roi, min_score=0.45, offset_global=True)
                    cards = parse_right_panel_bounty_cards(drawer_tokens, img_width=img_w)

                # Right-hand guild drawer asynchronously populates ~1.5-2.5s after entering map or refreshing
                if swipe_idx == 0 and not cards:
                    for _ in range(5):
                        sleep(1.2)
                        self.screenshot()
                        drawer_tokens = self._ocr_region_tokens(roi=drawer_roi, min_score=0.45, offset_global=True)
                        cards = parse_right_panel_bounty_cards(drawer_tokens, img_width=img_w)
                        if cards:
                            break

                # Pre-check 「建立道馆」 once per patrol: auto-create if colored (not established yet)
                if not own_dokan_checked:
                    own_dokan_checked = True
                    ready, create_note, fatal_today = self._ensure_own_dokan_created(full_tokens)
                    if not ready:
                        return ('fatal_today' if fatal_today else 'not_found'), create_note
                    if create_note == 'created_dokan':
                        self.screenshot()
                        drawer_tokens = self._ocr_region_tokens(roi=drawer_roi, min_score=0.45, offset_global=True)
                        cards = parse_right_panel_bounty_cards(drawer_tokens, img_width=img_w)

                if guild_funds is None:
                    if full_tokens is not None:
                        guild_funds = parse_guild_funds_wan(full_tokens, img_width=img_w)
                    if guild_funds is None:
                        top_toks = self._ocr_region_tokens(
                            roi=(int(img_w * 0.45), 0, max(int(img_w * 0.45) + 40, img_w - 220), 80),
                            min_score=0.45,
                            offset_global=True,
                        )
                        guild_funds = parse_guild_funds_wan(top_toks, img_width=img_w)
                sig = viewport_signature(cards)
                logger.info(
                    f'[WelfareDokan] 巡检 pass={refreshes_done} page={swipe_idx} '
                    f'寮资金={guild_funds}万 可见道馆={[(c.guild_name, c.bounty_wan) for c in cards]}'
                )
                if not cards:
                    break
                if prev_sig is not None and sig == prev_sig:
                    break
                prev_sig = sig

                for card in cards:
                    key = (card.guild_name, card.bounty_wan)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    total_candidates += 1
                    ok, reason, detail = self._inspect_and_verify_welfare_card(
                        card,
                        badge_keyword=badge_keyword,
                        min_people=min_people,
                        guild_funds_wan=guild_funds,
                    )
                    if reason != 'badge_mismatch':
                        total_xin_seen += 1
                    if not ok or detail is None or detail.defense_people is None:
                        if reason != 'badge_mismatch':
                            last_reject = f'{card.guild_name or "候选"}:{reason}'
                        continue

                    last_opened_key = key
                    pass_approved.append(
                        WelfareCandidate(
                            guild_name=card.guild_name,
                            bounty_wan=card.bounty_wan,
                            defense_people=int(detail.defense_people),
                            challenge_cost_wan=detail.challenge_cost_wan,
                            page_index=swipe_idx,
                            card_cx=card.cx,
                            card_cy=card.cy,
                        )
                    )

                if swipe_idx < 7:
                    # Peek next page to make sure we don't miss a higher-people 「鑫」 guild below
                    self._dismiss_dokan_detail_popup(timeout=2.0)
                    last_opened_key = None
                    self._swipe_dokan_right_panel(direction='up')

            # Phase 2: Rank all verified 「鑫」 guilds in this pass by defense_people DESC (then bounty DESC)
            if pass_approved:
                ranked = rank_welfare_candidates(pass_approved)
                summary_list = [
                    f'{c.guild_name or "福利寮"}({c.defense_people}人/{c.bounty_wan}万)' for c in ranked
                ]
                logger.info(
                    f'[WelfareDokan] 本轮共核验通过 {len(ranked)} 个「{badge_keyword}」福利寮：'
                    f'{summary_list}，按防守人数最多优先发起挑战'
                )

                for rank_idx, cand in enumerate(ranked):
                    display_cand = cand.guild_name or '福利寮'
                    label = f'{display_cand}({cand.defense_people}人/{cand.bounty_wan}万)'
                    cand_key = (cand.guild_name, cand.bounty_wan)
                    logger.info(f'[WelfareDokan] 尝试第 {rank_idx + 1}/{len(ranked)} 顺位：{label}')

                    # Fast-path if this candidate's detail popup is still open right now; else locate & select it
                    need_select = not (
                        last_opened_key == cand_key and self.appear(self.I_CENTER_CHALLENGE)
                    )
                    if need_select:
                        located = self._locate_right_panel_card(cand.guild_name, cand.bounty_wan)
                        if located is None:
                            logger.warning(f'[WelfareDokan] 回溯列表未找到 {label}，顺延下一顺位')
                            last_reject = f'{label}:scroll_missing'
                            continue
                        self._dismiss_dokan_detail_popup(timeout=2.5)
                        self.device.click_record_clear()
                        sel_deadline = time.monotonic() + 5.5
                        last_sel_click = 0.0
                        while time.monotonic() < sel_deadline:
                            self.screenshot()
                            if self.appear(self.I_CENTER_CHALLENGE):
                                break
                            if time.monotonic() - last_sel_click >= 1.5:
                                last_sel_click = time.monotonic()
                                self.device.click(
                                    x=int(round(located.cx)),
                                    y=max(20, int(round(located.cy - 8))),
                                    control_name=f'道馆_选中优选_{cand.guild_name}',
                                )
                            sleep(0.5)
                        if not self.appear(self.I_CENTER_CHALLENGE):
                            logger.info(f'[WelfareDokan] 优选目标 {label} 已不可挑战（可能已被抢），顺延下一顺位')
                            last_reject = f'{label}:unavailable'
                            continue

                    # 调试留证：保存目标详情卡片截图（含防守人数、面具、消耗与寮资金）
                    self._capture_dokan_settlement_shot(
                        round_num=round_num, stage='Target', recorder=recorder
                    )

                    # Confirm challenge with full reactive notice handling
                    for attempt in range(2):
                        confirm_deadline = time.monotonic() + 25.0
                        started = False
                        clicked_confirm = False
                        retry_after_create = False
                        retry_after_short_cd = False
                        abort_reason = None
                        fatal_abort = False

                        while time.monotonic() < confirm_deadline:
                            self.screenshot()
                            _, sc = self._detect_welfare_scene(allow_ocr=clicked_confirm)
                            if (
                                sc != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN
                                and sc != DokanScene.RYOU_DOKAN_SCENE_UNKNOWN
                            ):
                                started = True
                                break

                            notice_tokens = self._ocr_region_tokens(
                                roi=(200, 120, 1100, 580), min_score=0.50, offset_global=True
                            )
                            cat, ntxt = classify_dokan_notice(notice_tokens)
                            if cat == 'need_create_dokan':
                                logger.warning(f'[WelfareDokan] 开战提示未建立道馆（{ntxt}），立即尝试建馆')
                                self._click_ocr_keyword(
                                    ('确定', '确认', '取消'), roi=(420, 340, 960, 580), control_name='道馆_关闭未建馆提示'
                                )
                                if not own_dokan_retry_done:
                                    own_dokan_retry_done = True
                                    ready, cnote, cfatal = self._ensure_own_dokan_created(force_click=True)
                                    if ready:
                                        retry_after_create = True
                                        break
                                    abort_reason = cnote
                                    fatal_abort = cfatal
                                    break
                                abort_reason = '本寮尚未建立道馆，无法挑战'
                                fatal_abort = True
                                break
                            if cat == 'target_taken':
                                logger.info(f'[WelfareDokan] 目标 {label} 已被击破/抢先挑战或处于保护期（{ntxt}），立即顺延下一顺位')
                                self._capture_dokan_debug_shot(f'target_taken_r{round_num}')
                                self._click_ocr_keyword(
                                    ('确定', '确认', '知道了'), roi=(420, 340, 960, 580), control_name='道馆_关闭被抢提示'
                                )
                                self._dismiss_dokan_detail_popup(timeout=2.5)
                                abort_reason = f'{label}:已被击破/保护期'
                                break
                            if cat in ('no_permission', 'insufficient_funds', 'not_open_time'):
                                logger.warning(f'[WelfareDokan] 开启道馆受阻（不可重试）: {cat} ({ntxt})')
                                self._capture_dokan_debug_shot(f'blocked_{cat}_r{round_num}')
                                self._click_ocr_keyword(
                                    ('确定', '确认', '取消'), roi=(420, 340, 960, 580), control_name='道馆_关闭受阻提示'
                                )
                                msg_map = {
                                    'no_permission': '当前账号无开启道馆权限',
                                    'insufficient_funds': '本寮资金不足，无法开启道馆',
                                    'not_open_time': f'当前不可开启道馆（{ntxt}）',
                                }
                                abort_reason = msg_map[cat]
                                fatal_abort = True
                                break
                            if cat in ('cooldown', 'other_activity_busy'):
                                logger.info(f'[WelfareDokan] 道馆暂时无法开启: {cat} ({ntxt})')
                                self._capture_dokan_debug_shot(f'notice_{cat}_r{round_num}')
                                self._capture_dokan_settlement_shot(
                                    round_num=round_num,
                                    stage='CdNotice',
                                    recorder=recorder,
                                    overwrite=True,
                                    with_ocr=True,
                                )
                                cd_sec = parse_cooldown_seconds(notice_tokens) if cat == 'cooldown' else None
                                self._click_ocr_keyword(
                                    ('确定', '确认', '取消'), roi=(420, 340, 960, 580), control_name='道馆_关闭冷却提示'
                                )
                                if cat == 'cooldown' and cd_sec is not None and 1 <= cd_sec <= 300 and not short_cd_waited:
                                    short_cd_waited = True
                                    wait_total = cd_sec + 5
                                    logger.info(
                                        f'[WelfareDokan] 检测到开馆短冷却（约 {cd_sec}s），原地等待 {wait_total}s 后直接重开'
                                    )
                                    wait_end = time.monotonic() + wait_total
                                    while time.monotonic() < wait_end:
                                        self.device.stuck_record_clear()
                                        self.device.click_record_clear()
                                        sleep(min(4.0, max(0.5, wait_end - time.monotonic())))
                                    retry_after_short_cd = True
                                    break
                                if cd_sec is not None:
                                    self._last_cooldown_seconds = cd_sec
                                return ('cooldown' if cat == 'cooldown' else 'not_found'), f'暂不可开启（{ntxt}）'

                            if self.appear(self.I_CHALLENGE_ENSURE) or self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE):
                                self._capture_dokan_settlement_shot(
                                    round_num=round_num, stage='OpenConfirm', recorder=recorder
                                )
                                btn = (
                                    self.I_CHALLENGE_ENSURE
                                    if self.appear(self.I_CHALLENGE_ENSURE)
                                    else self.I_RYOU_DOKAN_EXIT_ENSURE
                                )
                                self.click(btn, interval=1.0)
                                clicked_confirm = True
                                confirm_deadline = max(confirm_deadline, time.monotonic() + 12.0)
                                sleep(1.4)
                                continue
                            confirm_tok = next(
                                (t for t in notice_tokens if t.cx >= 520 and t.cy >= 340 and any(k in t.text for k in ('确定', '确认'))),
                                None,
                            )
                            if confirm_tok is not None:
                                self._capture_dokan_settlement_shot(
                                    round_num=round_num, stage='OpenConfirm', recorder=recorder
                                )
                                self.device.click(
                                    x=int(round(confirm_tok.cx)),
                                    y=int(round(confirm_tok.cy)),
                                    control_name='道馆_确认开战',
                                )
                                clicked_confirm = True
                                confirm_deadline = max(confirm_deadline, time.monotonic() + 12.0)
                                sleep(1.4)
                                continue
                            if self.appear_then_click(self.I_CENTER_CHALLENGE, interval=1.5):
                                confirm_deadline = max(confirm_deadline, time.monotonic() + 12.0)
                                sleep(0.8)
                                continue
                            sleep(0.5)

                        if not started and not fatal_abort and not abort_reason and clicked_confirm:
                            self.screenshot()
                            _, sc_final = self._detect_welfare_scene(allow_ocr=True)
                            if (
                                sc_final != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN
                                and sc_final != DokanScene.RYOU_DOKAN_SCENE_UNKNOWN
                            ):
                                started = True

                        if started:
                            self._last_opened_welfare_meta = {
                                'guild_name': cand.guild_name,
                                'bounty_wan': cand.bounty_wan,
                                'defense_people': cand.defense_people,
                                'challenge_cost_wan': cand.challenge_cost_wan,
                            }
                            self.config.dokan.attack_count_config.del_attack_count(1, self.config.save)
                            return 'started', label
                        if fatal_abort:
                            return 'fatal_today', abort_reason or '开启道馆失败'
                        if (retry_after_create or retry_after_short_cd) and attempt == 0:
                            located = self._locate_right_panel_card(cand.guild_name, cand.bounty_wan)
                            if located is not None:
                                self.device.click(
                                    x=int(round(located.cx)),
                                    y=max(20, int(round(located.cy - 8))),
                                    control_name=f'道馆_重试选中_{cand.guild_name}',
                                )
                                sleep(1.0)
                                continue
                        if not started and not fatal_abort and not abort_reason:
                            self._capture_dokan_debug_shot(f'open_timeout_r{round_num}')
                        last_reject = abort_reason or f'{label}:open_timeout'
                        break

                    last_opened_key = None

            if refreshes_done >= max_refreshes:
                break
            refreshed, ref_cat = self._click_refresh_dokan_list()
            if ref_cat == 'no_permission':
                return 'fatal_today', '当前账号无刷新/开启道馆权限'
            if ref_cat == 'insufficient_medals':
                return 'no_medals', '寮勋章不足，停止刷新'
            if not refreshed:
                if ref_cat == 'cooldown':
                    return 'cooldown', '刷新冷却中'
                break
            refreshes_done += 1

        summary = f'已巡 {total_candidates} 寮/刷新 {refreshes_done} 次'
        if total_xin_seen:
            summary += f'/见{total_xin_seen}个「{badge_keyword}」寮未达标({last_reject})'
        elif last_reject:
            summary += f'/{last_reject}'
        logger.info(f'[WelfareDokan] 本轮未发现严格达标的福利寮（{summary}），绝不随机开启')
        return 'not_found', summary

    def _is_master_phase_visible(self, check_ocr: bool = True) -> bool:
        """Hard no-master safety lock: returns True if ANY master indicator is visible."""
        if (
            self.appear(self.I_DOKAN_BOSS_WAITING)
            or self.appear(self.I_RYOU_DOKAN_MASTER_BATTLE)
            or self.appear(self.I_RYOU_DOKAN_BATTLE_MASTER_FIRST)
            or self.appear(self.I_RYOU_DOKAN_BATTLE_MASTER_SECOND)
        ):
            return True
        if check_ocr:
            top_tokens = self._ocr_region_tokens(roi=(280, 0, 1270, 380), min_score=0.55)
            if is_master_phase_text(top_tokens):
                logger.info('[WelfareDokan] OCR 检测到馆主阶段提示，立即触发禁打馆主保护')
                return True
        return False

    def _compute_daruma_basket_ratios(self) -> tuple[float, float, float, float]:
        """Measure ``(warm, red, gold, blue_beads)`` HSV ratios on the bottom-center Daruma basket ROI."""
        img = getattr(self.device, 'image', None)
        if img is None or not hasattr(img, 'shape') or len(img.shape) < 3:
            return 0.0, 0.0, 0.0, 0.0
        img_h, img_w = int(img.shape[0]), int(img.shape[1])
        if img_h < 100 or img_w < 100:
            return 0.0, 0.0, 0.0, 0.0
        x1 = max(0, int(img_w * 460 / 1280))
        x2 = min(img_w, int(img_w * 820 / 1280))
        y1 = max(0, int(img_h * 520 / 720))
        y2 = img_h
        crop = img[y1:y2, x1:x2]
        if crop is None or getattr(crop, 'size', 0) == 0:
            return 0.0, 0.0, 0.0, 0.0
        hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
        h_ch = hsv[:, :, 0]
        s_ch = hsv[:, :, 1]
        v_ch = hsv[:, :, 2]
        warm = float(np.mean(((h_ch <= 30) | (h_ch >= 165)) & (s_ch >= 110) & (v_ch >= 120)))
        red = float(np.mean(((h_ch <= 12) | (h_ch >= 168)) & (s_ch >= 110) & (v_ch >= 110)))
        gold = float(np.mean((h_ch >= 13) & (h_ch <= 32) & (s_ch >= 110) & (v_ch >= 130)))
        blue = float(np.mean((h_ch >= 90) & (h_ch <= 120) & (s_ch >= 110) & (v_ch >= 120)))
        return warm, red, gold, blue

    def _capture_opened_daruma_if_visible(
        self,
        *,
        round_num: int,
        recorder: dict | None = None,
        check_ocr: bool = False,
    ) -> bool:
        """Capture the opened Daruma reward screen (either classic 「获得奖励」 banner OR
        post-member opened red/gold/cyan Daruma basket reward grid) BEFORE dismissing it."""
        has_ui_reward = self.appear(self.I_UI_REWARD)
        has_ocr_reward = False
        has_daruma_basket = False
        if not has_ui_reward and check_ocr:
            hdr_toks = self._ocr_region_tokens(roi=(360, 60, 920, 260), min_score=0.55)
            has_ocr_reward = any(('获得奖励' in t.text or '突破奖励' in t.text) for t in hdr_toks)

        if not (has_ui_reward or has_ocr_reward):
            # Ultra-fast (~0.4ms) bottom-center HSV gate for the opened Daruma basket grid;
            # excludes map, lobby, prepare, active battle, rank modal, and closed Daruma.
            if not (
                self.appear(self.I_RYOU_DOKAN_FINDING_DOKAN)
                or self.appear(self.I_RYOU_DOKAN_CENTER_TOP)
                or self.appear(self.I_RYOU_DOKAN_IN_FIELD)
                or self.appear(self.I_PREPARE_HIGHLIGHT)
                or self.appear(self.I_RYOU_DOKAN_FIGHTING, threshold=0.75)
                or self.appear(self.I_RYOU_DOKAN_TOPPA_RANK)
                or self.appear(GeneralBattle.I_REWARD)
                or self.appear(self.I_RYOU_DOKAN_BATTLE_OVER, threshold=0.65)
            ):
                warm, red, gold, blue = self._compute_daruma_basket_ratios()
                if has_opened_daruma_basket_colors(warm, red, gold, blue):
                    img = getattr(self.device, 'image', None)
                    img_h, img_w = int(img.shape[0]), int(img.shape[1])
                    grid_roi = (
                        int(img_w * 90 / 1280),
                        int(img_h * 110 / 720),
                        int(img_w * 1190 / 1280),
                        int(img_h * 570 / 720),
                    )
                    grid_toks = self._ocr_region_tokens(roi=grid_roi, min_score=0.55, offset_global=True)
                    has_daruma_basket = is_dokan_daruma_basket_screen(
                        grid_toks,
                        warm_ratio=warm,
                        red_ratio=red,
                        gold_ratio=gold,
                        blue_beads_ratio=blue,
                        img_width=img_w,
                        img_height=img_h,
                    )
                    if has_daruma_basket:
                        logger.info(
                            f'[WelfareDokan] 检测到开盖达摩奖励页 '
                            f'(warm={warm:.2f}, red={red:.2f}, gold={gold:.2f}, blue={blue:.3f}, '
                            f'数值={[t.text for t in grid_toks[:8]]})'
                        )

        if not (has_ui_reward or has_ocr_reward or has_daruma_basket):
            return False

        already_saved = bool(recorder is not None and 'Daruma' in recorder.get('captured_stages', ()))
        if not already_saved:
            # Wait briefly so 2nd-row Daruma reward cards (e.g. guild medals) finish popping open
            sleep(0.7)
            self.screenshot()
            self._capture_dokan_settlement_shot(round_num=round_num, stage='Daruma', recorder=recorder)
        self.device.click_record_clear()
        if not (has_ui_reward and self.ui_reward_appear_click()):
            self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.0)
        sleep(0.6)
        return True

    def _advance_victory_or_closed_daruma(
        self,
        *,
        round_num: int,
        recorder: dict | None = None,
        capture_reward_first: bool = False,
    ) -> None:
        """Click past victory / closed-Daruma screen and immediately check for the opened Daruma basket."""
        if capture_reward_first:
            self._capture_dokan_settlement_shot(round_num=round_num, stage='Reward', recorder=recorder)
        self.device.click_record_clear()
        self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.0)
        sleep(1.1)
        self.screenshot()
        self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=True)

    def _quit_battle_safe(
        self,
        timeout: float = 25.0,
        *,
        round_num: int = 1,
        recorder: dict | None = None,
    ) -> bool:
        """Bounded exit from battle/prepare screen back to dokan lobby."""
        logger.info('[WelfareDokan] 退出当前战斗/准备界面...')
        deadline = time.monotonic() + max(8.0, float(timeout))
        while time.monotonic() < deadline:
            self.screenshot()
            if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder):
                continue
            if (
                self.appear(self.I_RYOU_DOKAN_CENTER_TOP)
                or self.appear(self.I_DOKAN_ABANDONED_TOPPA)
                or self.appear(self.I_RYOU_DOKAN_FINDING_DOKAN)
                or self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
                or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
            ):
                return True
            if self.appear(self.I_RYOU_DOKAN_QUIT_BATTLE_ENSURE) or self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE):
                btn = (
                    self.I_RYOU_DOKAN_QUIT_BATTLE_ENSURE
                    if self.appear(self.I_RYOU_DOKAN_QUIT_BATTLE_ENSURE)
                    else self.I_RYOU_DOKAN_EXIT_ENSURE
                )
                self.click(btn, interval=1.0)
                sleep(0.8)
                continue
            if self._click_ocr_keyword(
                ('确定', '确认'), roi=(520, 340, 960, 560), control_name='道馆_确认退战'
            ):
                sleep(0.8)
                continue
            if self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                self._capture_dokan_settlement_shot(round_num=round_num, stage='Rank', recorder=recorder)
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.5)
                continue
            if (
                self.appear(GeneralBattle.I_WIN)
                or self.appear(GeneralBattle.I_FALSE)
                or self.appear(GeneralBattle.I_REWARD)
                or self.appear(self.I_RYOU_DOKAN_WIN)
                or self.appear(self.I_RYOU_DOKAN_BATTLE_OVER, threshold=0.65)
                or self.appear(GeneralBattle.I_REWARD_GOLD)
            ):
                self._advance_victory_or_closed_daruma(
                    round_num=round_num,
                    recorder=recorder,
                    capture_reward_first=bool(
                        self.appear(GeneralBattle.I_REWARD_GOLD)
                        or self.appear(self.I_RYOU_DOKAN_WIN)
                    ),
                )
                continue
            self.click(self.C_DOKAN_BATTLE_QUIT_AREA, interval=2.2)
            sleep(0.5)
        logger.warning('[WelfareDokan] quit_battle_safe timed out')
        return False

    def _choose_welfare_attack_priority_safe(self, attack_priority: int = 0, timeout: float = 10.0) -> bool:
        """Bounded priority selector (default 0=见习) during gathering."""
        if not self.appear_then_click(self.I_RYOU_DOKAN_ATTACK_PRIORITY, interval=1.5):
            return False
        try:
            target = self._attack_priorities[attack_priority]
        except Exception:
            target = self._attack_priorities[0]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear_then_click(target, interval=1.2):
                logger.info(f'[WelfareDokan] 已选优先攻击档位={attack_priority}')
                return True
            sleep(0.4)
        return False

    def _click_rule_image_bullseye(
        self,
        target: RuleImage,
        *,
        control_name: str,
        jitter: int = 4,
    ) -> tuple[int, int]:
        """Click the exact center (+/- jitter px) of a matched RuleImage.

        Required for 45-degree rotated diamond buttons (e.g. 再战道馆 / 保留赏金)
        whose rectangular roi_front corners fall outside the clickable diamond hitbox.
        """
        cx, cy = target.front_center()
        dx = random.randint(-jitter, jitter) if jitter > 0 else 0
        dy = random.randint(-jitter, jitter) if jitter > 0 else 0
        px, py = int(cx + dx), int(cy + dy)
        self.device.click(x=px, y=py, control_name=control_name)
        return px, py

    def _abandon_and_vote_safe(
        self,
        *,
        want_second_round: bool,
        timeout: float = 240.0,
        round_num: int = 1,
        recorder: dict | None = None,
    ) -> str:
        """Abandon dokan at master phase and vote 再战道馆 (R1) or 保留赏金 (R2).

        Uses bullseye clicks on rotated diamond vote buttons, verifies vote tally
        progression (e.g. ``再战0 -> 再战1``) before stopping retries, and NEVER
        exits early on bottom-bar ``今日可挑战机会：1次`` while the right-side vote
        box is still active.
        Returns one of: ``'returned_map'``, ``'finished'``, ``'won'``, ``'no_permission'``, ``'timeout'``.
        """
        vote_label = '再战道馆' if want_second_round else '保留赏金'
        logger.info(f'[WelfareDokan] 成员已清至馆主阶段，执行放弃突破（后续投票：{vote_label}）')
        self.screenshot()
        self._capture_dokan_settlement_shot(round_num=round_num, stage='Master', recorder=recorder)
        deadline = time.monotonic() + max(30.0, float(timeout))
        voted_abandon = False
        voted_post_abandon = False
        saw_victory = False
        last_abandon_click = 0.0
        last_vote_click = 0.0
        last_finished_ocr = 0.0
        last_vote_ocr_sig = ''
        baseline_target_votes: int | None = None
        post_vote_clicks = 0
        abandon_vote_clicks = 0
        keep_only_frames = 0
        logged_vote_confirmed = False
        logged_vote_cap = False
        logged_btn_changed = False

        while time.monotonic() < deadline:
            self.screenshot()
            self.device.stuck_record_clear()

            # Capture & dismiss opened Daruma / reward / victory / spoils / rank popups BEFORE leaving
            if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=True):
                continue
            if self.appear(GeneralBattle.I_REWARD_GOLD):
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=True
                )
                continue
            if self.appear(self.I_RYOU_DOKAN_WIN) or self.appear(self.I_RYOU_DOKAN_SPOILS_OF_DOKAN):
                saw_victory = True
                logger.info('[WelfareDokan] 检测到本场道馆已突破成功，正在清理结算界面')
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=True
                )
                continue
            if self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                self._capture_dokan_settlement_shot(round_num=round_num, stage='Rank', recorder=recorder)
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.5)
                sleep(0.6)
                continue
            if self.appear(GeneralBattle.I_REWARD) or self.appear(self.I_RYOU_DOKAN_BATTLE_OVER, threshold=0.65):
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=False
                )
                continue

            if self.appear(self.I_RYOU_DOKAN_FINDING_DOKAN):
                self._capture_dokan_settlement_shot(
                    round_num=round_num, stage='VoteSettled', recorder=recorder, overwrite=True
                )
                logger.info('[WelfareDokan] 已返回道馆地图界面')
                return 'returned_map'

            # Confirm modal popups FIRST (in case a confirm modal overlays an active right-side vote box)
            if self.appear(self.I_DOKAN_ABANDONED_TOPPA_ENSURE) or self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE):
                self._capture_dokan_settlement_shot(
                    round_num=round_num,
                    stage=('VoteConfirmModal' if post_vote_clicks > 0 else 'AbandonModal'),
                    recorder=recorder,
                )
                btn = (
                    self.I_DOKAN_ABANDONED_TOPPA_ENSURE
                    if self.appear(self.I_DOKAN_ABANDONED_TOPPA_ENSURE)
                    else self.I_RYOU_DOKAN_EXIT_ENSURE
                )
                self.click(btn, interval=1.2)
                sleep(1.0)
                continue

            # CRITICAL: Inspect right-side vote box BEFORE checking I_RYOU_DOKAN_TODAY_ATTACK_COUNT!
            # Bottom-bar 「今日可挑战机会：1次」 appears immediately after abandon while the 60s
            # post-abandon vote box (保留0 / 再战0) is STILL active on the right.
            vote_tokens = self._ocr_region_tokens(roi=(920, 140, 1280, 420), min_score=0.50, offset_global=True)
            vote_sig = '|'.join(t.text for t in vote_tokens)
            if vote_sig and vote_sig != last_vote_ocr_sig:
                last_vote_ocr_sig = vote_sig
                logger.info(f'[WelfareDokan] 投票区 OCR: {vote_sig}')

            has_battle_again = self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)
            has_keep_bounty = self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
            has_abandon_vote_btn = self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
            has_continue_vote_btn = self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_CONTINUE)
            keep_votes, again_votes = parse_dokan_vote_tallies(vote_tokens)
            ocr_again_pt = find_vote_button_ocr_center(vote_tokens, button='battle_again')
            ocr_keep_pt = find_vote_button_ocr_center(vote_tokens, button='keep_bounty')
            ocr_abandon_pt = find_vote_button_ocr_center(vote_tokens, button='abandon')
            vote_box_active = bool(
                has_battle_again
                or has_keep_bounty
                or has_abandon_vote_btn
                or has_continue_vote_btn
                or is_dokan_vote_box_active(vote_tokens)
            )

            # Step E: Post-abandon vote (再战道馆 vs 保留赏金)
            is_post_abandon_vote = bool(
                has_battle_again
                or has_keep_bounty
                or ocr_again_pt is not None
                or ocr_keep_pt is not None
                or keep_votes is not None
                or again_votes is not None
            )
            if is_post_abandon_vote:
                if post_vote_clicks == 0 and baseline_target_votes is None:
                    baseline_target_votes = again_votes if want_second_round else keep_votes

                vote_confirmed_now = (
                    has_my_vote_registered(
                        vote_tokens,
                        want_second_round=want_second_round,
                        baseline_target_votes=baseline_target_votes,
                    )
                    if post_vote_clicks > 0
                    else is_vote_already_cast_text(vote_tokens)
                )
                if vote_confirmed_now:
                    if not logged_vote_confirmed:
                        logged_vote_confirmed = True
                        voted_post_abandon = True
                        logger.info(
                            f'[WelfareDokan] 已确认投票生效（{vote_label}，保留={keep_votes}，'
                            f'再战={again_votes}），等待投票倒计时结束'
                        )
                        self._capture_dokan_settlement_shot(
                            round_num=round_num, stage='VoteAfter', recorder=recorder, overwrite=True
                        )
                    sleep(1.5)
                    continue

                # If a previous vote click opened a center confirmation dialog, confirm it first
                if post_vote_clicks > 0:
                    center_toks = self._ocr_region_tokens(
                        roi=(260, 140, 1040, 560), min_score=0.50, offset_global=True
                    )
                    if any(k in t.text for t in center_toks for k in ('再战', '保留', '赏金', '放弃')) and self._click_ocr_keyword(
                        ('确定', '确认'), roi=(480, 340, 960, 560), control_name='道馆_确认投票弹窗'
                    ):
                        self._capture_dokan_settlement_shot(
                            round_num=round_num, stage='VoteConfirmModal', recorder=recorder
                        )
                        sleep(1.0)
                        continue

                max_post_clicks = 6 if (baseline_target_votes in (None, 0)) else 2
                if post_vote_clicks < max_post_clicks and (time.monotonic() - last_vote_click) >= 1.8:
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='VoteBefore', recorder=recorder)
                    last_vote_click = time.monotonic()
                    self.device.click_record_clear()
                    clicked_pt: tuple[int, int] | None = None
                    chosen_label = vote_label
                    if want_second_round:
                        if has_battle_again:
                            keep_only_frames = 0
                            clicked_pt = self._click_rule_image_bullseye(
                                self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN, control_name='道馆_再战道馆'
                            )
                        elif ocr_again_pt is not None:
                            keep_only_frames = 0
                            clicked_pt = ocr_again_pt
                            self.device.click(x=clicked_pt[0], y=clicked_pt[1], control_name='道馆_OCR再战道馆')
                        elif post_vote_clicks >= 1:
                            # Already clicked 再战道馆 and the button dimmed/changed state — NEVER click 保留赏金!
                            if not logged_btn_changed:
                                logged_btn_changed = True
                                self._capture_dokan_settlement_shot(
                                    round_num=round_num, stage='VoteAfter', recorder=recorder, overwrite=True
                                )
                                logger.info(
                                    '[WelfareDokan] 已点击再战道馆且按钮状态已变化，绝不误点保留赏金，等待倒计时结束'
                                )
                        elif has_keep_bounty or ocr_keep_pt is not None:
                            keep_only_frames += 1
                            if keep_only_frames >= 3:
                                if has_keep_bounty:
                                    chosen_label = '保留赏金(仅见保留按钮)'
                                    clicked_pt = self._click_rule_image_bullseye(
                                        self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY, control_name='道馆_保留赏金'
                                    )
                                else:
                                    chosen_label = '保留赏金(OCR兜底)'
                                    clicked_pt = ocr_keep_pt
                                    self.device.click(
                                        x=clicked_pt[0], y=clicked_pt[1], control_name='道馆_OCR保留赏金'
                                    )
                    else:
                        if has_keep_bounty:
                            clicked_pt = self._click_rule_image_bullseye(
                                self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY, control_name='道馆_保留赏金'
                            )
                        elif ocr_keep_pt is not None:
                            clicked_pt = ocr_keep_pt
                            self.device.click(x=clicked_pt[0], y=clicked_pt[1], control_name='道馆_OCR保留赏金')
                    if clicked_pt is not None:
                        post_vote_clicks += 1
                        voted_post_abandon = True
                        logger.info(
                            f'[WelfareDokan] 投票选择：{chosen_label}（第 {post_vote_clicks}/{max_post_clicks} 次，'
                            f'靶心坐标={clicked_pt}，当前票数 保留={keep_votes}/再战={again_votes}）'
                        )
                        sleep(1.3)
                        if post_vote_clicks == 1:
                            self.screenshot()
                            self._capture_dokan_settlement_shot(
                                round_num=round_num, stage='VoteClick1', recorder=recorder
                            )
                        continue
                elif post_vote_clicks >= max_post_clicks and not logged_vote_cap:
                    logged_vote_cap = True
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='VoteAfter', recorder=recorder)
                    logger.info(
                        f'[WelfareDokan] 已完成 {post_vote_clicks} 次投票点击（保留={keep_votes}，'
                        f'再战={again_votes}），原地等待投票倒计时结束'
                    )
                sleep(1.0)
                continue

            # Step D: Abandon vote (放弃突破 vs 继续突破)
            if has_abandon_vote_btn or (ocr_abandon_pt is not None and not voted_post_abandon):
                if abandon_vote_clicks < 5 and (time.monotonic() - last_vote_click) >= 1.8:
                    last_vote_click = time.monotonic()
                    self.device.click_record_clear()
                    if has_abandon_vote_btn:
                        pt = self._click_rule_image_bullseye(
                            self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED, control_name='道馆_投票放弃'
                        )
                    else:
                        pt = ocr_abandon_pt
                        self.device.click(x=pt[0], y=pt[1], control_name='道馆_OCR投票放弃')
                    abandon_vote_clicks += 1
                    voted_abandon = True
                    logger.info(f'[WelfareDokan] 放弃投票选择：放弃突破（第 {abandon_vote_clicks} 次，坐标={pt}）')
                sleep(1.0)
                continue

            # Vote box still visible (e.g. waiting after voting): stay put until countdown ends
            if vote_box_active:
                sleep(1.2)
                continue

            # Returned-to-map OCR fallback: catches instant return to Dokan map even when
            # a world-chat marquee overlaps the top of the 「推荐」 tab template.
            if not self.appear(self.I_RYOU_DOKAN_CENTER_TOP) and (
                ('最强' in vote_sig or '推荐' in vote_sig or '荐' in vote_sig) and '万' in vote_sig
            ):
                bl_toks = self._ocr_region_tokens(roi=(0, 560, 440, 720), min_score=0.50, offset_global=True)
                if is_finding_dokan_map_by_ocr(list(vote_tokens) + list(bl_toks)):
                    self._capture_dokan_settlement_shot(
                        round_num=round_num, stage='VoteSettled', recorder=recorder, overwrite=True
                    )
                    logger.info('[WelfareDokan] OCR 确认已返回道馆地图界面（避开弹幕遮挡）')
                    return 'returned_map'

            # Settled lobby checks — ONLY allowed when right-side vote box is completely closed!
            settled_by_template = bool(
                self.appear(self.I_RYOU_DOKAN_CENTER_TOP)
                and (
                    self.appear(self.I_RYOU_DOKAN_TODAY_ATTACK_COUNT, threshold=0.78)
                    or self.appear(self.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_DONE, threshold=0.80)
                )
            )
            settled_by_ocr = False
            settled_won_text = False
            settled_rem: int | None = None
            if (
                not settled_by_template
                and self.appear(self.I_RYOU_DOKAN_CENTER_TOP)
                and (time.monotonic() - last_finished_ocr) >= 3.0
            ):
                last_finished_ocr = time.monotonic()
                img = getattr(self.device, 'image', None)
                img_h = int(img.shape[0]) if img is not None and hasattr(img, 'shape') else 720
                bottom_toks = self._ocr_region_tokens(
                    roi=(240, max(0, img_h - 140), 1060, img_h), min_score=0.50, offset_global=True
                )
                settled_rem = parse_remain_attack_count(bottom_toks, img_height=img_h)
                if settled_rem is not None:
                    settled_by_ocr = True
                    settled_won_text = any(
                        k in t.text for t in bottom_toks for k in ('已挑战成功', '已成功突破', '今日已突破')
                    )

            if settled_by_template or settled_by_ocr:
                # 2-frame clean confirmation: guard against 1-frame flicker during active vote
                # AND give post-bounty Daruma / reward modal 1.2s to finish animating!
                sleep(1.2)
                self.screenshot()
                recheck_vote_toks = self._ocr_region_tokens(
                    roi=(920, 140, 1280, 420), min_score=0.50, offset_global=True
                )
                if (
                    self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)
                    or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
                    or self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
                    or self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_CONTINUE)
                    or is_dokan_vote_box_active(recheck_vote_toks)
                ):
                    logger.info('[WelfareDokan] 二次复核发现投票区仍在倒计时，继续等待结算')
                    continue
                if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=True):
                    pass
                elif self.appear(GeneralBattle.I_REWARD_GOLD) or self.appear(self.I_RYOU_DOKAN_SPOILS_OF_DOKAN):
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='Reward', recorder=recorder)
                    self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.2)
                    sleep(0.8)
                    self.screenshot()
                    self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=True)
                elif recorder is not None and not recorder.get('shots'):
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='Reward', recorder=recorder)
                if voted_post_abandon:
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='VoteAfter', recorder=recorder)
                self._capture_dokan_settlement_shot(
                    round_num=round_num, stage='VoteSettled', recorder=recorder, overwrite=True, with_ocr=True
                )
                if settled_by_ocr:
                    logger.info(f'[WelfareDokan] 底部栏确认本场结算（剩余机会={settled_rem}）')
                else:
                    logger.info('[WelfareDokan] 本场道馆已结算完成')
                return 'won' if (saw_victory or settled_won_text) else 'finished'

            # Step B: Confirm abandon popup / check blocking notices via OCR
            center_tokens = self._ocr_region_tokens(
                roi=(260, 140, 1040, 560), min_score=0.50, offset_global=True
            )
            cat, ntxt = classify_dokan_notice(center_tokens)
            if cat == 'no_permission':
                logger.warning(f'[WelfareDokan] 当前账号无放弃突破权限（{ntxt}），安全退出绝不进攻馆主')
                self._click_ocr_keyword(
                    ('确定', '确认', '取消'), roi=(420, 340, 960, 560), control_name='道馆_关闭无放弃权限提示'
                )
                return 'no_permission'
            if cat == 'abandon_wait':
                logger.info(f'[WelfareDokan] 暂未到可放弃时间（{ntxt}），原地等待后重试放弃（绝不进攻馆主）')
                sleep(4.0)
                continue
            if any(k in t.text for t in center_tokens for k in ('放弃', '再战', '保留', '赏金')):
                if any(k in t.text for t in center_tokens if t.cx >= 480 and t.cy >= 340 for k in ('确定', '确认')):
                    self._capture_dokan_settlement_shot(
                        round_num=round_num,
                        stage=('VoteConfirmModal' if post_vote_clicks > 0 else 'AbandonModal'),
                        recorder=recorder,
                    )
                if self._click_ocr_keyword(
                    ('确定', '确认'), roi=(480, 340, 960, 560), control_name='道馆_确认放弃或投票'
                ):
                    sleep(1.0)
                    continue

            # Step A: Click bottom-left 放弃突破 button (skip if we already voted and are awaiting tally)
            if not voted_abandon and not voted_post_abandon and (time.monotonic() - last_abandon_click) >= 3.0:
                if self.appear(self.I_DOKAN_ABANDONED_TOPPA):
                    last_abandon_click = time.monotonic()
                    self.device.click_record_clear()
                    self.click(self.I_DOKAN_ABANDONED_TOPPA, interval=1.5)
                    sleep(0.8)
                    continue
                if self._click_ocr_keyword(
                    ('放弃突破',), roi=(0, 0, 420, 720), control_name='道馆_点放弃突破'
                ) or self._click_ocr_keyword(
                    ('放弃',), roi=(0, 520, 260, 720), control_name='道馆_点放弃'
                ):
                    last_abandon_click = time.monotonic()
                    self.device.click_record_clear()
                    sleep(0.8)
                    continue

            sleep(1.0)
        self._capture_dokan_debug_shot(f'abandon_timeout_r{round_num}')
        logger.warning('[WelfareDokan] abandon_and_vote_safe reached timeout')
        return 'timeout'

    def _wait_on_dokan_map_until(
        self,
        target_dt: datetime,
        *,
        label: str,
        round_num: int = 1,
        recorder: dict | None = None,
    ) -> bool:
        """Stay idle right on the Dokan map until ``target_dt`` (Shanghai clock) without spending medals.

        Keeps the game session & OAS stuck watchdog healthy and wakes within <= 0.5s
        of ``target_dt`` so 20:30:00 sharp refreshes fire on time.
        """
        last_probe = 0.0
        while True:
            now_sh = now_naive_shanghai()
            remain_sec = (target_dt - now_sh).total_seconds()
            if remain_sec <= 0.0:
                break
            self.device.stuck_record_clear()
            self.device.click_record_clear()
            if (time.monotonic() - last_probe) >= 10.0:
                last_probe = time.monotonic()
                self.screenshot()
                if self._capture_opened_daruma_if_visible(
                    round_num=round_num, recorder=recorder, check_ocr=False
                ):
                    continue
                if self.appear(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE):
                    self.click(self.I_RYOU_DOKAN_DOKAN_INFO_CLOSE, interval=1.5)
                    sleep(0.5)
                    continue
                in_dokan, sc = self._detect_welfare_scene(allow_ocr=False)
                if not in_dokan or sc != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                    in_dokan_ocr, sc_ocr = self._detect_welfare_scene(allow_ocr=True)
                    if not in_dokan_ocr:
                        logger.warning(f'[WelfareDokan] 原地等待「{label}」期间偏离道馆地图，尝试重新进图')
                        ok_back, sc_back = self._goto_dokan_scene_safe(
                            timeout=45.0, round_num=round_num, recorder=recorder
                        )
                        if not ok_back:
                            return False
                        if sc_back != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                            return True
                    elif sc_ocr != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                        # An officer or teammate opened a dokan while we waited: return immediately!
                        logger.info(f'[WelfareDokan] 等待「{label}」期间检测到道馆场景变化: {sc_ocr}')
                        return True
            tick = min(0.4, remain_sec) if remain_sec <= 3.0 else min(2.0, remain_sec - 2.0)
            sleep(max(0.05, tick))

        # Final readiness check right at wake-up
        self.device.stuck_record_clear()
        self.device.click_record_clear()
        self.screenshot()
        return True

    def _reenter_game_after_force_close(
        self,
        *,
        round_num: int = 1,
        recorder: dict | None = None,
        timeout: float = 180.0,
    ) -> str:
        """Relaunch Onmyoji after a Round-1 force-close wait and detect the resulting state.

        Unlike ``Restart.LoginHandler`` (which clicks Cancel on unfinished battles), this
        method explicitly clicks **Yes / Confirm** on ``有未完成的战斗，是否继续`` so any
        remaining members are cleanly finished with our normal loop, or returns ``'yard'``
        when the server already finished all 160 members with no prompt.

        Returns one of: ``'resumed_battle'``, ``'in_dokan'``, ``'yard'``, ``'failed'``.
        """
        from module.login_notices import LoginNotices
        from module.role_profiles import PATTERN, get as role_profile
        from module.role_vision import confirm_entry, is_role_confirmation, kind as vision_kind
        from tasks.GameUi.courtyard_hud import courtyard_controls, town_landmarks
        from tasks.GameUi.game_ui import GameUi
        from tasks.GameUi.page import page_main

        logger.info(f'[WelfareDokan][大退] 静默等待结束，重新拉起阴阳师核查第 {round_num} 场进度...')
        try:
            self.device.app_start()
        except Exception as exc:
            logger.warning(f'[WelfareDokan][大退] 重新拉起游戏异常: {exc}')
            return 'failed'

        sleep(4.0)
        notices = LoginNotices()
        deadline = time.monotonic() + max(60.0, float(timeout))
        title_since: float | None = None
        last_title_tap = 0.0
        last_modal_ocr = 0.0
        clicked_resume = False
        yard_seen_since: float | None = None

        while time.monotonic() < deadline:
            self.device.stuck_record_clear()
            self.device.click_record_clear()
            try:
                self.device.screenshot()
            except Exception:
                sleep(1.5)
                continue
            img = getattr(self.device, 'image', None)
            if img is None or not hasattr(img, 'shape') or len(img.shape) < 3:
                sleep(1.0)
                continue

            # Priority 1: Already inside battle / Dokan / Daruma reward
            if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=False):
                return 'in_dokan'
            if self._is_master_phase_visible(check_ocr=False):
                self._capture_dokan_settlement_shot(round_num=round_num, stage='ForceCloseMaster', recorder=recorder)
                return 'in_dokan'
            if (
                self.appear(self.I_RYOU_DOKAN_FIGHTING, threshold=0.75)
                or self.appear(self.I_RYOU_DOKAN_IN_FIELD)
                or self.appear(self.I_PREPARE_HIGHLIGHT)
            ):
                self._capture_dokan_settlement_shot(round_num=round_num, stage='ForceCloseResumed', recorder=recorder)
                return 'resumed_battle'
            if (
                self.appear(self.I_RYOU_DOKAN_CENTER_TOP)
                or self.appear(self.I_RYOU_DOKAN_FINDING_DOKAN)
                or self.appear(self.I_RYOU_DOKAN_TOPPA_RANK)
                or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)
                or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
                or self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
            ):
                return 'in_dokan'

            bgr = np.ascontiguousarray(img[:, :, ::-1])
            page_kind = vision_kind(bgr)

            # Priority 2: Check 「有未完成的战斗，是否继续」 BEFORE any login-notice dismissal!
            now_m = time.monotonic()
            should_check_modal = (
                page_kind not in ('title', 'role_confirm')
                and (
                    (now_m - last_modal_ocr) >= 1.5
                    or (page_kind == 'yard' and yard_seen_since is None)
                )
            )
            if should_check_modal:
                last_modal_ocr = now_m
                modal_toks = self._ocr_region_tokens(
                    roi=(240, 160, 1040, 560), min_score=0.50, offset_global=True
                )
                if is_unfinished_battle_prompt(modal_toks):
                    self._capture_dokan_settlement_shot(
                        round_num=round_num,
                        stage='ForceCloseResumeModal',
                        recorder=recorder,
                        overwrite=True,
                        with_ocr=True,
                    )
                    pt = find_unfinished_battle_confirm_point(modal_toks) or (745, 435)
                    logger.info(f'[WelfareDokan][大退] 检测到「有未完成的战斗，是否继续」，点击「是」{pt} 接回继续打')
                    self.device.click(x=pt[0], y=pt[1], control_name='道馆_大退重连继续战斗')
                    clicked_resume = True
                    yard_seen_since = None
                    sleep(2.5)
                    continue

            # Priority 3: Title / Role confirm / Town / Clean Yard
            if page_kind == 'title':
                yard_seen_since = None
                if title_since is None:
                    title_since = now_m
                if (now_m - title_since) >= 2.0 and (now_m - last_title_tap) >= 6.0:
                    last_title_tap = now_m
                    logger.info('[WelfareDokan][大退] 标题页点击进入游戏')
                    self.device.click(x=640, y=590, control_name='道馆_大退标题页进入')
                sleep(1.0)
                continue
            title_since = None

            if PATTERN.fullmatch(self.config.config_name) and is_role_confirmation(bgr):
                row = role_profile(self.config.config_name)
                if row is not None:
                    confirm_entry(bgr, row['recognized_name'], row['zone'], row['manual_name'], row['ocr_at_edit'])
                    sleep(2.0)
                    continue

            if town_landmarks(self):
                GameUi(self.config, self.device).goto_page(page_main, timeout=45)
                continue

            if page_kind == 'yard' or courtyard_controls(self):
                if yard_seen_since is None:
                    yard_seen_since = now_m
                    sleep(2.5)
                    continue
                if (now_m - yard_seen_since) >= 2.5:
                    # Final double-check that no delayed unfinished-battle modal popped over the yard
                    recheck_toks = self._ocr_region_tokens(
                        roi=(240, 160, 1040, 560), min_score=0.50, offset_global=True
                    )
                    if is_unfinished_battle_prompt(recheck_toks):
                        self._capture_dokan_settlement_shot(
                            round_num=round_num,
                            stage='ForceCloseResumeModal',
                            recorder=recorder,
                            overwrite=True,
                            with_ocr=True,
                        )
                        pt = find_unfinished_battle_confirm_point(recheck_toks) or (745, 435)
                        logger.info(f'[WelfareDokan][大退] 庭院延迟检测到未完成战斗弹窗，点击「是」{pt}')
                        self.device.click(x=pt[0], y=pt[1], control_name='道馆_大退重连继续战斗')
                        clicked_resume = True
                        yard_seen_since = None
                        sleep(2.5)
                        continue
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='ForceCloseYard', recorder=recorder)
                    return 'yard'

            # Priority 4: Routine login notices (announcements, buff panels, etc.)
            if notices.handle(bgr, lambda x, y: self.device.click(x=x, y=y, control_name='道馆_大退关登录弹窗')):
                sleep(0.8)
                continue

            if clicked_resume:
                sleep(1.2)
            else:
                sleep(1.0)

        self._capture_dokan_debug_shot(f'force_close_reenter_timeout_r{round_num}')
        logger.warning(f'[WelfareDokan][大退] 第 {round_num} 场大退重进游戏超时')
        return 'failed'

    def _fight_welfare_members_loop(
        self,
        round_deadline: float,
        *,
        round_num: int = 1,
        recorder: dict | None = None,
        force_close_after_second_prepare: bool = False,
    ) -> str:
        """Fight consecutive dokan members using locked default lineup.

        NEVER clicks prepare or enters battle once ANY master phase indicator appears.
        Captures the opened Daruma 「获得奖励」 reward grid before dismissing it!
        When ``force_close_after_second_prepare=True``, beats Member #1, waits for Member #2's
        prepare screen, clicks prepare and confirms combat entry, then returns ``'force_close_ready'``.
        """
        mode_tag = '大退托管模式：打完第1个、第2个点准备后大退' if force_close_after_second_prepare else '正常连战模式'
        logger.info(f'[WelfareDokan] 进入成员连战循环（{mode_tag}，使用游戏锁定默认阵容，严格禁打馆主）')
        battles_in_streak = 0
        last_seen_battle_ui = time.monotonic()
        last_fallback_ocr = 0.0
        # Force-close state machine: 0=member1 prepare -> 1=member1 fighting -> 2=member2 prepare -> trigger
        fc_phase = 0
        member1_clicked_at = 0.0
        member1_gone_since = 0.0
        member1_fighting_since = 0.0
        member2_clicked_at = 0.0
        member2_gone_since = 0.0
        while time.monotonic() < round_deadline:
            self.screenshot()
            self.device.stuck_record_add('BATTLE_STATUS_S')

            # Fast (<1ms) Daruma capture: I_UI_REWARD template + 0.4ms HSV tricolor basket check
            if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=False):
                continue

            # HARD LOCK #1: check ALL 4 master templates EVERY single frame (<2ms)
            if self._is_master_phase_visible(check_ocr=False):
                logger.info('[WelfareDokan] 战斗中检测到馆主阶段，立即退战绝不进攻馆主')
                self._capture_dokan_settlement_shot(round_num=round_num, stage='MemberEnd', recorder=recorder)
                self._quit_battle_safe(timeout=25.0, round_num=round_num, recorder=recorder)
                return 'master'

            if self.appear(self.I_RYOU_DOKAN_CENTER_TOP) or self.appear(self.I_RYOU_DOKAN_FINDING_DOKAN):
                self._capture_dokan_settlement_shot(round_num=round_num, stage='MemberEnd', recorder=recorder)
                return 'lobby'

            if (
                self.appear(self.I_RYOU_DOKAN_TOPPA_RANK)
                or self.appear(self.I_RYOU_DOKAN_ABANDONED_TOPPA_ABANDONED)
                or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_KEEP_BOUNTY)
                or self.appear(self.I_RYOU_DOKAN_FAILED_VOTE_BATTLE_AGAIN)
            ):
                self._capture_dokan_settlement_shot(round_num=round_num, stage='MemberEnd', recorder=recorder)
                return 'lobby'

            if (
                self.appear(GeneralBattle.I_WIN)
                or self.appear(GeneralBattle.I_FALSE)
                or self.appear(GeneralBattle.I_REWARD)
                or self.appear(self.I_RYOU_DOKAN_WIN)
                or self.appear(self.I_RYOU_DOKAN_SPOILS_OF_DOKAN)
                or self.appear(self.I_RYOU_DOKAN_BATTLE_OVER, threshold=0.65)
                or self.appear(GeneralBattle.I_REWARD_GOLD)
            ):
                last_seen_battle_ui = time.monotonic()
                self._advance_victory_or_closed_daruma(
                    round_num=round_num,
                    recorder=recorder,
                    capture_reward_first=bool(
                        self.appear(GeneralBattle.I_REWARD_GOLD)
                        or self.appear(self.I_RYOU_DOKAN_SPOILS_OF_DOKAN)
                        or self.appear(self.I_RYOU_DOKAN_WIN)
                    ),
                )
                continue

            # Active member combat: keep loop light (<5ms/frame) so CPU stays free and sweep runs fast
            if self.appear(self.I_RYOU_DOKAN_FIGHTING, threshold=0.75):
                now_f = time.monotonic()
                last_seen_battle_ui = now_f
                if force_close_after_second_prepare:
                    if fc_phase == 0:
                        fc_phase = 1
                        member1_fighting_since = now_f
                        logger.info('[WelfareDokan][大退] 第 1 个成员已进入战斗，等待打完进入第 2 个成员准备界面...')
                    elif fc_phase == 2 and member2_clicked_at > 0.0:
                        self._capture_dokan_settlement_shot(
                            round_num=round_num, stage='ForceCloseTrigger', recorder=recorder
                        )
                        logger.info(
                            f'[WelfareDokan][大退] 第 2 个成员已点准备并确认进入战斗（场次=R{round_num}），立即大退托管'
                        )
                        return 'force_close_ready'
                sleep(0.2)
                continue

            # Ready for next member battle — templates already checked above;
            # run focused master-badge OCR on first lobby entry OR near-threshold master match!
            has_in_field = self.appear(self.I_RYOU_DOKAN_IN_FIELD)
            has_prepare = (not has_in_field) and self.appear(self.I_PREPARE_HIGHLIGHT)
            if has_in_field or has_prepare:
                now_p = time.monotonic()
                last_seen_battle_ui = now_p
                master_prepare_near = (
                    getattr(self.I_RYOU_DOKAN_BATTLE_MASTER_FIRST, 'score', -1.0) >= 0.62
                    or getattr(self.I_RYOU_DOKAN_BATTLE_MASTER_SECOND, 'score', -1.0) >= 0.62
                )
                if battles_in_streak == 0 or master_prepare_near:
                    badge_toks = self._ocr_region_tokens(roi=(1040, 160, 1275, 275), min_score=0.55)
                    if is_master_phase_text(badge_toks):
                        logger.info('[WelfareDokan] 准备界面 OCR 检测到馆主，立即中止并退出')
                        self._capture_dokan_settlement_shot(round_num=round_num, stage='MemberEnd', recorder=recorder)
                        self._quit_battle_safe(timeout=25.0, round_num=round_num, recorder=recorder)
                        return 'master'
                if battles_in_streak == 0:
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='BattleStart', recorder=recorder)

                if force_close_after_second_prepare and fc_phase == 1 and (now_p - member1_fighting_since) >= 1.5:
                    fc_phase = 2
                    member2_clicked_at = 0.0
                    member2_gone_since = 0.0
                    self._capture_dokan_settlement_shot(
                        round_num=round_num, stage='ForceCloseM2Prep', recorder=recorder
                    )
                    logger.info('[WelfareDokan][大退] 第 1 个成员已击败，进入第 2 个成员准备界面，点准备后大退')

                if force_close_after_second_prepare:
                    if fc_phase == 0:
                        member1_gone_since = 0.0
                    elif fc_phase == 2:
                        member2_gone_since = 0.0

                self.device.click_record_clear()
                clicked_now = (
                    self.click(self.I_RYOU_DOKAN_IN_FIELD, interval=0.3)
                    if has_in_field
                    else self.click(self.I_PREPARE_HIGHLIGHT, interval=0.3)
                )
                if clicked_now:
                    if force_close_after_second_prepare:
                        if fc_phase == 0 and member1_clicked_at <= 0.0:
                            member1_clicked_at = now_p
                        elif fc_phase == 2 and member2_clicked_at <= 0.0:
                            member2_clicked_at = now_p
                    battles_in_streak += 1
                sleep(0.15)
                continue

            # Transition detection when prepare button vanished continuously after clicking
            if force_close_after_second_prepare:
                now_t = time.monotonic()
                if fc_phase == 0 and member1_clicked_at > 0.0:
                    if member1_gone_since <= 0.0:
                        member1_gone_since = now_t
                    elif (now_t - member1_gone_since) >= 1.2:
                        fc_phase = 1
                        member1_fighting_since = member1_gone_since
                        logger.info('[WelfareDokan][大退] 第 1 个成员准备按钮已消失，判定开战中，等待第 2 个成员...')
                elif fc_phase == 2 and member2_clicked_at > 0.0:
                    if member2_gone_since <= 0.0:
                        member2_gone_since = now_t
                    elif (now_t - member2_gone_since) >= 1.0:
                        self._capture_dokan_settlement_shot(
                            round_num=round_num, stage='ForceCloseTrigger', recorder=recorder
                        )
                        logger.info(
                            f'[WelfareDokan][大退] 第 2 个成员已点准备进入战斗（场次=R{round_num}），立即大退托管'
                        )
                        return 'force_close_ready'

            # Stalled/unrecognized screen fallback (>=6s without battle/prepare UI): run full OCR safety check
            now_m = time.monotonic()
            if (now_m - last_seen_battle_ui) >= 6.0 and (now_m - last_fallback_ocr) >= 4.0:
                last_fallback_ocr = now_m
                if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=True):
                    last_seen_battle_ui = time.monotonic()
                    continue
                if self._is_master_phase_visible(check_ocr=True):
                    logger.info('[WelfareDokan] 兜底 OCR 检测到馆主阶段，立即退战绝不进攻馆主')
                    self._quit_battle_safe(timeout=25.0, round_num=round_num, recorder=recorder)
                    return 'master'
                br_toks = self._ocr_region_tokens(roi=(1060, 500, 1280, 700), min_score=0.60, offset_global=True)
                prep_tok = next((t for t in br_toks if '准备' in t.text), None)
                if prep_tok is not None:
                    last_seen_battle_ui = time.monotonic()
                    self.device.click_record_clear()
                    self.device.click(
                        x=int(round(prep_tok.cx)),
                        y=int(round(prep_tok.cy)),
                        control_name='道馆_OCR点准备',
                    )
                    battles_in_streak += 1
                    sleep(0.4)
                    continue

            sleep(0.2)
        self._capture_dokan_settlement_shot(round_num=round_num, stage='MemberEnd', recorder=recorder)
        return 'timeout'

    def _run_welfare_dokan_round(
        self,
        *,
        want_second_round: bool,
        timeout: float = 42 * 60,
        round_num: int = 1,
        recorder: dict | None = None,
        force_close_enable: bool = False,
        force_close_wait_min: int = 10,
    ) -> str:
        """Execute one full welfare dokan round: gather -> sweep (or force-close) members -> abandon at master."""
        round_deadline = time.monotonic() + float(timeout)
        priority_selected = False
        saw_victory = False
        force_close_done = False
        resume_fight_started_at = 0.0
        out_timer = Timer(45)
        last_scene_ocr = 0.0

        while time.monotonic() < round_deadline:
            self.screenshot()
            if self._capture_opened_daruma_if_visible(round_num=round_num, recorder=recorder, check_ocr=False):
                continue
            if self.appear(GeneralBattle.I_REWARD_GOLD):
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=True
                )
                continue
            if self.appear(GeneralBattle.I_REWARD):
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=False
                )
                continue

            do_scene_ocr = (time.monotonic() - last_scene_ocr) >= 3.0
            if do_scene_ocr:
                last_scene_ocr = time.monotonic()
            in_dokan, scene = self._detect_welfare_scene(allow_ocr=do_scene_ocr)

            if not in_dokan:
                if not out_timer.started():
                    out_timer.start()
                if out_timer.reached():
                    self._capture_dokan_debug_shot(f'left_scene_r{round_num}')
                    logger.warning('[WelfareDokan] 长时间不在道馆场景，结束本场循环')
                    return 'won' if saw_victory else 'left_scene'
                sleep(1.2)
                continue
            out_timer.clear()

            if scene == DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                return 'returned_map'

            if scene == DokanScene.RYOU_DOKAN_SCENE_FINISHED:
                return 'won' if saw_victory else 'finished'

            if scene == DokanScene.RYOU_DOKAN_SCENE_FOUND_DOKAN:
                self.enter_dokan()
                sleep(1.0)
                continue

            if scene in (DokanScene.RYOU_DOKAN_SCENE_ABANDON_VOTE, DokanScene.RYOU_DOKAN_SCENE_FAILED_VOTE):
                ab_res = self._abandon_and_vote_safe(
                    want_second_round=want_second_round,
                    timeout=240.0,
                    round_num=round_num,
                    recorder=recorder,
                )
                if ab_res in ('returned_map', 'finished', 'won', 'no_permission', 'timeout'):
                    return ab_res
                continue

            if scene == DokanScene.RYOU_DOKAN_SCENE_WIN:
                saw_victory = True
                logger.info('[WelfareDokan] 检测到道馆突破胜利/战利品界面，点击继续结算')
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=True
                )
                continue

            if scene == DokanScene.RYOU_DOKAN_SCENE_TOPPA_RANK:
                self._capture_dokan_settlement_shot(round_num=round_num, stage='Rank', recorder=recorder)
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=1.5)
                sleep(0.6)
                continue

            if scene == DokanScene.RYOU_DOKAN_SCENE_BATTLE_OVER:
                self._advance_victory_or_closed_daruma(
                    round_num=round_num, recorder=recorder, capture_reward_first=False
                )
                continue

            # HARD NO-MASTER CHECK in lobby/battle before any offensive click
            if (
                scene in (
                    DokanScene.RYOU_DOKAN_SCENE_BOSS_WAITING,
                    DokanScene.RYOU_DOKAN_SCENE_MASTER_BATTLING,
                    DokanScene.RYOU_DOKAN_SCENE_BATTLE_MASTER_FIRST,
                    DokanScene.RYOU_DOKAN_SCENE_BATTLE_MASTER_SECOND,
                )
                or self._is_master_phase_visible(check_ocr=(scene != DokanScene.RYOU_DOKAN_SCENE_GATHERING))
            ):
                if scene in (
                    DokanScene.RYOU_DOKAN_SCENE_BATTLE_MASTER_FIRST,
                    DokanScene.RYOU_DOKAN_SCENE_BATTLE_MASTER_SECOND,
                    DokanScene.RYOU_DOKAN_SCENE_IN_FIELD,
                ):
                    self._quit_battle_safe(timeout=25.0, round_num=round_num, recorder=recorder)
                ab_res = self._abandon_and_vote_safe(
                    want_second_round=want_second_round,
                    timeout=240.0,
                    round_num=round_num,
                    recorder=recorder,
                )
                return ab_res

            if scene == DokanScene.RYOU_DOKAN_SCENE_GATHERING:
                if not priority_selected:
                    self._choose_welfare_attack_priority_safe(attack_priority=0, timeout=10.0)
                    priority_selected = True
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='Gather', recorder=recorder)
                self.device.click_record_clear()
                self.device.stuck_record_clear()
                sleep(1.5)
                continue

            if scene == DokanScene.RYOU_DOKAN_SCENE_START_CHALLENGE:
                if not self.appear_then_click(self.I_RYOU_DOKAN_START_CHALLENGE, interval=1.5):
                    self._click_ocr_keyword(
                        ('挑战', '进攻'), roi=(1020, 510, 1280, 690), control_name='道馆_OCR点挑战成员'
                    )
                sleep(0.8)
                continue

            if scene in (DokanScene.RYOU_DOKAN_SCENE_IN_FIELD, DokanScene.RYOU_DOKAN_SCENE_FIGHTING):
                if force_close_done and resume_fight_started_at <= 0.0:
                    resume_fight_started_at = time.monotonic()
                    if isinstance(recorder, dict) and isinstance(recorder.get('force_close_report'), dict):
                        recorder['force_close_report']['finished_on_return'] = False
                outcome = self._fight_welfare_members_loop(
                    round_deadline,
                    round_num=round_num,
                    recorder=recorder,
                    force_close_after_second_prepare=bool(force_close_enable and not force_close_done),
                )
                if force_close_done and resume_fight_started_at > 0.0 and outcome in ('master', 'lobby', 'timeout'):
                    extra_sec = max(1, int(round(time.monotonic() - resume_fight_started_at)))
                    resume_fight_started_at = 0.0
                    if isinstance(recorder, dict) and isinstance(recorder.get('force_close_report'), dict):
                        prev_extra = int(recorder['force_close_report'].get('extra_finish_seconds') or 0)
                        total_extra = prev_extra + extra_sec
                        recorder['force_close_report']['extra_finish_seconds'] = total_extra
                        suggested_min = int(force_close_wait_min) + max(1, (total_extra + 59) // 60)
                        logger.info(
                            f'[WelfareDokan][大退统计] 第 {round_num} 场大退等 {force_close_wait_min} 分钟重进时未打完，'
                            f'续打补清耗时 {total_extra} 秒（建议后续可将等待调至约 {suggested_min} 分钟）'
                        )
                if outcome == 'force_close_ready':
                    force_close_done = True
                    if not want_second_round:
                        # Final round of the day: force-stop and finish immediately (mail delivers rewards)
                        if isinstance(recorder, dict):
                            recorder['force_close_report'] = {
                                'round': int(round_num),
                                'mode': 'final_round_no_wait',
                                'triggered_at': now_naive_shanghai().strftime('%H:%M:%S'),
                            }
                        logger.info(
                            f'[WelfareDokan][大退] 第 {round_num} 场（末场）已触发大退托管，直接关闭游戏并交由邮件自动发奖'
                        )
                        try:
                            self.device.app_stop()
                            sleep(1.5)
                        except Exception as exc:
                            logger.warning(f'[WelfareDokan][大退] 末场停止游戏异常（将由调度收尾补停）: {exc}')
                        self.force_quit_handoff = True
                        return 'force_closed_final'

                    # Round 1: force-stop, wait silently for N minutes (default 10m), then re-enter for abandon + vote
                    wait_sec = max(180, int(force_close_wait_min) * 60)
                    triggered_at_str = now_naive_shanghai().strftime('%H:%M:%S')
                    wake_str = (now_naive_shanghai() + timedelta(seconds=wait_sec)).strftime('%H:%M:%S')
                    logger.info(
                        f'[WelfareDokan][大退] 第 {round_num} 场已触发大退托管，关闭游戏并静默等待 '
                        f'{force_close_wait_min} 分钟（预计 {wake_str} 重新上线检查并放弃再战）'
                    )
                    try:
                        self.device.app_stop()
                    except Exception as exc:
                        logger.warning(f'[WelfareDokan][大退] 停止游戏进程异常: {exc}')
                    wait_end = time.monotonic() + wait_sec
                    while time.monotonic() < wait_end:
                        self.device.stuck_record_clear()
                        self.device.click_record_clear()
                        sleep(min(5.0, max(0.5, wait_end - time.monotonic())))

                    round_deadline = max(round_deadline, time.monotonic() + 30 * 60)
                    out_timer.clear()
                    re_status = self._reenter_game_after_force_close(
                        round_num=round_num, recorder=recorder, timeout=180.0
                    )
                    reentered_at_str = now_naive_shanghai().strftime('%H:%M:%S')
                    if isinstance(recorder, dict):
                        recorder['force_close_report'] = {
                            'round': int(round_num),
                            'wait_minutes': int(force_close_wait_min),
                            'triggered_at': triggered_at_str,
                            'reentered_at': reentered_at_str,
                            'reenter_status': re_status,
                            'finished_on_return': (re_status in ('yard', 'in_dokan')),
                            'extra_finish_seconds': 0,
                        }
                    if re_status == 'resumed_battle':
                        resume_fight_started_at = time.monotonic()
                        logger.info(
                            f'[WelfareDokan][大退统计] 第 {round_num} 场大退等 {force_close_wait_min} 分钟重进：'
                            f'未打完（弹出未完成战斗提示并已点「是」续打，将记录补清耗时）'
                        )
                        continue
                    if re_status == 'in_dokan':
                        logger.info(
                            f'[WelfareDokan][大退统计] 第 {round_num} 场大退等 {force_close_wait_min} 分钟重进：'
                            f'已全部打完（重进已在道馆内，直接走放弃与投票流程）'
                        )
                        continue
                    if re_status == 'yard':
                        logger.info(
                            f'[WelfareDokan][大退统计] 第 {round_num} 场大退等 {force_close_wait_min} 分钟重进：'
                            f'已全部打完（无未完成战斗弹窗，进道馆执行放弃与投票）'
                        )
                        ok_back, _ = self._goto_dokan_scene_safe(
                            timeout=75.0, round_num=round_num, recorder=recorder
                        )
                        if ok_back:
                            continue
                        self._capture_dokan_debug_shot(f'force_close_goto_dokan_fail_r{round_num}')
                        return 'timeout'
                    return 'timeout'

                if outcome == 'master':
                    ab_res = self._abandon_and_vote_safe(
                        want_second_round=want_second_round,
                        timeout=240.0,
                        round_num=round_num,
                        recorder=recorder,
                    )
                    return ab_res
                continue

            if scene == DokanScene.RYOU_DOKAN_SCENE_CD:
                self.device.click_record_clear()
                self.device.stuck_record_clear()
                sleep(2.0)
                continue

            sleep(1.0)
        if not saw_victory:
            self._capture_dokan_debug_shot(f'round_timeout_r{round_num}')
        return 'won' if saw_victory else 'timeout'

    def _run_welfare_dokan(self, cfg: Dokan) -> None:
        """Main entry point for 鑫鑫子福利寮道馆 mode.

        Default cadence:
        - ``patrol_start_time`` (20:25): log in, enter Dokan map, auto-build own Dokan if needed,
          and stage on map without spending medals.
        - ``refresh_start_time`` (20:30): start Wave 1 on the dot (3 fresh refreshes).
        - Between unsuccessful waves: pause ``patrol_interval_minutes`` (2 min) right on the map,
          then run the next 3-refresh wave until both rounds complete or window ends.
        """
        wcfg = cfg.welfare_dokan_config
        patrol_weekdays = parse_patrol_weekdays(getattr(wcfg, 'patrol_weekdays', None))
        start_hm = parse_hm(wcfg.patrol_start_time, (20, 25))
        refresh_hm = parse_hm(getattr(wcfg, 'refresh_start_time', None), (20, 30))
        end_hm = parse_hm(wcfg.patrol_end_time, (21, 20))
        interval_min = max(1, int(wcfg.patrol_interval_minutes or 2))
        daily_max_rounds = max(1, min(2, int(wcfg.daily_max_rounds or 2)))
        badge_kw = str(getattr(wcfg, 'badge_keyword', '鑫') or '鑫').strip() or '鑫'
        force_close_enable = bool(getattr(wcfg, 'force_close_battle_enable', True))
        force_close_wait_min = max(3, min(25, int(getattr(wcfg, 'force_close_wait_minutes', 10) or 10)))

        now = now_naive_shanghai()
        cfg.attack_count_config.init_attack_count(callback=self.config.save)
        today_str = now.strftime('%Y-%m-%d')
        entry_round2_grace = (
            25
            if (
                daily_max_rounds >= 2
                and str(getattr(cfg.attack_count_config, 'attack_date', '')) == today_str
                and int(getattr(cfg.attack_count_config, 'remain_attack_count', 2)) == 1
            )
            else 0
        )
        next_dt, in_window, reason = compute_welfare_patrol_next_run(
            now,
            start_hm=start_hm,
            end_hm=end_hm,
            interval_min=interval_min,
            peak_start_hm=refresh_hm,
            peak_interval_min=interval_min,
            round2_grace_min=entry_round2_grace,
            allowed_weekdays=patrol_weekdays,
        )
        if not in_window:
            self.set_next_run(task='Dokan', target=next_dt, server=False)
            next_lbl = format_next_patrol_day_label(now, next_dt)
            if reason == 'weekday_skipped':
                self.result_message = (
                    f'今日（{format_weekday_cn(now)}）不在福利寮道馆计划日（{format_patrol_weekdays_cn(patrol_weekdays)}）内，'
                    f'已排至 {next_lbl}'
                )
            elif reason == 'before_window':
                self.result_message = (
                    f'未到 {start_hm[0]:02d}:{start_hm[1]:02d} 福利寮进场准备时间，'
                    f'已排至 {next_lbl}'
                )
            else:
                self.result_message = (
                    f'已过 {end_hm[0]:02d}:{end_hm[1]:02d} 停止巡检时间，'
                    f'已排至 {next_lbl}'
                )
            logger.info(self.result_message)
            raise TaskEnd('Dokan')

        entry_recorder = {'captured_stages': set(), 'shots': [], 'ocr_extracts': {}}
        in_dokan, scene = self._goto_dokan_scene_safe(timeout=75.0, round_num=1, recorder=entry_recorder)
        if not in_dokan:
            self._goto_main_safe(timeout=35.0)
            now_fail = now_naive_shanghai()
            retry_dt, _, _ = compute_welfare_patrol_next_run(
                now_fail,
                start_hm=start_hm,
                end_hm=end_hm,
                interval_min=interval_min,
                peak_start_hm=refresh_hm,
                peak_interval_min=interval_min,
                allowed_weekdays=patrol_weekdays,
            )
            self.set_next_run(task='Dokan', target=retry_dt, server=False)
            self.result_message = f'进入道馆界面超时，已排至 {format_next_patrol_day_label(now_fail, retry_dt)} 再试'
            logger.warning(self.result_message)
            raise TaskEnd('Dokan')

        rounds_completed = 0
        opened_guilds: list[str] = []
        fc_timing_notes: list[str] = []
        completed_today = False
        won_dokan_today = False
        force_closed_final = False
        abandon_blocked_note = ''
        fatal_today_note = ''
        last_patrol_note = ''
        last_known_remain: int | None = None
        last_cooldown_sec: int | None = None
        own_dokan_ready = False
        total_waves_run = 0

        while rounds_completed < daily_max_rounds:
            self.screenshot()
            in_dokan, scene = self._detect_welfare_scene(allow_ocr=True)
            if not in_dokan:
                in_dokan, scene = self._goto_dokan_scene_safe(
                    timeout=40.0, round_num=rounds_completed + 1, recorder=entry_recorder
                )
                if not in_dokan:
                    break

            if scene == DokanScene.RYOU_DOKAN_SCENE_FINISHED:
                remain = self._read_welfare_remain_attack_count()
                if remain is not None:
                    last_known_remain = remain
                    cfg.attack_count_config.set_attack_count(remain, self.config.save)
                if remain == 0 or (remain is not None and remain <= max(0, 2 - daily_max_rounds)):
                    completed_today = True
                    break
                # Still has attempts left after Round 1: exit finished lobby cleanly back to dokan map.
                # After clicking confirm, wait up to 5s for the scene transition so we never double-click
                # I_RYOU_DOKAN_DOKAN_QUIT and back all the way out to page_guild!
                self._capture_dokan_settlement_shot(
                    round_num=max(1, rounds_completed), stage='LobbyExitBefore', recorder=entry_recorder
                )
                exit_deadline = time.monotonic() + 18.0
                left_finished = False
                confirmed_exit_at = 0.0
                while time.monotonic() < exit_deadline:
                    self.screenshot()
                    _, sc_now = self._detect_welfare_scene(allow_ocr=False)
                    if sc_now != DokanScene.RYOU_DOKAN_SCENE_FINISHED:
                        left_finished = True
                        self._capture_dokan_settlement_shot(
                            round_num=max(1, rounds_completed),
                            stage='LobbyExitAfter',
                            recorder=entry_recorder,
                            overwrite=True,
                        )
                        break
                    if self.appear(self.I_RYOU_DOKAN_EXIT_ENSURE):
                        self.click(self.I_RYOU_DOKAN_EXIT_ENSURE, interval=1.2)
                        confirmed_exit_at = time.monotonic()
                        sleep(1.5)
                        continue
                    if self._click_ocr_keyword(
                        ('确定', '确认'), roi=(480, 340, 960, 560), control_name='道馆_确认退回地图'
                    ):
                        confirmed_exit_at = time.monotonic()
                        sleep(1.5)
                        continue
                    if confirmed_exit_at > 0.0 and (time.monotonic() - confirmed_exit_at) < 5.0:
                        sleep(0.8)
                        continue
                    if self.appear(self.I_RYOU_DOKAN_DOKAN_QUIT):
                        self.click(self.I_RYOU_DOKAN_DOKAN_QUIT, interval=2.2)
                        sleep(0.9)
                        continue
                    sleep(0.6)
                if left_finished:
                    continue
                break

            if scene == DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                remain = self._read_welfare_remain_attack_count()
                if remain is not None:
                    last_known_remain = remain
                    cfg.attack_count_config.set_attack_count(remain, self.config.save)
                if remain == 0 or (remain is not None and remain <= max(0, 2 - daily_max_rounds)):
                    completed_today = True
                    break

                round_num = 2 if (remain == 1 or rounds_completed >= 1) else 1
                recorder = {'captured_stages': set(), 'shots': [], 'ocr_extracts': {}}
                cur_r2_grace = 25 if (round_num >= 2 or entry_round2_grace > 0) else 0
                self._capture_dokan_settlement_shot(round_num=round_num, stage='EntryMap', recorder=recorder)

                # Pre-check & build own Dokan right after entering map (BEFORE 20:30:00 and before R2!)
                if not own_dokan_ready:
                    self._last_cooldown_seconds = None
                    full_toks = self._ocr_region_tokens(min_score=0.45)
                    ready, create_note, fatal_today = self._ensure_own_dokan_created(full_toks)
                    if not ready:
                        cd_from_create = getattr(self, '_last_cooldown_seconds', None)
                        if cd_from_create is not None:
                            last_cooldown_sec = cd_from_create
                        if fatal_today:
                            completed_today = True
                            fatal_today_note = create_note
                        else:
                            last_patrol_note = create_note
                        break
                    own_dokan_ready = True

                # Pre-stage wait (e.g. 20:25 -> 20:30:00 sharp) right on the Dokan map
                start_with_refresh = False
                wait_dt, wave_action = compute_welfare_wave_wait(
                    now_naive_shanghai(),
                    refresh_start_hm=refresh_hm,
                    end_hm=end_hm,
                    wave_pause_min=interval_min,
                    round2_grace_min=cur_r2_grace,
                    after_wave=False,
                )
                if wave_action == 'stop_window_ended':
                    break
                if wave_action == 'prestage_wait' and wait_dt is not None:
                    logger.info(
                        f'[WelfareDokan] 已提前进场就位（剩余机会={remain}次），'
                        f'道馆地图原地待命，等待 {wait_dt.strftime("%H:%M:%S")} 准时开刷'
                    )
                    if not self._wait_on_dokan_map_until(
                        wait_dt, label='准时开刷', round_num=round_num, recorder=recorder
                    ):
                        self._capture_dokan_debug_shot(f'wait_map_lost_r{round_num}')
                        last_patrol_note = '待命期间偏离道馆地图'
                        break
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='PreStageEnd', recorder=recorder)
                    # Re-check scene in case a teammate opened a dokan while we staged
                    _, sc_after_wait = self._detect_welfare_scene(allow_ocr=True)
                    if sc_after_wait != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                        continue
                    start_with_refresh = True

                # In-place wave loop: 刷 N 次（默认 3 次） -> 原地停 M 分钟（默认 2 分钟） -> 继续刷
                started_info: str | None = None
                stop_outer = False
                while True:
                    total_waves_run += 1
                    self._last_opened_welfare_meta = {}
                    self._last_cooldown_seconds = None
                    logger.info(
                        f'[WelfareDokan] 开始第 {total_waves_run} 波搜寮'
                        f'（场次=R{round_num}, 首刷即换={start_with_refresh}）'
                    )
                    status, info = self._find_and_start_welfare_dokan(
                        wcfg,
                        round_num=round_num,
                        recorder=recorder,
                        start_with_refresh=start_with_refresh,
                        own_dokan_ready=own_dokan_ready,
                    )
                    if status == 'started':
                        started_info = info
                        break
                    if status == 'fatal_today':
                        completed_today = True
                        fatal_today_note = info
                        stop_outer = True
                        break
                    if status == 'no_medals':
                        completed_today = True
                        fatal_today_note = info
                        last_patrol_note = info
                        stop_outer = True
                        break

                    last_patrol_note = info
                    self._capture_dokan_settlement_shot(round_num=round_num, stage='WaveNoTarget', recorder=recorder)
                    cd_sec = getattr(self, '_last_cooldown_seconds', None) if status == 'cooldown' else None
                    if cd_sec is not None:
                        last_cooldown_sec = cd_sec
                    pause_dt, pause_action = compute_welfare_wave_wait(
                        now_naive_shanghai(),
                        refresh_start_hm=refresh_hm,
                        end_hm=end_hm,
                        wave_pause_min=interval_min,
                        round2_grace_min=cur_r2_grace,
                        cooldown_seconds=cd_sec,
                        after_wave=True,
                    )
                    if pause_action != 'wave_pause' or pause_dt is None:
                        stop_outer = True
                        break
                    logger.info(
                        f'[WelfareDokan] 第 {total_waves_run} 波未见达标福利寮（{info}），'
                        f'道馆地图原地停待至 {pause_dt.strftime("%H:%M:%S")} 继续下一波刷新'
                    )
                    if not self._wait_on_dokan_map_until(
                        pause_dt,
                        label=f'第{total_waves_run + 1}波刷新',
                        round_num=round_num,
                        recorder=recorder,
                    ):
                        stop_outer = True
                        break
                    _, sc_after_pause = self._detect_welfare_scene(allow_ocr=True)
                    if sc_after_pause != DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN:
                        break
                    start_with_refresh = True

                if stop_outer:
                    break
                if started_info is None:
                    # Scene changed while waiting (e.g. teammate opened dokan) — let outer loop handle it
                    continue

                opened_guilds.append(started_info)
                want_second = should_vote_battle_again(
                    remain_before_round=remain,
                    rounds_completed_before=rounds_completed,
                    daily_max_rounds=daily_max_rounds,
                )
                round_outcome = self._run_welfare_dokan_round(
                    want_second_round=want_second,
                    round_num=round_num,
                    recorder=recorder,
                    force_close_enable=force_close_enable,
                    force_close_wait_min=force_close_wait_min,
                )
                self._append_dokan_round_record(
                    round_num=round_num,
                    target_meta=getattr(self, '_last_opened_welfare_meta', {}) or {'guild_name': started_info},
                    outcome=round_outcome,
                    recorder=recorder,
                )
                fc_note = format_force_close_timing_note(recorder.get('force_close_report'))
                if fc_note:
                    fc_timing_notes.append(fc_note)
                rounds_completed += 1
                own_dokan_ready = False
                if round_outcome == 'force_closed_final':
                    force_closed_final = True
                    completed_today = True
                    break
                if round_outcome == 'won':
                    won_dokan_today = True
                    completed_today = True
                    break
                if round_outcome in ('no_permission', 'timeout'):
                    abandon_blocked_note = (
                        '到达馆主阶段但无放弃权限，已安全退出未打馆主'
                        if round_outcome == 'no_permission'
                        else '到达馆主阶段放弃超时，已安全退出未打馆主'
                    )
                    break
                sleep(2.0)
                continue

            # Already inside an active dokan (e.g. recovered mid-round or opened by officer)
            saved_remain = (
                int(getattr(cfg.attack_count_config, 'remain_attack_count', 2))
                if str(getattr(cfg.attack_count_config, 'attack_date', '')) == today_str
                else None
            )
            # Opening Round 1 decremented remain 2 -> 1; opening Round 2 decremented 1 -> 0.
            inferred_remain_before = (saved_remain + 1) if saved_remain is not None else None
            want_second = should_vote_battle_again(
                remain_before_round=inferred_remain_before,
                rounds_completed_before=rounds_completed,
                daily_max_rounds=daily_max_rounds,
            )
            opened_guilds.append('进行中道馆')
            round_num = 2 if (saved_remain == 0 or rounds_completed >= 1) else 1
            recorder = {'captured_stages': set(), 'shots': [], 'ocr_extracts': {}}
            round_outcome = self._run_welfare_dokan_round(
                want_second_round=want_second,
                round_num=round_num,
                recorder=recorder,
                force_close_enable=force_close_enable,
                force_close_wait_min=force_close_wait_min,
            )
            self._append_dokan_round_record(
                round_num=round_num,
                target_meta={'guild_name': '进行中道馆'},
                outcome=round_outcome,
                recorder=recorder,
            )
            fc_note = format_force_close_timing_note(recorder.get('force_close_report'))
            if fc_note:
                fc_timing_notes.append(fc_note)
            rounds_completed += 1
            own_dokan_ready = False
            if round_outcome == 'force_closed_final':
                force_closed_final = True
                completed_today = True
                break
            if round_outcome == 'won':
                won_dokan_today = True
                completed_today = True
                break
            if round_outcome in ('no_permission', 'timeout'):
                abandon_blocked_note = (
                    '到达馆主阶段但无放弃权限，已安全退出未打馆主'
                    if round_outcome == 'no_permission'
                    else '到达馆主阶段放弃超时，已安全退出未打馆主'
                )
                break
            sleep(2.0)

        if not force_closed_final:
            self._goto_main_safe(timeout=45.0)
        now_done = now_naive_shanghai()
        done_today = completed_today or (rounds_completed >= daily_max_rounds)
        round2_pending = (not done_today) and (
            rounds_completed >= 1 or last_known_remain == 1 or entry_round2_grace > 0
        )
        next_dt, _, next_reason = compute_welfare_patrol_next_run(
            now_done,
            start_hm=start_hm,
            end_hm=end_hm,
            interval_min=interval_min,
            peak_start_hm=refresh_hm,
            peak_interval_min=interval_min,
            completed_today=done_today,
            round2_grace_min=25 if round2_pending else 0,
            cooldown_seconds=last_cooldown_sec,
            allowed_weekdays=patrol_weekdays,
        )
        self.set_next_run(task='Dokan', target=next_dt, server=False)
        deferred_same_role: list[tuple[str, datetime | None, datetime]] = []
        if force_closed_final:
            deferred_same_role = self._defer_same_role_tasks_after_force_close(
                now_done,
                wait_minutes=force_close_wait_min,
            )

        next_day_lbl = format_next_patrol_day_label(now_done, next_dt)
        fc_suffix = f'；{"，".join(fc_timing_notes)}' if fc_timing_notes else ''
        if fatal_today_note:
            self.result_message = f'{fatal_today_note}，已排至 {next_day_lbl}'
        elif force_closed_final:
            gtxt = f'（{"、".join(opened_guilds)}）' if opened_guilds else ''
            defer_suffix = (
                f'，已顺延同账号 {len(deferred_same_role)} 项待排任务至 '
                f'{deferred_same_role[0][2].strftime("%H:%M")} 以保护后台结算'
                if deferred_same_role
                else ''
            )
            self.result_message = (
                f'鑫鑫子福利寮道馆已完成 {len(opened_guilds)} 场{gtxt}，'
                f'末场已大退托管等待邮件发奖{fc_suffix}{defer_suffix}，已排至 {next_day_lbl}'
            )
        elif won_dokan_today:
            gtxt = f'（{"、".join(opened_guilds)}）' if opened_guilds else ''
            self.result_message = f'今日道馆已突破成功{gtxt}{fc_suffix}，已排至 {next_day_lbl}'
        elif abandon_blocked_note:
            gtxt = f'（{"、".join(opened_guilds)}）' if opened_guilds else ''
            self.result_message = (
                f'已打完道馆成员{gtxt}，{abandon_blocked_note}{fc_suffix}，已排至 {next_day_lbl}'
            )
        elif done_today and opened_guilds:
            self.result_message = (
                f'鑫鑫子福利寮道馆已完成 {len(opened_guilds)} 场（{"、".join(opened_guilds)}，'
                f'只打成员跳过馆主）{fc_suffix}，已排至 {next_day_lbl}'
            )
        elif done_today:
            self.result_message = f'今日道馆已打过（可挑战机会为 0），已排至 {next_day_lbl}'
        elif opened_guilds:
            if next_reason == 'next_patrol':
                self.result_message = (
                    f'已完成 {len(opened_guilds)} 场福利寮（{"、".join(opened_guilds)}）{fc_suffix}，'
                    f'第 2 场暂未刷到目标，{next_dt.strftime("%H:%M")} 继续巡检'
                )
            else:
                self.result_message = (
                    f'已完成 {len(opened_guilds)} 场福利寮（{"、".join(opened_guilds)}）{fc_suffix}，'
                    f'已过 {end_hm[0]:02d}:{end_hm[1]:02d} 停止巡检，已排至 {next_day_lbl}'
                )
        else:
            detail_hint = f'（{last_patrol_note}）' if last_patrol_note else ''
            if next_reason == 'next_patrol':
                self.result_message = (
                    f'本轮巡检未发现严格达标的「{badge_kw}」福利寮{detail_hint}，'
                    f'已排至 {next_dt.strftime("%H:%M")} 再巡'
                )
            else:
                self.result_message = (
                    f'本轮巡检未发现严格达标的「{badge_kw}」福利寮{detail_hint}，'
                    f'已过 {end_hm[0]:02d}:{end_hm[1]:02d} 停止巡检，已排至 {next_day_lbl}'
                )
        logger.info(self.result_message)
        raise TaskEnd('Dokan')

    def _defer_same_role_tasks_after_force_close(
        self, now_dt: datetime, *, wait_minutes: int
    ) -> list[tuple[str, datetime | None, datetime]]:
        """Defer other enabled tasks on the SAME role (and same-account sibling roles) after Round-2 force-close."""
        deferred: list[tuple[str, datetime | None, datetime]] = []
        try:
            self.config.reload()
            self.config.update_scheduler()
            candidates = [
                (f.command, f.next_run)
                for f in list(getattr(self.config, 'pending_task', []) or [])
                + list(getattr(self.config, 'waiting_task', []) or [])
            ]
            to_defer = collect_same_role_tasks_to_defer_after_force_close(
                candidates,
                now_dt,
                wait_minutes=wait_minutes,
            )
            for cmd, old_dt, new_dt in to_defer:
                try:
                    self.set_next_run(task=cmd, target=new_dt, server=False)
                    deferred.append((cmd, old_dt, new_dt))
                except Exception as exc:
                    logger.warning(f'[WelfareDokan][大退] 顺延同角色任务 {cmd} 失败: {exc}')
        except Exception as exc:
            logger.warning(f'[WelfareDokan][大退] 读取同角色待排任务失败，跳过顺延保护: {exc}')

        # Also protect sibling enabled roles sharing the exact same NetEase account so they
        # never log into the same account prematurely during the 15-min background settlement window.
        cur_pid = str(getattr(self.config, 'config_name', '') or '').strip()
        if cur_pid:
            try:
                from module.config.config import Config
                from module.role_store import database

                with database() as db:
                    me = db.execute("SELECT account FROM workspace WHERE id=?", (cur_pid,)).fetchone()
                    sib_rows = (
                        db.execute(
                            """SELECT w.id FROM workspace w
                               LEFT JOIN role_preferences p ON p.a=w.account AND p.zone=w.zone
                               WHERE w.account=? AND w.id<>? AND w.enabled=1 AND COALESCE(p.archived_at, 0)=0""",
                            (me['account'], cur_pid),
                        ).fetchall()
                        if me
                        else []
                    )
                for srow in sib_rows:
                    spid = str(srow['id'] or '').strip()
                    if not spid:
                        continue
                    try:
                        scfg = Config(spid)
                        scfg.update_scheduler()
                        scands = [
                            (f.command, f.next_run)
                            for f in list(getattr(scfg, 'pending_task', []) or [])
                            + list(getattr(scfg, 'waiting_task', []) or [])
                        ]
                        for cmd, old_dt, new_dt in collect_same_role_tasks_to_defer_after_force_close(
                            scands,
                            now_dt,
                            wait_minutes=wait_minutes,
                        ):
                            scfg.task_delay(task=cmd, target=new_dt, server=False)
                            deferred.append((f'{spid[:8]}:{cmd}', old_dt, new_dt))
                    except Exception as exc:
                        logger.warning(f'[WelfareDokan][大退] 顺延同账号跨区角色 {spid[:8]} 任务失败: {exc}')
            except Exception as exc:
                logger.debug(f'[WelfareDokan][大退] 查询同账号跨区角色跳过: {exc}')

        if deferred:
            detail = '、'.join(
                f'{cmd}({old_dt.strftime("%H:%M") if isinstance(old_dt, datetime) else "?"}->{new_dt.strftime("%H:%M")})'
                for cmd, old_dt, new_dt in deferred
            )
            logger.info(
                f'[WelfareDokan][大退] 末场大退后台托管保护：已顺延同账号 {len(deferred)} 项待排任务，'
                f'避免提前回登影响后台战斗：{detail}'
            )
        return deferred

    def ui_click_until_appear_or_timeout(self, click, stop=None, interval: float = 1, timeout: float = 10):
        """
        在UI中点击某个元素，直到目标元素出现或达到超时时间。
        此函数主要用于自动化测试中，模拟用户点击操作，直到出现指定的界面元素或达到预设的超时时间。

        :param click: 要点击的元素规则，可以是图片规则、点击规则或OCR规则。
        :param stop: 可选参数，出现此元素时停止点击。如果为None，则一直点击直到超时。
        :param interval: 每次点击之间的间隔时间（秒）。默认为1秒。
        :param timeout: 总的超时时间（秒）。默认为10秒。
        :return: 如果在超时时间内找到目标元素，则返回True，否则返回False。
        """
        start_time = time.time()
        while (time.time() - start_time) < timeout:
            sleep(0.3)
            self.screenshot()
            if self.appear(stop):
                return True
            if isinstance(click, RuleImage) and self.appear_then_click(click, interval=interval):
                continue
            if isinstance(click, RuleClick) and self.click(click, interval=interval):
                continue
            elif isinstance(click, RuleOcr) and self.ocr_appear_click(click, interval=interval):
                continue
        return False

    def dokan_battle(self, cfg: Dokan, battle_count_limit=None):
        """ 道馆战斗
        道馆集结结束后会自动进入战斗，打完一个也会自动进入下一个，因此直接点击右下角的开始

        :return: 战斗成功(True) or 战斗失败(False) or 区域不可用（False）
        @type battle_count_limit: int 战斗次数限制
        """

        def anti_wait_long_time():
            self.device.stuck_record_add("BATTLE_STATUS_S")

        battle_config: GeneralBattleConfig = cfg.general_battle_config
        if not battle_count_limit:
            battle_count_limit = 999

        # 上面可能睡了一觉，重新截图
        self.screenshot()
        win = False

        # 等待准备按钮的出现
        self.wait_until_appear(self.I_PREPARE_HIGHLIGHT)

        # 战斗刚开始，需要添加绿标
        need_green_mark = battle_config.green_enable
        # 绿标区域初始化标识，只初始化一次绿标区域
        need_init_green_mark_area = battle_config.green_enable

        while True:
            if cfg.general_battle_config.green_enable:
                self.green_mark_screenshot(anti_wait_long_time)
            else:
                self.screenshot()

            def is_battle_end() -> (bool, bool):

                if battle_count_limit < 0:
                    logger.info(f"battle_count_limit:{battle_count_limit}")
                    win = True
                    return win, True

                # 如果出现赢 就点击
                if self.appear(GeneralBattle.I_WIN):
                    logger.info("Dokan guards eliminated, boss is on the way")
                    win = True
                    return win, True

                # 如果出现打败馆主的赢，就点击
                if self.appear(self.I_RYOU_DOKAN_WIN):
                    logger.info("We've defeated the boss, and win the final game.")
                    win = True
                    return win, True

                # 如果出现失败 就点击，返回False。 TODO 不知道挑战馆主失败是不是同一个画面？
                if self.appear(GeneralBattle.I_FALSE):
                    logger.info("Battle failed")
                    win = False
                    return win, True

                # 如果领奖励
                if self.appear(self.I_RYOU_DOKAN_BATTLE_OVER, threshold=0.6):
                    logger.info("Battle over")
                    win = True
                    return win, True

                # 如果领奖励出现金币
                if self.appear(GeneralBattle.I_REWARD_GOLD):
                    logger.info("Reward gold")
                    win = True
                    return win, True

                # 如果出现 寮境顶部“道馆突破”字样，表示已不再战斗中
                # 可能是截图时绿标，导致没有检测到战斗结束
                if self.appear(self.I_RYOU_DOKAN_CENTER_TOP):
                    logger.info("Exit Battle already")
                    # 因为不确定战斗成功还是失败，姑且当作成功
                    win = True
                    return win, True

                return False, False

            win, is_battle_end_and_exit = is_battle_end()
            if is_battle_end_and_exit:
                break

            # 击败馆主后出现的 带成功失败的 突破排名 列表
            if self.appear(self.I_RYOU_DOKAN_TOPPA_RANK):
                logger.info("Dokan challenge success / failed")
                # 只是点击尝试关闭改弹窗
                self.click(self.C_DOKAN_TOPPA_RANK_CLOSE_AREA, interval=2)
                continue

            # 如果开启战斗过程随机滑动-如果启用绿标则禁止滑动
            if battle_config.random_click_swipt_enable and not battle_config.green_enable:
                logger.info("random swipt ...")
                self.random_click_swipt()

            # 打完一个小朋友，自动进入下一个小朋友
            if self.appear(self.I_RYOU_DOKAN_IN_FIELD):
                # 在此处判断战斗次数,防止开启额外的战斗
                if battle_count_limit <= 0:
                    win = True
                    break
                self.device.click_record_clear()
                self.device.stuck_record_clear()

                logger.info("--------New battle starts---------")

                if need_init_green_mark_area:
                    need_init_green_mark_area = False
                    # 初始化 green_mark
                    self.init_green_mark_from_cfg(self.config.dokan.dokan_config.green_mark_shikigami_name,
                                                  self.config.dokan.general_battle_config.green_mark)
                if need_green_mark:
                    need_green_mark = False
                    # 缩短第一次绿标的检测时间，在短时间内触发标记动作
                    self.set_disappear_count(self.MAX_DISAPPEAR_COUNT - 10)

                # 正式进攻会设定 2s - 10s 的随机延迟，避免攻击间隔及其相近被检测为脚本。
                if cfg.dokan_config.random_delay:
                    self.anti_detect(False, False, True)

                self.ui_click_until_disappear(self.I_RYOU_DOKAN_IN_FIELD, interval=0.4)
                anti_wait_long_time()
                battle_count_limit -= 1
                continue

            sleep(0.02)
            continue

        self.stop_green_mark()
        logger.info(f"Win: {win}")
        return win


def test_goto_main():
    from module.config.config import Config
    from module.device.device import Device

    config = Config('oas1')
    device = Device(config)
    t = ScriptTask(config, device)
    # t.run()
    # t.ui_current = page_dokan
    t.run()
    # t.find_dokan(score=2.6)
    print("=====================")


if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    # config = Config('oas1')
    # device = Device(config)
    # t = ScriptTask(config, device)
    # t.run()

    # test_ocr_locate_dokan_target()
    # test_anti_detect_random_click()
    # test_goto_main()

    config = Config('测试')
    device = Device(config)
    t = ScriptTask(config, device)

    t.config.dokan.attack_count_config.init_attack_count(t.config.save)
    img = cv2.imread(r'E:\1.png')
    img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    t.device.image = img
    isapear = t.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ONE.match(img, threshold=0.8)
    # isappear=t.appear(t.I_RYOU_DOKAN_REMAIN_ATTACK_COUNT_ONE)
    t.update_remain_attack_count()
    t.config.dokan.attack_count_config.set_attack_count(3, t.config.save)
    t.config.dokan.attack_count_config.del_attack_count(1, t.config.save)

    img = cv2.imread(r'E:\1.png')
    res = t.I_RYOU_DOKAN_START_CHALLENGE.match(img, threshold=0.8)
    print(res)
