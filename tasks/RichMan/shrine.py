# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time

from module.base.timer import Timer
from module.logger import logger

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_summon
from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.config import Shrine as ConfigShrine


def is_shrine_slot_bought_text(raw: str | None) -> bool:
    """Return True when OCR text over a Shrine slot indicates it has already been exchanged."""
    text = str(raw or '').replace(' ', '')
    return '已兑换' in text or ('已' in text and ('兑' in text or '换' in text))


class Shrine(GameUi, RichManAssets):

    def _record_shrine_note(self, text: str) -> None:
        notes = getattr(self, '_richman_notes', None)
        if isinstance(notes, list) and text and text not in notes:
            notes.append(text)

    def execute_shrine(self, con: ConfigShrine):
        if not con or not con.enable:
            logger.info('Shrine is disabled')
            return
        if not (con.black_daruma or con.white_daruma_five or con.white_daruma_four):
            logger.info('神龛未勾选任何商品，跳过')
            return

        logger.hr('Start Shrine')
        self.goto_page(page_summon)

        enter_timer = Timer(20).start()
        entered = False
        while not enter_timer.reached():
            self.screenshot()
            if self.appear(self.I_S_NEXT_PERIOD):
                entered = True
                break
            if self.click(self.C_C_SHRINE, interval=2):
                continue
            time.sleep(0.3)

        if not entered:
            logger.warning('进入神龛超时，跳过本轮')
            self._record_shrine_note('神龛进入超时')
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
            self._exit_shrine()

        if bought:
            self._record_shrine_note('神龛买' + '、'.join(bought))
        elif skipped:
            self._record_shrine_note('神龛' + '、'.join(skipped))

    def _exit_shrine(self) -> None:
        exit_timer = Timer(15).start()
        while not exit_timer.reached():
            self.screenshot()
            if not self.appear(self.I_S_NEXT_PERIOD):
                break
            self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1.5)
            time.sleep(0.4)

    def _read_shrine_money(self) -> int | None:
        self.screenshot()
        ocr_rule = getattr(self, 'O_S_TOTAL', None) or getattr(self, 'O_TT_TOTOL', None)
        if ocr_rule is not None:
            current = ocr_rule.ocr(self.device.image)
            if isinstance(current, int):
                return current
        return None

    def shrine_check_money(self, mix: int) -> bool:
        current = self._read_shrine_money()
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

    def _exchange_shrine_item(self, *, label: str, cost: int, slot_img, slot_ocr, buy_img, confirm_img) -> str:
        logger.hr(f'Shrine {label}', 2)
        self.screenshot()
        if self._check_bought(slot_ocr):
            return '已兑换'
        if not self.appear(slot_img):
            logger.info(f'神龛「{label}」不可兑换或已售罄')
            return '已兑换'
        if not self.shrine_check_money(cost):
            return '御札不足'

        timer = Timer(15).start()
        bought = False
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
            if self.appear_then_click(slot_img, interval=2.5):
                continue
            time.sleep(0.3)

        self.ui_click_until_disappear(self.I_UI_BACK_RED, timeout=8)
        time.sleep(0.8)
        return 'bought' if bought else '未确认'

    def shrine_black_daruma(self) -> str:
        return self._exchange_shrine_item(
            label='black daruma',
            cost=1500,
            slot_img=self.I_S_BLACK,
            slot_ocr=getattr(self, 'O_S_BLACK', None),
            buy_img=self.I_S_BUY_BLACK,
            confirm_img=self.I_S_CONFIRM_BLACK,
        )

    def shrine_white_five(self) -> str:
        return self._exchange_shrine_item(
            label='white five',
            cost=1200,
            slot_img=self.I_S_WHITE_FIVE,
            slot_ocr=getattr(self, 'O_S_WHITE_FIVE', None),
            buy_img=self.I_S_BUY_WHITE_FIVE,
            confirm_img=self.I_S_CONFIRM_WHITE_FIVE,
        )

    def shrine_white_four(self) -> str:
        return self._exchange_shrine_item(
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
