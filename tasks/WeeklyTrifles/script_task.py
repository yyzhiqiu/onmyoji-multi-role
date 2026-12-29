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
            tf_note = self._save_touch_fish()
            parts.append(tf_note or '摸鱼已处理')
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

    @staticmethod
    def _load_touch_fish_logic():
        try:
            from tasks.WeeklyTrifles import touch_fish_logic as mod
            return mod
        except ImportError:
            import importlib.util
            import sys
            from pathlib import Path

            mod_name = '_wt_touch_fish_logic_fallback'
            if mod_name in sys.modules:
                return sys.modules[mod_name]
            spec = importlib.util.spec_from_file_location(
                mod_name,
                Path(__file__).resolve().parent / 'touch_fish_logic.py',
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            return mod

    def _ocr_touch_fish_tokens(self):
        try:
            from module.ocr.models import get_ocr_model
            from module.ocr.vision_ocr import prepare_bgr_crop

            bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
            if bgr is None:
                return []
            tf_logic = self._load_touch_fish_logic()
            return tf_logic.extract_touch_fish_tokens(get_ocr_model().detect_and_ocr(bgr), min_score=0.65)
        except Exception:
            return []

    def _dismiss_touch_fish_overlays(self, timeout: float = 10.0) -> None:
        """清除「上周存储 · 点击空白处关闭」气泡或首次进入引导弹窗，避免挡住储存与返回按钮。"""
        tf_logic = self._load_touch_fish_logic()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear_then_click(self.I_WT_HAPPY_GET, interval=1.0):
                sleep(0.8)
                continue
            reward_fn = getattr(self, 'ui_reward_appear_click', None)
            if callable(reward_fn) and reward_fn():
                sleep(0.5)
                continue
            tokens = self._ocr_touch_fish_tokens()
            if self.appear(self.I_WT_LAST_SAVE) or tf_logic.has_last_week_overlay(tokens):
                dev = getattr(self, 'device', None)
                if dev is not None and hasattr(dev, 'click'):
                    dev.click(x=95, y=360, control_name='关闭摸鱼上周存储提示')
                else:
                    self.ui_click_until_smt_disappear(
                        random_click(ltrb=(True, False, False, False)), self.I_WT_LAST_SAVE, timeout=6
                    )
                    return
                sleep(1.0)
                continue
            return

    def _confirm_touch_fish_dialog(self, batch_count: int = 1, timeout: float = 10.0) -> bool:
        """确认「奖励存储」弹窗：按 batch_count 点 + 号后点击底部「储存」按钮。"""
        tf_logic = self._load_touch_fish_logic()
        deadline = time.monotonic() + timeout
        adjusted = False
        confirmed = False
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear_then_click(self.I_WT_HAPPY_GET, interval=1.0):
                confirmed = True
                sleep(0.6)
                continue
            reward_fn = getattr(self, 'ui_reward_appear_click', None)
            if callable(reward_fn) and reward_fn():
                confirmed = True
                sleep(0.5)
                continue
            tokens = self._ocr_touch_fish_tokens()
            plus_xy, confirm_xy = tf_logic.find_save_dialog_controls(tokens)
            if confirm_xy is not None:
                if not adjusted and batch_count > 1 and plus_xy is not None:
                    for _ in range(batch_count - 1):
                        self.device.click(x=plus_xy[0], y=plus_xy[1], control_name='增加摸鱼储存次数')
                        sleep(0.35)
                    adjusted = True
                    sleep(0.35)
                self.device.click(x=confirm_xy[0], y=confirm_xy[1], control_name='确认奖励存储')
                confirmed = True
                sleep(1.1)
                continue
            if self.appear_then_click(self.I_WT_TF_CONFIRM, interval=1.0):
                confirmed = True
                sleep(0.8)
                continue
            btn = next(
                (t for t in tokens if t.text in ('确定', '确认', '确认储存', '确认存储') and 420 <= t.cx <= 880 and 420 <= t.cy <= 650),
                None,
            )
            if btn is not None:
                self.device.click(x=int(btn.cx), y=int(btn.cy), control_name='确认摸鱼储存')
                confirmed = True
                sleep(0.8)
                continue
            if confirmed:
                return True
            sleep(0.4)
        return confirmed

    def _save_touch_fish(self) -> str:
        """惠比寿的摸鱼行动：优先全部储存；御守不足全存时按高价值顺序逐项储存，避免 14/14 溢出。"""
        tf_logic = self._load_touch_fish_logic()

        logger.hr('Touch fish start')
        self.goto_page(page_guild)
        # 防止左侧入口被折叠横幅盖住
        fold_timer = Timer(15).start()
        goto_tf_asset = getattr(self, 'I_GUILD_GOTO_TF', None)
        while 1:
            self.screenshot()
            if goto_tf_asset is not None and self.appear(goto_tf_asset):
                break
            if self.appear_then_click(self.I_WT_OPEN_FOLD_WINDOW, interval=1):
                continue
            if self.appear(self.I_WT_FOLD_WINDOW, interval=1):
                break
            if fold_timer.reached():
                logger.warning('Touch fish fold window timeout')
                break

        self.goto_page(page_touch_fish)
        self.ui_click_until_smt_disappear(
            random_click(ltrb=(True, False, False, False)), self.I_WT_LAST_SAVE, timeout=15
        )
        self._dismiss_touch_fish_overlays(timeout=6.0)
        sleep(0.5)

        saved_actions: list[str] = []
        self.screenshot()
        tokens = self._ocr_touch_fish_tokens()
        parsed_counter = tf_logic.parse_lucky_tickets(tokens)
        if parsed_counter is not None:
            cu_tickets, cap_tickets = parsed_counter
        else:
            cu_tickets, _, cap_tickets = self.O_WT_LUCKY_TICKETS.ocr(self.device.image)

        raw_cost = self.O_WT_SAVE_COST.ocr(self.device.image) if self.appear(self.I_WT_SAVE_ALL) else None
        cost_tickets = raw_cost if isinstance(raw_cost, int) and 0 < raw_cost <= 30 else None
        logger.info(f'当前的福运御守数量：{cu_tickets}/{cap_tickets}，全部储存消耗：{cost_tickets}')

        # 路径 A：御守足够「全部储存」——保留标准节流重试点击与确认闭环
        if self.appear(self.I_WT_SAVE_ALL) and cost_tickets is not None and cu_tickets >= cost_tickets:
            not_save_flag = True
            get_timer = Timer(15).start()
            while 1:
                self.screenshot()
                if self.appear_then_click(self.I_WT_HAPPY_GET, interval=1):
                    continue
                if not_save_flag:
                    if self.appear_then_click(self.I_WT_SAVE_ALL, interval=1):
                        not_save_flag = False
                    continue
                if self.appear_then_click(self.I_WT_TF_CONFIRM, interval=1):
                    continue
                if self.appear(self.I_WT_TF_SAVE_SUCCESS) and not self.appear(self.I_WT_SAVE_ALL):
                    logger.info('Touch fish save all success')
                    saved_actions.append(f'全部储存(消耗{cost_tickets})')
                    break
                if get_timer.reached():
                    logger.warning('Touch fish save all timeout, exit!')
                    break
        else:
            # 路径 B：御守不足全存（如 13/14 vs 14）或全部储存按钮未识别时，按高价值顺序逐项储存
            loop_deadline = time.monotonic() + 120.0
            no_change_streak = 0
            prev_tickets: int | None = None
            for step in range(10):
                if time.monotonic() >= loop_deadline:
                    logger.warning('摸鱼行动达到总时长上限，结束储存')
                    break
                self.screenshot()
                tokens = self._ocr_touch_fish_tokens()
                if self.appear(self.I_WT_LAST_SAVE) or tf_logic.has_last_week_overlay(tokens):
                    self._dismiss_touch_fish_overlays(timeout=4.0)
                    self.screenshot()
                    tokens = self._ocr_touch_fish_tokens()
                parsed_counter = tf_logic.parse_lucky_tickets(tokens)
                if parsed_counter is not None:
                    cu_tickets, cap_tickets = parsed_counter
                else:
                    cu_tickets, _, cap_tickets = self.O_WT_LUCKY_TICKETS.ocr(self.device.image)

                if prev_tickets is not None and cu_tickets == prev_tickets:
                    no_change_streak += 1
                    if no_change_streak >= 2:
                        logger.info(f'摸鱼御守数量连续未变化({cu_tickets})，停止重试')
                        break
                else:
                    no_change_streak = 0

                rows = tf_logic.parse_touch_fish_rows(tokens)
                save_all_xy = tf_logic.find_save_all_button(tokens)
                raw_cost = self.O_WT_SAVE_COST.ocr(self.device.image) if save_all_xy is not None else None
                save_all_cost = raw_cost if isinstance(raw_cost, int) and 0 < raw_cost <= 30 else None

                action, click_xy, label, batch_count = tf_logic.plan_touch_fish_action(
                    cu_tickets,
                    rows,
                    save_all_xy=save_all_xy,
                    save_all_cost=save_all_cost,
                )
                logger.info(
                    f'摸鱼逐项巡检 step={step + 1}: 御守={cu_tickets}/{cap_tickets}, '
                    f'可存行={[(r.spec.display_name, r.remain_saves) for r in rows]}, 决策={action}({label})'
                )
                if action in ('done', 'insufficient') or click_xy is None:
                    break
                prev_tickets = cu_tickets
                self.device.click(x=click_xy[0], y=click_xy[1], control_name=label)
                sleep(1.0)
                if self._confirm_touch_fish_dialog(batch_count=batch_count, timeout=10.0):
                    saved_actions.append(label)
                sleep(0.8)
                if action == 'save_all':
                    break

        self._dismiss_touch_fish_overlays(timeout=4.0)
        logger.hr('Touch fish finished')
        self.goto_page(page_main)

        if saved_actions:
            if any(a.startswith('全部储存') for a in saved_actions):
                return '摸鱼全部储存'
            return f'摸鱼储存{len(saved_actions)}次'
        return '摸鱼已巡检'

    def _dismiss_collection_popup(self, *, allow_ocr: bool = False) -> bool:
        """关闭图鉴内偶发的「下载插画 / 取消」弹窗。"""
        for attr in ('I_UI_CANCEL_SAMLL', 'I_UI_CANCEL'):
            cancel_btn = getattr(self, attr, None)
            if cancel_btn is not None and self.appear_then_click(cancel_btn, interval=1.5):
                logger.info(f'Dismissed collection popup ({attr})')
                return True
        if not allow_ocr:
            return False
        img = getattr(getattr(self, 'device', None), 'image', None)
        if img is None:
            return False
        try:
            from module.ocr.models import get_ocr_model
            from module.ocr.vision_ocr import box_bounds, prepare_bgr_crop
            bgr = prepare_bgr_crop(img, color='rgb')
            if bgr is None:
                return False
            words = get_ocr_model().detect_and_ocr(bgr) or []
            for w in words:
                if getattr(w, 'score', 0) < 0.75:
                    continue
                txt = str(getattr(w, 'ocr_text', '')).replace(' ', '')
                if txt in ('取消', '暂不下载', '以后再说'):
                    bounds = box_bounds(getattr(w, 'box', None))
                    if bounds is None:
                        continue
                    _, _, _, _, cx, cy = bounds
                    if 320 <= cy <= 580 and 300 <= cx <= 700:
                        logger.info(f'Dismissed collection popup via OCR ({txt}) at ({int(cx)}, {int(cy)})')
                        self.device.click(x=int(cx), y=int(cy), control_name='关闭图鉴弹窗')
                        return True
        except Exception:
            return False
        return False

    def _share_collect(self) -> str:
        """
        图鉴分享
        :return:
        """
        logger.hr('Share collect')
        self.goto_page(page_collection)
        # 一路进去（先判 I_WT_LOGO -> 关「下载插画」弹窗 -> 再判 I_WT_SHARE -> 最后点 I_WT_SHIKIAGMI）
        enter_started = time.monotonic()
        enter_timer = Timer(40).start()
        last_ocr_check = 0.0
        while 1:
            self.screenshot()
            if self.appear(self.I_WT_LOGO):
                break
            if enter_timer.reached():
                logger.warning('Enter share collect timeout')
                self._dismiss_collection_popup(allow_ocr=True)
                self.goto_page(page_main)
                return '图鉴超时'
            now = time.monotonic()
            allow_ocr = (now - enter_started) >= 8.0 and (now - last_ocr_check) >= 4.0
            if allow_ocr:
                last_ocr_check = now
            if self._dismiss_collection_popup(allow_ocr=allow_ocr):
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
