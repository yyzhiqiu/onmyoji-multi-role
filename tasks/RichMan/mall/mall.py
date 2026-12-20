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

        # 寄售屋
        self.execute_consignment()
        # 蛇皮
        self.execute_scales()
        # 契灵
        self.execute_bondlings()

        # 杂货铺
        self.execute_special()
        self.execute_honor()
        self.execute_friendship()
        self.execute_medal()
        self.execute_charisma()

        # 退出
        self.goto_page(page_main)
