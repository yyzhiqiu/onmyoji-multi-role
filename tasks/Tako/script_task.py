# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time as _time
from time import sleep
from datetime import time, datetime, timedelta

from module.logger import logger
from module.exception import TaskEnd
from module.base.timer import Timer

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_team, page_shikigami_records
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralRoom.general_room import GeneralRoom
from tasks.Component.GeneralInvite.general_invite import GeneralInvite
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul


class ScriptTask(GameUi, GeneralBattle, GeneralRoom, GeneralInvite, SwitchSoul):

    def run(self):
        conf = self.config.tako
        if conf.switch_soul.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(conf.switch_soul.switch_group_team)

        if conf.switch_soul.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(conf.switch_soul.group_name,
                                         conf.switch_soul.team_name)
        # 加成
        conf_buff = conf.tako_config
        if conf_buff.enable:
            self.goto_page(page_main)
            self.open_buff()
            if conf_buff.buff_gold_50_click:
                self.gold_50()
            if conf_buff.buff_gold_100_click:
                self.gold_100()
            if conf_buff.buff_exp_50_click:
                self.exp_50()
            if conf_buff.buff_exp_100_click:
                self.exp_100()
            self.close_buff()

        # 进入
        self.goto_page(page_team)
        zone_name = '喷怒的石距' if 5 <= self.start_time.weekday() <= 6 else '石距'
        if not self.check_zones(zone_name):
            logger.warning(f'Failed to select zone {zone_name}, exit Tako')
            self.exit_task()
        if not self.create_room():
            self.exit_task()
        if not self.ensure_public() or not self.create_ensure():
            self.exit_task()
        # 进入到了房间里面
        wait_timer = Timer(60)
        wait_timer.start()
        enter_timer = Timer(15).start()
        settle_timer = None
        teammate_frames = 0
        fire_cooldown = Timer(5)
        while 1:
            self.screenshot()

            if not self.is_in_room(is_screenshot=False):
                if enter_timer.reached() or wait_timer.reached():
                    logger.warning('Failed to enter Tako room in time, exit')
                    break
                continue
            if settle_timer is None:
                settle_timer = Timer(2.5).start()
            if wait_timer.reached():
                logger.warning('Wait for too long, exit')
                self.exit_room()
                break
            if not settle_timer.reached():
                continue
            if self.appear(self.I_ADD_1):
                teammate_frames = 0
                continue
            teammate_frames += 1
            if teammate_frames >= 2 and (not fire_cooldown.started() or fire_cooldown.reached()):
                # 连续两帧确认空位「+」消失，再尝试点击挑战；若游戏提示“需要有队友”未离房，
                # 最多点 2 次即退回继续等待，避免连点 GI_FIRE 触发连点保护。
                logger.info('There is someone in the room and start the challenge')
                if self._try_click_fire(max_clicks=2):
                    self.run_general_battle()
                    break
                teammate_frames = 0
                fire_cooldown.reset()
        self.exit_task()

    def _try_click_fire(self, max_clicks: int = 2) -> bool:
        clicks = 0
        check_timer = Timer(4.5).start()
        while not check_timer.reached():
            self.screenshot()
            if not self.is_in_room(False):
                return True
            if clicks < max_clicks and self.appear_then_click(self.I_FIRE, interval=1.5, threshold=0.7):
                clicks += 1
                continue
        return not self.is_in_room(False)

    def exit_task(self):
        """
        退出任务
        :return:
        """
        conf_buff = self.config.tako.tako_config
        self.goto_page(page_main)
        if conf_buff.enable:
            self.goto_page(page_main)
            self.open_buff()
            if conf_buff.buff_gold_50_click:
                self.gold_50(False)
            if conf_buff.buff_gold_100_click:
                self.gold_100(False)
            if conf_buff.buff_exp_50_click:
                self.exp_50(False)
            if conf_buff.buff_exp_100_click:
                self.exp_100(False)
            self.close_buff()

        self.set_next_run(task='Tako', success=True, finish=False)
        raise TaskEnd('Tako')

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        # 重写
        from tasks.Component.GeneralBattle.battle_stuck_guard import BattleStuckGuard
        from tasks.GameUi.courtyard_hud import courtyard_controls
        guard = BattleStuckGuard(max_extensions=8)
        guard.arm(self.device)
        self.device.click_record_clear()
        # 战斗过程 随机点击和滑动 防封
        logger.info("Start battle process")
        battle_deadline = _time.monotonic() + 900
        while _time.monotonic() < battle_deadline:
            self.screenshot()
            guard.keep_alive(self.device)
            if self.appear_then_click(self.I_PREPARE_HIGHLIGHT, interval=1):
                logger.info('click prepare')
                guard.keep_alive(self.device)
            if self.appear(self.I_WIN) or self.appear(self.I_REWARD):
                logger.info('Win battle')
                self.ui_click_until_disappear(self.I_WIN)
                reward_deadline = _time.monotonic() + 30
                while _time.monotonic() < reward_deadline:
                    self.screenshot()
                    if self.appear(self.I_CHECK_MAIN) or courtyard_controls(self) or self.appear(self.I_CHECK_TEAM):
                        break
                    if self.click(self.C_REWARD_2, interval=2):
                        continue
                return True

            if self.appear(self.I_FALSE):
                logger.warning('False battle')
                self.ui_click_until_disappear(self.I_FALSE)
                return False
        logger.warning('Tako battle_wait timeout (15m)')
        return False

if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()



