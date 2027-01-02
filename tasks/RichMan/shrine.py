# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import importlib.util
from pathlib import Path
import time

from module.base.timer import Timer
from module.logger import logger

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_summon
from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.config import Shrine as ConfigShrine

try:
    from tasks.RichMan.shrine_logic import (
        ShrineToken,
        extract_shrine_tokens,
        find_shrine_buy_button,
        find_shrine_confirm_button,
        find_summon_shrine_entry,
        find_yard_summon_lantern,
        inspect_shrine_slot,
        is_shrine_page_tokens,
        is_shrine_slot_bought_text as _logic_is_shrine_slot_bought_text,
        is_summon_room_tokens,
        parse_shrine_balance,
    )
except Exception:
    _sl_path = Path(__file__).resolve().with_name('shrine_logic.py')
    _sl_spec = importlib.util.spec_from_file_location('_richman_shrine_logic_fallback', _sl_path)
    _sl_mod = importlib.util.module_from_spec(_sl_spec)
    _sl_spec.loader.exec_module(_sl_mod)
    ShrineToken = _sl_mod.ShrineToken
    extract_shrine_tokens = _sl_mod.extract_shrine_tokens
    find_shrine_buy_button = _sl_mod.find_shrine_buy_button
    find_shrine_confirm_button = _sl_mod.find_shrine_confirm_button
    find_summon_shrine_entry = _sl_mod.find_summon_shrine_entry
    find_yard_summon_lantern = _sl_mod.find_yard_summon_lantern
    inspect_shrine_slot = _sl_mod.inspect_shrine_slot
    is_shrine_page_tokens = _sl_mod.is_shrine_page_tokens
    _logic_is_shrine_slot_bought_text = _sl_mod.is_shrine_slot_bought_text
    is_summon_room_tokens = _sl_mod.is_summon_room_tokens
    parse_shrine_balance = _sl_mod.parse_shrine_balance


def is_shrine_slot_bought_text(raw: str | None) -> bool:
    """Return True when OCR text over a Shrine slot indicates it has already been exchanged."""
    text = str(raw or '').replace(' ', '')
    if not text:
        return False
    if any(m in text for m in ('已兑换', '色兑换', '兑换', '已获得', '已售罄', '已兑完', '售罄')):
        return True
    return '已' in text and ('兑' in text or '换' in text or '获' in text)


