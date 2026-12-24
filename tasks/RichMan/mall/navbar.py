# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import re
import time

from module.logger import logger

from tasks.GameUi.page import page_main, page_guild, page_mall
from tasks.GameUi.game_ui import GameUi
from tasks.Component.Buy.buy import Buy
from tasks.RichMan.assets import RichManAssets



class MallNavbar(GameUi, RichManAssets):

    def _enter_consignment(self) -> bool:
        """
        进入寄售屋
        :return:
        """
        return bool(self.ui_click(self.I_MALL_CONSIGNMENT, self.I_MALL_CONSIGNMENT_CHECK, timeout=15))

    def _enter_scales(self) -> bool:
        """
        进入密卷屋 蛇皮
        :return:
        """
        return bool(self.ui_click(self.I_MALL_SCCALES, self.I_MALL_SCCALES_CHECK, timeout=15))

    def _enter_bondlings(self) -> bool:
        """
        进入契灵
        :return:
        """
        if not self._enter_scales():
            return False
        return bool(self.ui_click(self.I_MALL_BONDLINGS_SURE, self.I_MALL_BONDLINGS_ON, timeout=15))

    def _enter_sundry(self) -> bool:
        """
        进入杂货铺
        :return:
        """
        return bool(self.ui_click(self.I_MALL_SUNDRY, self.I_MALL_SUNDRY_CHECK, timeout=15))

    def _enter_special(self) -> bool:
        """
        进入特殊
        :return:
        """
        if not self._enter_sundry():
            return False
        return bool(self.ui_click(self.I_SIDE_SURE_SPECIAL, self.I_SIDE_CHECK_SPECIAL, timeout=15))

    def _enter_honor(self) -> bool:
        """
        进入荣誉 屋
        :return:
        """
        if not self._enter_sundry():
            return False
        return bool(self.ui_click(self.I_SIDE_SUER_HONOR, self.I_SIDE_CHECK_HONOR, timeout=15))

    def _enter_friendship(self) -> bool:
        """
        友情点
        :return:
        """
        if not self._enter_sundry():
            return False
        return bool(self.ui_click(self.I_SIDE_SURE_FRIENDS, self.I_SIDE_CHECK_FRIENDS, timeout=15))

    def _enter_medal(self) -> bool:
        """
        勋章
        :return:
        """
        if not self._enter_sundry():
            return False
        return bool(self.ui_click(self.I_SIDE_SURE_MEDAL, self.I_SIDE_CHECK_MEDAL, interval=3, timeout=15))

    def _enter_charisma(self) -> bool:
        """
        魅力
        :return:
        """
        if not self._enter_sundry():
            return False
        return bool(self.ui_click(self.I_SIDE_SURE_CHARISMA, self.I_SIDE_CHECK_CHARISMA, timeout=15))

    def resolve_mall_resource_ocr(self, icon_asset, fallback_ocr=None):
        """定位商城顶部货币图标构造动态 OCR，失败时回退到固定位置 OCR。"""
        ocr = icon_asset.build_mall_resource_ocr(self.device.image)
        if ocr is not None:
            return ocr
        logger.warning(f'Dynamic mall resource icon {getattr(icon_asset, "name", icon_asset)} not found, using fallback OCR')
        return fallback_ocr

    def back_mall(self):
        """
        返回商城
        :return:
        """
        self.goto_page(page_mall, skip_first_screenshot=False, timeout=6)


    def mall_resource(self, index: int) -> int:
        """
        获取商城资源，
        :param index: 从左开始数
        :return:
        """
        match = {
            1: self.O_MALL_RESOURCE_1,
            2: self.O_MALL_RESOURCE_2,
            3: self.O_MALL_RESOURCE_3,
            4: self.O_MALL_RESOURCE_4,
            5: self.O_MALL_RESOURCE_5,
            6: self.O_MALL_RESOURCE_6,
            7: self.O_MALL_RESOURCE_7,
        }
        self.screenshot()
        result = match[index].ocr(self.device.image)
        # match = re.search(r'\d+', result)
        # result = int(match.group())
        if not isinstance(result, int):
            logger.warning(f'Get mall resource {index} error, result: {result}')
        if result == 0:
            logger.warning(f'Get mall resource {index} error, result: {result}')
        return result

    def mall_check_money(self, index: int, least: int) -> bool:
        return self.mall_resource(index) >= least
    
    #add legacy check money method for compatibility, for consignment task
    def mall_check_money_legacy(self, index: int, least: int) -> bool:
        """
        Legacy implementation.
        旧版商城资源判断逻辑（包含资源获取 + 校验）用于插画屋和寄售屋任务
        :param index: 从左开始数 1-4 对应第1-4个资源 least 最少多少
        :return: bool
        """

        match = {
            1: self.O_LEGACY_MALL_RESOURCE_1,
            2: self.O_LEGACY_MALL_RESOURCE_2,
            3: self.O_LEGACY_MALL_RESOURCE_3,
            4: self.O_LEGACY_MALL_RESOURCE_4,
        }

        self.screenshot()
        result = match[index].ocr(self.device.image)

        if not isinstance(result, int):
            logger.warning(f'Get mall resource {index} error, result: {result}')
            return False

        if result == 0:
            logger.warning(f'Get mall resource {index} error, result: {result}')
            return False

        return result >= least

if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = MallNavbar(c, d)

