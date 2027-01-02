# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import importlib.util
from pathlib import Path
import sys
import time as _time
from time import sleep
from datetime import timedelta, datetime, time
from cached_property import cached_property

from module.exception import TaskEnd
try:
    from module.exception import GameStuckError
except ImportError:
    class GameStuckError(RuntimeError):
        pass
try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)
from module.logger import logger
from module.base.timer import Timer

try:
    from module.role_clock import now_naive_shanghai
except ImportError:
    _rc_spec = importlib.util.spec_from_file_location(
        '_hunt_role_clock',
        Path(__file__).resolve().parents[2] / 'module' / 'role_clock.py',
    )
    _rc_mod = importlib.util.module_from_spec(_rc_spec)
    sys.modules[_rc_spec.name] = _rc_mod
    _rc_spec.loader.exec_module(_rc_mod)
    now_naive_shanghai = _rc_mod.now_naive_shanghai

try:
    from tasks.Hunt.planner import evaluate_hunt_schedule
except ImportError:
    _pl_spec = importlib.util.spec_from_file_location(
        '_hunt_planner_fallback',
        Path(__file__).resolve().parent / 'planner.py',
    )
    _pl_mod = importlib.util.module_from_spec(_pl_spec)
    sys.modules[_pl_spec.name] = _pl_mod
    _pl_spec.loader.exec_module(_pl_mod)
    evaluate_hunt_schedule = _pl_mod.evaluate_hunt_schedule

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_hunt, page_hunt_kirin, page_shikigami_records
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.Component.GeneralInvite.general_invite import GeneralInvite
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.Hunt.assets import HuntAssets


