# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from module.logger import logger

from tasks.RichMan.mall.special import Special
from tasks.RichMan.mall.friendship_points import FriendshipPoints
from tasks.RichMan.mall.medal import Medal
from tasks.RichMan.mall.charisma import Charisma
from tasks.RichMan.mall.consignment import Consignment
from tasks.RichMan.mall.scales import Scales
from tasks.RichMan.mall.honor import Honor
from tasks.RichMan.mall.bondlings import Bondlings
from tasks.GameUi.page import page_main, page_mall

class Mall(Medal, Charisma, Honor, Consignment, Scales, Bondlings):


    def execute_mall(self):
        logger.hr('Mall', 1)
        con = self.config.rich_man
        sub_configs = (
            con.consignment,
            con.scales,
            con.bondlings,
            con.special_room,
            con.honor_room,
            con.friendship_points,
            con.medal_room,
            con.charisma,
        )
        if not any(getattr(sc, 'enable', False) for sc in sub_configs):
            logger.info('No mall sub-room is enabled, skip entering page_mall')
            return
        self.goto_page(page_mall, confirm_wait=2.5)

        def _reset_clicks():
            dev = getattr(self, 'device', None)
            if hasattr(dev, 'click_record_clear'):
                dev.click_record_clear()

        # 寄售屋
        _reset_clicks()
        self.execute_consignment()
        # 蛇皮
        _reset_clicks()
        self.execute_scales()
        # 契灵
        _reset_clicks()
        self.execute_bondlings()

        # 杂货铺（每个子商店独立清空连点记录，防止跨店 sp_down 累计误触发连点保护）
        _reset_clicks()
        self.execute_special()
        _reset_clicks()
        self.execute_honor()
        _reset_clicks()
        self.execute_friendship()
        _reset_clicks()
        self.execute_medal()
        _reset_clicks()
        self.execute_charisma()

        # 退出
        self.goto_page(page_main)
