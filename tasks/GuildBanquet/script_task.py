# This Python file uses the following encoding: utf-8
# @author ohspecial
# github https://github.com/ohspecial
from datetime import datetime, timedelta
from enum import Enum
import importlib.util
from pathlib import Path
import sys
import time

from module.exception import TaskEnd
from module.logger import logger
from module.base.timer import Timer

try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)

try:
    from module.role_clock import now_naive_shanghai
except ImportError:
    _rc_spec = importlib.util.spec_from_file_location(
        '_guild_banquet_role_clock',
        Path(__file__).resolve().parents[2] / 'module' / 'role_clock.py',
    )
    _rc_mod = importlib.util.module_from_spec(_rc_spec)
    sys.modules[_rc_spec.name] = _rc_mod
    _rc_spec.loader.exec_module(_rc_mod)
    now_naive_shanghai = _rc_mod.now_naive_shanghai

try:
    from tasks.GuildBanquet.planner import (
        compute_banquet_start_time_from_end,
        is_banquet_window_expired,
        plan_next_banquet_run,
    )
except ImportError:
    _pl_spec = importlib.util.spec_from_file_location(
        '_guild_banquet_planner_fallback',
        Path(__file__).resolve().parent / 'planner.py',
    )
    _pl_mod = importlib.util.module_from_spec(_pl_spec)
    sys.modules[_pl_spec.name] = _pl_mod
    _pl_spec.loader.exec_module(_pl_mod)
    compute_banquet_start_time_from_end = _pl_mod.compute_banquet_start_time_from_end
    is_banquet_window_expired = _pl_mod.is_banquet_window_expired
    plan_next_banquet_run = _pl_mod.plan_next_banquet_run

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_guild, page_main
from tasks.GuildBanquet.assets import GuildBanquetAssets

WEEKDAYDICT = {
    0: '星期一',
    1: '星期二',
    2: '星期三',
    3: '星期四',
    4: '星期五',
    5: '星期六',
    6: '星期日'
}

class Weekday(str,Enum):
    Monday: str = "星期一"
    Tuesday: str = "星期二" 
    Wednesday: str = "星期三"
    Thursday: str = "星期四"
    Friday: str = "星期五"
    Saturday: str = "星期六"
    Sunday: str = "星期日"
    
