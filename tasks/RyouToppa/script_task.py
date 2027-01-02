# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time
from datetime import datetime, timedelta, time as dt_time
import random

from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.RyouToppa.assets import RyouToppaAssets
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.config_base import ConfigBase, Time
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_realm_raid, page_main, page_kekkai_toppa, page_shikigami_records
from tasks.RealmRaid.assets import RealmRaidAssets
from tasks.Component.GeneralBattle.battle_wait import battle_wait_strategy

from module.logger import logger
from module.exception import TaskEnd
from module.atom.image_grid import ImageGrid
from module.base.utils import point2str
from module.base.timer import Timer
from module.exception import GamePageUnknownError

try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)



area_map = (
    {
        "fail_sign": (RyouToppaAssets.I_AREA_1_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_1_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_1,
        "finished_sign": (RyouToppaAssets.I_AREA_1_FINISHED, RyouToppaAssets.I_AREA_1_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_2_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_2_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_2,
        "finished_sign": (RyouToppaAssets.I_AREA_2_FINISHED, RyouToppaAssets.I_AREA_2_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_3_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_3_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_3,
        "finished_sign": (RyouToppaAssets.I_AREA_3_FINISHED, RyouToppaAssets.I_AREA_3_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_4_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_4_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_4,
        "finished_sign": (RyouToppaAssets.I_AREA_4_FINISHED, RyouToppaAssets.I_AREA_4_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_5_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_5_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_5,
        "finished_sign": (RyouToppaAssets.I_AREA_5_FINISHED, RyouToppaAssets.I_AREA_5_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_6_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_6_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_6,
        "finished_sign": (RyouToppaAssets.I_AREA_6_FINISHED, RyouToppaAssets.I_AREA_6_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_7_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_7_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_7,
        "finished_sign": (RyouToppaAssets.I_AREA_7_FINISHED, RyouToppaAssets.I_AREA_7_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_8_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_8_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_8,
        "finished_sign": (RyouToppaAssets.I_AREA_8_FINISHED, RyouToppaAssets.I_AREA_8_FINISHED_NEW)
    }
)


def random_delay(min_value: float = 1.0, max_value: float = 2.0, decimal: int = 1):
    """
    生成一个指定范围内的随机小数
    """
    random_float_in_range = random.uniform(min_value, max_value)
    return (round(random_float_in_range, decimal))

class ScriptTask(GeneralBattle, GameUi, SwitchSoul, RyouToppaAssets):
    medal_grid: ImageGrid = None

    def run(self):
        """
        执行
        :return:
        """
        ryou_config = self.config.ryou_toppa
        time_limit: Time = ryou_config.raid_config.limit_time
        time_delta = timedelta(hours=time_limit.hour, minutes=time_limit.minute, seconds=time_limit.second)
        self.medal_grid = ImageGrid([RealmRaidAssets.I_MEDAL_5, RealmRaidAssets.I_MEDAL_4, RealmRaidAssets.I_MEDAL_3,
                                     RealmRaidAssets.I_MEDAL_2, RealmRaidAssets.I_MEDAL_1, RealmRaidAssets.I_MEDAL_0])

        if ryou_config.switch_soul_config.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(ryou_config.switch_soul_config.switch_group_team)

        if ryou_config.switch_soul_config.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(ryou_config.switch_soul_config.group_name, ryou_config.switch_soul_config.team_name)

        self.goto_page(page_kekkai_toppa)
        ryou_toppa_start_flag = True
        ryou_toppa_success_penetration = False
        ryou_toppa_admin_flag = False
        # 点击突破
        enter_deadline = time.monotonic() + 60.0
        while time.monotonic() < enter_deadline:
            self.screenshot()
            if self.appear_then_click(RealmRaidAssets.I_REALM_RAID, interval=1):
                continue
            if self.appear(self.I_REAL_RAID_REFRESH, threshold=0.8):
                if self.appear_then_click(self.I_RYOU_TOPPA, interval=1):
                    continue
            # 攻破阴阳寮，说明寮突已开，则退出
            elif self.appear(self.I_SUCCESS_PENETRATION, threshold=0.8):
                ryou_toppa_start_flag = True
                ryou_toppa_success_penetration = True
                break
            # 出现选择寮突说明寮突未开
            elif self.appear(self.I_SELECT_RYOU_BUTTON, threshold=0.8):
                ryou_toppa_start_flag = False
                ryou_toppa_admin_flag = True
                break
            # 出现晴明说明寮突未开
            elif self.appear(self.I_NO_SELECT_RYOU, threshold=0.8):
                ryou_toppa_start_flag = False
                break
            # 出现寮奖励， 说明寮突已开
            elif self.appear(self.I_RYOU_REWARD, threshold=0.8) or self.appear(self.I_RYOU_REWARD_90, threshold=0.8):
                ryou_toppa_start_flag = True
                break
        else:
            logger.warning('RyouToppa enter state check timeout (60s)')
            ryou_toppa_start_flag = False

        logger.attr('ryou_toppa_start_flag', ryou_toppa_start_flag)
        logger.attr('ryou_toppa_success_penetration', ryou_toppa_success_penetration)
        # 寮突未开 并且有权限，开启今天的寮突；没有权限则按时段重排
        if not ryou_toppa_start_flag:
            if ryou_config.raid_config.ryou_access and ryou_toppa_admin_flag:
                logger.info("As the manager of the ryou, try to start ryou toppa.")
                if not self.start_ryou_toppa():
                    logger.warning('自动开启寮突破未确认生效，稍后重试')
                    self.result_message = '寮突破尚未开启（自动开寮未确认），稍后重试'
                    self._safe_return_main()
                    self._schedule_retry_or_tomorrow(no_ticket=False)
                    raise TaskEnd('RyouToppa')
            else:
                logger.info("The ryou toppa is not open and you are a ryou member.")
                self.result_message = '今日寮突破尚未开启，稍后复查'
                self._safe_return_main()
                self._schedule_retry_or_tomorrow(no_ticket=False)
                raise TaskEnd('RyouToppa')

        # 100% 攻破, 第二天再执行
        if ryou_toppa_success_penetration:
            logger.info('RyouToppa is 100%')
            self.result_message = '今日寮突破已 100% 攻破，预约明日继续'
            self._safe_return_main()
            self.plan_tomorrow_ryoutoppa()
            raise TaskEnd('RyouToppa')
        if self.config.ryou_toppa.general_battle_config.lock_team_enable:
            logger.info("Lock team.")
            self.ui_click(self.I_TOPPA_UNLOCK_TEAM, self.I_TOPPA_LOCK_TEAM)
        else:
            logger.info("Unlock team.")
            self.ui_click(self.I_TOPPA_LOCK_TEAM, self.I_TOPPA_UNLOCK_TEAM)
        # --------------------------------------------------------------------------------------------------------------
        # 开始突破
        # --------------------------------------------------------------------------------------------------------------
        area_index = 0
        exit_reason = 'completed'
        missing_record_since = None
        last_flush_snap = None
        same_flush_count = 0
        sweep_finished_count = 0
        while True:
            if datetime.now() >= self.start_time + time_delta:
                logger.warning("We have attacked the limit time.")
                exit_reason = 'limit_time'
                break
            self.screenshot()
            if self.appear(self.I_SUCCESS_PENETRATION, threshold=0.8):
                logger.info('RyouToppa reached 100% during battle loop')
                exit_reason = 'penetrated'
                break
            if not self.appear(self.I_TOPPA_RECORD, threshold=0.6):
                now_mono = time.monotonic()
                if missing_record_since is None:
                    missing_record_since = now_mono
                else:
                    elapsed_missing = now_mono - missing_record_since
                    if elapsed_missing >= 45.0:
                        logger.warning('等待返回寮突破界面超时（45s），提前结束本轮')
                        exit_reason = 'ui_lost'
                        break
                    if elapsed_missing >= 4.0:
                        if not self.ui_reward_appear_click(screenshot=False):
                            self.click(self.C_SAFE_AREA, interval=3)
                time.sleep(0.25)
                continue
            missing_record_since = None

            # 设置长任务标志,用来寻找寮突可进攻的目标
            self.device.stuck_record_add('PREPARE_BEFORE_BATTLE')
            if not self.has_ticket(screenshot=False):
                logger.info("We have no chance to attack. Try again after 1 hour.")
                exit_reason = 'no_ticket'
                break
            if self.current_count >= ryou_config.raid_config.limit_count:
                logger.warning("We have attacked the limit count.")
                exit_reason = 'limit_count'
                break
            if datetime.now() >= self.start_time + time_delta:
                logger.warning("We have attacked the limit time.")
                exit_reason = 'limit_time'
                break

            # 复用刚截好的列表帧检查状态，避免每场多截 1~2 次冗余 ADB 帧
            area_state = self._check_area_state(area_index, screenshot=False)
            if area_state == 'finished':
                sweep_finished_count += 1
                res = False
            elif area_state == 'failed':
                res = False
            else:
                res = self.attack_area(area_index, skip_check=True, first_screenshot=False)

            if res:
                # 胜场后目标移出列表，重置底部滑屏计数并清理长连战点击/卡死记录
                same_flush_count = 0
                last_flush_snap = None
                sweep_finished_count = 0
                try:
                    self.device.click_record_clear()
                    self.device.stuck_record_clear()
                except Exception:
                    pass
                continue

            # 战斗失败或区域不可用，尝试下一个位置
            area_index += 1
            if area_index >= len(area_map):
                if sweep_finished_count >= len(area_map):
                    logger.info('当前屏全部结界均已攻破，本轮寮突破结束')
                    exit_reason = 'all_finished'
                    break
                cur_snap = self._area_grid_snapshot()
                if self._snapshots_similar(cur_snap, last_flush_snap):
                    same_flush_count += 1
                    if same_flush_count >= 2:
                        logger.info('寮突破列表已滑到底部且无可进攻目标，结束本轮')
                        exit_reason = 'exhausted'
                        break
                else:
                    same_flush_count = 0
                last_flush_snap = cur_snap
                logger.warning('All areas are not available, it will flush the area cache')
                area_index = 0
                sweep_finished_count = 0
                self.flush_area_cache()
                continue

        # 回 page_main
        self._safe_return_main()
        if exit_reason in ('penetrated', 'all_finished'):
            self.result_message = f'寮突破已攻破（本轮出刀 {self.current_count} 次），预约明日继续'
            self.plan_tomorrow_ryoutoppa()
        elif exit_reason == 'no_ticket':
            self.result_message = f'寮突破完成 {self.current_count} 次，当前无进攻机会，1 小时后复查'
            self._schedule_retry_or_tomorrow(no_ticket=True)
        elif exit_reason == 'exhausted':
            self.result_message = f'寮突破完成 {self.current_count} 次，当前列表无可攻破结界'
            self._schedule_retry_or_tomorrow(no_ticket=False)
        elif exit_reason == 'limit_count':
            self.result_message = f'寮突破已达单轮上限（{self.current_count} 次）'
            self.plan_tomorrow_ryoutoppa()
        elif exit_reason == 'limit_time':
            self.result_message = f'寮突破已达时长上限（本轮出刀 {self.current_count} 次）'
            self._schedule_retry_or_tomorrow(no_ticket=False)
        else:
            self.result_message = f'寮突破异常中断（本轮出刀 {self.current_count} 次），1 小时后重试'
            self._schedule_retry_or_tomorrow(no_ticket=False)
        logger.info(self.result_message)
        raise TaskEnd('RyouToppa')

    def _safe_return_main(self):
        try:
            self.goto_page(page_main)
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'寮突破返回庭院失败（忽略继续收尾）: {exc}')

    def _schedule_retry_or_tomorrow(self, *, no_ticket: bool = False):
        """白天没票或暂未开寮时 1 小时后重试；若配置为晚间专用（>=21:00）则白天直接约到当晚。"""
        now = datetime.now()
        custom_time = getattr(getattr(getattr(self, 'config', None), 'ryou_toppa', None), 'raid_config', None)
        custom_time = getattr(custom_time, 'next_ryoutoppa_time', None)
        if custom_time is not None and getattr(custom_time, 'hour', 0) >= 21:
            if 5 <= now.hour < custom_time.hour:
                self.custom_next_run(task='RyouToppa', custom_time=custom_time, time_delta=0)
                return
            self.plan_tomorrow_ryoutoppa()
            return
        if no_ticket:
            target = now + timedelta(hours=1)
            if now.hour < 21 and target.hour >= 21:
                target = now.replace(hour=21, minute=1, second=0, microsecond=0)
            self.set_next_run(task='RyouToppa', target=target, server=False)
            return
        if 5 <= now.hour < 21:
            target = now + timedelta(hours=1)
            self.set_next_run(task='RyouToppa', target=target, server=False)
            return
        self.plan_tomorrow_ryoutoppa()

    def _area_grid_snapshot(self):
        img = getattr(getattr(self, 'device', None), 'image', None)
        if img is None:
            return None
        try:
            import cv2
            return cv2.cvtColor(img[130:640, 420:1100], cv2.COLOR_RGB2GRAY)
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

    def plan_tomorrow_ryoutoppa(self):
        # 安排下次寮突破，便于复用
        now = datetime.now()
        # 如果时间在00:00-5:00之间则设定时间为当天的自定义时间
        if now.time() < dt_time(5, 0):  # 不确定 time 的使用范围，重命名 datetime 中的 time
            self.custom_next_run(task='RyouToppa', custom_time=self.config.ryou_toppa.raid_config.next_ryoutoppa_time, time_delta=0)
        # 如果时间在05:00-23:59之间则设定时间为明天的自定义时间
        else:
            self.custom_next_run(task='RyouToppa', custom_time=self.config.ryou_toppa.raid_config.next_ryoutoppa_time, time_delta=1)

    def start_ryou_toppa(self):
        """
        开启寮突破
        :return:
        """
        # 点击寮突
        d1 = time.monotonic() + 30.0
        while time.monotonic() < d1:
            self.screenshot()
            if self.appear_then_click(self.I_SELECT_RYOU_BUTTON, interval=1):
                break
        logger.info(f'Click {self.I_SELECT_RYOU_BUTTON.name}')

        # 选择第一个寮
        d2 = time.monotonic() + 30.0
        while time.monotonic() < d2:
            self.screenshot()
            if self.appear_then_click(self.I_GUILD_ORDERS_REWARDS, action=self.C_SELECT_FIRST_RYOU, interval=1):
                break
        logger.info(f'Click {self.C_SELECT_FIRST_RYOU.name}')

        # 点击开始突入
        started = False
        d3 = time.monotonic() + 30.0
        while time.monotonic() < d3:
            self.screenshot()
            if self.appear_then_click(self.I_START_TOPPA_BUTTON, interval=1):
                continue
            # 出现寮奖励， 说明寮突已开
            if self.appear(self.I_RYOU_REWARD, threshold=0.8) or self.appear(self.I_RYOU_REWARD_90, threshold=0.8):
                started = True
                break
        logger.info(f'Click {self.I_START_TOPPA_BUTTON.name} (started={started})')
        return started

    def has_ticket(self, *, screenshot: bool = True) -> bool:
        """
        如果没有票了，那么就返回False
        :return:
        """
        # 21点后、次日5点前无限进攻机会（05:00 重置后恢复计数）
        if datetime.now().hour >= 21 or datetime.now().hour < 5:
            return True
        if screenshot:
            has_img = getattr(getattr(self, 'device', None), 'image', None) is not None
            appear_fn = getattr(self, 'appear', None)
            already_visible = has_img and callable(appear_fn) and appear_fn(self.I_TOPPA_RECORD, threshold=0.6)
            if not already_visible:
                self.wait_until_appear(self.I_TOPPA_RECORD)
                if getattr(getattr(self, 'device', None), 'image', None) is None:
                    self.screenshot()
        cu, res, total = self.O_NUMBER.ocr(self.device.image)
        if total <= 0:
            logger.warning(f'RyouToppa ticket OCR parse miss ({cu}, {res}, {total}), retrying once after 0.5s')
            time.sleep(0.5)
            self.screenshot()
            cu, res, total = self.O_NUMBER.ocr(self.device.image)
        if total > 0 and cu == 0 and cu + res == total:
            logger.warning('Execute round failed, no ticket')
            return False
        if total <= 0:
            logger.warning('RyouToppa ticket OCR still unreadable after retry (total=0), assuming tickets remain')
        return True

    def _check_area_state(self, index: int, *, screenshot: bool = True) -> str:
        """检查目标区域状态：'available' / 'failed' / 'finished'。"""
        f1, f2 = area_map[index].get("fail_sign")
        f3, f4 = area_map[index].get("finished_sign")
        if screenshot:
            self.screenshot()
        if self.appear(f3, threshold=0.8) or self.appear(f4, threshold=0.8):
            logger.info('Area [%s] is already finished, skip.' % str(index + 1))
            return 'finished'
        if self.appear(f1, threshold=0.8) or self.appear(f2, threshold=0.8):
            logger.info('Area [%s] is futile attack, skip.' % str(index + 1))
            return 'failed'
        return 'available'

    def check_area(self, index: int) -> bool:
        """
        检查该区域是否可进攻（兼容旧调用方）
        :return:
        """
        return self._check_area_state(index) == 'available'

    def flush_area_cache(self):
        time.sleep(2)
        duration = 0.352
        count = random.randint(1, 3)
        for i in range(count):
            # 测试过很多次 win32api, win32gui 的 MOUSEEVENTF_WHEEL, WM_MOUSEWHEEL
            # 都出现过很多次离奇的事件，索性放弃了使用以下方法，参数是精心调试的
            # 每次执行刚好刷新一组（2个）设定随机刷新 1 - 3 次
            safe_pos_x = random.randint(540, 1000)
            safe_pos_y = random.randint(320, 540)
            p1 = (safe_pos_x, safe_pos_y)
            p2 = (safe_pos_x, safe_pos_y - 101)
            logger.info('Swipe %s -> %s, %s ' % (point2str(*p1), point2str(*p2), duration))
            self.device.swipe_adb(p1, p2, duration=duration)
            time.sleep(2)

    def attack_area(self, index: int, *, skip_check: bool = False, first_screenshot: bool = True):
        """
        :return: 战斗成功(True) or 战斗失败(False) or 区域不可用（False）
        """
        # 每次进攻前检查区域可用性
        if not skip_check and not self.check_area(index):
            return False

        # 正式进攻会设定随机延迟，避免攻击间隔极其相近。
        if self.config.ryou_toppa.raid_config.random_delay:
            delay = random_delay()
            time.sleep(delay)
            first_screenshot = True

        rcl = area_map[index].get("rule_click")
        click_failure_count = 0
        fire_clicked_at = 0.0
        need_screenshot = first_screenshot
        attack_deadline = time.monotonic() + 45.0
        while time.monotonic() < attack_deadline:
            if need_screenshot:
                self.screenshot()
            need_screenshot = True
            if click_failure_count >= 5:
                logger.warning("Click failure, dismiss popup and skip area [%s]" % str(index + 1))
                self.click(self.C_SAFE_AREA)
                time.sleep(0.5)
                return False
            if not self.appear(self.I_TOPPA_RECORD, threshold=0.85):
                # 已点过进攻时界面切换只需 0.25s 二次确认，避免硬睡 1s
                time.sleep(0.25 if fire_clicked_at > 0 else 0.6)
                self.screenshot()
                if self.appear(self.I_TOPPA_RECORD, threshold=0.85):
                    continue
                logger.info("Start attach area [%s]" % str(index + 1))
                return self.run_general_battle(config=self.config.ryou_toppa.general_battle_config)

            if self.appear_then_click(RealmRaidAssets.I_FIRE, interval=1.5, threshold=0.8):
                fire_clicked_at = time.monotonic()
                click_failure_count += 1
                continue
            # 点完「进攻」后 4.5s 内禁止回点结界卡，防止弹窗刚关闭尚未切入战斗时误重点 area_1
            if fire_clicked_at > 0 and (time.monotonic() - fire_clicked_at) < 4.5:
                time.sleep(0.2)
                continue
            if self.click(rcl, interval=3.0):
                # https://github.com/runhey/OnmyojiAutoScript/issues/1748
                time.sleep(random.uniform(0.05, 0.2))
                click_failure_count += 1
                continue

        logger.warning("Attack area [%s] timed out (45s), dismiss popup and skip" % str(index + 1))
        self.click(self.C_SAFE_AREA)
        time.sleep(0.5)
        return False

    def battle_before(self, buff, config, timeout: float = 5) -> bool:
        # 锁阵容且无需绿标/切预设时直接交由 battle_wait，省去每场 ~4-5s 进场空等
        if (
            getattr(config, 'lock_team_enable', False)
            and not getattr(config, 'green_enable', False)
            and not getattr(config, 'preset_enable', False)
            and not buff
        ):
            return True
        return super().battle_before(buff, config, timeout=timeout)

    @battle_wait_strategy()
    def battle_wait(self, *args, **kwargs):
        return self.battle_wait_with_strategy(*args, **kwargs)


if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    config = Config('oas1')
    device = Device(config)
    t = ScriptTask(config, device)
    t.run()
