# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time
from time import sleep

from module.exception import TaskEnd
from module.logger import logger
from module.base.timer import Timer

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import (
    page_main,
    page_collection,
    page_area_boss,
    page_secret_zones,
    page_summon,
    page_guild,
    page_touch_fish,
    random_click,
)
from tasks.WeeklyTrifles.assets import WeeklyTriflesAssets


class ScriptTask(GameUi, WeeklyTriflesAssets):

    def run(self):
        con = self.config.weekly_trifles.trifles
        parts = []
        if con.share_collect:
            parts.append(self._share_collect())
        if con.share_area_boss:
            parts.append(self._share_area_boss())
        if con.share_secret:
            parts.append(self._share_secret())
        if con.save_touch_fish:
            self._save_touch_fish()
            parts.append('摸鱼已处理')
        if con.broken_amulet and con.broken_amulet > 0:
            self._broken_amulet(con.broken_amulet)
            parts.append(f'破碎符咒{con.broken_amulet}')

        self.goto_page(page_main)
        self.result_message = ' · '.join(p for p in parts if p) or '已完成'
        self.set_next_run(task='WeeklyTrifles', success=True, finish=True)
        raise TaskEnd('WeeklyTrifles')

    def click_share(self, button, check_badge=None) -> bool:
        """
        点击分享按钮（优先微博，无微信容器下不跳转外部应用也能完成每周分享）。
        若传入 check_badge（如 I_WT_AB_JADE），当角标消失时即视为领取成功。
        """
        wait_timer = Timer(12).start()
        clicked = False
        while 1:
            self.screenshot()
            if self.ui_reward_appear_click():
                logger.info('Get reward directly on share click')
                return True
            if self.appear(self.I_WT_QR_CODE):
                break
            if clicked and check_badge is not None and not self.appear(check_badge):
                logger.info('Share weekly badge cleared after click')
                return True
            if wait_timer.reached():
                if clicked and check_badge is None:
                    logger.info('Share button clicked without QR popup (may already be obtained)')
                    return False
                logger.warning('Wait share reward/QR timeout')
                return False
            if self.appear_then_click(button, interval=3.5):
                clicked = True
                continue
        logger.info('Click share')
        get_timer = Timer(8).start()
        while 1:
            self.screenshot()
            if self.ui_reward_appear_click():
                logger.info('Get reward')
                return True
            if check_badge is not None and not self.appear(check_badge):
                logger.info('Share weekly badge cleared')
                return True
            if self.appear_then_click(
                self.I_WT_QR_CODE, self.C_WT_WECHAT, interval=3.5
            ):
                continue
            if get_timer.reached():
                logger.warning('Share timeout. The reward may have been obtained')
                return False

    def _save_touch_fish(self):
        """
        惠比寿的摸鱼行动
        :return:
        """
        logger.hr('Touch fish start')
        self.goto_page(page_guild)
        # 防止入口被折叠
        fold_timer = Timer(15).start()
        while 1:
            self.screenshot()
            if self.appear_then_click(self.I_WT_OPEN_FOLD_WINDOW, interval=1):
                continue
            if self.appear(self.I_WT_FOLD_WINDOW, interval=1):
                break
            if fold_timer.reached():
                logger.warning('Touch fish fold window timeout')
                break
        # 保存次数，后续做了也会邮件返还福运御守
        self.goto_page(page_touch_fish)
        self.ui_click_until_smt_disappear(
            random_click(ltrb=(True, False, False, False)), self.I_WT_LAST_SAVE, timeout=15
        )
        sleep(0.5)  # 等待动画
        if self.appear(self.I_WT_SAVE_ALL):
            cu_tickts, _, _ = self.O_WT_LUCKY_TICKETS.ocr(self.device.image)
            logger.info(f"当前的福运御守数量：{cu_tickts}")
            cost_tickts = self.O_WT_SAVE_COST.ocr(self.device.image)
            logger.info(f"全部存储需要花费的福运御守数量：{cost_tickts}")
            not_save_flag = True
            get_timer = Timer(15)
            get_timer.start()
            while 1:
                self.screenshot()
                if self.appear_then_click(self.I_WT_HAPPY_GET, interval=1):
                    continue
                if cu_tickts >= cost_tickts and not_save_flag:
                    if self.appear_then_click(self.I_WT_SAVE_ALL, interval=1):
                        not_save_flag = False
                    continue
                if self.appear_then_click(self.I_WT_TF_CONFIRM, interval=1):
                    continue
                if self.appear(self.I_WT_TF_SAVE_SUCCESS) and not self.appear(
                    self.I_WT_SAVE_ALL
                ):
                    logger.info('Touch fish save success')
                    break
                if cu_tickts < cost_tickts and not_save_flag:
                    logger.warning('Touch fish tickts not enough, exit!')
                    break
                if get_timer.reached():
                    logger.warning('Touch fish timeout, exit!')
                    break
        logger.hr('Touch fish finished')
        self.goto_page(page_main)

    def _dismiss_collection_popup(self) -> bool:
        """关闭图鉴内偶发的「下载插画 / 取消」弹窗。"""
        cancel_btn = getattr(self, 'I_UI_CANCEL_SAMLL', None)
        if cancel_btn is not None and self.appear_then_click(cancel_btn, interval=1.5):
            logger.info('Dismissed collection popup (cancel)')
            return True
        return False

    def _share_collect(self) -> str:
        """
        图鉴分享
        :return:
        """
        logger.hr('Share collect')
        self.goto_page(page_collection)
        # 一路进去（先判 I_WT_LOGO -> 关「下载插画」弹窗 -> 再判 I_WT_SHARE -> 最后点 I_WT_SHIKIAGMI）
        enter_timer = Timer(25).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_WT_LOGO):
                break
            if enter_timer.reached():
                logger.warning('Enter share collect timeout')
                self._dismiss_collection_popup()
                self.goto_page(page_main)
                return '图鉴超时'
            if self._dismiss_collection_popup():
                continue
            if self.appear_then_click(self.I_WT_SHARE, interval=3):
                continue
            if self.appear_then_click(self.I_WT_SHIKIAGMI, interval=3):
                continue
        # 点击分享（优先微博，无微信容器不触发「未安装相关应用」提示）
        self.screenshot()
        share_btn = self.I_WT_COLLECT_WEIBO if self.appear(self.I_WT_COLLECT_WEIBO) else self.I_WT_COLLECT_WECHAT
        got = self.click_share(share_btn)
        # 返回
        back_timer = Timer(20).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_WT_SHIKIAGMI):
                break
            if back_timer.reached():
                logger.warning('Back from share collect timeout, fallback to page_main')
                self.goto_page(page_main)
                break
            if self.appear_then_click(self.I_UI_BACK_RED, interval=1):
                continue
            if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1):
                continue
        return '图鉴已领' if got else '图鉴已分享(无弹窗)'

    def _share_area_boss(self) -> str:
        """
        地鬼分享
        :return:
        """

        def back_boss():
            back_timer = Timer(20).start()
            while 1:
                self.screenshot()
                if self.appear(self.I_WT_DAY_BATTLE) or self.appear(
                    self.I_CHECK_EXPLORATION
                ):
                    break
                if back_timer.reached():
                    logger.warning('Back to boss timeout, fallback to page_main')
                    self.goto_page(page_main)
                    return
                if self.appear_then_click(self.I_UI_BACK_RED, interval=1):
                    continue
                if self.appear_then_click(self.I_UI_BACK_BLUE, interval=1):
                    continue
                if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1):
                    continue
            logger.info('Back to boss')

        logger.hr('Share area boss')
        self.goto_page(page_area_boss)

        # 一路进去
        not_battled = False
        opened_day_list = False
        enter_timer = Timer(25).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_WT_AB_WEIBO) or self.appear(self.I_WT_AB_WECHAT):
                break
            if self.appear(self.I_WT_NO_DAY):
                not_battled = True
                break
            if enter_timer.reached():
                logger.warning('Enter share area boss timeout')
                back_boss()
                return '地鬼超时'
            if self.appear_then_click(self.I_WT_SHARE_AB, interval=1.5):
                continue
            if not opened_day_list:
                if self.appear_then_click(self.I_WT_DAY_BATTLE, interval=2):
                    opened_day_list = True
                    continue
            else:
                if self.appear_then_click(self.I_WT_DAY_BATTLE, interval=5):
                    continue
                if self.click(self.C_WT_AB_CLICK, interval=2.5):
                    continue
        if not_battled:
            back_boss()
            return '地鬼今日未打'
        # 再次检查一次这周有没有领取
        time.sleep(1)
        self.screenshot()
        if not self.appear(self.I_WT_AB_JADE):
            logger.warning('This week has been obtained')
            back_boss()
            return '地鬼本周已领'
        share_btn = self.I_WT_AB_WEIBO if self.appear(self.I_WT_AB_WEIBO) else self.I_WT_AB_WECHAT
        got = self.click_share(share_btn, check_badge=self.I_WT_AB_JADE)
        back_boss()
        return '地鬼已领' if got else '地鬼未弹奖'

    def _share_secret(self) -> str:
        """
        秘闻分享
        :return:
        """
        logger.hr('Share secret')
        self.goto_page(page_secret_zones)
        # 一路进去
        valid = False
        enter_clicks = 0
        inside_no_share_timer = None
        enter_timer = Timer(25).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_WT_SE_WECHAT):
                self.wait_until_stable(self.I_WT_SE_WECHAT, skip_first_screenshot=True)
                break
            if enter_timer.reached():
                logger.warning('Enter share secret timeout')
                self.goto_page(page_main)
                return '秘闻超时'
            # 最多点 2 次「进入」（周一首次会弹「秘闻挑战开启」横幅，第 1 下关闭横幅），避免误点「挑战」开战
            if enter_clicks < 2 and not self.appear(self.I_UI_BACK_RED):
                if self.appear_then_click(self.I_WT_ENTER_SE, interval=3):
                    enter_clicks += 1
                    continue
            if self.appear_then_click(self.I_WT_SE_SHARE, interval=5):
                valid = True
                inside_no_share_timer = None
                continue
            if self.appear(self.I_WT_SE_RANK) and (not valid):
                # 如果出现排名但是没有出现分享，那就是还没打，退出
                self.wait_until_stable(self.I_WT_SE_SHARE, skip_first_screenshot=True)
                if self.appear(self.I_WT_SE_SHARE):
                    continue
                logger.warning('This week has not been obtained')
                self.goto_page(page_main)
                return '秘闻未打'
            if enter_clicks > 0 and (self.appear(self.I_UI_BACK_RED) or enter_clicks >= 2) and not valid:
                # 已进入秘闻详情页或无分享按钮（避免再误点「进入/挑战」开战），安全退回
                if inside_no_share_timer is None:
                    inside_no_share_timer = Timer(8).start()
                elif inside_no_share_timer.reached():
                    logger.warning('No secret share button found in current UI, exiting safely')
                    self.goto_page(page_main)
                    return '秘闻暂无分享入口'
        logger.info('Enter secret')
        # 判断是否已经领取
        self.screenshot()
        if not self.appear(self.I_WT_SE_JADE):
            logger.warning('This week has been obtained')
            self.goto_page(page_main)
            return '秘闻本周已领'
        # 点击分享
        got = self.click_share(self.I_WT_SE_WECHAT)
        # 返回
        self.goto_page(page_main)
        return '秘闻已领' if got else '秘闻未弹奖'

    def _broken_amulet(self, dest_num: int):
        """

        :param dest_num:
        :return:
        """

        def exit_amulet():
            self.wait_until_appear(self.I_BM_CONFIRM, wait_time=3)
            exit_timer = Timer(15).start()
            while 1:
                self.screenshot()
                if not self.appear(self.I_BM_CONFIRM):
                    break
                if exit_timer.reached():
                    logger.warning('Exit broken amulet timeout')
                    break
                self.appear_then_click(self.I_BM_CONFIRM, interval=1)
            logger.info('Exit broken amulet')

        logger.hr('Broken amulet')
        self.goto_page(page_summon)
        self.screenshot()
        real_num = self.O_BA_AMOUNT_1.ocr(self.device.image)
        if not isinstance(real_num, int) or real_num <= 0:
            logger.warning('No broken amulet')
            return
        logger.info(f'Broken amulet: {real_num}')
        count = 0
        if not self.wait_until_appear(self.I_BM_ENTER, wait_time=15):
            logger.warning('Wait broken amulet enter button timeout')
            return
        logger.info('Enter broken amulet')
        loop_deadline = time.monotonic() + 180
        while count < dest_num:
            if time.monotonic() >= loop_deadline:
                logger.warning(f'Broken amulet overall timeout: Count[{count}]')
                exit_amulet()
                return
            self.screenshot()
            real_num = self.O_BA_AMOUNT_1.ocr(self.device.image)
            if not isinstance(real_num, int) or real_num <= 0:
                exit_amulet()
                return
            if self.appear_then_click(
                self.I_BM_ENTER, interval=1
            ) or self.appear_then_click(self.I_BM_AGAIN, interval=1):
                sleep(0.4)  # 等待动画开始
                timeout_timer = Timer(5).start()
                # 随机点击直到再次召唤出现或者超时
                while not timeout_timer.reached():
                    if not self.click(random_click(), interval=0.8):
                        continue
                    self.screenshot()
                    if self.appear(self.I_BM_AGAIN, interval=0.8):
                        break
                else:
                    logger.warning(
                        f'Wait for again timeout:Count[{count}], Remain[{real_num}]'
                    )
                    exit_amulet()
                    return
            else:
                # 既没有出现召唤破碎符咒也没有出现再次召唤, 则退出(一般不会出现这种情况, 只是为了异常处理)
                exit_amulet()
                return
            rect_10 = self.O_BA_TIMES.ocr(self.device.image, '10次')
            rect_50 = self.O_BA_TIMES.ocr(self.device.image, '50次')
            valid_10 = isinstance(rect_10, (tuple, list)) and len(rect_10) >= 4 and tuple(rect_10[:4]) != (0, 0, 0, 0) and rect_10[0] > 0
            valid_50 = isinstance(rect_50, (tuple, list)) and len(rect_50) >= 4 and tuple(rect_50[:4]) != (0, 0, 0, 0) and rect_50[0] > 0
            check_matched = self.I_BMT_CHECK.match(self.device.image)
            if not (valid_10 and valid_50 and check_matched):
                logger.warning(f'Broken amulet times OCR miss: 10={rect_10}, 50={rect_50}, check={check_matched}')
                count += 10
                continue
            x_10 = rect_10[0]
            x_50 = rect_50[0]
            x_check, y_check, width_check, height_check = self.I_BMT_CHECK.roi_front
            selected_10 = min(abs(x_10 - x_check), abs(x_50 - x_check)) == abs(
                x_10 - x_check
            )
            logger.info(f'Current selected {"10" if selected_10 else "50"} amulet')
            count += 10 if selected_10 else 50
            logger.info(f'Broken amulet:Count[{count}], Remain[{real_num}]')
            # 一次50票不超过限制且当前选择的是10票则切换50票
            if count + 50 < dest_num and selected_10:
                logger.hr('Switch to 50 amulet')
                self.device.click(
                    x=max(0, int(x_50 - width_check // 2)),
                    y=max(0, int(y_check + height_check // 2)),
                    control_name='Click_50',
                )
                self.device.click_record_clear()
            # 一次50票会超过限制且当前选择的是50票则切换10票
            if count + 50 >= dest_num and not selected_10:
                logger.hr('Switch to 10 amulet')
                self.device.click(
                    x=max(0, int(x_10 - width_check // 2)),
                    y=max(0, int(y_check + height_check // 2)),
                    control_name='Click_10',
                )
                self.device.click_record_clear()
        # 正常结束且还有票, 则执行一次退出
        exit_amulet()


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()
    # t._share_collect()
    t._share_area_boss()
    # t.click_share(t.I_WT_SE_WECHAT)
