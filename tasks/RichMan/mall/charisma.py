# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import time

from module.exception import CRITICAL_TASK_EXCEPTIONS
from module.logger import logger
from module.ocr.models import get_ocr_model
from module.ocr.vision_ocr import prepare_bgr_crop

from tasks.GameUi.page import page_main, page_mall, page_shikigami_records
from tasks.RichMan.config import Charisma as CharismaConfig
from tasks.RichMan.mall.charisma_logic import (
    BLACK_SCRAP_PRICE,
    BLACK_SCRAP_WEEKLY_MAX,
    BLUE_AMULET_PRICE,
    OTHER_GIFT_CARD_BOXES,
    SEIMEI_FAN_CARD_BOX,
    SEIMEI_FAN_CHARISMA,
    find_lineup_helper_entry,
    has_insufficient_gold_hint,
    is_community_list_ready,
    is_gift_drawer_open,
    is_lineup_helper_page,
    is_reward_popup,
    is_tutorial_overlay,
    parse_gift_quantity,
    parse_send_button,
    parse_weekly_charisma,
    should_gift_seimei_fan,
    verify_seimei_fan_send_safety,
)
from tasks.RichMan.mall.friendship_points import FriendshipPoints

# Fixed safe 1280x720 coordinates verified on live client inside 阵容助手.
_PT_TUTORIAL_DISMISS = (640, 480)
_PT_COMMUNITY_TAB = (42, 268)
_PT_SEIMEI_FAN_CARD = (1186, 185)
_PT_GIFT_MAX_BTN = (1038, 640)
_PT_GIFT_SEND_BTN = (1168, 640)
_PT_GIFT_CLOSE_BTN = (1213, 36)
_PT_REWARD_DISMISS = (640, 520)
_PT_LINEUP_BACK = (35, 35)

# OCR ROIs in 1280x720
_ROI_WEEKLY_CAP = (820, 565, 1255, 610)
_ROI_GIFT_QTY = (850, 622, 952, 660)
_ROI_SEND_BTN = (1082, 608, 1256, 672)

_FAN_SELECTED_GOLD_THRESHOLD = 0.35
_OTHER_SELECTED_GOLD_THRESHOLD = 0.15


def _card_gold_border_ratio(rgb_image, box: tuple[int, int, int, int]) -> float:
    """Measure bright golden selection frame ratio around a gift card (RGB image)."""
    if rgb_image is None or getattr(rgb_image, 'ndim', 0) != 3:
        return 0.0
    h, w = rgb_image.shape[:2]
    x1, y1, x2, y2 = box
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    if x2 - x1 < 8 or y2 - y1 < 8:
        return 0.0
    import numpy as np

    strips = np.concatenate(
        [
            rgb_image[y1:y1 + 3, x1:x2].reshape(-1, 3),
            rgb_image[y2 - 3:y2, x1:x2].reshape(-1, 3),
            rgb_image[y1:y2, x1:x1 + 3].reshape(-1, 3),
            rgb_image[y1:y2, x2 - 3:x2].reshape(-1, 3),
        ],
        axis=0,
    )
    r = strips[:, 0]
    g = strips[:, 1]
    b = strips[:, 2]
    mask = (r > 210) & (g > 195) & ((r.astype(int) - b.astype(int)) > 30)
    return float(mask.mean())


