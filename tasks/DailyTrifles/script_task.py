# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import copy
from time import sleep
from datetime import time, datetime, timedelta

from exceptiongroup import catch
from tasks.DailyTrifles.page import page_store_gift_room

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_summon, page_guild, page_mall, page_friends
from tasks.DailyTrifles.config import DailyTriflesConfig
from tasks.DailyTrifles.assets import DailyTriflesAssets
from tasks.Component.Summon.summon import Summon

from module.logger import logger
from module.exception import TaskEnd
from module.base.timer import Timer
from tasks.DailyTrifles.config import SummonType
import re

class ScriptTask(GameUi, Summon, DailyTriflesAssets):

    def run(self):
        con = self.config.daily_trifles.trifles_config
        notes = []
        # 每日召唤
        if con.one_summon:
            self.run_one_summon()
            notes.append('每日召唤')
        if con.guild_wish:
            pass
        # 友情点
        if con.friend_love:
            self.run_friend_love()
            notes.append('友情点')
        # 吉闻
        if con.luck_msg:
            self.run_luck_msg()
            notes.append('吉闻')
        # 商店签到 or 购买寿司
        if con.store_sign or con.buy_sushi_count > 0:
            store_note = self.run_store()
            if store_note:
                notes.append(store_note)
        self.result_message = ' · '.join(notes) or '每日琐事已巡检'
        self.set_next_run('DailyTrifles', success=True, finish=False)
        raise TaskEnd('DailyTrifles')

    def run_one_summon(self):
        self.goto_page(page_summon)
        config=self.config.daily_trifles.trifles_config
        if config.summon_type == SummonType.default:
            self.summon_one(draw_mystery_pattern=config.draw_mystery_pattern)
            self.check_time()
        elif config.summon_type == SummonType.recall:
            self.summon_recall()
        self.back_summon_main()

    def check_time(self):
        config = self.config.daily_trifles.trifles_config
        now = datetime.now()
        next_run = now + self.config.daily_trifles.scheduler.success_interval
        # 检查是否跨月（next_run的月份与当前月份不同）
        if next_run.month != now.month:
            # 跨月重置神秘图案触发状态
            if not config.draw_mystery_pattern:
                config.draw_mystery_pattern = True
                logger.info(
                    f"reset draw_mystery_pattern to True, next_run: {next_run}")
        else:
            # 如果还是在同一月份，则没必要再绘制神秘图案
            config.draw_mystery_pattern = False
        self.config.save()

    def summon_recall(self):
        """
        确保在召唤界面,每日召唤一次
        召唤结束后回到 召唤主界面
        :return:
        """
        list = [self.O_SELECT_SM2, self.O_SELECT_SM3, self.O_SELECT_SM4]
        count = 0
        while True:
            count += 1

            for i in range(len(list)):
                sleep(1)
                self.goto_page(page_main)
                self.goto_page(page_summon)
                self.appear_then_click(self.I_UI_BACK_RED, interval=1)
                x, y = list[i].coord()
                self.device.click(x, y)
                sleep(1)
                self.screenshot()
                if self.appear(self.I_RECALL_TICKET):
                    break
                logger.info("Select preset group RECALL")

            self.screenshot()
            if self.appear(self.I_RECALL_TICKET):
                break
            if count >= 3:
                self.config.notifier.push(title='今忆召唤抽卡失败', content='每日任务,今忆召唤抽卡失败!!!')
                return

        logger.info('Summon one RECALL')
        self.wait_until_appear(self.I_RECALL_TICKET)
        while True:
            ticket_info = self.O_RECALL_TICKET_AREA.ocr(self.device.image)
            # 处理 None 和空字符串
            if ticket_info is None or ticket_info == '':
                ticket_info = 0
            else:
                # 使用正则表达式提取字符串中的数字
                match = re.search(r'\d+', ticket_info)
                if match:
                    ticket_info = int(match.group())
                else:
                    logger.warning(f'Invalid ticket_info value: {ticket_info}, expected a numeric string')
                    ticket_info = 0  # 将无效值设置为默认值 0
            if ticket_info <= 0:
                logger.warning('There is no any one RECALL ticket')
                return
            # 某些情况下滑动异常
            self.S_RANDOM_SWIPE_1.name = 'S_RANDOM_SWIPE'
            self.S_RANDOM_SWIPE_2.name = 'S_RANDOM_SWIPE'
            self.S_RANDOM_SWIPE_3.name = 'S_RANDOM_SWIPE'
            self.S_RANDOM_SWIPE_4.name = 'S_RANDOM_SWIPE'
            while 1:
                self.screenshot()
                if self.appear(self.I_RECALL_ONE_TICKET):
                    break
                if self.appear_then_click(self.I_RECALL_TICKET, interval=1):
                    continue

            # 画一张票
            sleep(1)
            while 1:
                self.screenshot()
                if self.appear(self.I_RECALL_SM_CONFIRM, interval=0.6):
                    self.ui_click_until_disappear(self.I_RECALL_SM_CONFIRM)
                    break
                if self.appear(self.I_SM_CONFIRM_2, interval=0.6):
                    self.ui_click_until_disappear(self.I_SM_CONFIRM_2)
                    break
                if self.appear(self.I_RECALL_ONE_TICKET, interval=1):
                    # 某些时候会点击到 “语言召唤”
                    if self.appear_then_click(self.I_UI_CANCEL, interval=0.8):
                        continue
                    self.summon()
                    continue
            logger.info('Summon one success')

    def run_guild_wish(self):
        pass

    def run_luck_msg(self):
        self.goto_page(page_friends)
        while 1:
            self.screenshot()
            if self.appear(self.I_LUCK_TITLE):
                break
            if self.appear_then_click(self.I_FRIENDSHIP_UP, interval=1):
                continue
            if self.ocr_appear_click(self.O_LUCK_MSG, interval=1):
                continue
        logger.info('Start luck msg')
        check_timer = Timer(2)
        check_timer.start()
        while 1:
            self.screenshot()

            if self.appear_then_click(self.I_CLICK_BLESS, interval=1):
                continue
            if self.appear_then_click(self.I_ONE_CLICK_BLESS, interval=1):
                continue
            if self.ui_reward_appear_click():
                logger.info('Get reward of luck msg')
                break
            if check_timer.reached():
                logger.warning('There is no any luck msg')
                break

        self.ui_click(self.I_UI_BACK_RED, self.I_CHECK_MAIN)

    def run_friend_love(self):
        self.goto_page(page_friends)
        while 1:
            self.screenshot()
            if self.appear(self.I_L_LOVE):
                break
            if self.appear_then_click(self.I_FRIENDSHIP_UP, interval=1):
                continue
            if self.appear_then_click(self.I_L_FRIENDS, interval=1):
                continue
            if self.appear_then_click(self.I_FRIEND_TAB, interval=3):
                continue
        logger.info('Start friend love')
        check_timer = Timer(2)
        check_timer.start()
        while 1:
            self.screenshot()

            if self.appear_then_click(self.I_L_COLLECT, interval=1):
                continue
            if self.ui_reward_appear_click():
                logger.info('Get reward of friend love')
                break
            if check_timer.reached():
                logger.warning('There is no any love')
                break

        self.ui_click(self.I_UI_BACK_RED, self.I_CHECK_MAIN)

    def run_store(self):
        notes = []
        self.goto_page(page_mall, confirm_wait=3)

        if self.config.daily_trifles.trifles_config.store_sign:
            note = self.run_store_sign()
            if note:
                notes.append(note)
        if self.config.daily_trifles.trifles_config.buy_sushi_count > 0:
            self.run_buy_sushi()
            notes.append('购买体力')

        self.goto_page(page_mall, skip_first_screenshot=False, timeout=8)
        self.goto_page(page_main)
        return ' · '.join(notes)

    def _mark_gift_room_free_done_today(self) -> None:
        """同步写入当日幂等标记，避免 DailyTrifles 与 KekkaiUtilize 同日重复进入礼包屋。"""
        cfg = getattr(self, 'config', None)
        pid = str(getattr(cfg, 'config_name', '') or '')
        if not re.fullmatch(r'r[0-9a-f]{24}', pid):
            return
        try:
            from datetime import timezone
            from module.role_store import database
            today = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
            with database() as db:
                db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (f'gift_room_free_done:{pid}', today))
        except Exception as exc:
            logger.warning(f'礼包屋每日礼包：写入当日缓存失败：{exc}')

    def _ocr_gift_room_tokens(self):
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import prepare_bgr_crop
        from tasks.DailyTrifles.gift_sign_logic import extract_ocr_tokens

        bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
        if bgr is None:
            return []
        return extract_ocr_tokens(get_ocr_model().detect_and_ocr(bgr), min_score=0.65)

    def run_store_sign(self) -> str:
        """商店 → 礼包屋 → 右侧「日常」页签 → 领取免费「每日礼包」（累计50天送整黑蛋）。

        严格防误购联锁：只点击标题精确为「每日礼包」且按钮文字严格为「领取/免费领取」、
        按钮区不含任何数字/魂玉/勾玉标记的卡片，绝不触碰付费礼包。
        """
        import time as _time
        from tasks.DailyTrifles.gift_sign_logic import (
            find_free_daily_gift_action,
            find_gift_room_daily_tab,
            find_gift_room_subtab,
            is_in_gift_room_daily_view,
        )

        self.goto_page(page_store_gift_room)
        logger.info('进入礼包屋，准备领取免费「每日礼包」')
        sleep(1.2)

        # 1. 切换到右侧「日常」页签（2026 版默认进入「限时」页签）
        tab_deadline = _time.monotonic() + 14.0
        in_daily = False
        while _time.monotonic() < tab_deadline:
            self.screenshot()
            tokens = self._ocr_gift_room_tokens()
            if is_in_gift_room_daily_view(tokens):
                in_daily = True
                break
            tab_xy = find_gift_room_daily_tab(tokens)
            if tab_xy is not None:
                self.device.click(x=tab_xy[0], y=tab_xy[1], control_name='礼包屋日常页签')
            else:
                self.device.click(x=1208, y=402, control_name='礼包屋日常页签兜底')
            sleep(1.5)

        if not in_daily:
            logger.warning('礼包屋未能确认进入「日常」页签，安全退出')
            return '礼包屋未确认日常页'

        # 2. 查找并校验免费「每日礼包」卡片
        claim_deadline = _time.monotonic() + 18.0
        clicked = 0
        tried_subtab = False
        while _time.monotonic() < claim_deadline:
            self.screenshot()
            if clicked > 0 and self.ui_reward_appear_click():
                dismiss_end = min(claim_deadline, _time.monotonic() + 6.0)
                sleep(0.5)
                while _time.monotonic() < dismiss_end:
                    self.screenshot()
                    if not self.appear(self.I_UI_REWARD, threshold=0.6):
                        break
                    self.ui_reward_appear_click()
                logger.info('礼包屋免费「每日礼包」领取成功')
                self._mark_gift_room_free_done_today()
                return '礼包屋每日礼包已领取'

            tokens = self._ocr_gift_room_tokens()
            action, pt = find_free_daily_gift_action(tokens)
            if action == 'already_claimed':
                self._mark_gift_room_free_done_today()
                if clicked > 0:
                    logger.info('礼包屋免费「每日礼包」已变为已领取状态')
                    return '礼包屋每日礼包已领取'
                logger.info('礼包屋免费「每日礼包」今日已领取')
                return '礼包屋每日礼包今日已领'
            if action == 'claim' and pt is not None:
                if clicked >= 2:
                    sleep(0.8)
                    continue
                self.device.click(x=pt[0], y=pt[1], control_name='领取礼包屋免费每日礼包')
                clicked += 1
                sleep(1.5)
                continue
            if action == 'not_found' and not tried_subtab:
                sub_xy = find_gift_room_subtab(tokens, ('全部', '推荐'))
                if sub_xy is not None:
                    self.device.click(x=sub_xy[0], y=sub_xy[1], control_name='礼包屋日常全部页签')
                    tried_subtab = True
                    sleep(1.2)
                    continue
            if action == 'unsafe':
                logger.warning('礼包屋「每日礼包」按钮未通过免费安全校验，停止点击防止误购')
                return '礼包屋安全拦截跳过'
            sleep(0.8)

        logger.warning('礼包屋免费「每日礼包」领取超时')
        return '礼包屋每日礼包未确认'

    def run_buy_sushi(self):

        # 进入Special
        while 1:
            from tasks.RichMan.assets import RichManAssets
            self.screenshot()
            if self.appear(RichManAssets.I_SIDE_CHECK_SPECIAL):
                break
            if self.appear_then_click(RichManAssets.I_MALL_SUNDRY, interval=1):
                continue
            if self.appear_then_click(RichManAssets.I_SIDE_SURE_SPECIAL, interval=1):
                continue

        def detect_buy_count(base_element) -> (int, int):
            # 返回count,price
            MAX_PRICE = 9999
            MAX_COUNT = 9999
            roi = copy.deepcopy(base_element.roi_front)
            roi[0] = roi[0] + roi[2]
            roi[1] = roi[1] + roi[3] - 30
            roi[2] = 60
            roi[3] = 30
            self.O_STORE_SUSHI_PRICE.roi = roi
            _price = self.O_STORE_SUSHI_PRICE.detect_text(self.device.image)
            # 保守策略，避免OCR错误购买
            try:
                _price = int(_price)
            except Exception as e:
                _price = MAX_PRICE

            if _price < 60:
                return 0, MAX_PRICE
            _count = (_price - 60) / 20
            return _count, _price

        roi = None
        # 购买体力
        while 1:
            self.screenshot()
            # count, price = detect_buy_count(roi)
            # if count >= self.config.model.daily_trifles.trifles_config.buy_sushi_count:
            #     break
            if self.appear(self.I_STORE_COST_TYPE_JADE):
                count, price = detect_buy_count(self.I_STORE_COST_TYPE_JADE)
                if count >= self.config.daily_trifles.trifles_config.buy_sushi_count:
                    break
                self.ui_click_until_disappear(self.I_STORE_COST_TYPE_JADE, interval=2)
                logger.info(f"Buy Sushi With {price} Jade")
                continue

            if self.appear(self.I_SPECIAL_SUSHI):
                # 此处确定当前购买体力所需勾玉数量的位置,用于后续识别
                count, price = detect_buy_count(self.I_SPECIAL_SUSHI)
                if count >= self.config.daily_trifles.trifles_config.buy_sushi_count:
                    break
                self.ui_click(self.I_SPECIAL_SUSHI, stop=self.I_STORE_COST_TYPE_JADE, interval=2)
                continue
        return


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)

    t.run_friend_love()
