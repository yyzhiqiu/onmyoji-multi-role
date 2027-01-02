# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time

import cv2
import numpy as np
import random
import re
from module.atom.click import RuleClick
from module.atom.swipe import RuleSwipe
from tasks.base_task import BaseTask
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralBattle.battle import Battle
from tasks.Component.GeneralBattle.battle_wait import battle_wait_strategy, battle_wait_options
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_area_boss, page_shikigami_records
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.AreaBoss.assets import AreaBossAssets
from tasks.AreaBoss.config_boss import AreaBossFloor
from module.logger import logger
from module.exception import TaskEnd, GameStuckError
try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)
from module.atom.image import RuleImage
from typing import List


class ScriptTask(Battle, GeneralBattle, GameUi, SwitchSoul, AreaBossAssets):

    @staticmethod
    def _reputation_to_boss_count(rep: int) -> int:
        if rep >= 10000:
            return 3
        if rep >= 2000:
            return 2
        return 1

    def _get_dynamic_boss_count(self) -> int:
        """
        从地域鬼王主界面连续两帧核对 OCR 声望值，动态决定可挑战次数，
        避免单帧 OCR 异常把 3 只鬼王误降级为 1 只。
        :return: 可挑战鬼王数量 (1/2/3)
        """
        previous_count = None
        best_positive = None
        for attempt in range(4):
            self.screenshot()
            raw = self.O_AB_REPUTATION.ocr_digit(self.device.image)
            try:
                rep = int(raw)
            except (TypeError, ValueError):
                rep = 0
            count = self._reputation_to_boss_count(rep)
            logger.info(f"地域鬼王：第 {attempt + 1} 帧声望 {rep} -> {count} 只")
            if rep > 0:
                if best_positive is None or count > best_positive:
                    best_positive = count
                if previous_count == count:
                    return count
                previous_count = count
            else:
                previous_count = None
            if attempt < 3:
                time.sleep(0.4)
        return best_positive if best_positive is not None else 1


    def run(self) -> bool:
        self.config.area_boss.general_battle.lock_team_enable = False
        con = self.config.area_boss.boss
        soul = self.config.area_boss.switch_soul
        if soul.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(soul.switch_group_team)
        if soul.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(soul.group_name, soul.team_name)

        self.goto_page(page_area_boss)
        limit = self._get_dynamic_boss_count()
        completed = 0
        if con.boss_reward and self.fight_reward_boss():
            completed += 1

        candidates = (self.I_BATTLE_1, self.I_BATTLE_2, self.I_BATTLE_3)
        for slot_idx, battle in enumerate(candidates, 1):
            if completed >= limit:
                break
            logger.info(f'地域鬼王：准备挑战第 {completed + 1}/{limit} 只（候选位 {slot_idx}），难度 {con.reward_floor.value}')
            if self.boss_fight(battle):
                completed += 1
                logger.info(f'地域鬼王：已确认胜利 {completed}/{limit}')
            elif slot_idx < len(candidates):
                logger.warning(f'地域鬼王：候选位 {slot_idx} 未能完成挑战（可能声望不足/未解锁），尝试下一位')

        share_note = ''
        if completed > 0:
            share_note = self._try_weekly_share_area_boss()

        self.finish_area_boss(completed, limit, completed >= limit, share_note=share_note)

    def _try_weekly_share_area_boss(self) -> str:
        """打完地鬼后顺手完成每周一次的地鬼分享（仅本周首次，后续日期零点击跳过）。"""
        try:
            from module.weekly_share import has_shared_this_week, resolve_task_pid
            from tasks.WeeklyTrifles.share_actions import share_area_boss_inline

            pid = resolve_task_pid(self)
            if pid and has_shared_this_week(pid, 'area_boss'):
                return ''
            claimed, status = share_area_boss_inline(self, pid=pid, force_goto=False)
            if claimed:
                return '地鬼每周分享已领'
            logger.info(f'地域鬼王：每周分享检查结果 -> {status}')
            return ''
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'地域鬼王：顺手执行每周分享失败（不影响地鬼结果）：{exc}')
            return ''

    def finish_area_boss(self, completed: int, limit: int, success: bool, *, share_note: str = ''):
        result = '已确认胜利' if success else '本轮结束，已确认胜利'
        self.result_message = f'地域鬼王 {self.config.area_boss.boss.reward_floor.value}，{result} {completed}/{limit}'
        if not success:
            self.result_message += '；其余挑战未完成'
        if share_note:
            self.result_message += f' · {share_note}'
        (logger.info if success else logger.warning)(self.result_message)
        # 先保存已经核验的结果与下轮时间，再退出地图，收尾失败不能重复挑战。
        self.set_next_run(task='AreaBoss', success=success, finish=False)
        raise TaskEnd('AreaBoss')

    def go_back(self) -> None:
        self.goto_page(page_main)

    def boss(self, battle: RuleImage, collect: bool = False):

        # 点击右上角的鬼王选择
        logger.info("Script filter")
        filter_deadline = time.monotonic() + 30
        while time.monotonic() < filter_deadline:
            self.screenshot()
            # 如果筛选界面已经打开 点击热门按钮
            if self.appear(self.I_AB_FILTER_OPENED):
                self.click(self.C_AB_FAMOUS_BTN)
                break
            if self.appear_then_click(self.I_FILTER, interval=3):
                continue
        else:
            raise GameStuckError('打开地域鬼王筛选列表超时')

        if collect:
            self.switch_to_collect()
        # 页面没有可挑战的BOSS
        if not (self.appear(self.I_BATTLE_1) or self.appear(self.I_BATTLE_2) or self.appear(self.I_BATTLE_3)):
            logger.error("There is no boss could be challenged")
            return
        # 点击第几个鬼王
        logger.info(f'Script area boss {battle}')
        if not self.ui_click(battle, self.I_AB_CLOSE_RED, timeout=20):
            logger.warning('Open area boss detail timeout')
            return
        # 点击挑战
        logger.info("Script fire ")
        fire_deadline = time.monotonic() + 30
        while time.monotonic() < fire_deadline:
            self.screenshot()
            if self.appear_then_click(self.I_FIRE, interval=1):
                continue
            if not self.appear(self.I_AB_CLOSE_RED):  # 如果这个红色的关闭不见了才可以进行继续
                break
        else:
            raise GameStuckError('地域鬼王点击挑战超时')
        if not self.run_general_battle(self.config.area_boss.general_battle):
            logger.info("地域鬼王第2只战斗失败")
        # 红色关闭
        logger.info("Script close red")
        self.wait_until_appear(self.I_AB_CLOSE_RED, wait_time=15)
        self.ui_click(self.I_AB_CLOSE_RED, self.I_FILTER, timeout=20)

    def boss_fight(self, battle: RuleImage, fileter_open: bool = True) -> bool:
        """
            完成挑战一个鬼王的全流程
            从打开筛选界面开始 到关闭鬼王详情界面结束
        @param battle: 挑战按钮,鬼王头像也可,只要点击能进入详情界面
        @type battle:
        @return:    True        挑战成功
                    False       挑战失败
        @rtype:
        """
        reward_floor = self.config.area_boss.boss.reward_floor
        if fileter_open:
            self.open_filter()
            if self.config.area_boss.boss.use_collect:
                self.switch_to_collect()
            else:
                self.switch_to_famous()
        # 如果打不开鬼王详情界面,直接退出
        if not self.open_boss_detail(battle, 3):
            return False

        if reward_floor == AreaBossFloor.NORMAL_LV1 and self.boss_has_score():
            logger.info('地域鬼王：已连续核实该鬼王已有成绩，跳过重复挑战')
            self.close_boss_detail()
            return True

        # 根据 reward_floor 决定模式
        if reward_floor in (AreaBossFloor.ONE, AreaBossFloor.TEN):
            if not self.setup_ultra(reward_floor):
                return False
        elif reward_floor == AreaBossFloor.NORMAL_LV60:
            if not self.setup_normal():
                return False
            self.switch_to_level_60()
        elif reward_floor == AreaBossFloor.NORMAL_LV1:
            self.setup_normal_level_one()
        # DEFAULT: 不更改，直接打

        result = True
        if not self.start_fight():
            result = False
            logger.warning('地域鬼王：本场战斗未确认胜利')
        # 战斗模块允许直接返回地图；收尾同时接受地图和详情页，不能只等红叉。
        self.close_boss_detail()
        return result

    def start_fight(self) -> bool:
        deadline = time.monotonic() + 75
        attempts = 0
        next_click = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if not self.appear(self.I_AB_CLOSE_RED):
                if attempts:
                    break
                raise GameStuckError('发起挑战前鬼王详情页发生变化，已停止')
            if attempts < 3 and time.monotonic() >= next_click and self.appear(self.I_FIRE):
                if self.config.area_boss.boss.reward_floor == AreaBossFloor.NORMAL_LV1 and not self.normal_level_one():
                    raise GameStuckError('发起挑战前未核实普通1级，已停止')
                self.click(self.I_FIRE)
                attempts += 1
                next_click = time.monotonic() + 12
            time.sleep(.6)
        else:
            raise GameStuckError('75秒内未确认地域鬼王进入战斗，已停止重复点击')
        strategies, options = self.loadout_from_config(self.config.area_boss.general_battle)
        options['completion'].check_imgs = [self.I_FIRE, self.I_FILTER]
        options['prepare'].click_interval = 8.0
        self.loadout_show((strategies, options))
        with battle_wait_strategy(**strategies), battle_wait_options(**options):
            win = self.battle_wait()
            return win



    def score_on_detail(self):
        if not (self.appear(self.I_AB_CLOSE_RED) and self.appear(self.I_FIRE)):
            return None
        # “无小组排名”是尚未完成的正向标记，不能用没有识别到排名反推成功。
        if self.appear(self.I_AB_GROUP_RANK_NONE):
            return 0
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import prepare_bgr_crop
        crop = prepare_bgr_crop(self.device.image, (1045, 431, 1119, 474), color='rgb')
        if crop is None:
            return None
        text, confidence = get_ocr_model().ocr_single_line(crop)
        if text.strip().isdigit() and int(text) > 0 and confidence >= .95:
            return int(text)
        return None

    def boss_has_score(self):
        deadline = time.monotonic() + 30
        previous = None
        while time.monotonic() < deadline:
            self.screenshot()
            score = self.score_on_detail()
            if score is not None and score == previous:
                return score > 0
            previous = score
            time.sleep(.7)
        raise GameStuckError('未能核实鬼王当前成绩，已停止，避免重复挑战')

    def normal_level_one(self) -> bool:
        if not (self.appear(self.I_AB_CLOSE_RED) and self.appear(self.I_AB_LEVEL_HANDLE)):
            return False
        x, _ = self.I_AB_LEVEL_HANDLE.front_center()
        if not 174 <= x <= 199:
            return False
        # 滑块在最左端，并且等级数字清楚读到 1，两个条件同时满足才允许开战。
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import prepare_bgr_crop
        crop = prepare_bgr_crop(self.device.image, (334, 190, 358, 227), color='rgb')
        if crop is None:
            return False
        text, confidence = get_ocr_model().ocr_single_line(crop)
        return text.strip() == '1' and confidence >= .90

    def setup_normal_level_one(self):
        deadline = time.monotonic() + 65
        next_action = 0
        attempts = 0
        confirmed = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.normal_level_one():
                confirmed += 1
                if confirmed == 2:
                    logger.info('地域鬼王：已连续两帧核实普通模式、等级 1')
                    return
                time.sleep(.7)
                continue
            else:
                confirmed = 0
            now = time.monotonic()
            if now >= next_action and attempts < 3 and self.appear(self.I_AB_CLOSE_RED):
                if self.appear(self.I_AB_DIFFICULTY_JI):
                    self.click(self.I_AB_DIFFICULTY_JI)
                elif self.appear(self.I_AB_LEVEL_HANDLE):
                    x, y = self.I_AB_LEVEL_HANDLE.front_center()
                    gesture = RuleSwipe(roi_front=(x-2,y-2,4,4), roi_back=(174,y-2,4,4),
                                        mode='vector', name='普通鬼王调整至1级')
                    self.swipe(gesture)
                else:
                    time.sleep(.7)
                    continue
                attempts += 1
                next_action = now + 8
            time.sleep(.7)
        raise GameStuckError('未能核实地域鬼王为普通1级，已停止挑战')

    def setup_ultra(self, floor: AreaBossFloor = AreaBossFloor.ONE) -> bool:
        # 确定进入鬼王界面
        if not self.wait_until_appear(self.I_AB_CLOSE_RED, wait_time=15):
            return False
        # 尝试切换
        if not self.get_difficulty():
            # 如果可以切换，直接切换
            if self.appear(self.I_AB_DIFFICULTY_NORMAL):
                self.switch_difficulty(True)
            else:
                logger.warning("Cannot switch difficulty")
                return False
        # 调整极地鬼层数
        match floor:
            case AreaBossFloor.ONE:
                self.switch_to_floor_1()
            case AreaBossFloor.TEN:
                self.switch_to_floor_10()
        return True

    def setup_normal(self) -> bool:
        """
        确保当前为普通地鬼模式
        :return: True 成功（已处于普通模式），False 失败
        """
        if not self.wait_until_appear(self.I_AB_CLOSE_RED, wait_time=15):
            return False
        if self.get_difficulty():
            # 当前是极地鬼，需要切回普通
            if self.appear(self.I_AB_DIFFICULTY_JI):
                self.switch_difficulty(False)
            else:
                logger.warning("Cannot switch to normal difficulty")
                return False
        return True

    def switch_to_level_60(self):
        logger.info("Switch to level 60")
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_LEVEL_60):
                return
            if self.appear(self.I_AB_LEVEL_HANDLE):
                x, y = self.I_AB_LEVEL_HANDLE.front_center()
                self.S_AB_LEVEL_RIGHT.roi_front = (x, y, 10, 10)
                self.swipe(self.S_AB_LEVEL_RIGHT, interval=3)
        raise GameStuckError('切换地域鬼王等级至 60 级超时')

    def get_difficulty(self) -> bool:
        """
        @return:    True           极地鬼
                    False           普通地鬼
        @rtype: bool
        """
        self.screenshot()
        return self.appear(self.I_AB_DIFFICULTY_JI)

    def switch_difficulty(self, ultra: bool = True):
        """
            切换普通地鬼/极地鬼
        @param ultra:  是否切换到极地鬼
                    True        切换到极地鬼
                    False       切换到普通地鬼
        @type ultra:
        """
        _from = self.I_AB_DIFFICULTY_NORMAL if ultra else self.I_AB_DIFFICULTY_JI
        _to = self.I_AB_DIFFICULTY_JI if ultra else self.I_AB_DIFFICULTY_NORMAL
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(_to):
                return
            if self.appear(_from):
                self.click(_from, interval=3)
                continue
        raise GameStuckError('切换普通/极地鬼难度超时')

    def switch_to_floor_1(self):
        """
            更改层数为一层
        """
        # _Floor = ["壹星", "贰星", "叁星", "肆星", "伍星", "陆星", "柒星", "捌星", "玖星", "拾星"]
        # 打开选择列表
        if not self.ui_click(self.C_AB_JI_FLOOR_SELECTED, self.I_AB_JI_FLOOR_LIST_CHECK, interval=3, timeout=15):
            raise GameStuckError('打开极地鬼层数列表超时')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_JI_FLOOR_ONE):
                self.click(self.I_AB_JI_FLOOR_ONE)
                logger.info("Switch to floor 1")
                return
            self.swipe(self.S_AB_FLOOR_DOWN, interval=1)
            # 等待滑动动画
            self.wait_until_appear(self.I_AB_JI_FLOOR_ONE, False, 1)
        raise GameStuckError('极地鬼切换至 1 层超时')

    def switch_to_floor_10(self):
        """
            更改层数为十层
        """
        # 打开选择列表
        if not self.ui_click(self.C_AB_JI_FLOOR_SELECTED, self.I_AB_JI_FLOOR_LIST_CHECK, interval=3, timeout=15):
            raise GameStuckError('打开极地鬼层数列表超时')
        floor_up = RuleSwipe(roi_front=(450, 500, 10, 10), roi_back=(390, 260, 10, 10), mode="default", name="ab_floor_up")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_JI_FLOOR_TEN):
                self.click(self.I_AB_JI_FLOOR_TEN)
                logger.info("Switch to floor 10")
                return
            self.swipe(floor_up, interval=1)
            self.wait_until_appear(self.I_AB_JI_FLOOR_TEN, False, 1)
        raise GameStuckError('极地鬼切换至 10 层超时')

    def fight_reward_boss(self):
        BOSS_REWARD_PHOTO1 = [self.C_AB_BOSS_REWARD_PHOTO_1, self.C_AB_BOSS_REWARD_PHOTO_2, self.C_AB_BOSS_REWARD_PHOTO_3]
        BOSS_REWARD_PHOTO2 = [self.C_AB_BOSS_REWARD_PHOTO_MINUS_2, self.C_AB_BOSS_REWARD_PHOTO_MINUS_1]
        need_open_filter, boss_name, photo = self.get_hot_in_reward()  # 获取挑战人数最多的Boss的名字
        if photo is None or boss_name == '声望不够':
            return False
        # 不需要打开筛选界面说明直接找到了目标boss, 直接挑战
        if not need_open_filter:
            return self.boss_fight(photo, fileter_open=False)
        # 滑动到最顶层
        logger.info("Swipe to top")
        for i in range(random.randint(1, 3)):
            self.swipe(self.S_AB_FILTER_DOWN)
        # 遍历所有boss找到名称一致的即目前挑战人数最多的
        for PHOTO in BOSS_REWARD_PHOTO1:
            self.open_filter()
            name = self.get_bossName(PHOTO)
            if self.check_common_chars(str(name), boss_name):
                return self.boss_fight(PHOTO, fileter_open=False)
            self.ui_click_until_disappear(self.I_AB_CLOSE_RED)
        # 倒数一和二
        for i in range(random.randint(1, 3)):
            self.swipe(self.S_AB_FILTER_UP)
        for PHOTO in BOSS_REWARD_PHOTO2:
            self.open_filter()
            name = self.get_bossName(PHOTO)
            if self.check_common_chars(str(name), boss_name):
                return self.boss_fight(PHOTO, fileter_open=False)
            self.ui_click_until_disappear(self.I_AB_CLOSE_RED)
        self.ui_click_until_disappear(self.I_AB_CLOSE_RED)

    def get_hot_in_reward(self):
        """
            返回挑战人数最多的悬赏鬼王
        @return: 是否打开筛选界面, boss名称, boss图片的click
        @rtype:
        """
        self.switch_to_reward()
        boss_configs = [
            {"photo": self.C_AB_BOSS_REWARD_PHOTO_1, "need_swipe": False},
            {"photo": self.C_AB_BOSS_REWARD_PHOTO_2, "need_swipe": False},
            {"photo": self.C_AB_BOSS_REWARD_PHOTO_3, "need_swipe": False},
            {"photo": self.C_AB_BOSS_REWARD_PHOTO_MINUS_2, "need_swipe": True},
            {"photo": self.C_AB_BOSS_REWARD_PHOTO_MINUS_1, "need_swipe": True},
        ]

        def check_boss(photo: RuleClick):
            """
            检查boss是否满足条件
            :param photo:
            :return: 是否满足条件, 挑战数量, boss名称
            """
            self.open_filter()
            num = self.get_num_challenge(photo) or 0
            if not num:
                name = '声望不够'
            else:
                name = self.get_bossName(photo)
                if num >= 20000 and not self.appear(self.I_AB_NUM_CHALLENGE_RAIL):
                    logger.info("The number of challenges is enough")
                    return True, num, name
            # 没找到满足的则关闭boss页面
            self.ui_click_until_disappear(self.I_AB_CLOSE_RED)
            return False, num, name

        mx_challenge_boss_name = None
        mx_challenge_num = 0
        photo = None
        # 遍历所有boss配置, 找挑战人数最多的boss
        for cfg in boss_configs:
            if cfg["need_swipe"]:
                self.open_filter()
                for _ in range(random.randint(1, 3)):
                    self.swipe(self.S_AB_FILTER_UP)
                if hasattr(cfg["photo"], "match"):
                    self.wait_until_appear(cfg["photo"], wait_time=1)
                else:
                    time.sleep(0.8)
            ret, challenge_num, boss_name = check_boss(cfg["photo"])
            if ret:  # 直接找到满足条件的, 则不需要打开筛选界面直接挑战即可
                return False, boss_name, cfg["photo"]
            if challenge_num > mx_challenge_num:
                mx_challenge_num = challenge_num
                mx_challenge_boss_name = boss_name
                photo = cfg['photo']
                logger.attr(mx_challenge_num, f'Select:{boss_name},{photo.name}')
        return True, mx_challenge_boss_name if mx_challenge_boss_name else '声望不够', photo if mx_challenge_boss_name else None

    def get_num_challenge(self, click_area):
        """
            获取鬼王挑战人数
        @param click_area: 鬼王相应的挑战按钮
        @type click_area:
        @return:
        @rtype:
        """
        # 如果鬼王不可挑战(未解锁),限制3次尝试打开鬼王详情界面
        if not self.open_boss_detail(click_area, 3):
            logger.info("%s unavailable", str(click_area))
            return 0
        return self.O_AB_NUM_OF_CHALLENGE.ocr_digit(self.device.image)

    def get_bossName(self, click_area):
        """
            获取鬼王名字
        @param click_area: 鬼王相应的挑战按钮
        @type click_area:
        @return:
        @rtype:
        """
        # 如果鬼王不可挑战(未解锁),限制3次尝试打开鬼王详情界面
        if not self.open_boss_detail(click_area, 3):
            logger.info("%s unavailable", str(click_area))
            return 0
        ocrName = self.O_AB_BOSS_NAME.detect_and_ocr(self.device.image)
        bossName = re.sub(r"[\'\[\]]", "", str([result.ocr_text for result in ocrName]))
        return bossName

    def open_boss_detail(self, battle: RuleImage, try_num: int = 3) -> bool:
        """
            打开鬼王详情界面
        @param battle:
        @type battle:
        @param try_num: 重试次数
        @type try_num:
        @return:    True        打开成功
                    False       打开失败
        @rtype:
        """
        try_count = 0
        next_click = 0
        deadline = time.monotonic() + 65
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_CLOSE_RED) and self.appear(self.I_FIRE):
                self.screenshot()
                if not self.appear(self.I_FIRE):
                    continue
                return True
            can_click = self.appear(battle) if hasattr(battle, 'match') else True
            if try_count < try_num and time.monotonic() >= next_click and can_click:
                self.click(battle)
                try_count += 1
                next_click = time.monotonic() + 10
            time.sleep(.6)
        logger.warning(f'地域鬼王详情未打开，已尝试 {try_count} 次')
        return False

    def is_group_ranked(self):
        """
            判断该鬼王是否已经获取到小组排名
        """
        return not self.appear(self.I_AB_GROUP_RANK_NONE)
        pass


    def close_boss_detail(self):
        deadline = time.monotonic() + 65
        next_click = 0
        attempts = 0
        stable = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if not self.appear(self.I_AB_CLOSE_RED) and self.appear(self.I_FILTER):
                stable += 1
                if stable >= 3:
                    return
                time.sleep(.7)
                continue
            stable = 0
            if attempts < 3 and time.monotonic() >= next_click and self.appear(self.I_AB_CLOSE_RED):
                self.click(self.I_AB_CLOSE_RED)
                attempts += 1
                next_click = time.monotonic() + 10
            time.sleep(.7)
        raise GameStuckError('鬼王详情关闭后未确认地图已恢复，已停止重复点击')

    def open_filter(self):
        logger.info('地域鬼王：打开列表并等待展开完成')
        self.screenshot()
        if self.appear(self.I_AB_CLOSE_RED) and self.appear(self.I_FIRE):
            logger.info('地域鬼王详情仍在前台，先返回地图再打开列表')
            self.close_boss_detail()
        deadline = time.monotonic() + 75
        next_click = 0
        attempts = 0
        stable = 0
        missing_since = None
        reentered = False
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_FILTER_OPENED):
                stable += 1
                missing_since = None
                if stable >= 3:
                    return
                time.sleep(.7)
                continue
            stable = 0
            now = time.monotonic()
            has_filter = self.appear(self.I_FILTER)
            has_close = self.appear(self.I_AB_CLOSE_RED)
            if has_filter or has_close:
                missing_since = None
                if attempts < 3 and now >= next_click and has_filter and not has_close:
                    self.click(self.I_FILTER)
                    attempts += 1
                    next_click = now + 10
            else:
                if missing_since is None:
                    missing_since = now
                elif not reentered and now - missing_since >= 8:
                    current = self.get_current_page(skip_first_screenshot=True, fallback=True)
                    if current is not None and current != page_area_boss:
                        logger.warning(f'地域鬼王：展开列表时退回至 {current.name}，重新进入地域鬼王')
                        self.goto_page(page_area_boss)
                        reentered = True
                        attempts = 0
                        next_click = 0
                        missing_since = None
                        deadline = max(deadline, time.monotonic() + 45)
                        continue
            time.sleep(.7)
        raise GameStuckError('地域鬼王列表未稳定展开，已停止重复点击')

    def switch_to_collect(self):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_FILTER_TITLE_COLLECTION):
                return
            if self.appear(self.I_AB_FILTER_OPENED):
                self.click(self.C_AB_COLLECTION_BTN, 1.5)
                continue
        raise GameStuckError('切换至地域鬼王收藏列表超时')

    def switch_to_famous(self):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_FILTER_TITLE_FAMOUS):
                return
            if self.appear(self.I_AB_FILTER_OPENED):
                self.click(self.C_AB_FAMOUS_BTN, 1.5)
                continue
        raise GameStuckError('切换至地域鬼王热门列表超时')

    def switch_to_reward(self):
        self.open_filter()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_AB_FILTER_TITLE_REWARD):
                return
            if self.appear(self.I_AB_FILTER_OPENED):
                self.click(self.C_AB_REWARD_BTN, 1.5)
                continue
        raise GameStuckError('切换至地域鬼王悬赏列表超时')

    def check_common_chars(self, bossName, name):
        # 将两个字符串转为集合，去除重复的字符
        set_boss = set(bossName)
        set_name = set(name)

        # 计算交集，判断交集的元素个数
        common_chars = set_boss & set_name  # & 是集合的交集运算符

        if len(common_chars) >= 2:
            return 1
        else:
            return 0  # 如果交集的字符少于2个，可以根据需要返回其他值


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    # time.sleep(3)
    # t.switchFloor2One()
    # t.switch2Level60()
    t.run()
