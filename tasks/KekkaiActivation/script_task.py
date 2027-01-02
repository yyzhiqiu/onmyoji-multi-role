# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import importlib.util
from pathlib import Path
import sys
import time

import random
import re
from cached_property import cached_property
from datetime import datetime, timedelta
from module.atom.click import RuleClick

from module.base.timer import Timer
from module.atom.image_grid import ImageGrid
from module.atom.image import RuleImage
from module.base.utils import point2str
from module.logger import logger
from module.exception import TaskEnd, GameStuckError

try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)

try:
    from module.role_clock import now_naive_shanghai
except ImportError:
    _rc_spec = importlib.util.spec_from_file_location(
        '_kekkai_activation_role_clock',
        Path(__file__).resolve().parents[2] / 'module' / 'role_clock.py',
    )
    _rc_mod = importlib.util.module_from_spec(_rc_spec)
    sys.modules[_rc_spec.name] = _rc_mod
    _rc_spec.loader.exec_module(_rc_mod)
    now_naive_shanghai = _rc_mod.now_naive_shanghai

try:
    from module.ocr.vision_ocr import box_bounds, clamp_roi
except ImportError:
    _vo_spec = importlib.util.spec_from_file_location(
        '_kekkai_activation_vision_ocr',
        Path(__file__).resolve().parents[2] / 'module' / 'ocr' / 'vision_ocr.py',
    )
    _vo_mod = importlib.util.module_from_spec(_vo_spec)
    sys.modules[_vo_spec.name] = _vo_mod
    _vo_spec.loader.exec_module(_vo_mod)
    box_bounds = _vo_mod.box_bounds
    clamp_roi = _vo_mod.clamp_roi

try:
    from tasks.KekkaiActivation.planner import (
        card_search_plan as _plan_cards,
        duration_matches_star as _plan_duration_matches_star,
        exp_matches_star as _plan_exp_matches_star,
        parse_active_card_detail as _plan_parse_active_card_detail,
        parse_preview_exp as _plan_parse_preview_exp,
        parse_preview_hours as _plan_parse_preview_hours,
        star_rule_label as _plan_star_rule_label,
        star_search_plan as _plan_stars,
    )
except ImportError:
    _pl_spec = importlib.util.spec_from_file_location(
        '_kekkai_activation_planner_fallback',
        Path(__file__).resolve().parent / 'planner.py',
    )
    _pl_mod = importlib.util.module_from_spec(_pl_spec)
    sys.modules[_pl_spec.name] = _pl_mod
    _pl_spec.loader.exec_module(_pl_mod)
    _plan_cards = _pl_mod.card_search_plan
    _plan_duration_matches_star = _pl_mod.duration_matches_star
    _plan_exp_matches_star = _pl_mod.exp_matches_star
    _plan_parse_active_card_detail = _pl_mod.parse_active_card_detail
    _plan_parse_preview_exp = _pl_mod.parse_preview_exp
    _plan_parse_preview_hours = _pl_mod.parse_preview_hours
    _plan_star_rule_label = _pl_mod.star_rule_label
    _plan_stars = _pl_mod.star_search_plan

try:
    from tasks.KekkaiActivation.inventory import build_inventory_snapshot as _build_inventory_snapshot
except ImportError:
    _inv_spec = importlib.util.spec_from_file_location(
        '_kekkai_activation_inventory_fallback',
        Path(__file__).resolve().parent / 'inventory.py',
    )
    _inv_mod = importlib.util.module_from_spec(_inv_spec)
    sys.modules[_inv_spec.name] = _inv_mod
    _inv_spec.loader.exec_module(_inv_mod)
    _build_inventory_snapshot = _inv_mod.build_inventory_snapshot

from tasks.KekkaiUtilize.script_task import ScriptTask as KU
from tasks.KekkaiUtilize.utils import CardClass
from tasks.KekkaiActivation.assets import KekkaiActivationAssets
from tasks.KekkaiActivation.utils import parse_hourly_rate
from tasks.KekkaiActivation.config import ActivationConfig, CardOrder, CardStarRule, CardType
from tasks.Utils.config_enum import ShikigamiClass
from tasks.GameUi.page import page_main, page_guild, page_own_realm