class ScriptTask(GameUi, GeneralBattle, GeneralInvite, SwitchSoul, HuntAssets):
    kirin_day = True  # 不是麒麟就是阴界之门
    tomorrow_kirin_day = True  # 明天是麒麟还是阴界之门

    def run(self):
        self.con_time = self.config.hunt.hunt_time
        if not self.check_datetime():
            # 设置下次运行时间 为今天的晚上七点钟
            raise TaskEnd('Hunt')
        con = self.config.hunt.hunt_config
        if con.kirin_group_team != '-1,-1' or con.netherworld_group_team != '-1,-1':
            self.goto_page(page_shikigami_records)

            if self.kirin_day:
                if con.kirin_group_team != '-1,-1':
                    self.run_switch_soul(con.kirin_group_team)
            else:
                if con.netherworld_group_team != '-1,-1':
                    self.run_switch_soul(con.netherworld_group_team)
        if self.kirin_day:
            self.goto_page(page_hunt_kirin)
            self.kirin()
        else:
            self.goto_page(page_hunt)
            self.netherworld()
        if not getattr(self, 'force_quit_handoff', False):
            # 等麒麟/阴界结算动画彻底回到狩猎主界面再交接退庭院
            sleep(2.5)

        self.plan_tomorrow_hunt()
        raise TaskEnd('Hunt')

    def check_datetime(self) -> bool:
        """
        检查日期和时间, 会设置是麒麟还是阴界之门
        :return: 符合麒麟6:00-23:00、阴界17:00-23:00的时间返回True, 否则返回False
        """
        now = now_naive_shanghai()
        plan = evaluate_hunt_schedule(now, self.con_time.kirin_time, self.con_time.netherworld_time)
        self.kirin_day = plan['kirin_day']
        self.tomorrow_kirin_day = plan['tomorrow_kirin_day']
        self._hunt_tomorrow_target = plan['tomorrow_target']

        if self.kirin_day:
            logger.info('Today is the Kirin day')
        else:
            logger.info('Today is the Netherworld day')

        if plan['action'] == 'wait_today':
            self.result_message = '未到狩猎战开放时间，已安排当日定时运行'
            self.set_next_run(task='Hunt', target=plan['next_target'], server=False)
            raise TaskEnd('Hunt')
        if plan['action'] == 'wait_tomorrow':
            self.result_message = '已过今日狩猎战开放时间，已安排次日运行'
            self.plan_tomorrow_hunt()
            raise TaskEnd('Hunt')
        return True

    def plan_tomorrow_hunt(self):
        # 安排次日狩猎战，便于复用
        now = now_naive_shanghai()
        plan = evaluate_hunt_schedule(now, self.con_time.kirin_time, self.con_time.netherworld_time)
        if plan['tomorrow_kirin_day']:
            logger.info('Tomorrow is the Kirin day')
        else:
            logger.info('Tomorrow is the Netherworld day')
        self.set_next_run(task='Hunt', target=plan['tomorrow_target'], server=False)

    def _prepare_button_is_bright(self) -> bool:
        """过滤阴界之门中已变灰不可点的准备鼓（TM_CCOEFF_NORMED 亮度无关会误匹配灰态按钮）。"""
        img = getattr(self.device, 'image', None)
        rule = getattr(self, 'I_PREPARE_HIGHLIGHT', None)
        if img is None or rule is None or not hasattr(rule, 'roi_front'):
            return True
        try:
            x, y, w, h = [int(v) for v in rule.roi_front]
            crop = img[max(0, y):y + h, max(0, x):x + w]
            if crop is None or getattr(crop, 'size', 0) == 0:
                return True
            return float(crop.mean()) >= 100.0
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            return True

    def kirin(self):
        logger.hr('kirin', 2)
        enter_deadline = _time.monotonic() + 90
        while _time.monotonic() < enter_deadline:
            self.screenshot()
            if self.appear(self.I_PREPARE_HIGHLIGHT) or self.is_in_battle(False):
                break
            if self.appear(self.I_KIRIN_END):
                # 今日已挑战
                logger.warning('Today have already challenged the Kirin')
                self.result_message = '麒麟今日已挑战'
                self.ui_click_until_disappear(self.I_UI_BACK_YELLOW)
                return
            if self.appear_then_click(self.I_UI_CONFIRM, interval=1.5)\
                    or self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=1.5):
                continue
            # 模拟器进入麒麟残影/战斗准备场景耗时较长，间隔放宽至 4.5s 避免加载期间触发连点保护
            if self.appear_then_click(self.I_KIRIN_CHALLAGE, interval=4.5):
                continue
            if self.appear_then_click(self.I_KIRIN_START_CHALLAGE, interval=4.5):
                continue
        else:
            logger.warning('Kirin enter battle timeout (90s)')
            raise GameStuckError('麒麟进入战斗超时（90秒），等待调度延后重试')
        logger.info('Start battle')
        won = self.run_general_battle(self.config.hunt.kirin_battle_config)
        self.result_message = '麒麟挑战已完成' if won is not False else '麒麟挑战未胜利'
        # 打完麒麟会先回到战报或已挑战页，主动点返回退至町中，避免收尾再花 35-70s 兜底退出
        exit_deadline = _time.monotonic() + 20.0
        backed_once = False
        while _time.monotonic() < exit_deadline:
            self.screenshot()
            if self.appear(self.I_KIRIN_END):
                self.ui_click_until_disappear(self.I_UI_BACK_YELLOW)
                break
            if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=3.0):
                backed_once = True
                continue
            if backed_once:
                sleep(1.2)
                self.screenshot()
                if not self.appear(self.I_UI_BACK_YELLOW) and not self.appear(self.I_KIRIN_END):
                    break
            else:
                sleep(0.6)

    def netherworld(self):
        logger.hr('netherworld', 2)
        enter_deadline = _time.monotonic() + 90
        while _time.monotonic() < enter_deadline:
            self.screenshot()
            if self.is_in_room(False):
                if not self.appear(self.I_FIRE):
                    continue
                self.click_fire()
                break

            if self.appear_then_click(self.I_NW, interval=1.2):
                continue
            if self.appear_then_click(self.I_UI_CONFIRM, interval=1.2):
                continue
            if self.appear_then_click(self.I_NW_CHALLAGE, interval=3.0):
                continue
            if self.appear(self.I_NW_DONE):
                # 今日已挑战
                logger.warning('Today have already challenged the Netherworld')
                self.result_message = '阴界之门今日已挑战'
                self.ui_click_until_disappear(self.I_UI_BACK_RED)
                return
        else:
            logger.warning('Netherworld enter battle timeout (90s)')
            raise GameStuckError('阴界之门进入战斗超时（90秒），等待调度延后重试')
        logger.info('Start battle')
        battle_cfg = self.config.hunt.netherworld_battle_config
        if bool(getattr(self.config.hunt.hunt_config, 'netherworld_force_quit', False)):
            fq_state = self.confirm_battle_started_for_force_quit(
                battle_cfg,
                settle_seconds=5.0,
                timeout=50.0,
                prepare_filter=self._prepare_button_is_bright,
            )
            if fq_state == 'started':
                self.force_quit_handoff = True
                self.result_message = '阴界之门已进战大退托管，奖励由邮箱发放'
                logger.info(self.result_message)
                return
        won = self.run_general_battle(battle_cfg)
        self.result_message = '阴界之门挑战已完成' if won is not False else '阴界之门挑战未胜利'

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        """
        重写，
        阴界之门： 胜利后回到狩猎战的主界面
        麒麟： 胜利后回到麒麟的主界面
        :param random_click_swipt_enable:
        :return:
        """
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

        # 阴界之门 / 麒麟
        self.device.stuck_record_add('BATTLE_STATUS_S')
        self.device.click_record_clear()
        # 战斗过程 随机点击和滑动 防封
        logger.info("Start battle process")
        stuck_timer = Timer(180)
        stuck_timer.start()
        extensions_left = 3  # 阴界之门 70 轮在低帧率容器下约需 11-12 分钟，最多续期 3 次（总上限 ~14 分钟）
        overall_deadline = _time.monotonic() + 1200
        combat_throttled = False
        try:
            while _time.monotonic() < overall_deadline:
                self.screenshot()
                detect_rec = getattr(self.device, 'detect_record', None)
                if detect_rec is not None and 'BATTLE_STATUS_S' not in detect_rec:
                    self.device.stuck_record_add('BATTLE_STATUS_S')
                if self.appear(self.I_WIN):
                    _set_screenshot_interval()
                    combat_throttled = False
                    logger.info('Battle win')
                    self.ui_click_until_disappear(self.I_WIN)
                    return True
                # 如果出现失败 就点击，返回False
                if self.appear(self.I_FALSE, threshold=0.8):
                    _set_screenshot_interval()
                    combat_throttled = False
                    logger.info("Battle result is false")
                    self.ui_click_until_disappear(self.I_FALSE)
                    return False
                if self.appear(self.I_PREPARE_HIGHLIGHT) and self._prepare_button_is_bright():
                    if combat_throttled:
                        _set_screenshot_interval()
                        combat_throttled = False
                    if self.appear_then_click(self.I_PREPARE_HIGHLIGHT, interval=4.0):
                        logger.info('Netherworld click prepare after maybe failed')
                        self.device.stuck_record_add('BATTLE_STATUS_S')
                        continue
                elif not combat_throttled:
                    _set_screenshot_interval('combat')
                    combat_throttled = True
                # 每 3 分钟续期一次防卡死计时（最多 3 次），避免阴界之门正常自动战斗被误判超时
                if extensions_left > 0 and stuck_timer.reached():
                    extensions_left -= 1
                    stuck_timer.reset()
                    self.device.stuck_record_clear()
                    self.device.stuck_record_add('BATTLE_STATUS_S')
            logger.warning('Hunt battle_wait reached 20min hard deadline')
            return False
        finally:
            _set_screenshot_interval()


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()
