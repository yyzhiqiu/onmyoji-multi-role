# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import re
import time

from module.atom.click import RuleClick
from module.atom.image import RuleImage
from module.base.timer import Timer
from module.logger import logger

from tasks.Component.Buy.buy import Buy
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_guild, page_main, random_click
from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.config import GuildStore
from tasks.RichMan.guild_store_logic import (
    GUILD_STORE_SPEC_BY_KEY,
    VisibleGuildCard,
    build_wanted_guild_items,
    compute_purchase_quantity,
    find_guild_purchase_modal_button,
    is_any_guild_purchase_modal_open,
    parse_guild_merit_balance,
    parse_guild_store_cards,
    tokens_from_ocr_words,
    viewport_signature,
)


class ButtonException(Exception):
    pass


class Guild(Buy, GameUi, RichManAssets):

    def _record_guild_note(self, text: str) -> None:
        notes = getattr(self, '_richman_notes', None)
        if isinstance(notes, list) and text and text not in notes:
            notes.append(text)

    def _ocr_guild_tokens(self):
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import prepare_bgr_crop

        bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
        if bgr is None:
            return []
        return tokens_from_ocr_words(get_ocr_model().detect_and_ocr(bgr), min_score=0.65)

    def _read_guild_merit_balance(self, tokens=None) -> int | None:
        if tokens is not None:
            val = parse_guild_merit_balance(tokens)
            if val is not None:
                return val
        raw = self.O_GUILD_TOTAL.ocr(self.device.image)
        if isinstance(raw, int):
            return raw
        return None

    def _dismiss_purchase_modal_or_reward(self) -> None:
        """Close any leftover reward banner or purchase confirmation modal cleanly."""
        end = time.monotonic() + 8.0
        while time.monotonic() < end:
            self.screenshot()
            if self.ui_reward_appear_click():
                time.sleep(0.5)
                continue
            if self.appear(self.I_BUY_SUCCESS):
                self.click(random_click(), interval=0.6)
                time.sleep(0.4)
                continue
            if self.appear(self.I_BUY_PLUS) or self.appear(self.I_BUY_RMB):
                self.device.click(x=150, y=360, control_name='关闭功勋商店购买弹窗')
                time.sleep(0.8)
                continue
            tokens = self._ocr_guild_tokens()
            if is_any_guild_purchase_modal_open(tokens):
                self.device.click(x=150, y=360, control_name='关闭功勋商店单品弹窗')
                time.sleep(0.8)
                continue
            if self.appear(self.I_GUILD_CLOSE_RED):
                return
            self.click(random_click(), interval=0.8)
            time.sleep(0.4)

    def _confirm_multi_modal_default(self) -> bool:
        """Confirm a multi-quantity modal at its default quantity (1) without touching '+'."""
        confirm_timer = Timer(15).start()
        clicked_confirm = False
        gone_timer = None
        while not confirm_timer.reached():
            self.screenshot()
            if self.appear(self.I_BUY_RMB):
                self.click(self.C_BUY_CANCEL, interval=0.5)
                return False
            if self.appear(self.I_BUY_SUCCESS):
                self.ui_click_until_smt_disappear(random_click(), self.I_BUY_SUCCESS, interval=0.8)
                return True
            if self.ui_reward_appear_click():
                reward_timer = Timer(8).start()
                while not reward_timer.reached():
                    self.screenshot()
                    if not self.appear(self.I_UI_REWARD, threshold=0.6):
                        break
                    self.ui_reward_appear_click()
                return True
            if self.appear(self.I_UI_CONFIRM_SAMLL):
                self.ui_click_until_disappear(self.I_UI_CONFIRM_SAMLL, interval=1, timeout=10)
                return False
            if clicked_confirm and not self.appear(self.I_BUY_PLUS):
                if gone_timer is None:
                    gone_timer = Timer(1.2).start()
                elif gone_timer.reached():
                    self.click(random_click(), interval=0.5)
                    time.sleep(0.5)
                    return True
                continue
            gone_timer = None
            if not clicked_confirm and not self.appear(self.I_BUY_PLUS):
                return False
            if self.click(self.C_BUY_MORE, interval=2.0):
                clicked_confirm = True
        self._buy_cancel(self.I_BUY_PLUS)
        return False

    def _buy_guild_card(self, card: VisibleGuildCard, qty: int) -> bool:
        """Click a visible Guild Store card and complete either multi-quantity or single-confirm purchase."""
        if qty <= 0:
            return False
        tap = RuleClick(
            roi_front=(max(0, card.tap_x - 24), max(0, card.tap_y - 24), 48, 48),
            roi_back=(max(0, card.tap_x - 24), max(0, card.tap_y - 24), 48, 48),
            name=f'guild_store_{card.spec.key}',
        )

        # Open item purchase modal: click the card FIRST so we don't burn 6s running
        # full-screen OCR on the unopened shelf before the very first click.
        modal_kind = None
        single_btn_xy: tuple[int, int] | None = None
        self.device.click(x=card.tap_x, y=card.tap_y, control_name=tap.name)
        clicks = 1
        last_click_at = time.monotonic()
        time.sleep(1.0)
        open_deadline = time.monotonic() + 25.0
        while True:
            self.screenshot()
            if self.appear(self.I_BUY_RMB):
                logger.warning('功勋商店检测到非功勋/RMB 弹窗，立即取消')
                self.device.click(x=150, y=360, control_name='取消非功勋弹窗')
                return False
            if self.appear(self.I_BUY_PLUS):
                modal_kind = 'multi'
                break
            if self.appear(self.I_GUILD_CHECK_SCRAP) or self.appear(self.I_UI_CONFIRM):
                modal_kind = 'single'
                break
            tokens = self._ocr_guild_tokens()
            modal_btn = find_guild_purchase_modal_button(tokens, card.spec, card.price)
            if modal_btn is not None:
                modal_kind = 'single'
                single_btn_xy = modal_btn
                break
            # Detect generic purchase confirm dialog ("购买" button near y in [460, 580])
            if any(t.text in ('购买', '确认购买', '确定') and 420 <= t.cx <= 860 and 440 <= t.cy <= 595 for t in tokens):
                modal_kind = 'single'
                break
            now = time.monotonic()
            if now >= open_deadline:
                break
            if clicks < 3 and (now - last_click_at) >= 3.0:
                self.device.click(x=card.tap_x, y=card.tap_y, control_name=tap.name)
                clicks += 1
                last_click_at = time.monotonic()
                time.sleep(1.2)
                continue
            time.sleep(0.8)

        if modal_kind is None:
            logger.warning(f'功勋商店打开「{card.spec.display_name}」购买弹窗超时')
            self._dismiss_purchase_modal_or_reward()
            return False

        if modal_kind == 'multi':
            if qty == 1 and (card.remain is None or card.remain > 1):
                # buy_more(tap, 1) clicks '+' before reading OCR and would buy 2!
                # Confirm default qty=1 directly via C_BUY_MORE without touching '+'.
                ok = self._confirm_multi_modal_default()
            else:
                target_num = None if (card.remain is not None and qty >= card.remain) else qty
                ok = bool(self.buy_more(tap, target_num))
            self._dismiss_purchase_modal_or_reward()
            return ok

        # Single-purchase confirmation flow (e.g. 奉为达摩 remain=1, 御行碎片礼包)
        bought = 0
        for step in range(qty):
            if step > 0:
                self.device.click(x=card.tap_x, y=card.tap_y, control_name=tap.name)
                time.sleep(1.2)
            confirm_deadline = time.monotonic() + 14.0
            confirmed = False
            while time.monotonic() < confirm_deadline:
                self.screenshot()
                if self.appear(self.I_BUY_RMB):
                    self.device.click(x=150, y=360, control_name='取消非功勋弹窗')
                    return bought > 0
                if self.appear(self.I_BUY_SUCCESS):
                    self.ui_click_until_smt_disappear(random_click(), self.I_BUY_SUCCESS, interval=0.8)
                    bought += 1
                    break
                if self.ui_reward_appear_click():
                    reward_end = min(confirm_deadline, time.monotonic() + 6.0)
                    while time.monotonic() < reward_end:
                        self.screenshot()
                        if not self.appear(self.I_UI_REWARD, threshold=0.6):
                            break
                        self.ui_reward_appear_click()
                    bought += 1
                    break
                if self.appear_then_click(self.I_UI_CONFIRM, interval=1.2):
                    confirmed = True
                    time.sleep(0.8)
                    continue
                if not confirmed and single_btn_xy is not None:
                    self.device.click(x=single_btn_xy[0], y=single_btn_xy[1], control_name='确认购买功勋商品')
                    confirmed = True
                    single_btn_xy = None
                    time.sleep(1.2)
                    continue
                tokens = self._ocr_guild_tokens()
                modal_btn = find_guild_purchase_modal_button(tokens, card.spec, card.price)
                if modal_btn is not None:
                    self.device.click(x=modal_btn[0], y=modal_btn[1], control_name='确认购买功勋商品')
                    confirmed = True
                    time.sleep(1.2)
                    continue
                buy_btn = next(
                    (t for t in tokens if t.text in ('购买', '确认购买', '确定') and 420 <= t.cx <= 860 and 440 <= t.cy <= 595),
                    None,
                )
                if buy_btn is not None:
                    self.device.click(x=int(buy_btn.cx), y=int(buy_btn.cy), control_name='确认购买功勋商品')
                    confirmed = True
                    time.sleep(1.0)
                    continue
                if confirmed:
                    # Modal closed cleanly after clicking purchase; dismiss any reward overlay
                    bought += 1
                    break
                self.click(self.C_BUY_ONE, interval=2.0)
                confirmed = True
                time.sleep(0.8)
            self._dismiss_purchase_modal_or_reward()
        return bought > 0

    def execute_guild(self, con: GuildStore = None):
        if con is None:
            con = self.config.rich_man.guild_store
        if not con or not con.enable:
            return
        wanted = build_wanted_guild_items(con)
        if not wanted:
            logger.info('功勋商店未勾选任何商品，跳过')
            return

        logger.hr('Start guild', 1)
        self.goto_page(page_guild)

        # 1. 有界进入神社 -> 功勋商店（加大 I_GUILD_STORE 点击间隔，避免淡入期间连点到商店内的「奉为达摩」弹窗）
        enter_timer = Timer(25).start()
        entered = False
        while not enter_timer.reached():
            self.screenshot()
            if self.appear(self.I_GUILD_CLOSE_RED):
                entered = True
                break
            if self.appear_then_click(self.I_GUILD_SHRINE, interval=1.5):
                continue
            if self.appear_then_click(self.I_GUILD_STORE, interval=3.5):
                time.sleep(1.2)
                continue
            time.sleep(0.3)

        if not entered:
            logger.warning('进入功勋商店超时，跳过本轮')
            self._record_guild_note('功勋商店进入超时')
            return

        logger.info('Enter guild store success')
        time.sleep(1.0)
        # 若进店瞬间意外叠加了单品购买弹窗，先安全取消再读货架
        self.screenshot()
        if self.appear(self.I_BUY_PLUS) or self.appear(self.I_UI_CONFIRM):
            self._dismiss_purchase_modal_or_reward()

        pending = dict(wanted)
        bought_summary: list[str] = []
        locked_summary: list[str] = []
        last_sig: tuple[str, ...] | None = None
        same_sig_count = 0
        max_swipes = 4
        swipes = 0

        try:
            while pending:
                self.screenshot()
                tokens = self._ocr_guild_tokens()
                balance = self._read_guild_merit_balance(tokens)
                cards = parse_guild_store_cards(tokens)
                logger.info(f'功勋商店余额={balance}，本页识别商品={[c.spec.display_name for c in cards]}')

                acted = False
                for card in cards:
                    key = card.spec.key
                    if key not in pending:
                        continue
                    desired = pending[key]
                    if card.status == 'locked':
                        lvl = card.unlock_level or '?'
                        logger.info(f'功勋商店跳过「{card.spec.display_name}」：需 {lvl} 级寮解锁')
                        locked_summary.append(f'{card.spec.display_name}({lvl}级寮)')
                        pending.pop(key, None)
                        continue
                    if card.status == 'sold_out':
                        logger.info(f'功勋商店「{card.spec.display_name}」本周已售罄')
                        pending.pop(key, None)
                        continue
                    if card.status != 'available':
                        continue

                    qty = compute_purchase_quantity(card, desired, balance)
                    if qty <= 0:
                        logger.info(f'功勋不足以购买「{card.spec.display_name}」(余额={balance}, 单价={card.price})')
                        pending.pop(key, None)
                        continue

                    logger.info(f'功勋商店准备购买「{card.spec.display_name}」×{qty} (剩余={card.remain}, 单价={card.price})')
                    if self._buy_guild_card(card, qty):
                        bought_summary.append(f'{card.spec.display_name}×{qty}')
                        if balance is not None:
                            balance = max(0, balance - qty * card.price)
                        acted = True
                    pending.pop(key, None)
                    break

                if not pending:
                    break
                if acted:
                    time.sleep(0.8)
                    continue

                sig = viewport_signature(tokens)
                if sig and sig == last_sig:
                    same_sig_count += 1
                    if same_sig_count >= 2:
                        logger.info('功勋商店已滑到底部，结束巡检')
                        break
                else:
                    last_sig = sig
                    same_sig_count = 0

                if swipes >= max_swipes:
                    logger.info(f'功勋商店已滑动 {swipes} 次，结束巡检')
                    break
                # 兼容新版功勋商店居中滚屏手势（轻微 x 偏移避免 Swipe x distance is 0）
                self.device.swipe((600, 560), (605, 190))
                swipes += 1
                time.sleep(1.5)
        finally:
            # 2. 有界关闭功勋商店并返回神社/阴阳寮（先关红 X，再退神社）
            exit_timer = Timer(20).start()
            while not exit_timer.reached():
                self.screenshot()
                if self.appear(self.I_GUILD_SHRINE):
                    break
                if self.appear_then_click(self.I_GUILD_CLOSE_RED, interval=1.8):
                    time.sleep(0.8)
                    continue
                if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1.8):
                    time.sleep(0.8)
                    continue
                time.sleep(0.3)

        if bought_summary:
            self._record_guild_note('功勋买' + '、'.join(bought_summary))
        if locked_summary:
            self._record_guild_note('未解锁跳过:' + '、'.join(locked_summary))
        if not bought_summary and not locked_summary:
            self._record_guild_note('功勋商店已巡检')

    def check_remain(self, image: RuleImage) -> int:
        """Legacy helper retained for compatibility; gracefully returns 0 on locked items."""
        if not self.appear(image):
            logger.warning(f'Image {image.name} not appear')
            return 0
        self.O_GUILD_REMAIN.roi[0] = image.roi_front[0] - 38
        self.O_GUILD_REMAIN.roi[1] = image.roi_front[1] + 83
        self.screenshot()
        result = str(self.O_GUILD_REMAIN.ocr(self.device.image) or '')
        if '解锁' in result:
            logger.info(f'Item {image.name} locked by guild level: {result}')
            return 0
        result = result.replace('？', '2').replace('?', '2').replace(':', '；')
        if '本周剩余数量' not in result:
            raise ButtonException(f'Image {image.name} ocr result is empty: {result}')
        match = re.findall(r'本周剩余数量(\d+)', result)
        return int(match[0]) if match else 0


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Guild(c, d)
    t.execute_guild(con=c.rich_man.guild_store)
