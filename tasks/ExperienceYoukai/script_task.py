# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time
from cached_property import cached_property

from module.exception import TaskEnd
from module.logger import logger
from module.base.timer import Timer

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_team, page_shikigami_records
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.Component.GeneralRoom.general_room import GeneralRoom
from tasks.Component.GeneralInvite.general_invite import GeneralInvite
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.ExperienceYoukai.assets import ExperienceYoukaiAssets
from tasks.ExperienceYoukai.config import ExperienceYoukaiConfig


class ScriptTask(GameUi, GeneralBattle, GeneralRoom, GeneralInvite, SwitchSoul, ExperienceYoukaiAssets):

    def run(self):
        # 切换御魂
        if self.config.experience_youkai.switch_soul.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(self.config.experience_youkai.switch_soul.switch_group_team)

        if self.config.experience_youkai.switch_soul.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(self.config.experience_youkai.switch_soul.group_name,
                                         self.config.experience_youkai.switch_soul.team_name)

        # 开启加成
        con = self.config.experience_youkai.experience_youkai
        if con.buff_exp_50_click or con.buff_exp_100_click:
            self.goto_page(page_main)
            self.open_buff()
            if con.buff_exp_50_click:
                self.exp_50()
            if con.buff_exp_100_click:
                self.exp_100()
            self.close_buff()
        count = 0
        create_fails = 0
        attempts = 0
        while count < 2 and attempts < 6:
            attempts += 1
            self.goto_page(page_team)
            if not self.check_zones('经验妖怪'):
                create_fails += 1
                logger.warning('Failed to select ExperienceYoukai zone')
                if create_fails >= 3:
                    self.experience_exit(con)
                continue
            # 开始
            if not self.create_room():
                self.experience_exit(con)
            if not self.ensure_public() or not self.create_ensure():
                create_fails += 1
                if create_fails >= 3:
                    logger.warning('Create ExperienceYoukai room failed repeatedly, exiting')
                    self.experience_exit(con)
                continue
            # 进入到了房间里面
            wait_timer = Timer(50)
            wait_timer.start()
            enter_timer = Timer(15).start()
            settle_timer = None
            teammate_frames = 0
            fire_cooldown = Timer(5)
            while 1:
                self.screenshot()

                if not self.is_in_room(is_screenshot=False):
                    if enter_timer.reached() or wait_timer.reached():
                        logger.warning('Failed to enter ExperienceYoukai room in time')
                        create_fails += 1
                        if create_fails >= 3:
                            self.experience_exit(con)
                        break
                    continue
                if settle_timer is None:
                    settle_timer = Timer(2.5).start()
                if wait_timer.reached():
                    if self.appear(self.I_ADD_5_1):
                        logger.warning('Wait for too long with no teammates in ExperienceYoukai room, exiting room')
                        self.exit_room()
                        create_fails += 1
                        if create_fails >= 3:
                            self.experience_exit(con)
                        break
                    logger.warning('Wait for too long and start the challenge')
                    if self._try_click_fire(max_clicks=2):
                        count += 1
                        self.run_general_battle()
                    else:
                        self.exit_room()
                    break
                if not settle_timer.reached():
                    continue
                if self.appear(self.I_ADD_5_1):
                    teammate_frames = 0
                    continue
                teammate_frames += 1
                if teammate_frames >= 2 and (not fire_cooldown.started() or fire_cooldown.reached()):
                    # 有人进来了，可以进行挑战
                    logger.info('There is someone in the room and start the challenge')
                    if self._try_click_fire(max_clicks=2):
                        count += 1
                        self.run_general_battle()
                        break
                    teammate_frames = 0
                    fire_cooldown.reset()
        # 退出 (要么是在组队界面要么是在庭院)
        self.experience_exit(con)

    def _try_click_fire(self, max_clicks: int = 2) -> bool:
        clicks = 0
        check_timer = Timer(4.5).start()
        while not check_timer.reached():
            self.screenshot()
            if not self.is_in_room(is_screenshot=False):
                return True
            if clicks < max_clicks and self.appear_then_click(self.I_FIRE, interval=1.5, threshold=0.7):
                clicks += 1
                continue
        return not self.is_in_room(is_screenshot=False)

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        # 重写
        from tasks.Component.GeneralBattle.battle_stuck_guard import BattleStuckGuard
        guard = BattleStuckGuard(max_extensions=5)
        guard.arm(self.device)
        self.device.click_record_clear()
        # 战斗过程 随机点击和滑动 防封
        logger.info("Start battle process")
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            self.screenshot()
            guard.keep_alive(self.device)
            if self.appear_then_click(self.I_PREPARE_HIGHLIGHT, interval=1):
                logger.info('click prepare')
                guard.keep_alive(self.device)
            if self.appear(self.I_DE_WIN):
                logger.info('Win battle')
                self.ui_click_until_disappear(self.I_DE_WIN)
                return True
            if self.appear(self.I_EXP_WIN):
                logger.info('Win battle')
                self.ui_click_until_disappear(self.I_EXP_WIN)
                return True

            if self.appear(self.I_FALSE):
                logger.warning('False battle')
                self.ui_click_until_disappear(self.I_FALSE)
                return False
        logger.warning('ExperienceYoukai battle_wait timeout (10m)')
        return False

    def experience_exit(self, con):
        self.goto_page(page_main)
        if con.buff_exp_50_click or con.buff_exp_100_click:
            self.open_buff()
            if con.buff_exp_50_click:
                self.exp_50(False)
            if con.buff_exp_100_click:
                self.exp_100(False)
            self.close_buff()

        self.set_next_run(task='ExperienceYoukai', success=True, finish=False)
        raise TaskEnd('ExperienceYoukai')

if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()
