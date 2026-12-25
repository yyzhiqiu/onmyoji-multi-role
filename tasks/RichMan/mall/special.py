# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time
import re

from module.logger import logger
from module.atom.image import RuleImage

from tasks.GameUi.page import page_main, page_guild
from tasks.RichMan.mall.navbar import MallNavbar
from tasks.Component.Buy.buy import Buy
from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.config import SpecialRoom


def _mall_shelf_unchanged(prev_img, cur_img) -> bool:
    """判断杂货铺货架主体区域 [130:560, 150:1060] 滑动前后是否几乎无变化（已触底）。"""
    if prev_img is None or cur_img is None:
        return False
    p_shape = getattr(prev_img, 'shape', None)
    c_shape = getattr(cur_img, 'shape', None)
    if not p_shape or p_shape != c_shape or len(p_shape) < 2 or p_shape[0] < 560 or p_shape[1] < 1060:
        return False
    try:
        import numpy as np
        diff = np.abs(
            prev_img[130:560, 150:1060].astype(np.int16)
            - cur_img[130:560, 150:1060].astype(np.int16)
        )
        return float(diff.mean()) < 2.0
    except Exception:
        return False


class Special(Buy, MallNavbar):

    def execute_special(self, con: SpecialRoom = None):
        if not con:
            con = self.config.rich_man.special_room
        if not con.enable:
            logger.info('Special room is not enable')
            return

        if self._enter_special() is False:
            logger.warning('Enter special shop timeout')
            return
        dev = getattr(self, 'device', None)
        if hasattr(dev, 'click_record_clear'):
            dev.click_record_clear()
        notes = getattr(self, '_richman_notes', None)
        need_totem = bool(con.totem_pass)
        need_medium = con.medium_bondling_discs > 0
        need_low = con.low_bondling_discs > 0
        totem_done = not need_totem
        medium_done = not need_medium
        low_done = not need_low
        totem_ok = False
        max_swipes = 6
        swipe_count = 0
        stalled_swipes = 0
        prev_swipe_img = None
        loop_deadline = time.monotonic() + 60
        # 向下滑找到购买的物品
        while time.monotonic() < loop_deadline:
            self.screenshot()
            cur_dev = getattr(self, 'device', None)
            if prev_swipe_img is not None:
                if _mall_shelf_unchanged(prev_swipe_img, getattr(cur_dev, 'image', None)):
                    stalled_swipes += 1
                    if stalled_swipes >= 2:
                        logger.info('Special shop reached bottom (shelf unchanged after swipe)')
                        break
                else:
                    stalled_swipes = 0
                prev_swipe_img = None
            if not totem_done and self.appear(self.I_SP_BUY_TOTEM):
                totem_ok = self._special_totom(con.totem_pass)
                totem_done = True
            if not medium_done and self.appear(self.I_SP_BUY_MEDIUM):
                self._special_medium(con.medium_bondling_discs)
                medium_done = True
            if not low_done and self.appear(self.I_SP_BUY_LOW):
                self._special_low(con.low_bondling_discs)
                low_done = True

            if totem_done and medium_done and low_done:
                logger.info('All enabled special items processed')
                break
            if swipe_count >= max_swipes:
                logger.warning('Special shop swipe limit reached')
                break
            if self.appear(self.I_SP_SWIPE_CHECK):
                # 如果滑动到底了
                logger.info('Swipe to bottom')
                break

            cur_img = getattr(cur_dev, 'image', None)
            if self.swipe(self.S_SP_DOWN, interval=2):
                prev_swipe_img = cur_img.copy() if hasattr(cur_img, 'copy') else cur_img
                swipe_count += 1
                time.sleep(1.2)
        if notes is not None:
            notes.append('特殊买御灵券' if totem_ok else '特殊已巡检')

    def _special_totom(self, totem_pass: bool) -> bool:
        """
        购买御灵，要求必须下滑出现御灵
        :return:
        """
        logger.hr('Buy totem', 3)
        if not totem_pass:
            logger.info('Buy totem is disabled')
            return False
        # 检查剩余数量
        buy_number = 40
        remain_number = self._special_check_remain(self.I_SP_BUY_TOTEM)
        if remain_number < buy_number:
            logger.warning(f'Totem is not enough: {remain_number}')
            if remain_number <= 0:
                logger.warning('Totem remain is empty')
                return False
            buy_number = remain_number
        # 用金币买的没必要再检查金币
        # 购买
        ok = bool(self.buy_more(self.I_SP_BUY_TOTEM))
        time.sleep(1)
        return ok

    def _special_medium(self, buy_number: int = 10):
        """
        购买中级盘，要求必须下滑出现中级盘
        :return:
        """
        logger.hr('Buy medium', 3)
        if buy_number <= 0:
            logger.info('Buy medium is disabled')
            return
        # 检查剩余数量
        remain_number = self._special_check_remain(self.I_SP_BUY_MEDIUM)
        if remain_number < buy_number:
            logger.warning(f'Medium is not enough: {remain_number}')
            if remain_number <= 0:
                logger.warning('Medium remain is empty')
                return
            buy_number = remain_number
        # 用金币买的没必要再检查金币
        # 购买 , 中级盘一次最多购买20个
        buy_max = 20
        logger.info(f'Buy number is {buy_number}')
        if buy_number >= buy_max:
            buy_cycles_number = buy_number // buy_max
            buy_res_number = buy_number % buy_max
        else:
            buy_cycles_number = None
            buy_res_number = buy_number

        if buy_cycles_number:
            for i in range(buy_cycles_number):
                self.buy_more(self.I_SP_BUY_MEDIUM)
                time.sleep(0.5)
        if buy_res_number:
            self.buy_more(self.I_SP_BUY_MEDIUM, buy_res_number)
            time.sleep(0.5)

    def _special_low(self, buy_number: int = 10):
        """
        购买低级盘，要求必须下滑出现低级盘
        :return:
        """
        logger.hr('Buy low', 3)
        if buy_number <= 0:
            logger.info('Buy low is disabled')
            return
        # 检查剩余数量
        remain_number = self._special_check_remain(self.I_SP_BUY_LOW)
        if remain_number < buy_number:
            logger.warning(f'Low is not enough: {remain_number}')
            if remain_number <= 0:
                logger.warning('Low remain is empty')
                return
            buy_number = remain_number
        # 用金币买的没必要再检查金币
        # 购买 , 低级级盘一次最多购买20个
        buy_max = 20
        logger.info(f'Buy number is {buy_number}')
        if buy_number >= buy_max:
            buy_cycles_number = buy_number // buy_max
            buy_res_number = buy_number % buy_max
        else:
            buy_cycles_number = None
            buy_res_number = buy_number
        if buy_cycles_number:
            for i in range(buy_cycles_number):
                if not self.buy_more(self.I_SP_BUY_LOW):
                    return
                time.sleep(0.5)
        if buy_res_number:
            self.buy_more(self.I_SP_BUY_LOW, buy_res_number)
            time.sleep(0.5)

    def _special_check_remain(self, target: RuleImage):
        """
        检查这个种类的剩余， 要求必须这个出现在当前的页面
        :param target:
        :return:
        """
        upper_midpoint = target.roi_front[0] + target.roi_front[2] // 2, target.roi_front[1]
        # 重设roi并钳制到画面合法范围内
        roi = self.O_SP_RES_NUMBER.roi
        rx = max(0, int(upper_midpoint[0] - roi[2] // 2))
        ry = max(0, int(upper_midpoint[1] - roi[3]))
        self.O_SP_RES_NUMBER.roi = [rx, ry, int(roi[2]), int(roi[3])]
        # logger.info(f'图片的ROI是: {target.roi_front}')
        # logger.info(f'上中点是：{upper_midpoint}')
        # logger.info(f'数字的ROI是: {self.O_SP_RES_NUMBER.roi}')
        result = self.O_SP_RES_NUMBER.ocr(self.device.image)
        # https://github.com/runhey/OnmyojiAutoScript/issues/1400
        result = (result.replace('？', '2').replace('?', '2')
                  .replace(':', '：').replace('火', '次')
                  .replace('教', '数').replace('刺', '剩')
                  .replace('头', '买'))
        # 冒号可能被漏识别, 如"剩余购买次数2", 所以冒号设为可选
        matched = re.search(r'(?:剩余)?(?:购买次数|本周剩余数量)：?(\d+)', result)
        result = int(matched.group(1)) if matched else 0
        logger.info(f'Remain [{result}]')
        return result


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Special(c, d)

    t.execute_special()