class ScriptTask(GameUi, GuildBanquetAssets):

    def run(self):
        self.run_time = self.config.guild_banquet.guild_banquet_time
        # 第一天宴会日期及时间
        self.banquet_day_1 = self.get_key_from_value(WEEKDAYDICT, self.run_time.day_1.value)
        self.banquet_day_1_start_time = self.run_time.run_time_1
        
        # 第二天宴会日期及时间
        self.banquet_day_2 = self.get_key_from_value(WEEKDAYDICT, self.run_time.day_2.value)
        self.banquet_day_2_start_time = self.run_time.run_time_2
        
        
        self.goto_page(page_guild)
        
        if self.appear(self.I_FLAG):
            wait_count = 0
            wait_timer = Timer(230)
            wait_timer.start()
            logger.info("Start guild banquet!")
            self.device.stuck_record_add('BATTLE_STATUS_S')
        else:
            # 如果没有找到FLAG，并且没超过晚上10点，可能是宴会时间没开始，5分钟后尝试再次查找，超过10点则直接退出
            if self.check_runtime():
                time_now = now_naive_shanghai()
                time_later = time_now + timedelta(minutes=5)
                self.result_message = '寮宴会尚未开启，5分钟后复查'
                self.set_next_run(task='GuildBanquet',
                              finish=True,
                              server=False,
                              target=time_later)
            else:
                self.result_message = '寮宴会未开启且已过22:00，按失败延后'
            self.goto_page(page_main)
            raise TaskEnd

        last_check_time = 0  # 记录上次实际检测时间
        last_log_time = 0  # 记录上次日志输出时间
        last_flag_status = False  # 记录上次真实检测结果
        banquet_deadline = time.monotonic() + 20 * 60
        banquet_timed_out = False

        while time.monotonic() < banquet_deadline:
            self.screenshot()
            # 条件1: 强制检测间隔管理
            current_time = time.time()
            if current_time - last_check_time >= 10:
                # 达到间隔要求时执行真实检测
                actual_status = self.appear(self.I_FLAG)
                last_flag_status = actual_status
                last_check_time = current_time
                logger.debug(f"Actual detection at {current_time}, status: {actual_status}")
                
                # 重置日志计时器
                last_log_time = current_time
            else:
                # 未达间隔时沿用上次结果
                logger.debug(f"Using cached status: {last_flag_status}")
                
                
            # 条件2: 状态判断逻辑
            if last_flag_status:
                if current_time - last_log_time >= 10:
                    logger.info("Banquet ongoing, waiting...")
                    last_log_time = current_time
            else:
                logger.info("Guild banquet end")
                break  # 退出循环

            # 条件3: 超时保护
            if wait_timer.reached():
                wait_timer.reset()
                if wait_count >= 3:
                    # 宴会最长15分钟
                    logger.info('Guild banquet timeout')
                    banquet_timed_out = True
                    break
                wait_count += 1
                logger.info(f'Banquet ongoing, waiting... (Count: {wait_count})')
                self.device.stuck_record_clear()
                self.device.stuck_record_add('BATTLE_STATUS_S')
        else:
            logger.warning('Guild banquet reached 20min hard deadline')
            banquet_timed_out = True
        self.device.stuck_record_clear()
        self.set_config()
        self.goto_page(page_main)
        self.plan_next_run()
        self.result_message = '寮宴会等待超时退出' if banquet_timed_out else '寮宴会已完成'
        raise TaskEnd
    
    def check_runtime(self) -> bool:
        """
        检查时间, 一般寮不会晚上10点再开吧。。。。。
        """

        # 如果当日时间超过22点，说明配置时间可能出错，设置下次失败运行时间
        if is_banquet_window_expired(now_naive_shanghai()):
            self.set_next_run(task="GuildBanquet", success=False)
            logger.error("Guild banquet time config error, set next run fail")
            return False
        return True

    def plan_next_run(self):
        # 安排下次宴会（支持 day_1 > day_2 跨周场景与上海时区）
        now_sh = now_naive_shanghai()
        target_dt, chosen_time, _ = plan_next_banquet_run(
            now_sh,
            self.banquet_day_1,
            self.banquet_day_1_start_time,
            self.banquet_day_2,
            self.banquet_day_2_start_time,
        )
        logger.info(f"Plan next run: {chosen_time} -> {target_dt}")
        self.set_next_run(task='GuildBanquet', target=target_dt, server=False)
    
    def get_key_from_value(self, dict, value):
        return [k for k, v in dict.items() if v == value][0]
    
    def get_weekday_enum(self, value: str) -> Weekday:
        for day in Weekday:
            if day.value == value:
                return day
        
    def set_config(self):
        """
        修改周几配置时会出现警告
        UserWarning: Pydantic serializer warnings:
  Expected `enum` but got `Weekday` with value `<Weekday.Thursday: '星期四'>` - serialized value may not be as expected
        """
        
        try:
            # 当结束宴会时，设置宴会时间的日期及时间，宴会时间设置为运行结束时间提前15分钟(因识图问题，宴会可能被认为提前关闭几秒钟)
            now_sh = now_naive_shanghai()
            next_time = compute_banquet_start_time_from_end(now_sh)
            today = now_sh.weekday()          
            
            # 修改配置文件
            if today == self.banquet_day_1:
                self.run_time.run_time_1 = next_time
            elif today == self.banquet_day_2:
                self.run_time.run_time_2 = next_time
            elif today < self.banquet_day_1:
                self.run_time.day_1 = self.get_weekday_enum(WEEKDAYDICT.get(today))
                self.run_time.run_time_1 = next_time
            elif today > self.banquet_day_2:
                self.run_time.day_2 = self.get_weekday_enum(WEEKDAYDICT.get(today))    
                self.run_time.run_time_2 = next_time
            else:
                # 如果当前时间在两个配置时间之间，则默认把工作日设置第一天，周末设为第二天
                if today <= 4:  # 工作日
                    self.run_time.day_1 = self.get_weekday_enum(WEEKDAYDICT.get(today))
                    self.run_time.run_time_1 = next_time
                else:  # 周末
                    self.run_time.day_2 = self.get_weekday_enum(WEEKDAYDICT.get(today))       
                    self.run_time.run_time_2 = next_time
            logger.info(f"Set next run time: {self.run_time}")
            
            self.config.save()
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error(f"Error setting banquet config: {e}")
            raise TaskEnd


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.run()

