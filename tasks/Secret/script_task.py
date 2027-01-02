# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import importlib.util
from pathlib import Path
import sys
import time
try:
    from cached_property import cached_property
except ImportError:
    from functools import cached_property

from module.exception import TaskEnd
from module.logger import logger
from module.atom.ocr import RuleOcr

try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)

try:
    from module.role_clock import now_naive_shanghai
except ImportError:
    _rc_spec = importlib.util.spec_from_file_location(
        '_secret_role_clock',
        Path(__file__).resolve().parents[2] / 'module' / 'role_clock.py',
    )
    _rc_mod = importlib.util.module_from_spec(_rc_spec)
    sys.modules[_rc_spec.name] = _rc_mod
    _rc_spec.loader.exec_module(_rc_mod)
    now_naive_shanghai = _rc_mod.now_naive_shanghai

try:
    from tasks.Secret.planner import (
        decide_secret_action,
        extract_secret_unpassed_layer,
        is_monday_maintenance_window,
        next_monday_secret_target,
        parse_secret_total_time_cleared,
        should_share_secret,
    )
except ImportError:
    _pl_spec = importlib.util.spec_from_file_location(
        '_secret_planner_fallback',
        Path(__file__).resolve().parent / 'planner.py',
    )
    _pl_mod = importlib.util.module_from_spec(_pl_spec)
    sys.modules[_pl_spec.name] = _pl_mod
    _pl_spec.loader.exec_module(_pl_mod)
    decide_secret_action = _pl_mod.decide_secret_action
    extract_secret_unpassed_layer = _pl_mod.extract_secret_unpassed_layer
    is_monday_maintenance_window = _pl_mod.is_monday_maintenance_window
    next_monday_secret_target = _pl_mod.next_monday_secret_target
    parse_secret_total_time_cleared = _pl_mod.parse_secret_total_time_cleared
    should_share_secret = _pl_mod.should_share_secret

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_secret_zones, page_shikigami_records
from tasks.Secret.config import SecretConfig, Secret
from tasks.Secret.assets import SecretAssets
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.Component.GeneralBuff.config_buff import BuffClass
from tasks.WeeklyTrifles.assets import WeeklyTriflesAssets