""" 结界挂卡 """
class ScriptTask(KU, KekkaiActivationAssets):

    def run(self):
        con = self.config.kekkai_activation.activation_config
        self.goto_page(page_guild)

        # 在寮的主界面 检查是否有收取体力或者是收取寮资金
        # self.check_guild_ap_or_assets()

        # 进入寮结界
        self.goto_realm()

        if con.exchange_before:
            self.check_max_lv(con.shikigami_class)
        # 收取经验
        self.harvest_card()
        # 开始挂卡
        self.run_activation(con)
        exit_deadline = time.monotonic() + 60
        while time.monotonic() < exit_deadline:
            # 关闭到结界界面
            self.screenshot()
            if page_own_realm.recognizer.evaluate(self):
                break
            if self._dismiss_demount_dialog():
                continue
            if self.appear_then_click(self.I_UI_BACK_RED, interval=1):
                continue
        else:
            raise GameStuckError('结界卡页退出超时，未能返回结界界面')

        if con.exchange_max:
            self.check_max_lv(con.shikigami_class)
        self.back_guild()
        self.goto_page(page_main)

        raise TaskEnd('KekkaiActivation')

    def _dismiss_demount_dialog(self) -> bool:
        """退出结界卡页面时如出现“删除结界卡/卸下”等二次确认框，绝不点确认，只点取消。"""
        cancel_btn = getattr(self, 'I_UI_CANCEL', None)
        if cancel_btn is not None and self.appear_then_click(cancel_btn, interval=1):
            logger.warning('结界卡页出现确认弹窗，已点击取消防止误删结界卡')
            return True

        confirm_small = getattr(self, 'I_UI_CONFIRM_SAMLL', None)
        confirm_btn = getattr(self, 'I_UI_CONFIRM', None)
        has_confirm = (
            (confirm_small is not None and self.appear(confirm_small))
            or (confirm_btn is not None and self.appear(confirm_btn))
        )
        if not has_confirm:
            return False

        img = getattr(getattr(self, 'device', None), 'image', None)
        if img is not None:
            try:
                from module.ocr.models import get_ocr_model
                shape = getattr(img, 'shape', None)
                if shape is not None:
                    mbox = clamp_roi(shape, 380, 220, 900, 480)
                    if mbox is None:
                        return False
                    mx1, my1, mx2, my2 = mbox
                else:
                    mx1, my1, mx2, my2 = 380, 220, 900, 480
                modal = img[my1:my2, mx1:mx2]
                lines = get_ocr_model().detect_and_ocr(modal[:, :, ::-1].copy())
                for item in lines:
                    if getattr(item, 'ocr_text', '').replace(' ', '') == '取消':
                        bounds = box_bounds(getattr(item, 'box', None))
                        if bounds is None:
                            continue
                        _, _, _, _, cx, cy = bounds
                        px, py = int(round(mx1 + cx)), int(round(my1 + cy))
                        self.device.click(x=px, y=py, control_name='取消卸下结界卡')
                        logger.warning('结界卡页检测到卸下/删除确认框，已点击取消防止误删结界卡')
                        time.sleep(0.8)
                        return True
                joined = ''.join(getattr(item, 'ocr_text', '').replace(' ', '') for item in lines)
                if '删除结界卡' in joined or '卸下' in joined:
                    self.device.click(x=535, y=421, control_name='取消卸下结界卡')
                    logger.warning('结界卡页检测到卸下/删除确认框，已点击取消防止误删结界卡')
                    time.sleep(0.8)
                    return True
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception as exc:
                logger.warning(f'识别结界卡确认弹窗取消按钮失败：{exc}')

        time.sleep(0.5)
        return False

    @cached_property
    def dict_card_image(self) -> dict:
        match_targets = {
            CardClass.TAIKO6: self.I_CARDS_KAIKO_6,
            CardClass.TAIKO5: self.I_CARDS_KAIKO_5,
            CardClass.TAIKO4: self.I_CARDS_KAIKO_4,
            CardClass.TAIKO3: self.I_CARDS_KAIKO_3,
            CardClass.FISH6: self.I_CARDS_FISH_6,
            CardClass.FISH5: self.I_CARDS_FISH_5,
            CardClass.FISH4: self.I_CARDS_FISH_4,
            CardClass.FISH3: self.I_CARDS_FISH_3,
            CardClass.MOON6: self.I_CARDS_MOON_6,
            CardClass.MOON5: self.I_CARDS_MOON_5,
            CardClass.MOON4: self.I_CARDS_MOON_4,
            CardClass.MOON3: self.I_CARDS_MOON_3,
            CardClass.MOON2: self.I_CARDS_MOON_2,
            CardClass.MOON1: self.I_CARDS_MOON_1
        }
        return match_targets

    @cached_property
    def dict_image_card(self) -> dict:
        return {v: k for k, v in self.dict_card_image.items()}

    @staticmethod
    def _card_search_plan(card_type) -> list[CardType]:
        try:
            return _plan_cards(card_type, card_type_enum=CardType)
        except ValueError:
            logger.error(f'未知的结界卡筛选规则: {card_type}')
            raise

    @staticmethod
    def _star_search_plan(star_rule) -> list[int]:
        try:
            return _plan_stars(star_rule)
        except ValueError:
            logger.error(f'未知的结界卡星级规则: {star_rule}')
            raise

    @staticmethod
    def _star_rule_label(star_rule) -> str:
        return _plan_star_rule_label(star_rule)

    def _star_templates_for(self, single_type) -> list[tuple[int, RuleImage]]:
        if single_type == CardType.TAIKO or getattr(single_type, 'value', single_type) == CardType.TAIKO.value:
            return [
                (6, self.I_CARDS_KAIKO_6),
                (5, self.I_CARDS_KAIKO_5),
                (4, self.I_CARDS_KAIKO_4),
                (3, self.I_CARDS_KAIKO_3),
            ]
        return [
            (6, self.I_CARDS_FISH_6),
            (5, self.I_CARDS_FISH_5),
            (4, self.I_CARDS_FISH_4),
            (3, self.I_CARDS_FISH_3),
        ]

    @cached_property
    def order_targets(self) -> ImageGrid:
        con = self.config.kekkai_activation.activation_config
        plan = self._card_search_plan(con.card_type)
        star_map_taiko = {6: self.I_CARDS_KAIKO_6, 5: self.I_CARDS_KAIKO_5}
        star_map_fish = {6: self.I_CARDS_FISH_6, 5: self.I_CARDS_FISH_5}
        images = []
        for single_type in plan:
            if single_type == CardType.TAIKO:
                star_rule = getattr(con, 'taiko_star_rule', CardStarRule.STAR_6_THEN_5)
                smap = star_map_taiko
            else:
                star_rule = getattr(con, 'fish_star_rule', CardStarRule.STAR_6_ONLY)
                smap = star_map_fish
            for star in self._star_search_plan(star_rule):
                if star in smap and smap[star] not in images:
                    images.append(smap[star])
        return ImageGrid(images)

    def run_activation(self, _config: ActivationConfig) -> bool:
        """
        执行挂卡，要求在结界的界面
        顺便把下一次执行也设置了
        :return: 挂卡成功（）返回True，失败(时间没到提前来了)返回False
        退出的时候还是在挂卡界面而不是结界界面
        """
        self.goto_cards()
        # 太诡异了 为什么有这么长的动画, 那么长的动画先休息一会
        logger.hr('开始上卡（激活结界卡）')
        time.sleep(0.5)
        self._observed_screen_cards = {}
        self._last_selected_card = None
        self._inventory_scanned = False
        self._inventory_scan_complete = False
        self._scanned_card_types = set()
        selection_verified = False
        outer_deadline = time.monotonic() + 180
        for _ in range(60):
            if time.monotonic() >= outer_deadline:
                break
            self.screenshot()
            card_status = self.check_card_status()
            card_effect = self.check_card_effect()

            # 不稳定太，等待动画结束
            if not card_status and not card_effect:
                # 黄色的 ”激活“
                if self.appear(self.I_A_ACTIVATE_YELLOW, threshold=0.95):
                    continue
                if self.appear(self.I_A_DEMOUNT):
                    # 现在在动画里面
                    logger.info('正在等待结界卡动画结束')
                    logger.info('当前卡槽为空')
                    continue
            # 如果这张卡生效着，在使用中
            if card_status and card_effect:
                logger.info('已有结界卡生效，读取剩余时间')
                self.schedule_active_card(newly_activated=False)
                return False
            # 如果已经选中这张卡了， 那就激活这张卡
            if card_status and not card_effect and selection_verified:
                logger.info('结界卡已选中，准备激活')
                activate_deadline = time.monotonic() + 45
                while time.monotonic() < activate_deadline:
                    self.screenshot()
                    if self.appear(self.I_A_INVITE, threshold=0.8):
                        logger.info('游戏已显示邀请按钮，结界卡已激活')
                        break
                    if self.appear_then_click(self.I_UI_CONFIRM, interval=0.6):
                        continue
                    if self.appear_then_click(self.I_A_ACTIVATE_YELLOW, interval=2.5):
                        continue
                else:
                    raise GameStuckError('激活结界卡 45 秒内未确认生效')
                self.schedule_active_card(newly_activated=True)
                return True
            # 如果是什么都没有，那就是可以开始挂卡了
            if not card_effect:
                logger.info('按当前配置选择卡片并核对收益')
                self.screening_card(_config.card_type)
                selection_verified = True
        raise GameStuckError('结界挂卡流程超时，未能完成激活')

    def goto_cards(self):
        """
        寮结界,前往挂卡界面
        :return:
        """
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            self.screenshot()

            if self.appear(self.I_A_CHECK_CARD):
                break
            if self.appear(self.I_A_AUTO_INVITE):
                break
            if self.appear_then_click_multi_scale(self.I_SHI_CARD, interval=1):
                continue
        else:
            raise GameStuckError('60 秒内未能进入结界卡页面')
        logger.info('已进入结界卡页面')

    def check_card_status(self, screenshot=False) -> bool:
        """
        判断使用有挂卡在上面了， 判断依据就是如果没看就可以显示背景图
        :param screenshot:
        :return: 如果有卡在上面了返回True，否则返回False
        """
        if screenshot:
            self.screenshot()
        return not self.appear(self.I_A_EMPTY)

    def check_card_effect(self, screenshot=False) -> bool:
        """
        检查这张卡是否生效了, 如果是出现的“邀请”那就是生效了， 如果是“激活”那就是还没生效
        :param screenshot:
        :return: 生效返回True
        """
        if screenshot:
            self.screenshot()
        if self.appear(self.I_A_INVITE, threshold=0.8):
            return True
        elif self.appear(self.I_A_ACTIVATE_YELLOW):
            return False
        logger.info('等待识别卡片的激活状态')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_A_INVITE, threshold=0.7):
                return True
            elif self.appear(self.I_A_ACTIVATE_YELLOW):
                return False
            elif self.appear(self.I_A_ACTIVATE_GRAY):
                return False
        raise GameStuckError('30 秒内未能识别结界卡激活状态')

    def schedule_active_card(self, newly_activated):
        # 游戏已显示邀请按钮，此后即使 OCR 暂时失败也只应复查，不能再次激活。
        self.card_activated_ok = True
        self.result_message = '上卡成功，游戏已确认激活' if newly_activated else '已有结界卡生效'
        remaining_seconds = 0
        for _ in range(3):
            self.screenshot()
            delta = self.O_CARD_ALL_TIME.ocr_duration(self.device.image)
            if isinstance(delta, timedelta) and delta.total_seconds() > 0:
                remaining_seconds = int(delta.total_seconds())
                self.result_message += f'，剩余 {delta}'
                break
        else:
            delta = timedelta(minutes=5)
            remaining_seconds = int(delta.total_seconds())
            self.result_message += '，未读到倒计时，5分钟后复查'
        logger.info(self.result_message)
        selected_meta = dict(getattr(self, '_last_selected_card', None) or {})
        if not newly_activated and not selected_meta.get('hourly_rate'):
            img = getattr(getattr(self, 'device', None), 'image', None)
            if img is not None and getattr(img, 'shape', None) is not None:
                try:
                    from module.ocr.models import get_ocr_model
                    mbox = clamp_roi(img.shape, 668, 240, 1050, 397)
                    if mbox is not None:
                        x1, y1, x2, y2 = mbox
                        detail = img[y1:y2, x1:x2]
                        lines = get_ocr_model().detect_and_ocr(detail[:, :, ::-1].copy())
                        text = ''.join(getattr(item, 'ocr_text', '').replace(' ', '') for item in lines)
                        parsed = _plan_parse_active_card_detail(text)
                        if parsed:
                            selected_meta.update({k: v for k, v in parsed.items() if v})
                except CRITICAL_TASK_EXCEPTIONS:
                    raise
                except Exception:
                    pass
        active_card = {
            'card_type': selected_meta.get('card_type', ''),
            'star': int(selected_meta.get('star', 0) or 0),
            'hourly_rate': int(selected_meta.get('hourly_rate', 0) or 0),
            'status': 'active',
            'status_text': self.result_message,
            'newly_activated': bool(newly_activated),
            'remaining_seconds': remaining_seconds,
        }
        self._persist_kekkai_inventory(active_card=active_card, depleted=False)
        self.set_next_run("KekkaiActivation", target=now_naive_shanghai() + delta, server=False)

    def _select_card_type_filter(self, single_type):
        if single_type == CardType.TAIKO:
            card_class = CardClass.TAIKO
            target_class = self.I_A_CARD_KAIKO
        else:
            card_class = CardClass.FISH
            target_class = self.I_A_CARD_FISH

        open_deadline = time.monotonic() + 30
        while time.monotonic() < open_deadline:
            self.screenshot()
            if self.appear(target_class):
                time.sleep(0.3)
                self.screenshot()
                if self.appear(target_class):
                    break
            if self.click(self.C_A_SELECT_CARD_LIST, interval=2.5):
                continue
        else:
            raise GameStuckError(f'30 秒内未能展开卡片筛选菜单（{card_class}）')
        logger.info('出现卡片类型：{}'.format(card_class))
        pick_deadline = time.monotonic() + 30
        while time.monotonic() < pick_deadline:
            self.screenshot()
            if not self.appear(target_class):
                break
            if self.appear_then_click(target_class, interval=1):
                continue
        else:
            raise GameStuckError(f'30 秒内未能选中卡片类型（{card_class}）')
        logger.info('已选卡片类型：{}'.format(card_class))
        time.sleep(0.8)

    @staticmethod
    def _parse_preview_hours(text: str):
        return _plan_parse_preview_hours(text)

    @staticmethod
    def _parse_preview_exp(text: str):
        return _plan_parse_preview_exp(text)

    @staticmethod
    def _duration_matches_star(delta: timedelta, target_star: int) -> bool:
        return _plan_duration_matches_star(delta, target_star)

    @staticmethod
    def _exp_matches_star(exp: int, target_star: int) -> bool:
        return _plan_exp_matches_star(exp, target_star)

    def _card_type_params(self, active_type):
        con = self.config.kekkai_activation.activation_config
        val = getattr(active_type, 'value', active_type)
        if active_type == CardType.TAIKO or val == CardType.TAIKO.value:
            return (
                CardType.TAIKO,
                '太鼓',
                '勾玉',
                getattr(con, 'taiko_star_rule', CardStarRule.STAR_6_THEN_5),
                getattr(con, 'taiko_order', CardOrder.LOWEST),
            )
        if active_type == CardType.FISH or val == CardType.FISH.value:
            return (
                CardType.FISH,
                '斗鱼',
                '体力',
                getattr(con, 'fish_star_rule', CardStarRule.STAR_6_ONLY),
                getattr(con, 'fish_order', CardOrder.HIGHEST),
            )
        logger.error('未知的结界卡筛选规则')
        raise ValueError('未知的结界卡筛选规则')

    def screening_card(self, rule):
        """
        开始挑选卡，支持按星级顺序与同星级收益排序，并在主卡类无合适卡时自动切到备用卡类。
        """
        try:
            plan = self._card_search_plan(rule)
        except ValueError:
            logger.warning('未知的上卡规则')
            self.push_notify(content='Unknown card rule')
            return

        self._rejected_preview_cards = set()
        for single_type in plan:
            norm_type, kind, _, star_rule, order = self._card_type_params(single_type)
            star_plan = self._star_search_plan(star_rule)
            self._select_card_type_filter(norm_type)

            for idx, target_star in enumerate(star_plan):
                did_swipe_any = False
                for _preview_try in range(3):
                    selection, did_swipe = self._find_card_of_star(norm_type, target_star, order)
                    did_swipe_any = did_swipe_any or did_swipe
                    if selection is None:
                        logger.info(f'{kind}页未找到 {target_star}★ 卡片')
                        break

                    target, resource, rate, matched_star = selection
                    card_sig = (
                        str(getattr(norm_type, 'value', norm_type)),
                        matched_star,
                        rate,
                        round(target.roi_front[1] / 24),
                    )
                    if card_sig in self._rejected_preview_cards:
                        logger.warning(f'跳过已校验不符的候选卡：{matched_star}★{kind} {resource}+{rate}/H')
                        break

                    self.click(target)
                    deadline = time.monotonic() + 45
                    mismatch_count = 0
                    rejected = False
                    while time.monotonic() < deadline:
                        self.screenshot()
                        if not self.appear(self.I_A_ACTIVATE_YELLOW):
                            continue
                        from module.ocr.models import get_ocr_model
                        detail = self.device.image[240:397, 668:1050]
                        lines = get_ocr_model().detect_and_ocr(detail[:, :, ::-1].copy())
                        text = ''.join(item.ocr_text.replace(' ', '') for item in lines)
                        if not (kind in text and re.search(resource + r'\D{0,3}' + str(rate) + r'(?!\d)', text)):
                            time.sleep(0.8)
                            continue
                        hours = self._parse_preview_hours(text)
                        if hours is not None and hours >= 1:
                            if not self._duration_matches_star(timedelta(hours=hours), matched_star):
                                mismatch_count += 1
                                logger.warning(
                                    f'上卡预览总时长 {hours}小时 与目标 {matched_star}★ 不符（第 {mismatch_count} 次）'
                                )
                                if mismatch_count >= 2:
                                    self._rejected_preview_cards.add(card_sig)
                                    rejected = True
                                    break
                                time.sleep(0.8)
                                continue
                        exp = self._parse_preview_exp(text)
                        if exp is not None:
                            if not self._exp_matches_star(exp, matched_star):
                                mismatch_count += 1
                                logger.warning(
                                    f'上卡预览式神经验 +{exp}/h 与目标 {matched_star}★ 不符（第 {mismatch_count} 次）'
                                )
                                if mismatch_count >= 2:
                                    self._rejected_preview_cards.add(card_sig)
                                    rejected = True
                                    break
                                time.sleep(0.8)
                                continue
                        suffix = f'，时长 {hours}小时' if hours else ''
                        logger.info(f'上卡预览已核对：{matched_star}★{kind}，{resource}每小时 +{rate}{suffix}')
                        self._last_selected_card = {
                            'card_type': kind,
                            'star': int(matched_star),
                            'hourly_rate': int(rate),
                        }
                        return
                    if rejected:
                        logger.warning(f'候选卡 {matched_star}★{kind} {resource}+{rate}/H 连续预览不符，跳过并继续查找')
                        continue
                    raise GameStuckError('45 秒内未能确认所选卡片的预览，已停止激活')

                if idx + 1 < len(star_plan) and did_swipe_any:
                    logger.info(f'重选{kind}筛选以回到列表顶部，继续查找 {star_plan[idx + 1]}★')
                    self._select_card_type_filter(norm_type)

        self._card_not_found()

    def _detect_star_icons(self, image, single_type) -> list[tuple[int, float, float]]:
        """匹配当前屏幕可见结界卡图标，按行去重并保留最高置信度星级，返回 [(star, score, cy), ...]。"""
        if image is None:
            return []
        raw = []
        for star, tpl in self._star_templates_for(single_type):
            threshold = getattr(tpl, 'threshold', 0.8)
            matches = tpl.match_all_any(image, threshold=threshold, nms_threshold=0.3) or []
            for m in matches:
                score, _, y, _, h = m
                cy = float(y) + float(h) / 2.0
                raw.append((star, float(score), cy))
        # 按置信度降序贪心去重：同一行只保留得分最高的星级模板
        raw.sort(key=lambda item: item[1], reverse=True)
        kept = []
        for star, score, cy in raw:
            if any(abs(k_cy - cy) <= 55.0 for _, _, k_cy in kept):
                continue
            kept.append((star, score, cy))
        kept.sort(key=lambda item: item[2])
        return kept

    @staticmethod
    def _pair_cards_with_stars(
        results,
        check_card: str,
        ocr_roi_y: int,
        star_icons: list[tuple[int, float, float]],
        max_y_gap: float = 65.0,
    ) -> list[tuple[int, int, object]]:
        """将右侧每小时收益 OCR 与左侧星级图标按行中心 y 配对，无法配对时不猜测星级。"""
        parsed = []
        for result in results or []:
            if check_card not in getattr(result, 'ocr_text', ''):
                continue
            rate = parse_hourly_rate(result.ocr_text, check_card)
            if rate is None:
                logger.info(f"收益格式未核实，跳过该行：{result.ocr_text}")
                continue
            ocr_cy = float(ocr_roi_y) + (float(result.box[0][1]) + float(result.box[2][1])) / 2.0
            parsed.append((ocr_cy, rate, result))

        if not parsed or not star_icons:
            return []

        candidates = []
        for p_idx, (ocr_cy, _, _) in enumerate(parsed):
            for i_idx, (star, _, star_cy) in enumerate(star_icons):
                gap = abs(ocr_cy - star_cy)
                if gap <= max_y_gap:
                    candidates.append((gap, p_idx, i_idx))
        candidates.sort(key=lambda item: item[0])

        used_ocr = set()
        used_icon = set()
        paired = []
        for _, p_idx, i_idx in candidates:
            if p_idx in used_ocr or i_idx in used_icon:
                continue
            used_ocr.add(p_idx)
            used_icon.add(i_idx)
            _, rate, result = parsed[p_idx]
            star = star_icons[i_idx][0]
            paired.append((star, rate, result))
        paired.sort(key=lambda item: item[2].box[0][1])
        return paired

    @staticmethod
    def _pick_from_visible(eligible, order):
        """按 highest/lowest 从当前屏已达标卡中选择一张；同分时最高选上方、最低选下方。"""
        if order == CardOrder.LOWEST or str(getattr(order, 'value', order)) == 'lowest':
            return min(eligible, key=lambda item: (item[1], -item[2].box[0][1]))
        return max(eligible, key=lambda item: (item[1], -item[2].box[0][1]))

    def _make_card_click(self, result, check_card: str, rate: int, star: int):
        bounds = box_bounds(getattr(result, 'box', None))
        if bounds is not None:
            left, top, right, bottom, _, _ = bounds
        else:
            left, top, right, bottom = 0.0, 0.0, 1.0, 1.0
        x_min = self.O_CHECK_CARD_NUMBER.roi[0] + left
        y_min = self.O_CHECK_CARD_NUMBER.roi[1] + top
        width = max(1, int(round(right - left)))
        height = max(1, int(round(bottom - top)))
        roi = max(0, int(round(x_min))), max(0, int(round(y_min))), width, height
        target = RuleClick(roi_front=roi, roi_back=roi, name="tmpclick")
        logger.info(f"选择挂卡: {star}★ [{getattr(result, 'ocr_text', '')}] {roi}")
        return target, check_card, rate, star

    def _swipe_card_list(self, direction: str = 'down', distance: int = 410):
        duration = 2
        safe_pos_x = random.randint(200, 400)
        if direction == 'up':
            safe_pos_y = random.randint(230, 250)
            p1 = (safe_pos_x, safe_pos_y)
            p2 = (safe_pos_x, min(680, safe_pos_y + distance))
        else:
            safe_pos_y = random.randint(580, 600)
            p1 = (safe_pos_x, safe_pos_y)
            p2 = (safe_pos_x, max(40, safe_pos_y - distance))
        logger.info('滑动 %s → %s，耗时 %s 秒' % (point2str(*p1), point2str(*p2), duration))
        self.device.swipe_adb(p1, p2, duration=duration)
        time.sleep(1)

    def _list_snapshot(self):
        img = getattr(getattr(self, 'device', None), 'image', None)
        if img is None:
            return None
        try:
            import cv2
            return cv2.cvtColor(img[180:600, 180:620], cv2.COLOR_RGB2GRAY)
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            return None

    @staticmethod
    def _snapshots_similar(snap, prev_snap) -> bool:
        if snap is None or prev_snap is None:
            return False
        if snap is prev_snap:
            return True
        try:
            import cv2
            return float(cv2.absdiff(snap, prev_snap).mean()) < 2.0
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            return snap == prev_snap

    def _scan_screen_cards(self, single_type, check_card: str, target_star: int):
        results = self.O_CHECK_CARD_NUMBER.detect_and_ocr(self.device.image)
        logger.info(f"识别到卡: {[result.ocr_text for result in results if check_card in getattr(result, 'ocr_text', '')]}")
        star_icons = self._detect_star_icons(self.device.image, single_type)
        paired = self._pair_cards_with_stars(
            results,
            check_card,
            self.O_CHECK_CARD_NUMBER.roi[1],
            star_icons,
        )
        type_label = '太鼓' if (single_type == CardType.TAIKO or str(getattr(single_type, 'value', single_type)) == '太鼓') else '斗鱼'
        self._inventory_scanned = True
        scanned_types = getattr(self, '_scanned_card_types', None)
        if isinstance(scanned_types, set):
            scanned_types.add(type_label)
        observed = getattr(self, '_observed_screen_cards', None)
        if isinstance(observed, dict):
            roi_y = self.O_CHECK_CARD_NUMBER.roi[1]
            for star, rate, res in paired:
                bounds = box_bounds(getattr(res, 'box', None))
                top = bounds[1] if bounds is not None else 0.0
                key = (type_label, int(star), int(rate), round((roi_y + top) / 48))
                observed[key] = {'card_type': type_label, 'star': int(star), 'hourly_rate': int(rate), 'count': 1}
        eligible = [item for item in paired if item[0] == target_star]
        rejected = getattr(self, '_rejected_preview_cards', None)
        if rejected:
            roi_y = self.O_CHECK_CARD_NUMBER.roi[1]
            type_key = str(getattr(single_type, 'value', single_type))
            filtered = []
            for item in eligible:
                star, rate, res = item
                bounds = box_bounds(getattr(res, 'box', None))
                top = bounds[1] if bounds is not None else 0.0
                sig = (type_key, star, rate, round((roi_y + top) / 24))
                if sig not in rejected:
                    filtered.append(item)
            eligible = filtered
        all_stars = {item[0] for item in paired} | {icon[0] for icon in star_icons}
        logger.info(
            f"星级配对: {[f'{s}★{check_card}+{r}/H' for s, r, _ in paired]} "
            f"(星级图标: {[s for s, _, _ in star_icons]})"
        )
        return eligible, all_stars

    def _find_card_of_star(self, single_type, target_star: int, order):
        """在当前筛选列表下按星级和收益顺序查找目标卡，返回 (selection_or_None, did_swipe)。"""
        check_card = '勾玉' if single_type == CardType.TAIKO else '体力'
        is_lowest = (order == CardOrder.LOWEST or str(getattr(order, 'value', order)) == 'lowest')
        act_cfg = getattr(getattr(getattr(self, 'config', None), 'kekkai_activation', None), 'activation_config', None)
        protect_floor = max(1, int(getattr(act_cfg, 'protect_star_threshold', 5) or 5))
        MAX_SWIPES = 15
        seen_target = False
        did_swipe = False
        prev_snap = None
        empty_swipes = 0

        for step in range(MAX_SWIPES + 1):
            self.screenshot()
            eligible, all_stars = self._scan_screen_cards(single_type, check_card, target_star)
            has_lower_star = any(s < target_star for s in all_stars)
            has_higher_star = any(s > target_star for s in all_stars)
            snap = self._list_snapshot()
            at_bottom = self._snapshots_similar(snap, prev_snap)
            if at_bottom or any(s < protect_floor for s in all_stars):
                self._inventory_scan_complete = True

            if eligible:
                seen_target = True
                if not is_lowest:
                    star, rate, chosen = self._pick_from_visible(eligible, CardOrder.HIGHEST)
                    return self._make_card_click(chosen, check_card, rate, star), did_swipe
                if has_lower_star or at_bottom or step == MAX_SWIPES:
                    star, rate, chosen = self._pick_from_visible(eligible, CardOrder.LOWEST)
                    return self._make_card_click(chosen, check_card, rate, star), did_swipe
                prev_snap = snap
                self._swipe_card_list('down', distance=340)
                did_swipe = True
                continue

            if seen_target:
                logger.info(f'列表滑过 {target_star}★ 边界，回滑查找最低收益 {target_star}★ 卡')
                for _ in range(2):
                    self._swipe_card_list('up', distance=260)
                    did_swipe = True
                    self.screenshot()
                    back_eligible, _ = self._scan_screen_cards(single_type, check_card, target_star)
                    if back_eligible:
                        star, rate, chosen = self._pick_from_visible(back_eligible, CardOrder.LOWEST)
                        return self._make_card_click(chosen, check_card, rate, star), did_swipe
                return None, did_swipe

            if has_lower_star or at_bottom:
                logger.info(f'当前列表已过 {target_star}★ 区间或到底，无 {target_star}★ 可用卡')
                return None, did_swipe

            if has_higher_star:
                empty_swipes = 0
                if step == MAX_SWIPES:
                    return None, did_swipe
                prev_snap = snap
                self._swipe_card_list('down', distance=340)
                did_swipe = True
                continue

            empty_swipes += 1
            if empty_swipes >= 3 or step == MAX_SWIPES:
                logger.info(f'本轮扫描未找到可用的 {target_star}★ 卡片')
                return None, did_swipe
            prev_snap = snap
            self._swipe_card_list('down', distance=340)
            did_swipe = True

        return None, did_swipe

    def check_card_num(self, card_type=None):
        con = self.config.kekkai_activation.activation_config
        active_type = card_type or con.card_type
        norm_type, _, _, star_rule, order = self._card_type_params(active_type)
        star_plan = self._star_search_plan(star_rule)
        for idx, target_star in enumerate(star_plan):
            selection, did_swipe = self._find_card_of_star(norm_type, target_star, order)
            if selection is not None:
                return selection
            if idx + 1 < len(star_plan) and did_swipe:
                self._select_card_type_filter(norm_type)
        return None

    def _persist_kekkai_inventory(self, *, active_card=None, depleted: bool = False, base_dir: Path | None = None):
        """Lazily persist Kekkai inventory snapshot & synthesis advice to JSONL + SQLite meta."""
        import json

        pid = str(getattr(getattr(self, 'config', None), 'config_name', '') or '').strip()
        if not pid and base_dir is None:
            return None
        pid = pid or 'unknown'

        activation = getattr(getattr(getattr(self, 'config', None), 'kekkai_activation', None), 'activation_config', None)
        min_protect_star = int(getattr(activation, 'protect_star_threshold', 5) or 5)
        protect_moon = bool(getattr(activation, 'protect_moon_high_star', False))
        min_reserve = int(getattr(activation, 'low_stock_threshold', 2) if getattr(activation, 'low_stock_threshold', None) is not None else 2)
        pref = str(getattr(activation, 'synthesis_preference', 'taiko') or 'taiko')
        card_type = getattr(activation, 'card_type', '太鼓')

        observed = getattr(self, '_observed_screen_cards', None)
        cards_list = list(observed.values()) if isinstance(observed, dict) else []
        raw_scanned = getattr(self, '_inventory_scanned', None)
        if raw_scanned is None:
            inventory_scanned = bool(cards_list) or bool(depleted)
        else:
            inventory_scanned = bool(raw_scanned) or bool(cards_list)
        raw_complete = getattr(self, '_inventory_scan_complete', None)
        scan_complete = True if raw_complete is None else bool(raw_complete)
        raw_types = getattr(self, '_scanned_card_types', None)
        scanned_types = sorted(raw_types) if isinstance(raw_types, (set, list, tuple)) and raw_types else None

        previous_snapshot = None
        meta_key = f'kekkai_inventory:{pid}'
        try:
            from module import role_store
            with role_store.database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', (meta_key,)).fetchone()
                if row and row[0]:
                    parsed_prev = json.loads(row[0])
                    if isinstance(parsed_prev, dict):
                        previous_snapshot = parsed_prev
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            previous_snapshot = None

        now_sh = now_naive_shanghai()
        snapshot = _build_inventory_snapshot(
            pid=pid,
            date_str=now_sh.strftime('%Y-%m-%d'),
            at_str=now_sh.strftime('%Y-%m-%d %H:%M:%S'),
            card_type=str(getattr(card_type, 'value', card_type)),
            cards=cards_list,
            active_card=active_card,
            min_reserve=min_reserve,
            min_protect_star=min_protect_star,
            protect_moon_high_star=protect_moon,
            target_preference=pref,
            depleted=depleted,
            inventory_scanned=inventory_scanned,
            scan_complete=scan_complete,
            scanned_types=scanned_types,
            previous_snapshot=previous_snapshot,
        )

        if base_dir is None:
            try:
                from module import role_profiles as profiles
                target_dir = Path(profiles.D)
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception:
                target_dir = Path('config') / 'rotation'
        else:
            target_dir = Path(base_dir)

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            rec_file = target_dir / 'kekkai_records.jsonl'
            line = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')) + '\n'
            with rec_file.open('a', encoding='utf-8') as fh:
                try:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                except Exception:
                    pass
                fh.write(line)
                fh.flush()
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'写入结界库存记录文件失败（不影响主流程）: {exc}')

        try:
            from module import role_store
            meta_key = f'kekkai_inventory:{pid}'
            with role_store.database() as db:
                db.execute(
                    'INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',
                    (meta_key, json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'))),
                )
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'写入结界库存 SQLite meta 失败（不影响主流程）: {exc}')

        if snapshot.get('low_stock') and snapshot.get('alert_message'):
            logger.warning(snapshot['alert_message'])
        return snapshot

    def _card_not_found(self):
        activation = self.config.kekkai_activation.activation_config
        plan = self._card_search_plan(activation.card_type)
        parts = [
            (f"太鼓（{self._star_rule_label(getattr(activation, 'taiko_star_rule', CardStarRule.STAR_6_THEN_5))}）"
             if ct == CardType.TAIKO else
             f"斗鱼（{self._star_rule_label(getattr(activation, 'fish_star_rule', CardStarRule.STAR_6_ONLY))}）")
            for ct in plan
        ]
        # 没有合格卡是正常结果，不更改用户所选类型，也不暂停角色的其他任务；标记断粮以便发告警提醒补卡。
        next_check = now_naive_shanghai() + timedelta(days=1)
        self.card_depleted_alert = True
        self.card_depleted_next_run = next_check.strftime('%m-%d %H:%M')
        self.result_message = (
            f"未找到符合条件的{'或'.join(parts)}，"
            "本轮未激活结界卡，24 小时后重查"
        )
        logger.info(self.result_message)
        self._persist_kekkai_inventory(active_card={'status': 'depleted'}, depleted=True)
        self.set_next_run("KekkaiActivation",
                          target=next_check, server=False)
        raise TaskEnd('KekkaiActivation')

    def harvest_card(self):
        """
        收卡的经验
        :return:
        """
        cards = [
            self.I_A_HARVEST_EXP,  # 如果到最后没有领的话有下面的一些图片
            self.I_A_HARVEST_FISH4,  # 斗鱼4/5区别不大 斗鱼的如果一直没有领的话
            self.I_A_HARVEST_KAIKO_4,  # 太鼓4
            self.I_A_HARVEST_KAIKO_3,   # 太鼓3
            self.I_A_HARVEST_KAIKO_6,  # 太鼓6
            self.I_A_HARVEST_FISH_6,  # 斗鱼6
            self.I_A_HARVEST_MOON_3,  # 太阴3
            self.I_A_HARVEST_FISH_3,  # 斗鱼三
        ]
        for i in range(5):
            self.screenshot()
            appear = [ self.appear_then_click_multi_scale(card, threshold=0.7) for card in cards ]
            if any(appear):
                break
        logger.info("")


if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device
    import cv2

    c = Config('oas1')
    d = Device(c)

    t = ScriptTask(c, d)
    t.run()
