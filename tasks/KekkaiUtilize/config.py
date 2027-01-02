# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from pydantic import BaseModel, Field
from enum import Enum
from datetime import datetime, time, timedelta

from tasks.Component.config_scheduler import Scheduler
from tasks.Component.config_base import ConfigBase, TimeDelta
from tasks.Utils.config_enum import ShikigamiClass

class SelectFriendList(str, Enum):
    SAME_SERVER = 'same_server'
    DIFFERENT_SERVER = 'different_server'
    SAME_THEN_CROSS = 'same_then_cross'  # 先同区，无可用卡再尝试跨区

class UtilizeRule(str, Enum):
    DEFAULT = 'default'          # 高收益优先（同档优先斗鱼）
    TAIKO_FIRST = 'taiko_first'  # 高收益优先（同档优先太鼓）
    TAIKO = 'kaiko'              # 仅限太鼓（5~6★）
    FISH = 'fish'                # 仅限斗鱼（5~6★）
    # AUTO = 'auto'  # 自动 兼容代码罢了



class UtilizeScheduler(Scheduler):
    priority: int = Field(default=2, description='priority_help')
    success_interval: TimeDelta = Field(default=TimeDelta(hours=6), description='success_interval_help')
    failure_interval: TimeDelta = Field(default=TimeDelta(hours=6), description='failure_interval_help')

class UtilizeConfig(BaseModel):
    utilize_rule: UtilizeRule = Field(default=UtilizeRule.DEFAULT, description='utilize_rule_help')
    select_friend_list: SelectFriendList = Field(default=SelectFriendList.SAME_SERVER, description='select_friend_list_help')
    shikigami_class: ShikigamiClass = Field(default=ShikigamiClass.N, description='shikigami_class_help')
    shikigami_order: int = Field(default=4, description='shikigami_order_help')
    min_run_interval: TimeDelta = Field(default=timedelta(0), description='min_run_interval_help')
    harvest_guild_max_times: int = Field(default=3, description='收取寮资金或体力失败的最大尝试次数')
    utilize_enable: bool = Field(default=True, description='是否蹭卡，小号可以选择不蹭卡')
    gift_room_daily_free: bool = Field(default=True, description='gift_room_daily_free_help')
    daily_mail_claim: bool = Field(default=True, description='daily_mail_claim_help')
    guild_ap_enable: bool = Field(default=True, description='guild_ap_enable_help')
    guild_assets_enable: bool = Field(default=True, description='guild_assets_enable_help')
    box_ap_enable: bool = Field(default=True, description='box_ap_enable_help')
    box_exp_enable: bool = Field(default=True, description='box_exp_enable_help')
    box_exp_waste: bool = Field(default=True, description='box_exp_waste_help')
    role_priority: int = Field(default=10, description='role_priority_help')
    reserve_top_for_priority: bool = Field(default=False, description='reserve_top_for_priority_help')
    reserve_window_minutes: int = Field(default=30, description='reserve_window_minutes_help')


class KekkaiUtilize(ConfigBase):
    scheduler: UtilizeScheduler = Field(default_factory=UtilizeScheduler)
    utilize_config: UtilizeConfig = Field(default_factory=UtilizeConfig)