class ScriptTask(GameUi, GeneralBattle, SwitchSoul, SecretAssets):
    lay_list = ['壹', '贰', '叁', '肆', '伍', '陆', '柒', '捌', '玖', '拾']

    @cached_property
    def match_layer(self) -> dict:
        return {
            '壹': 1, '贰': 2,
            '叁': 3, '肆': 4,
            '伍': 5, '陆': 6,
            '柒': 7, '捌': 8,
            '玖': 9, '拾': 10,
        }

    @cached_property
    def battle_config(self) -> GeneralBattleConfig:
        conf = self.config.model.secret.general_battle
        conf.lock_team_enable = False
        return conf

    def _enter_secret_zone(self, timeout: float = 25.0) -> bool:
        """安全进入本周秘闻副本：避免 I_SE_ENTER 与 I_SE_FIRE 重叠导致连点误开战。"""
        clicks = 0
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_SE_FIRE) or self.appear(self.I_SE_PLACEMENT):
                time.sleep(1.2)
                self.screenshot()
                return bool(self.appear(self.I_SE_FIRE) or self.appear(self.I_SE_PLACEMENT))
            if clicks < 2 and self.appear(self.I_SE_ENTER):
                self.click(self.I_SE_ENTER)
                clicks += 1
                time.sleep(3.2)
                continue
            time.sleep(0.6)
        return False

    def _wait_return_secret_screen(self, timeout: float = 18.0) -> bool:
        """战后等待返回秘闻层数界面（出现挑战/排行/分享按钮之一）。"""
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            self.screenshot()
            if (
                self.appear(self.I_SE_FIRE)
                or self.appear(self.I_SE_PLACEMENT)
                or self.appear(WeeklyTriflesAssets.I_WT_SE_SHARE)
            ):
                time.sleep(0.8)
                self.screenshot()
                return True
            time.sleep(0.6)
        return False

    def _is_secret_fully_cleared(self) -> bool:
        """正向核实本周秘闻已全部通关（10 层打完），空 OCR 绝不误判为已通关。"""
        if self.appear(self.I_SE_FINISHED_1):
            return True
        if self.appear(WeeklyTriflesAssets.I_WT_SE_SHARE):
            return True
        try:
            text = self.O_SE_TOTAL_TIME.ocr_single(self.device.image)
        except Exception:
            text = ''
        return parse_secret_total_time_cleared(text)

    def _try_weekly_share_secret(self, *, cleared_all: bool) -> str:
        """仅在确认通关后顺手领取每周秘闻分享 20 勾玉；未通关绝不分享。"""
        if not cleared_all:
            logger.info('秘闻副本：未通关，跳过本周分享')
            return ''
        try:
            from module.weekly_share import has_shared_this_week, resolve_task_pid
            from tasks.WeeklyTrifles.share_actions import share_secret_inline

            pid = resolve_task_pid(self)
            already = bool(pid and has_shared_this_week(pid, 'secret'))
            if not should_share_secret(cleared_all=cleared_all, already_shared_this_week=already):
                logger.info(f'秘闻副本：本周秘闻分享已记录完成 ({pid})，跳过')
                return ''
            claimed, status = share_secret_inline(
                self,
                pid=pid,
                already_inside=True,
                exit_to_main=False,
                assets=WeeklyTriflesAssets,
            )
            if claimed:
                return '秘闻每周分享已领'
            logger.info(f'秘闻副本：每周分享检查结果 -> {status}')
            return ''
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'秘闻副本：通关后顺手分享失败（不影响秘闻结果）：{exc}')
            return ''

    def run(self):
        self.check_time()
        secret: Secret = self.config.secret
        con = secret.secret_config
        if secret.switch_soul.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(secret.switch_soul.switch_group_team)
        if secret.switch_soul.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(secret.switch_soul.group_name, secret.switch_soul.team_name)
        self.goto_page(page_secret_zones)

        # 安全进入本周秘闻
        entered = self._enter_secret_zone(timeout=25.0)
        success = entered
        if not entered:
            logger.warning('Unsuccessful entry into secret zone')

        logger.info('Start secret zone')
        first_battle = True
        empty_layer_scans = 0
        cleared_layers: list[int] = []
        failed_layer: int | None = None
        cleared_all = False
        stop_reason = ''
        run_deadline = time.monotonic() + 1800
        while time.monotonic() < run_deadline:
            self.screenshot()
            if not success:
                logger.warning('Secret zone failed to enter or battle lost, stop')
                if not stop_reason:
                    stop_reason = (
                        f'秘闻未通关（第 {failed_layer} 层战斗失败）'
                        if failed_layer is not None
                        else '秘闻未能进入'
                    )
                break
            if not (self.appear(self.I_SE_FIRE) or self.appear(self.I_SE_PLACEMENT)):
                time.sleep(0.5)
                continue
            if self._is_secret_fully_cleared():
                logger.info('Secret zone confirmed fully cleared')
                cleared_all = True
                stop_reason = '本周秘闻已通关'
                break

            layer = self.find_battle()
            logger.info(f'Current layer: {layer}')
            if not layer:
                empty_layer_scans += 1
                if self._is_secret_fully_cleared():
                    logger.info('Secret zone confirmed fully cleared after scan')
                    cleared_all = True
                    stop_reason = '本周秘闻已通关'
                    break
                if empty_layer_scans >= 12:
                    logger.warning('Secret zone swipe/layer scan limit reached (12), stop')
                    stop_reason = '未找到可挑战秘闻层数，已安全退出'
                    break
                continue
            empty_layer_scans = 0

            plan = decide_secret_action(
                layer,
                layer_9=con.layer_9,
                layer_10=con.layer_10,
                gold_50=con.secret_gold_50,
                gold_100=con.secret_gold_100,
                first_battle=first_battle,
            )
            first_battle = plan['next_first_battle']

            if layer == 9 and plan['action'] == 'stop':
                if not con.layer_9:
                    logger.info('Secret zone layer 9 disabled, stop')
                    stop_reason = '已按配置在 9 层前停止'
                    break
            if layer == 10 and plan['action'] == 'stop':
                if not con.layer_10:
                    logger.info('Secret zone layer 10 disabled, stop')
                    stop_reason = '已按配置在 10 层前停止'
                    break

            buff_map = {
                'gold_50': BuffClass.GOLD_50,
                'gold_100': BuffClass.GOLD_100,
                'gold_50_close': BuffClass.GOLD_50_CLOSE,
                'gold_100_close': BuffClass.GOLD_100_CLOSE,
            }
            buff = [buff_map[b] for b in plan['buffs'] if b in buff_map] or None
            if not self.click_battle():
                logger.warning(f'Secret zone layer {layer} failed to start battle, stop')
                success = False
                failed_layer = layer
                stop_reason = f'秘闻未通关（第 {layer} 层未能进入战斗）'
                break
            success = self.run_general_battle(self.battle_config, buff=buff)
            if success:
                cleared_layers.append(layer)
                if layer == 10:
                    cleared_all = True
            else:
                failed_layer = layer
                stop_reason = f'秘闻未通关（第 {layer} 层战斗失败）'
                break
            if plan['stop_after_battle']:
                if layer == 10 and success:
                    self._wait_return_secret_screen(timeout=18.0)
                    stop_reason = '本周秘闻已通关'
                elif not stop_reason:
                    stop_reason = f'秘闻已打至第 {layer} 层'
                break

        share_note = ''
        if entered and cleared_all:
            self._wait_return_secret_screen(timeout=10.0)
            share_note = self._try_weekly_share_secret(cleared_all=True)

        if entered:
            self.ui_click(self.I_UI_BACK_BLUE, self.I_UI_BACK_YELLOW, timeout=15)
        self.goto_page(page_main)
        if con.secret_gold_50 or con.secret_gold_100:
            self.open_buff()
            if con.secret_gold_50:
                self.gold_50(False)
            if con.secret_gold_100:
                self.gold_100(False)
            self.close_buff()

        if cleared_all and cleared_layers:
            msg = f'秘闻已通关（本次层数：{",".join(str(x) for x in cleared_layers)}）'
        elif cleared_all:
            msg = stop_reason or '本周秘闻已通关'
        elif cleared_layers and stop_reason:
            msg = f'{stop_reason}，本次通过：{",".join(str(x) for x in cleared_layers)}'
        elif cleared_layers:
            msg = f'秘闻完成层数：{",".join(str(x) for x in cleared_layers)}（未通关，未分享）'
        else:
            msg = stop_reason or '秘闻副本检查完成'
        if share_note:
            msg += f' · {share_note}'
        self.result_message = msg

        next_target = next_monday_secret_target(now_naive_shanghai())
        self.set_next_run(task='Secret', success=True, finish=True, server=False, target=next_target)
        raise TaskEnd('Secret')

    def _find_battle_via_full_ocr(self) -> tuple[int, tuple[int, int, int, int]] | None:
        """优先用整帧 OCR 精准定位「未通关」层（严格排除「未解锁」并直接读层数汉字）。"""
        try:
            from module.ocr.models import get_ocr_model
            from module.ocr.vision_ocr import prepare_bgr_crop

            img = getattr(self.device, 'image', None)
            bgr = prepare_bgr_crop(img, color='rgb')
            if bgr is None:
                return None
            h, w = bgr.shape[:2]
            raw_tokens = get_ocr_model().detect_and_ocr(bgr)
            return extract_secret_unpassed_layer(raw_tokens, frame_w=w, frame_h=h)
        except Exception as exc:
            logger.debug(f'Secret full-frame OCR layer scan fallback: {exc}')
            return None

    def find_battle(self, screenshot: bool = False) -> int | None:
        """
        自动寻找当前可挑战的「未通关」层数并选定，找不到时向下滑动列表。
        严格排除「未解锁」行，避免误点未解锁层。
        """
        def confirm_layer(ocr_target: RuleOcr, roi=None) -> int | None:
            ocr_target.roi[0] = int(roi[0]) - 118
            ocr_target.roi[1] = int(roi[1]) + 37
            jade_num = ocr_target.ocr(self.device.image)
            if not isinstance(jade_num, int):
                logger.warning(f'OCR failed, try again {jade_num}')
                return None
            if jade_num < 7:
                gold_number = self.O_SE_GOLD.ocr(self.device.image)
                if isinstance(gold_number, int) and gold_number in (10000, 18000):
                    logger.info(f'No find jade number, but find gold number {gold_number}')
                    return 1
                return None
            if jade_num > 70:
                logger.warning(f'OCR failed, try again {jade_num}')
                return None
            return jade_num // 7

        if screenshot:
            self.screenshot()
        if self.appear(self.I_CHAT_CLOSE_BUTTON):
            self.ui_click_until_disappear(self.I_CHAT_CLOSE_BUTTON, interval=2)

        hit = self._find_battle_via_full_ocr()
        if hit is not None:
            layer_num, bbox = hit
            self.C_SE_CLICK_LAYER.roi_front = bbox
            self.click(self.C_SE_CLICK_LAYER, interval=1)
            time.sleep(0.5)
            return layer_num

        # 兜底：若整帧 OCR 未命中，再用区域 OCR 查找「未通关」（绝不扫未解锁区）
        text_pos = self.O_SE_NO_PASS.ocr(self.device.image)
        if text_pos != (0, 0, 0, 0):
            layer = confirm_layer(self.O_SE_JADE, text_pos)
            if layer:
                self.C_SE_CLICK_LAYER.roi_front = text_pos
                self.click(self.C_SE_CLICK_LAYER, interval=1)
                time.sleep(0.5)
                return layer
            return None

        # 当前可见范围全是已通关层，向下滑动寻找下一层
        if not self._is_secret_fully_cleared():
            self.swipe(self.S_SE_DOWN_SEIPE, interval=3)
            time.sleep(1.8)
        return None

    def click_battle(self) -> bool:
        deadline = time.monotonic() + 30.0
        clicked = False
        while time.monotonic() < deadline:
            self.screenshot()
            if not self.appear(self.I_SE_FIRE):
                return clicked
            if self.appear_then_click(self.I_SE_FIRE, interval=1.5):
                clicked = True
                continue
            time.sleep(0.3)
        return False

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        # 重写：兼容秘闻加载较慢时的「准备」按钮、御魂提示，以及无达摩结算直接回到秘闻界面的情形；
        # 每次点击后 device.handle_control_check 会清空 detect_record，必须及时补回 BATTLE_STATUS_S
        # 防止 9/10 层长战（>110s）误触 GameStuckError。
        def _set_screenshot_interval(interval=None):
            setter = getattr(getattr(self, 'device', None), 'screenshot_interval_set', None)
            if callable(setter):
                try:
                    if interval is None:
                        setter()
                    else:
                        setter(interval)
                except Exception as exc:
                    logger.warning(f'Failed to set screenshot interval {interval!r}: {exc}')

        self.device.stuck_record_add('BATTLE_STATUS_S')
        self.device.click_record_clear()
        logger.info("Start battle process")
        started = time.monotonic()
        last_battle_keepalive = started
        deadline = started + 900.0
        saw_win = False
        saw_false = False
        combat_throttled = False
        try:
            while time.monotonic() < deadline:
                detect_rec = getattr(self.device, 'detect_record', None)
                if detect_rec is not None and 'BATTLE_STATUS_S' not in detect_rec:
                    self.device.stuck_record_add('BATTLE_STATUS_S')
                self.screenshot()
                if hasattr(self, 'I_DISABLE_7DAYS_DIFF_SOUL') and self.appear_then_click(self.I_DISABLE_7DAYS_DIFF_SOUL, interval=0.8):
                    if combat_throttled:
                        _set_screenshot_interval()
                        combat_throttled = False
                    continue
                if hasattr(self, 'I_CONFIRM_CLOSE_DIFF_SOUL') and self.appear_then_click(self.I_CONFIRM_CLOSE_DIFF_SOUL, interval=0.8):
                    if combat_throttled:
                        _set_screenshot_interval()
                        combat_throttled = False
                    continue
                if hasattr(self, 'I_PREPARE_HIGHLIGHT') and self.appear_then_click(self.I_PREPARE_HIGHLIGHT, interval=1.5):
                    if combat_throttled:
                        _set_screenshot_interval()
                        combat_throttled = False
                    continue
                if self.appear(self.I_SE_BATTLE_WIN):
                    _set_screenshot_interval()
                    combat_throttled = False
                    logger.info('Win battle')
                    self.ui_click_until_disappear(self.I_SE_BATTLE_WIN, interval=2)
                    return True
                if self.appear_then_click(self.I_WIN, interval=1):
                    _set_screenshot_interval()
                    combat_throttled = False
                    saw_win = True
                    continue
                if self.appear(self.I_REWARD):
                    _set_screenshot_interval()
                    combat_throttled = False
                    logger.info('Win battle')
                    self.ui_click_until_disappear(self.I_REWARD)
                    return True
                if self.appear(self.I_FALSE):
                    _set_screenshot_interval()
                    combat_throttled = False
                    logger.warning('False battle')
                    saw_false = True
                    self.ui_click_until_disappear(self.I_FALSE)
                    return False
                in_secret_screen = self.appear(self.I_SE_FIRE) or self.appear(self.I_SE_PLACEMENT)
                if in_secret_screen:
                    if saw_win:
                        logger.info('Win battle (returned directly to secret screen)')
                        return True
                    if saw_false:
                        return False
                    if (time.monotonic() - started) >= 15.0:
                        logger.warning('Returned to secret screen without battle result, aborting layer')
                        return False
                elif not saw_win and not saw_false and not combat_throttled:
                    _set_screenshot_interval('combat')
                    combat_throttled = True
                # 战斗确实进行中（左上角退出图标可见）时每 120s 续期一次长等待计时，仍受 900s 总上限约束
                now = time.monotonic()
                if (now - last_battle_keepalive) >= 120.0 and hasattr(self, 'I_EXIT') and self.appear(self.I_EXIT):
                    if hasattr(self.device, 'stuck_record_clear'):
                        self.device.stuck_record_clear()
                    self.device.stuck_record_add('BATTLE_STATUS_S')
                    last_battle_keepalive = now
            logger.warning('Secret battle_wait timeout (15min)')
            return False
        finally:
            _set_screenshot_interval()

    def check_time(self) -> None:
        """
        周一早上维护时段不能打
        @return:
        """
        time_now = now_naive_shanghai()
        should_defer, target = is_monday_maintenance_window(time_now)
        if should_defer and target is not None:
            self.result_message = '周一维护时段，已延后至 09:00 执行秘闻'
            self.set_next_run(task='Secret',
                              finish=True,
                              server=False,
                              target=target)
            raise TaskEnd('Secret')


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()
