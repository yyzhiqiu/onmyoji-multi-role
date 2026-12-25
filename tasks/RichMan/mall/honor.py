# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time

from module.logger import logger

from tasks.GameUi.page import page_main, page_guild
from tasks.GameUi.game_ui import GameUi
from tasks.Component.Buy.buy import Buy
from tasks.RichMan.mall.navbar import MallNavbar
from tasks.RichMan.mall.special import Special, _mall_shelf_unchanged
from tasks.RichMan.config import HonorRoom


class Honor(Special):

    def execute_honor(self, con: HonorRoom = None):
        if not con:
            con = self.config.rich_man.honor_room
        if not con.enable:
            logger.info('Honor is not enable')
            return
        if self._enter_honor() is False:
            logger.warning('Enter honor shop timeout')
            return
        dev = getattr(self, 'device', None)
        if hasattr(dev, 'click_record_clear'):
            dev.click_record_clear()
        notes = getattr(self, '_richman_notes', None)
        bought = 0

        # 向下滑找到购买的物品
        mystery_bought, black_bought = False, False
        max_swipes = 8
        swipe_count = 0
        stalled_swipes = 0
        prev_swipe_img = None
        loop_deadline = time.monotonic() + 60

        while time.monotonic() < loop_deadline:
            self.screenshot()
            cur_dev = getattr(self, 'device', None)
            if prev_swipe_img is not None:
                if _mall_shelf_unchanged(prev_swipe_img, getattr(cur_dev, 'image', None)):
                    stalled_swipes += 1
                    if stalled_swipes >= 2:
                        logger.info('Honor shop reached bottom (shelf unchanged after swipe)')
                        break
                else:
                    stalled_swipes = 0
                prev_swipe_img = None
            if not mystery_bought and con.mystery_amulet and self.appear(self.I_HONOR_BLUE):
                if self._honor_mystery_amulet(con.mystery_amulet):
                    bought += 1
                mystery_bought = True
            if not black_bought and con.black_daruma_scrap and self.appear(self.I_HONOR_BLACK):
                if self._honor_black_daruma_scrap(con.black_daruma_scrap):
                    bought += 1
                black_bought = True

            # 如果所有需要购买的物品都已购买完成
            if (not con.mystery_amulet or mystery_bought) and (not con.black_daruma_scrap or black_bought):
                logger.info('All honor items processed')
                break
            # 如果滑动次数过多，避免无限循环或触发 GameTooManyClickError
            if swipe_count >= max_swipes:
                logger.info('Honor shop swipe limit reached')
                break
            # 如果滑动到底了
            if self.appear(self.I_SP_SWIPE_CHECK):
                break

            cur_img = getattr(cur_dev, 'image', None)
            if self.swipe(self.S_SP_DOWN, interval=2):
                prev_swipe_img = cur_img.copy() if hasattr(cur_img, 'copy') else cur_img
                swipe_count += 1
                time.sleep(1.2)
        if notes is not None:
            notes.append(f'荣誉买{bought}项' if bought else '荣誉已巡检')

    def _honor_mystery_amulet(self, enable: bool=False) -> bool:
        logger.hr('Buy mystery amulet', 3)
        if not enable:
            logger.info('Buy mystery amulet is disabled')
            return False

        # 检查剩余数量
        remain_number = self._special_check_remain(self.I_HONOR_BLUE)
        if not isinstance(remain_number, int):
            logger.warning('Can not get remain number')
            return False
        if remain_number == 0:
            logger.warning(f'No blue honor {remain_number}')
            return False
        money_ocr = self.resolve_mall_resource_ocr(self.I_MALL_RESOURCE_HONOR, self.O_MALL_RESOURCE_4)
        if money_ocr is None or not self.buy_check_money(money_ocr, 1500):
            logger.warning('No enough money')
            return False
        # 购买: 点商品打开购买弹窗, 点加号拉满数量后确认购买
        return bool(self.buy_more(self.I_HONOR_BLUE))

    def _honor_black_daruma_scrap(self, enable: bool=False) -> bool:
        logger.hr('Buy black daruma scrap', 3)
        if not enable:
            logger.info('Buy black daruma scrap is disabled')
            return False

        # 检查剩余数量
        remain_number = self._special_check_remain(self.I_HONOR_BLACK)
        if not isinstance(remain_number, int):
            logger.warning('Can not get remain number')
            return False
        if remain_number == 0:
            logger.warning(f'No black daruma scrap {remain_number}')
            return False
        money_ocr = self.resolve_mall_resource_ocr(self.I_MALL_RESOURCE_HONOR, self.O_MALL_RESOURCE_4)
        if money_ocr is None or not self.buy_check_money(money_ocr, 540):
            logger.warning('No enough money')
            return False
        # 使用动态位置点击购买
        ok = bool(self.buy_more(self.I_HONOR_BLACK))
        time.sleep(0.5)
        return ok


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Honor(c, d)

    t.execute_honor()