class Shrine(GameUi, RichManAssets):

    def _record_shrine_note(self, text: str) -> None:
        notes = getattr(self, '_richman_notes', None)
        if isinstance(notes, list) and text and text not in notes:
            notes.append(text)

    def _ocr_tokens(self, roi: tuple[int, int, int, int] | None = None, *, min_score: float = 0.45) -> list[ShrineToken]:
        try:
            from module.ocr.models import get_ocr_model
            from module.ocr.vision_ocr import prepare_bgr_crop

            img = getattr(self.device, 'image', None)
            if img is None:
                return []
            crop = prepare_bgr_crop(img, roi=roi, color='rgb')
            if crop is None:
                return []
            ox, oy = (float(roi[0]), float(roi[1])) if roi is not None else (0.0, 0.0)
            words = get_ocr_model().detect_and_ocr(crop) or []
            return extract_shrine_tokens(words, min_score=min_score, offset=(ox, oy))
        except Exception as exc:
            logger.warning(f'神龛 OCR 扫描失败: {exc}')
            return []

    def _in_shrine_page(self, tokens: list[ShrineToken] | None = None) -> bool:
        if self.appear(self.I_S_NEXT_PERIOD):
            return True
        toks = tokens if tokens is not None else self._ocr_tokens()
        return is_shrine_page_tokens(toks)

    def _click_shrine_from_summon(self, attempt: int) -> bool:
        """Click the Shrine entrance inside any default or skinned Summon Room."""
        # Prefer OCR-located 神龛 (handles custom Summon Room skins where 神龛 moves);
        # alternate with legacy C_C_SHRINE on odd attempts in case the label sits beside the hitbox.
        if attempt % 2 == 0:
            right_tokens = self._ocr_tokens(roi=(680, 100, 1280, 640))
            pt = find_summon_shrine_entry(right_tokens)
            if pt is not None:
                logger.info(f'召唤屋 OCR 定位神龛入口: {pt}')
                self.device.click(x=pt[0], y=pt[1], control_name='shrine_ocr_entry')
                return True
        return bool(self.click(self.C_C_SHRINE, interval=2))

    def _in_summon_room(self) -> bool:
        if hasattr(self, 'I_CHECK_SUMMON') and self.appear(self.I_CHECK_SUMMON):
            return True
        if hasattr(self, 'I_CHECK_MAIN') and self.appear(self.I_CHECK_MAIN):
            return False
        return is_summon_room_tokens(self._ocr_tokens())

    def _enter_summon_room(self) -> bool:
        """Navigate from anywhere to Summon Room with full support for custom Summon Room skins."""
        self.screenshot()
        if self._in_shrine_page() or self._in_summon_room():
            return True
        self.goto_page(page_main)
        enter_timer = Timer(25).start()
        last_click = 0.0
        while not enter_timer.reached():
            self.screenshot()
            if self._in_shrine_page() or self._in_summon_room():
                return True
            now = time.monotonic()
            if now - last_click >= 2.5:
                clicked = False
                if hasattr(self, 'I_MAIN_GOTO_SUMMON') and self.appear_then_click(self.I_MAIN_GOTO_SUMMON, interval=2.0):
                    clicked = True
                if not clicked:
                    yard_tokens = self._ocr_tokens(roi=(580, 80, 1240, 470))
                    pt = find_yard_summon_lantern(yard_tokens)
                    if pt is not None:
                        logger.info(f'庭院 OCR 定位召唤灯笼: {pt}')
                        self.device.click(x=pt[0], y=pt[1], control_name='shrine_yard_ocr_summon')
                last_click = now
            time.sleep(0.4)
        return False

    def _exit_to_main(self) -> None:
        """Exit Shrine and any skinned Summon Room cleanly back to courtyard."""
        self._exit_shrine()
        back_timer = Timer(18).start()
        last_click = 0.0
        while not back_timer.reached():
            self.screenshot()
            if hasattr(self, 'I_CHECK_MAIN') and self.appear(self.I_CHECK_MAIN):
                break
            if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1.5):
                last_click = time.monotonic()
                continue
            if hasattr(self, 'I_UI_BACK_BLUE') and self.appear_then_click(self.I_UI_BACK_BLUE, interval=1.5):
                last_click = time.monotonic()
                continue
            if time.monotonic() - last_click >= 2.0:
                self.device.click(x=50, y=42, control_name='shrine_summon_back_fallback')
                last_click = time.monotonic()
            time.sleep(0.4)

    def execute_shrine(self, con: ConfigShrine):
        if not con or not con.enable:
            logger.info('Shrine is disabled')
            return
        if not (con.black_daruma or con.white_daruma_five or con.white_daruma_four):
            logger.info('神龛未勾选任何商品，跳过')
            return

        logger.hr('Start Shrine')
        if not self._enter_summon_room():
            logger.warning('进入召唤屋超时，跳过本轮神龛')
            self._record_shrine_note('召唤屋进入超时')
            return

        enter_timer = Timer(24).start()
        entered = False
        attempt = 0
        last_click_at = 0.0
        while not enter_timer.reached():
            self.screenshot()
            if self._in_shrine_page():
                entered = True
                break
            now = time.monotonic()
            if now - last_click_at >= 2.2:
                self._click_shrine_from_summon(attempt)
                attempt += 1
                last_click_at = now
                continue
            time.sleep(0.35)

        if not entered:
            logger.warning('进入神龛超时，跳过本轮')
            self._record_shrine_note('神龛进入超时')
            self._exit_to_main()
            return

        logger.info('Enter Shrine')
        time.sleep(0.6)
        bought: list[str] = []
        skipped: list[str] = []
        try:
            if con.black_daruma:
                res = self.shrine_black_daruma()
                if res == 'bought':
                    bought.append('黑蛋')
                elif res:
                    skipped.append(f'黑蛋({res})')
            if con.white_daruma_five:
                res = self.shrine_white_five()
                if res == 'bought':
                    bought.append('五星白蛋')
                elif res:
                    skipped.append(f'五星白蛋({res})')
            if con.white_daruma_four:
                res = self.shrine_white_four()
                if res == 'bought':
                    bought.append('四星白蛋')
                elif res:
                    skipped.append(f'四星白蛋({res})')
        finally:
            self._exit_to_main()

        if bought:
            self._record_shrine_note('神龛买' + '、'.join(bought))
        elif skipped:
            self._record_shrine_note('神龛' + '、'.join(skipped))

    def _exit_shrine(self) -> None:
        exit_timer = Timer(15).start()
        last_back = 0.0
        while not exit_timer.reached():
            self.screenshot()
            if not self._in_shrine_page():
                break
            if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1.5):
                last_back = time.monotonic()
                continue
            if hasattr(self, 'I_UI_BACK_BLUE') and self.appear_then_click(self.I_UI_BACK_BLUE, interval=1.5):
                last_back = time.monotonic()
                continue
            if time.monotonic() - last_back >= 2.0:
                self.device.click(x=50, y=45, control_name='shrine_back_fallback')
                last_back = time.monotonic()
            time.sleep(0.4)

    def _read_shrine_money(self, tokens: list[ShrineToken] | None = None) -> int | None:
        self.screenshot()
        toks = tokens if tokens is not None else self._ocr_tokens(roi=(1080, 0, 1280, 68))
        bal = parse_shrine_balance(toks)
        if isinstance(bal, int):
            return bal
        ocr_rule = getattr(self, 'O_S_TOTAL', None) or getattr(self, 'O_TT_TOTOL', None)
        if ocr_rule is not None:
            current = ocr_rule.ocr(self.device.image)
            if isinstance(current, int):
                return current
        return None

    def shrine_check_money(self, mix: int, *, tokens: list[ShrineToken] | None = None) -> bool:
        current = self._read_shrine_money(tokens=tokens)
        if not isinstance(current, int):
            logger.warning('OCR current shrine money failed')
            return False
        if current >= mix:
            logger.info(f'神龛御札充足：{current} >= {mix}')
            return True
        logger.info(f'神龛御札不足：{current} < {mix}')
        return False

    def _check_bought(self, target) -> bool:
        if target is None:
            return False
        self.screenshot()
        result = target.ocr(self.device.image)
        if is_shrine_slot_bought_text(result):
            logger.info(f'神龛商品已兑换：{result}')
            return True
        return False

    def _exchange_shrine_item(
        self,
        *,
        item_key: str,
        label: str,
        cost: int,
        slot_img,
        slot_ocr,
        buy_img,
        confirm_img,
    ) -> str:
        logger.hr(f'Shrine {label}', 2)
        self.screenshot()
        shelf_tokens = self._ocr_tokens(roi=(180, 0, 1280, 380))
        slot_status, ocr_slot_xy, detected_price = inspect_shrine_slot(shelf_tokens, item_key)
        effective_cost = detected_price if isinstance(detected_price, int) and detected_price > 0 else cost

        if slot_status == 'bought' or self._check_bought(slot_ocr):
            logger.info(f'神龛「{label}」已兑换，跳过')
            return '已兑换'

        has_template = bool(self.appear(slot_img))
        if not has_template and slot_status != 'available':
            logger.info(f'神龛「{label}」不可兑换或已售罄')
            return '已兑换'

        if not self.shrine_check_money(effective_cost, tokens=shelf_tokens):
            return '御札不足'

        timer = Timer(18).start()
        bought = False
        last_ocr_click = 0.0
        while not timer.reached():
            self.screenshot()
            if self.ui_reward_appear_click():
                logger.info(f'神龛「{label}」兑换成功')
                bought = True
                break
            if self.appear_then_click(confirm_img, interval=1.0):
                continue
            if self.appear_then_click(buy_img, interval=1.0):
                continue

            now = time.monotonic()
            if now - last_ocr_click >= 1.2:
                modal_tokens = self._ocr_tokens(roi=(460, 420, 1020, 625))
                confirm_pt = find_shrine_confirm_button(modal_tokens, item_key, price=effective_cost)
                if confirm_pt is not None:
                    logger.info(f'神龛「{label}」OCR 点击确认按钮: {confirm_pt}')
                    self.device.click(x=confirm_pt[0], y=confirm_pt[1], control_name=f'shrine_confirm_{item_key}')
                    last_ocr_click = now
                    continue
                buy_pt = find_shrine_buy_button(modal_tokens, item_key, price=effective_cost)
                if buy_pt is not None:
                    logger.info(f'神龛「{label}」OCR 点击兑换按钮: {buy_pt}')
                    self.device.click(x=buy_pt[0], y=buy_pt[1], control_name=f'shrine_buy_{item_key}')
                    last_ocr_click = now
                    continue

            if self.appear_then_click(slot_img, interval=2.5):
                continue
            if ocr_slot_xy is not None and (now - last_ocr_click >= 2.5):
                logger.info(f'神龛「{label}」OCR 坐标点击货架位: {ocr_slot_xy}')
                self.device.click(x=ocr_slot_xy[0], y=ocr_slot_xy[1], control_name=f'shrine_slot_{item_key}')
                last_ocr_click = now
                continue
            time.sleep(0.3)

        self.ui_click_until_disappear(self.I_UI_BACK_RED, timeout=8)
        time.sleep(0.8)
        return 'bought' if bought else '未确认'

    def shrine_black_daruma(self) -> str:
        return self._exchange_shrine_item(
            item_key='black_daruma',
            label='black daruma',
            cost=1500,
            slot_img=self.I_S_BLACK,
            slot_ocr=getattr(self, 'O_S_BLACK', None),
            buy_img=self.I_S_BUY_BLACK,
            confirm_img=self.I_S_CONFIRM_BLACK,
        )

    def shrine_white_five(self) -> str:
        return self._exchange_shrine_item(
            item_key='white_daruma_five',
            label='white five',
            cost=1200,
            slot_img=self.I_S_WHITE_FIVE,
            slot_ocr=getattr(self, 'O_S_WHITE_FIVE', None),
            buy_img=self.I_S_BUY_WHITE_FIVE,
            confirm_img=self.I_S_CONFIRM_WHITE_FIVE,
        )

    def shrine_white_four(self) -> str:
        return self._exchange_shrine_item(
            item_key='white_daruma_four',
            label='white four',
            cost=200,
            slot_img=self.I_S_WHITE_FOUR,
            slot_ocr=getattr(self, 'O_S_WHITE_FOUR', None),
            buy_img=self.I_S_BUY_WHITE_FOUR,
            confirm_img=self.I_S_CONFIRM_WHITE_FOUR,
        )


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Shrine(c, d)
    t.execute_shrine(t.config.rich_man.shrine)
