# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import time

from module.exception import CRITICAL_TASK_EXCEPTIONS
from module.logger import logger
from module.ocr.vision_ocr import box_bounds, prepare_bgr_crop

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_travel
from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.config import ThousandThings as ConfigThousandThings
from tasks.RichMan.thousand_things_logic import (
    BORROW_LENDING_BANNER_ROI,
    MODAL_COST_ROI,
    MODAL_HEADER_ROI,
    TT_ITEMS,
    card_ribbon_roi,
    choose_borrow_candidate_slot,
    compute_purchase_qty,
    detect_lending_columns,
    format_tt_note,
    is_card_sold_out,
    parse_modal_cost,
    parse_modal_remaining,
    parse_modal_title_matches,
    parse_weekly_limit,
    price_bar_click_point,
)


class ThousandThings(GameUi, RichManAssets):

    def _tt_ocr_region_words(self, roi: tuple[int, int, int, int]) -> list[tuple[str, float, float]]:
        """OCR an RGB screenshot sub-region; returns list of (text, abs_cx, score)."""
        try:
            from module.ocr.models import get_ocr_model

            bgr = prepare_bgr_crop(getattr(self.device, "image", None), roi, color="rgb")
            if bgr is None:
                return []
            model = get_ocr_model()
            if model is None:
                return []
            words = model.detect_and_ocr(bgr) or []
            out: list[tuple[str, float, float]] = []
            x1 = roi[0]
            for w in words:
                sc = float(getattr(w, "score", 0.0) or 0.0)
                if sc < 0.55:
                    continue
                txt = str(getattr(w, "ocr_text", "") or "").strip()
                if not txt:
                    continue
                bounds = box_bounds(getattr(w, "box", None))
                cx = (x1 + bounds[4]) if bounds is not None else float(x1)
                out.append((txt, cx, sc))
            return out
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.debug(f"ThousandThings OCR region {roi} failed: {exc}")
            return []

    def _tt_ocr_region_text(self, roi: tuple[int, int, int, int]) -> str:
        return " ".join(txt for txt, _, _ in self._tt_ocr_region_words(roi))

    def _tt_read_balance(self) -> int | None:
        """Read current 樱灯饰 token balance from 千物宝库 top-right counter (O_TT_TOTOL)."""
        self.screenshot()
        val = self.O_TT_TOTOL.ocr(self.device.image)
        if isinstance(val, int) and val >= 0:
            return val
        logger.warning(f"ThousandThings O_TT_TOTOL OCR invalid: {val!r}")
        return None

    def _tt_record_note(self, note: str) -> None:
        if not note:
            return
        notes = getattr(self, "_richman_notes", None)
        if isinstance(notes, list):
            notes.append(note)

    def _tt_enter_shop(self) -> bool:
        deadline = time.monotonic() + 25.0
        clicks = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_TT_CHECK):
                return True
            if clicks < 4 and self.appear_then_click(self.I_TT_ENTER, interval=2.0):
                clicks += 1
                continue
            if clicks >= 4:
                break
            time.sleep(0.3)
        logger.warning("Enter ThousandThings shop timed out")
        return False

    def _tt_exit_shop(self) -> None:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_TT_ENTER):
                return
            if self.appear_then_click(self.I_UI_BACK_RED, interval=1.2):
                continue
            time.sleep(0.3)
        logger.warning("Exit ThousandThings shop timed out")

    def _tt_close_buy_modal(self) -> None:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_TT_CHECK) and not self.appear(self.I_TT_BUY_CONFIRM):
                return
            if self.appear(self.I_UI_REWARD):
                self.ui_reward_appear_click()
                time.sleep(0.4)
                continue
            if self.appear(self.I_TT_BUY_CONFIRM) or self.appear(self.I_TT_BUY_UP):
                self.device.click(200, 360, control_name="tt_close_buy_modal")
                time.sleep(0.8)
                continue
            if self.appear_then_click(self.I_UI_BACK_RED, interval=1.5):
                continue
            time.sleep(0.3)

    def execute_tt(self, con: ConfigThousandThings) -> None:
        """Execute 千物宝库: optional 唤妖借处 +500 樱灯饰 + weekly shop purchases."""
        logger.hr("Start Thousand Things")
        if not con.enable:
            logger.info("Thousand Things is disabled")
            return

        self.goto_page(page_travel)

        earned_status: str | None = None
        if con.earn_money:
            logger.info("Start Earn Money (唤妖借处)")
            earned_status = self.tt_earn_money()

        want_items = [
            key
            for key, enabled in (
                ("mystery_amulet", con.mystery_amulet),
                ("black_daruma_fragment", con.black_daruma_fragment),
                ("ap", con.ap),
            )
            if enabled
        ]

        bought_items: list[str] = []
        shop_checked = False
        if want_items:
            if self._tt_enter_shop():
                shop_checked = True
                logger.info("Enter Thousand Things")
                # Give shelf cards a moment to finish rendering
                wait_shelf = time.monotonic() + 3.0
                while time.monotonic() < wait_shelf:
                    self.screenshot()
                    if (
                        self.appear(self.I_TT_TICKET_BULE)
                        or self.appear(self.I_TT_BLACK)
                        or self.appear(self.I_TT_AP)
                    ):
                        break
                    time.sleep(0.3)

                for key in want_items:
                    if self._tt_buy_item(key):
                        bought_items.append(TT_ITEMS[key].display_name)
                self._tt_exit_shop()
                logger.info("Exit Thousand Things")

        note = format_tt_note(
            earned_status=earned_status,
            bought_items=bought_items,
            shop_checked=shop_checked,
        )
        self._tt_record_note(note)

    def tt_buy_mystery_amulet(self) -> bool:
        return self._tt_buy_item("mystery_amulet")

    def tt_buy_black_daruma_scrap(self) -> bool:
        return self._tt_buy_item("black_daruma_fragment")

    def tt_buy_ap(self) -> bool:
        return self._tt_buy_item("ap")

    def _tt_buy_item(self, item_key: str) -> bool:
        spec = TT_ITEMS[item_key]
        icon_rule = getattr(self, spec.asset_attr)

        self.screenshot()
        if not self.appear(icon_rule):
            logger.info(f"ThousandThings: {spec.display_name} not visible on shelf")
            return False

        icon_roi = tuple(icon_rule.roi_front)
        ribbon_text = self._tt_ocr_region_text(card_ribbon_roi(icon_roi))
        if is_card_sold_out(ribbon_text):
            logger.info(f"ThousandThings: {spec.display_name} sold out this week ({ribbon_text!r})")
            return False

        parsed_limit = parse_weekly_limit(ribbon_text)
        remaining_limit = parsed_limit if parsed_limit is not None else spec.weekly_limit
        if remaining_limit <= 0:
            logger.info(f"ThousandThings: {spec.display_name} remaining limit is 0")
            return False

        balance = self._tt_read_balance()
        target_qty = compute_purchase_qty(balance, spec.unit_price, remaining_limit)
        if target_qty <= 0:
            logger.info(
                f"ThousandThings: balance {balance} < {spec.unit_price} for {spec.display_name}, skip"
            )
            return False

        # Open purchase modal by clicking the red price bar directly below the matched card
        px, py = price_bar_click_point(icon_roi)
        modal_opened = False
        open_deadline = time.monotonic() + 15.0
        open_clicks = 0
        next_open = 0.0
        while time.monotonic() < open_deadline:
            self.screenshot()
            if self.appear(self.I_TT_BUY_CONFIRM) or self.appear(self.I_TT_BUY_UP):
                modal_opened = True
                break
            now = time.monotonic()
            if open_clicks >= 3 or now < next_open:
                time.sleep(0.3)
                continue
            self.device.click(px, py, control_name=f"tt_price_{item_key}")
            open_clicks += 1
            next_open = now + 2.5

        if not modal_opened:
            logger.warning(f"ThousandThings: buy modal did not open for {spec.display_name}")
            return False

        # Safety interlock: verify opened modal title matches the intended item
        modal_header = self._tt_ocr_region_text(MODAL_HEADER_ROI)
        if modal_header and not parse_modal_title_matches(modal_header, item_key):
            logger.warning(
                f"ThousandThings safety abort: expected {spec.display_name}, modal header={modal_header!r}"
            )
            self._tt_close_buy_modal()
            return False

        modal_rem = parse_modal_remaining(modal_header)
        if modal_rem is not None:
            target_qty = compute_purchase_qty(balance, spec.unit_price, modal_rem)
            if target_qty <= 0:
                self._tt_close_buy_modal()
                return False

        # For multi-buy items (e.g. 体力 x2), click MAX (▲▲) when buying > 1
        if target_qty > 1:
            expected_cost = target_qty * spec.unit_price
            up_deadline = time.monotonic() + 10.0
            up_clicks = 0
            while time.monotonic() < up_deadline:
                self.screenshot()
                cost_val = parse_modal_cost(self._tt_ocr_region_text(MODAL_COST_ROI))
                if cost_val == expected_cost:
                    break
                if up_clicks >= 3:
                    break
                if self.appear_then_click(self.I_TT_BUY_UP, interval=1.2):
                    up_clicks += 1
                    continue
                time.sleep(0.3)

        logger.info(f"Buy {spec.display_name} x{target_qty} (balance={balance})")
        ok = self.tt_get_reward(self.I_TT_BUY_CONFIRM)
        if ok:
            logger.info(f"Buy {spec.display_name} success")
        else:
            logger.warning(f"Buy {spec.display_name} did not confirm reward")
            self._tt_close_buy_modal()
        time.sleep(0.5)
        return ok

    def tt_check_money(self, mix: int) -> bool:
        current = self._tt_read_balance()
        if current is None:
            return False
        if current >= mix:
            logger.info(f"Money is enough ({current} >= {mix})")
            return True
        logger.info(f"Money is not enough ({current} < {mix})")
        return False

    def tt_get_reward(self, image_button) -> bool:
        """Click confirm button and dismiss 获得奖励 with bounded deadlines."""
        click_count = 0
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            self.screenshot()

            if self.ui_reward_appear_click():
                time.sleep(0.5)
                dismiss_deadline = time.monotonic() + 12.0
                while time.monotonic() < dismiss_deadline:
                    self.screenshot()
                    if not self.appear(self.I_UI_REWARD, threshold=0.6):
                        logger.info("Get reward success")
                        return True
                    self.ui_reward_appear_click()
                    time.sleep(0.3)
                logger.warning("Reward banner did not dismiss in time")
                return True

            if click_count > 0 and self.appear(self.I_TT_CHECK) and not self.appear(self.I_TT_BUY_CONFIRM):
                logger.info("Purchase modal closed back to shop")
                return True

            if click_count >= 4:
                logger.warning("Get reward failed after 4 clicks")
                self._tt_close_buy_modal()
                return False

            if self.appear_then_click(image_button, interval=2.0):
                click_count += 1
                continue
            time.sleep(0.3)

        logger.warning("tt_get_reward timed out")
        self._tt_close_buy_modal()
        return False

    def _tt_exit_borrow(self) -> None:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_TT_ENTER):
                return
            if self.appear(self.I_UI_REWARD):
                self.ui_reward_appear_click()
                time.sleep(0.4)
                continue
            if self.appear_then_click(self.I_UI_CANCEL, interval=1.5):
                continue
            if self.appear_then_click(self.I_UI_BACK_RED, interval=1.2):
                continue
            time.sleep(0.3)
        logger.warning("Exit 唤妖借处 timed out")

    def _tt_borrow_locked_toast_visible(self) -> bool:
        """检测未满 15 个 6 星式神时点击「唤妖借处」弹出的居中解锁提示。"""
        toast = self._tt_ocr_region_text((340, 180, 940, 290)).replace(" ", "")
        return (
            "才可进入唤妖借处" in toast
            or ("15个6星" in toast and "唤妖借处" in toast)
            or ("6星式神" in toast and "才可进入" in toast)
        )

    def tt_earn_money(self) -> str:
        """Swap/configure 1 shikigami in 唤妖借处 to claim weekly 500 樱灯饰.

        Returns one of: 'claimed', 'already_claimed', 'skipped'.
        """
        dev = getattr(self, "device", None)
        if hasattr(dev, "click_record_clear"):
            dev.click_record_clear()
        # 1. Enter 唤妖借处（最多点击 3 次，避免小号未解锁时点满 10 次触发 TT_TT_BORROW 连点保护）
        enter_deadline = time.monotonic() + 18.0
        enter_clicks = 0
        last_click_at = 0.0
        entered = False
        while time.monotonic() < enter_deadline:
            self.screenshot()
            if self.appear(self.I_TT_CONFIGURE) or self.appear(self.I_TT_CONFIRM):
                entered = True
                break
            if enter_clicks > 0 and self._tt_borrow_locked_toast_visible():
                logger.info("唤妖借处未解锁（未满足 15 个 6 星式神条件），跳过借妖并继续千物宝库")
                return "skipped"
            if enter_clicks < 3 and self.appear_then_click(self.I_TT_BORROW, interval=2.2):
                enter_clicks += 1
                last_click_at = time.monotonic()
                time.sleep(0.5)
                continue
            if enter_clicks >= 3 and (time.monotonic() - last_click_at) >= 2.5:
                break
            time.sleep(0.3)
        if not entered:
            logger.warning("Cannot enter 唤妖借处 configure screen (possibly locked/ineligible), skipping")
            self._tt_exit_borrow()
            return "skipped"

        # 2. Enter configure mode (配置 -> 确认)
        cfg_deadline = time.monotonic() + 20.0
        cfg_clicks = 0
        while time.monotonic() < cfg_deadline:
            self.screenshot()
            if self.appear(self.I_TT_CONFIRM):
                break
            if cfg_clicks < 4 and self.appear_then_click(self.I_TT_CONFIGURE, interval=2.0):
                cfg_clicks += 1
                continue
            if cfg_clicks >= 4:
                break
            time.sleep(0.3)
        else:
            pass
        if not self.appear(self.I_TT_CONFIRM):
            logger.warning("Could not switch 唤妖借处 into configure mode, skipping")
            self._tt_exit_borrow()
            return "skipped"

        # 3. Pick first Row 1 shikigami NOT currently lending (default Col 3)
        banner_words = [
            (txt, cx) for txt, cx, _ in self._tt_ocr_region_words(BORROW_LENDING_BANNER_ROI)
        ]
        lending_cols = detect_lending_columns(banner_words)
        cand_x, cand_y = choose_borrow_candidate_slot(lending_cols)
        logger.info(
            f"唤妖借处: lending_cols={sorted(lending_cols)}, selecting candidate ({cand_x}, {cand_y})"
        )

        self.device.click(cand_x, cand_y, control_name="tt_borrow_candidate")
        time.sleep(1.2)

        # Handle both 3-lent (可替换 -> 此刻更换确认) and <3-lent (added directly without 可替换)
        replace_seen = False
        wait_replace_deadline = time.monotonic() + 4.0
        while time.monotonic() < wait_replace_deadline:
            self.screenshot()
            if self.appear(self.I_TT_SHIKIGAMI_REPLACE):
                replace_seen = True
                break
            time.sleep(0.3)

        if replace_seen:
            rep_deadline = time.monotonic() + 20.0
            while time.monotonic() < rep_deadline:
                self.screenshot()
                if not self.appear(self.I_TT_SHIKIGAMI_REPLACE) and not self.appear(self.I_UI_CONFIRM):
                    break
                if self.appear_then_click(self.I_UI_CONFIRM, interval=1.5):
                    continue
                if self.appear_then_click(self.I_TT_SHIKIGAMI_REPLACE, interval=1.8):
                    continue
                time.sleep(0.3)

        # 4. Tap 确认 -> wait for 借出 (I_TT_BORROW_CONFIRM)
        confirm_deadline = time.monotonic() + 20.0
        borrow_popup_seen = False
        while time.monotonic() < confirm_deadline:
            self.screenshot()
            if self.appear(self.I_TT_BORROW_CONFIRM):
                borrow_popup_seen = True
                break
            if self.appear(self.I_TT_CONFIGURE) and not self.appear(self.I_TT_CONFIRM):
                break
            if self.appear_then_click(self.I_TT_CONFIRM, interval=1.8):
                continue
            time.sleep(0.3)

        status = "already_claimed"
        if borrow_popup_seen:
            # 5. Tap 借出 and handle BOTH first-time (+500 获得奖励) and already-claimed (returns directly to 配置)
            borrow_deadline = time.monotonic() + 20.0
            borrow_clicked = False
            cfg_back_since: float | None = None
            while time.monotonic() < borrow_deadline:
                self.screenshot()
                if self.ui_reward_appear_click():
                    status = "claimed"
                    logger.info("唤妖借处: 获得每周 500 樱灯饰奖励")
                    time.sleep(0.5)
                    dismiss_end = time.monotonic() + 10.0
                    while time.monotonic() < dismiss_end:
                        self.screenshot()
                        if not self.appear(self.I_UI_REWARD, threshold=0.6):
                            break
                        self.ui_reward_appear_click()
                        time.sleep(0.3)
                    break

                if borrow_clicked and self.appear(self.I_TT_CONFIGURE) and not self.appear(self.I_TT_BORROW_CONFIRM):
                    now = time.monotonic()
                    if cfg_back_since is None:
                        cfg_back_since = now
                    elif now - cfg_back_since >= 2.5:
                        logger.info("唤妖借处: 借出成功（本周 500 樱灯饰已领取，无需等待奖励弹窗）")
                        status = "already_claimed"
                        break
                else:
                    cfg_back_since = None

                if self.appear_then_click(self.I_TT_BORROW_CONFIRM, interval=2.0):
                    borrow_clicked = True
                    continue
                time.sleep(0.3)

        # 6. Exit 唤妖借处 back to page_travel
        self._tt_exit_borrow()
        return status


if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    c = Config("oas1")
    d = Device(c)
    t = ThousandThings(c, d)
    t.execute_tt(t.config.rich_man.thousand_things)
