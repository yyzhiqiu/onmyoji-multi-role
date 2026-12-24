# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time
import random
import cv2
import numpy as np

from random import randint

from tasks.Component.GeneralRoom.assets import GeneralRoomAssets
from module.atom.ocr import RuleOcr
from module.atom.image import RuleImage
from tasks.base_task import BaseTask
from module.logger import logger
from module.base.timer import Timer


class GeneralRoom(BaseTask, GeneralRoomAssets):

    def create_room(self) -> bool:
        """
        创建队伍  一般是下方的黄色按钮
        :return:
        """
        logger.info('Create room')
        self.screenshot()
        if not self.appear(self.I_CREATE_ROOM):
            logger.warning('No create room button')
            return False
        click_number = 0
        deadline = time.monotonic() + 25
        while 1:
            self.screenshot()
            # 必须先判断创建弹窗是否已弹出：弹窗外变暗的「创建队伍」按钮仍能匹配，
            # 先点 I_CREATE_ROOM 会把刚弹出的创建窗口误点关闭。
            if self.appear(self.I_CREATE_ENSURE):
                return True
            if self.appear(self.I_CREATE_ENSURE_2):
                return True
            if click_number > 3 or time.monotonic() >= deadline:
                logger.warning('Create room button do not take effect')
                logger.warning('The most possible reason is that there are not challenge tickets')
                return False
            if self.appear_then_click(self.I_CREATE_ROOM, interval=4):
                click_number += 1
                continue

    def ensure_private(self) -> bool:
        """
        确认私人房间, 不公开仅邀请
        :return:
        """
        logger.info('Ensure private')
        deadline = time.monotonic() + 20
        while 1:
            self.screenshot()
            if self.appear(self.I_ENSURE_PRIVATE):
                return True
            if self.appear(self.I_ENSURE_PRIVATE_2):
                return True
            if time.monotonic() >= deadline:
                logger.warning('Ensure private timeout: create room dialog not visible')
                return False
            if self.appear_then_click(self.I_ENSURE_PRIVATE_FALSE, interval=1):
                continue
            if self.appear_then_click(self.I_ENSURE_PRIVATE_FALSE_2, interval=1):
                continue

    def ensure_public(self) -> bool:
        """
        确认公开房间， 允许任何人加入
        :return:
        """
        logger.info('Ensure public')
        timeout = Timer(20).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_ENSURE_PUBLIC):
                return True
            if self.appear(self.I_ENSURE_PUBLIC_2):
                return True
            if timeout.reached():
                logger.warning('Ensure public timeout: create room dialog not visible')
                return False
            if self.appear_then_click(self.I_ENSURE_PUBLIC_FALSE, interval=1):
                continue
            if self.appear_then_click(self.I_ENSURE_PUBLIC_FALSE_2, interval=1):
                continue

    def create_ensure(self) -> bool:
        """
        创建确认
        :return:
        """
        logger.info('Create ensure')
        self.screenshot()
        if getattr(self.device, 'image', None) is None:
            logger.warning('No screenshot image for create ensure')
            return False
        appear1 = self.I_CREATE_ENSURE.match(self.device.image)
        appear2 = self.I_CREATE_ENSURE_2.match(self.device.image)
        target = None
        if appear1:
            target = self.I_CREATE_ENSURE
        elif appear2:
            target = self.I_CREATE_ENSURE_2
        if not target:
            logger.warning('No create ensure button')
            return False

        timeout = Timer(20).start()
        while 1:
            self.screenshot()
            if not self.appear(target):
                return True
            if timeout.reached():
                logger.warning('Create ensure timeout')
                return False
            if self.appear_then_click(target, interval=1.5):
                continue

    def exit_team(self) -> bool:
        """
        在组队界面 退出组队的界面， 返回到庭院或者是你一开始进入的入口
        :return:
        """
        self.screenshot()
        if self.appear(self.I_CHECK_TEAM):
            logger.info('Exit team ui')
            deadline = time.monotonic() + 20
            while 1:
                self.screenshot()
                if not self.appear(self.I_CHECK_TEAM):
                    return True
                if time.monotonic() >= deadline:
                    logger.warning('Exit team ui timeout')
                    return False
                if self.appear_then_click(self.I_GR_BACK_YELLOW, interval=0.5):
                    continue
        return False

    def check_zones(self, name: str) -> bool:
        """
        确认副本的名称，并选中
        :param name:
        :return:
        """
        pos = self.list_find(self.L_TEAM_LIST, name)
        if not pos:
            return False
        if name == '愤怒的石距' or name == '喷怒的石距':
            name = '价悠的石距'
        self.O_GR_ZONES_NAME.keyword = name
        click_timer = Timer(1.1)
        click_timer.start()
        deadline = time.monotonic() + 20
        while 1:
            self.screenshot()

            if self.ocr_appear(self.O_GR_ZONES_NAME):
                break
            # https://github.com/runhey/OnmyojiAutoScript/issues/488
            # 只能说朴实无华
            text_ocr = self.O_GR_ZONES_NAME.ocr(self.device.image)
            if name == '石距' and name in text_ocr:
                break
            if name == '金币妖怪' and "金币" in text_ocr:
                break
            if name == '经验妖怪' and '经验' in text_ocr:
                break
            if time.monotonic() >= deadline:
                logger.warning(f'Check zones [{name}] timeout')
                return False
            if click_timer.reached():
                click_timer.reset()
                self.device.click(x=pos[0] + randint(-5, 5), y=pos[1] + randint(-5, 5))

        return True

