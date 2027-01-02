# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from enum import Enum
from pydantic import BaseModel, Field
from tasks.Component.config_base import ConfigBase, TimeDelta
from tasks.Component.config_scheduler import Scheduler
from tasks.Utils.config_enum import ShikigamiClass


class CardType(str, Enum):
    TAIKO = '太鼓'
    FISH = '斗鱼'
    TAIKO_THEN_FISH = 'taiko_then_fish'
    FISH_THEN_TAIKO = 'fish_then_taiko'


class CardStarRule(str, Enum):
    STAR_6_ONLY = '6_only'
    STAR_6_THEN_5 = '6_then_5'
    STAR_5_THEN_6 = '5_then_6'
    STAR_5_ONLY = '5_only'


class CardOrder(str, Enum):
    HIGHEST = 'highest'
    LOWEST = 'lowest'


class ActivationScheduler(Scheduler):
    priority: int = Field(default=2, description='priority_help')
    success_interval: TimeDelta = Field(default=TimeDelta(days=1), description='success_interval_help')
    failure_interval: TimeDelta = Field(default=TimeDelta(hours=10), description='failure_interval_help')


class ActivationConfig(BaseModel):
    card_type: CardType = Field(default=CardType.TAIKO, description='card_rule_help')
    taiko_star_rule: CardStarRule = Field(default=CardStarRule.STAR_6_THEN_5, description='taiko_star_rule_help')
    taiko_order: CardOrder = Field(default=CardOrder.LOWEST, description='taiko_order_help')
    fish_star_rule: CardStarRule = Field(default=CardStarRule.STAR_6_ONLY, description='fish_star_rule_help')
    fish_order: CardOrder = Field(default=CardOrder.HIGHEST, description='fish_order_help')
    exchange_before: bool = Field(default=True, description='exchange_before_help')
    exchange_max: bool = Field(default=True, description='exchange_max_help')
    shikigami_class: ShikigamiClass = Field(default=ShikigamiClass.N, description='shikigami_class_help')
    protect_star_threshold: int = Field(default=5, description='protect_star_threshold_help')
    protect_moon_high_star: bool = Field(default=False, description='protect_moon_high_star_help')
    low_stock_threshold: int = Field(default=2, description='low_stock_threshold_help')
    synthesis_preference: str = Field(default='taiko', description='synthesis_preference_help')


class KekkaiActivation(ConfigBase):
    scheduler: ActivationScheduler = Field(default_factory=ActivationScheduler)
    activation_config: ActivationConfig = Field(default_factory=ActivationConfig)
