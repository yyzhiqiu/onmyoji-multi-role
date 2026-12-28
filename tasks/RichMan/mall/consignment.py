# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time

from module.logger import logger

from tasks.Component.Buy.buy import Buy
# from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.mall.navbar import MallNavbar
from tasks.RichMan.config import Consignment as ConsignmentStore


class Consignment(Buy, MallNavbar):

    def execute_consignment(self, con: ConsignmentStore=None):
        """
        必须要求这个是第一个执行的对于 商店来说
        :param con:
        :return:
        """
        if not con:
            con = self.config.rich_man.consignment
        if not con.enable:
            logger.info('Consignment is not enable')
            return
        if not con.buy_sale_ticket:
            logger.info('Consignment buy_sale_ticket is not enable')
            return
        if self._enter_consignment() is False:
            logger.warning('Enter consignment timeout')
            return
        try:
            # 等待页面加载
            time.sleep(0.5)
            self.screenshot()
            # 进入寄售屋兑换页面
            if not self.ui_click(self.I_CON_ENTER, self.I_CON_ENTER_CHECK, timeout=15):
                logger.warning('Enter consignment exchange page timeout')
                return
            # 检查勾玉是否足够
            if not self.mall_check_money_legacy(1, 100):
                logger.warning('Consignment money is not enough')
                return
            remain_number = self.O_CON_NUMBER.ocr(self.device.image)
            if not isinstance(remain_number, int) or remain_number <= 0:
                logger.warning(f'Consignment number is invalid or 0: {remain_number}')
                return
            if remain_number == 10:
                self.buy_more(self.I_CON_TICKET)
            else:
                self.buy_more(self.I_CON_TICKET, remain_number)
            logger.info('Consignment buy_sale_ticket is success')
        finally:
            if hasattr(self, 'back_mall'):
                self.back_mall()






if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Consignment(c, d)

    t.execute_consignment()