class Charisma(FriendshipPoints):

    def _tap_point(self, x: int, y: int, name: str = 'CHARISMA_TAP') -> None:
        self.device.click(x=x, y=y, control_name=name)

    def _ocr_words(self, roi=None) -> list:
        crop = prepare_bgr_crop(self.device.image, roi=roi, color='rgb')
        if crop is None:
            return []
        try:
            return list(get_ocr_model().detect_and_ocr(crop) or [])
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'Charisma OCR failed for roi={roi}: {exc}')
            return []

    def _ocr_texts(self, roi=None) -> list[str]:
        return [str(getattr(w, 'ocr_text', '') or '') for w in self._ocr_words(roi) if getattr(w, 'ocr_text', '')]

    def _resolve_charisma_money_ocr(self):
        """Resolve charisma top-bar currency OCR with fade-in settle and relaxed icon fallback."""
        icon_asset = getattr(self, 'I_MALL_RESOURCE_CHARISMA', None)
        build_fn = getattr(icon_asset, 'build_mall_resource_ocr', None)
        if not callable(build_fn):
            return self.resolve_mall_resource_ocr(icon_asset, self.O_MALL_RESOURCE_5)

        def _try_icon(img):
            ocr = build_fn(img)
            if ocr is not None:
                return ocr
            return build_fn(img, threshold=0.60)

        primary = _try_icon(self.device.image)
        if primary is None:
            time.sleep(0.7)
            self.screenshot()
            primary = _try_icon(self.device.image)

        owner = self

        class _ResilientCharismaOcr:
            def __init__(self, initial_ocr):
                self._ocr = initial_ocr

            def ocr(self, image):
                if self._ocr is not None:
                    val = self._ocr.ocr(image)
                    if isinstance(val, int) and val > 0:
                        return val
                fresh = _try_icon(image)
                if fresh is not None:
                    self._ocr = fresh
                    val = fresh.ocr(image)
                    if isinstance(val, int) and val > 0:
                        return val
                for slot in (getattr(owner, 'O_MALL_RESOURCE_5', None), getattr(owner, 'O_MALL_RESOURCE_4', None)):
                    if slot is None:
                        continue
                    val = slot.ocr(image)
                    if isinstance(val, int) and val > 0:
                        return val
                return 0

        if primary is None:
            logger.warning('Dynamic mall resource icon NAVBAR_MALL_RESOURCE_CHARISMA not found (0.70/0.60), using resilient fallback OCR')
        return _ResilientCharismaOcr(primary)

    def _read_charisma_balance(self, money_ocr) -> int | None:
        if money_ocr is None:
            return None
        try:
            val = money_ocr.ocr(self.device.image)
            return val if isinstance(val, int) else None
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'Read charisma balance failed: {exc}')
            return None

    def _probe_item_remain(self, button_asset) -> int:
        if not self.appear(button_asset):
            return 0
        try:
            remain = self._special_check_remain(button_asset)
            return int(remain) if isinstance(remain, int) and remain > 0 else 0
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'Check charisma item remain failed: {exc}')
            return 0

    def _exit_lineup_helper(self) -> None:
        """Cleanly close any open gift drawer / reward overlay and exit 阵容助手."""
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_CH_LINEUP_HELPER):
                # Already back on 式神录
                return
            words = self._ocr_words()
            dismiss = getattr(self, '_dismiss_optional_expansion_modal', None)
            if callable(dismiss) and dismiss(words=words):
                time.sleep(1.0)
                continue
            texts = [str(getattr(w, 'ocr_text', '') or '') for w in words if getattr(w, 'ocr_text', '')]
            if is_reward_popup(texts):
                self._tap_point(*_PT_REWARD_DISMISS, name='CHARISMA_REWARD_DISMISS')
                time.sleep(0.8)
                continue
            if is_tutorial_overlay(texts):
                self._tap_point(*_PT_TUTORIAL_DISMISS, name='CHARISMA_TUTORIAL_DISMISS')
                time.sleep(0.8)
                continue
            if is_gift_drawer_open(texts):
                self._tap_point(*_PT_GIFT_CLOSE_BTN, name='CHARISMA_GIFT_CLOSE')
                time.sleep(0.9)
                continue
            if is_lineup_helper_page(texts):
                self._tap_point(*_PT_LINEUP_BACK, name='CHARISMA_LINEUP_BACK')
                time.sleep(1.2)
                continue
            # Not in 阵容助手 anymore
            return

    def _gift_seimei_fan_in_lineup_helper(self) -> tuple[str, int]:
        """Navigate to 式神录 -> 阵容助手 -> 社区 and gift 金币晴明扇 up to weekly cap.

        Returns ``(status, gained_charisma)`` where status is one of:
        ``'gifted'``, ``'capped'``, ``'no_gold'``, ``'aborted'``.
        """
        logger.hr('Charisma Gift Seimei Fan', 2)
        gained = 0
        status = 'aborted'
        try:
            self.goto_page(page_shikigami_records)
            time.sleep(1.0)

            # 1. Enter 阵容助手 from 式神录 top bar (template + OCR fallback)
            enter_deadline = time.monotonic() + 25.0
            in_helper = False
            next_ocr_tap = 0.0
            while time.monotonic() < enter_deadline:
                self.screenshot()
                words = self._ocr_words()
                dismiss = getattr(self, '_dismiss_optional_expansion_modal', None)
                if callable(dismiss) and dismiss(words=words):
                    time.sleep(1.0)
                    continue
                texts = [str(getattr(w, 'ocr_text', '') or '') for w in words if getattr(w, 'ocr_text', '')]
                if is_tutorial_overlay(texts):
                    self._tap_point(*_PT_TUTORIAL_DISMISS, name='CHARISMA_TUTORIAL_DISMISS')
                    time.sleep(1.0)
                    continue
                if is_lineup_helper_page(texts):
                    in_helper = True
                    break
                if self.appear_then_click(self.I_CH_LINEUP_HELPER, interval=2):
                    time.sleep(1.5)
                    continue
                now = time.monotonic()
                if now >= next_ocr_tap:
                    entry_pt = find_lineup_helper_entry(words)
                    if entry_pt is not None:
                        self._tap_point(entry_pt[0], entry_pt[1], name='CHARISMA_LINEUP_HELPER_OCR')
                        next_ocr_tap = now + 2.5
                        time.sleep(1.5)
                        continue
                time.sleep(0.5)

            if not in_helper:
                logger.warning('Failed to enter 阵容助手 from 式神录')
                return 'aborted', 0

            # 2. Switch to 社区 tab and dismiss any first-time tutorials
            comm_deadline = time.monotonic() + 25.0
            in_community = False
            next_tab_tap = 0.0
            while time.monotonic() < comm_deadline:
                self.screenshot()
                texts = self._ocr_texts()
                if is_tutorial_overlay(texts):
                    self._tap_point(*_PT_TUTORIAL_DISMISS, name='CHARISMA_TUTORIAL_DISMISS')
                    time.sleep(1.0)
                    continue
                if is_community_list_ready(texts) and self.appear(self.I_CH_GIFT_BOX):
                    in_community = True
                    break
                now = time.monotonic()
                if now >= next_tab_tap:
                    self._tap_point(*_PT_COMMUNITY_TAB, name='CHARISMA_COMMUNITY_TAB')
                    next_tab_tap = now + 2.5
                time.sleep(0.6)

            if not in_community:
                logger.warning('Failed to load 斗技社区 gift list in 阵容助手')
                return 'aborted', 0

            # 3. Open first row's gift drawer
            drawer_deadline = time.monotonic() + 20.0
            drawer_open = False
            while time.monotonic() < drawer_deadline:
                self.screenshot()
                texts = self._ocr_texts()
                if is_tutorial_overlay(texts):
                    self._tap_point(*_PT_TUTORIAL_DISMISS, name='CHARISMA_TUTORIAL_DISMISS')
                    time.sleep(0.9)
                    continue
                if is_gift_drawer_open(texts) and self.appear(self.I_CH_SEIMEI_FAN):
                    drawer_open = True
                    break
                if self.appear_then_click(self.I_CH_GIFT_BOX, interval=2):
                    time.sleep(1.2)
                    continue
                time.sleep(0.5)

            if not drawer_open:
                logger.warning('Failed to open gift drawer in 斗技社区')
                return 'aborted', 0

            # 4. Check weekly cap before touching anything
            weekly = parse_weekly_charisma(self._ocr_texts(_ROI_WEEKLY_CAP))
            if weekly is not None and weekly.is_capped:
                logger.info(f'Weekly charisma already capped ({weekly.earned}/{weekly.cap}), skip gifting')
                return 'capped', 0

            # 5. Select 晴明扇 and verify golden selection frame
            sel_deadline = time.monotonic() + 12.0
            fan_selected = False
            while time.monotonic() < sel_deadline:
                self._tap_point(*_PT_SEIMEI_FAN_CARD, name='CHARISMA_SELECT_SEIMEI_FAN')
                time.sleep(0.9)
                self.screenshot()
                fan_ratio = _card_gold_border_ratio(self.device.image, SEIMEI_FAN_CARD_BOX)
                other_max = max(_card_gold_border_ratio(self.device.image, b) for b in OTHER_GIFT_CARD_BOXES)
                if fan_ratio >= _FAN_SELECTED_GOLD_THRESHOLD and other_max < _OTHER_SELECTED_GOLD_THRESHOLD:
                    fan_selected = True
                    break
            if not fan_selected:
                logger.warning('Could not verify 晴明扇 selection highlight, aborting gift to protect jade')
                return 'aborted', 0

            # 6. Tap MAX (▲▲) button so the client auto-fills up to weekly cap
            self._tap_point(*_PT_GIFT_MAX_BTN, name='CHARISMA_GIFT_MAX')
            time.sleep(1.0)
            self.screenshot()

            # 7. Four-layer anti-jade safety interlock before clicking 赠送
            fan_ratio = _card_gold_border_ratio(self.device.image, SEIMEI_FAN_CARD_BOX)
            other_max = max(_card_gold_border_ratio(self.device.image, b) for b in OTHER_GIFT_CARD_BOXES)
            gold_icon_ok = bool(self.appear(self.I_CH_SEND_GOLD_COIN))
            qty = parse_gift_quantity(self._ocr_texts(_ROI_GIFT_QTY))
            send_state = parse_send_button(self._ocr_texts(_ROI_SEND_BTN))
            weekly = parse_weekly_charisma(self._ocr_texts(_ROI_WEEKLY_CAP))

            if weekly is not None and weekly.is_capped:
                logger.info(f'Weekly charisma capped ({weekly.earned}/{weekly.cap}), skip send')
                return 'capped', 0

            safe, reason = verify_seimei_fan_send_safety(
                qty,
                send_state,
                weekly,
                fan_selected=fan_ratio >= _FAN_SELECTED_GOLD_THRESHOLD,
                other_selected=other_max >= _OTHER_SELECTED_GOLD_THRESHOLD,
                gold_icon_ok=gold_icon_ok,
            )
            if not safe:
                logger.warning(f'Seimei Fan send blocked by safety interlock: {reason}')
                if weekly is not None and weekly.is_capped:
                    return 'capped', 0
                return 'aborted', 0

            logger.info(f'Seimei Fan safety interlock passed: {reason}')
            expected_gain = weekly.gain if (weekly and weekly.gain) else (qty * SEIMEI_FAN_CHARISMA)
            prev_earned = weekly.earned if weekly else 0

            # 8. Click 赠送 and wait for 获得奖励 or weekly cap update
            self._tap_point(*_PT_GIFT_SEND_BTN, name='CHARISMA_GIFT_SEND')
            wait_deadline = time.monotonic() + 12.0
            while time.monotonic() < wait_deadline:
                time.sleep(1.0)
                self.screenshot()
                texts = self._ocr_texts()
                if has_insufficient_gold_hint(texts):
                    logger.warning('Insufficient gold to gift 晴明扇')
                    return 'no_gold', 0
                if is_reward_popup(texts):
                    gained = expected_gain
                    status = 'gifted'
                    self._tap_point(*_PT_REWARD_DISMISS, name='CHARISMA_REWARD_DISMISS')
                    time.sleep(1.0)
                    break
                updated_weekly = parse_weekly_charisma(self._ocr_texts(_ROI_WEEKLY_CAP))
                if updated_weekly is not None and updated_weekly.earned > prev_earned:
                    gained = updated_weekly.earned - prev_earned
                    status = 'gifted'
                    break

            return status, gained
        finally:
            try:
                self._exit_lineup_helper()
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception as exc:
                logger.warning(f'Cleanup exit from 阵容助手 encountered error: {exc}')

    def execute_charisma(self, con: CharismaConfig = None):
        if not con:
            logger.info('Charisma is not enable')
            con = self.config.rich_man.charisma
        if not con.enable:
            logger.info('Charisma is not enable')
            return
        if self._enter_charisma() is False:
            logger.warning('Enter charisma shop timeout')
            return
        self.screenshot()
        money_ocr = self._resolve_charisma_money_ocr()
        notes = getattr(self, '_richman_notes', None)
        bought = 0

        gift_enabled = bool(getattr(con, 'gift_seimei_fan', False))
        if gift_enabled:
            black_remain = self._probe_item_remain(self.I_CH_BLACK) if con.black_daruma_scrap else 0
            blue_remain = self._probe_item_remain(self.I_CH_BLUE) if con.mystery_amulet else 0
            current_charisma = self._read_charisma_balance(money_ocr)
            if should_gift_seimei_fan(
                gift_enabled=gift_enabled,
                want_black=bool(con.black_daruma_scrap),
                black_remain=black_remain,
                want_blue=bool(con.mystery_amulet),
                blue_remain=blue_remain,
                current_charisma=current_charisma,
            ):
                gift_status, gained = self._gift_seimei_fan_in_lineup_helper()
                if notes is not None:
                    if gift_status == 'gifted' and gained > 0:
                        notes.append(f'晴明扇+{gained}魅力')
                    elif gift_status == 'capped':
                        notes.append('魅力本周已满')
                    elif gift_status == 'no_gold':
                        notes.append('晴明扇金币不足')
                # Return to Charisma Shop to buy black scraps & mystery amulet
                if con.black_daruma_scrap or con.mystery_amulet:
                    self.goto_page(page_mall, confirm_wait=2.0)
                    if self._enter_charisma() is False:
                        logger.warning('Re-enter charisma shop after gifting failed')
                        return
                    self.screenshot()
                    money_ocr = self._resolve_charisma_money_ocr()
                else:
                    self.goto_page(page_main)
                    return

        # 开始购买
        # 黑蛋碎片（每周限购 2 片，320/片）
        if con.black_daruma_scrap:
            if self.buy_mall_more(
                buy_button=self.I_CH_BLACK,
                remain_number=True,
                money_ocr=money_ocr,
                buy_number=BLACK_SCRAP_WEEKLY_MAX,
                buy_max=BLACK_SCRAP_WEEKLY_MAX,
                buy_money=BLACK_SCRAP_PRICE,
            ):
                bought += 1
        # 蓝票（每周限购 1 张，400）
        if con.mystery_amulet:
            if self.buy_mall_one(
                buy_button=self.I_CH_BLUE,
                buy_check=self.I_CH_CHECK_BLUE,
                money_ocr=money_ocr,
                buy_money=BLUE_AMULET_PRICE,
            ):
                bought += 1
        if notes is not None:
            notes.append(f'魅力买{bought}项' if bought else '魅力已巡检')


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Charisma(c, d)
