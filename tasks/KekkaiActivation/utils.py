# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey

import re
import unicodedata

from tasks.KekkaiUtilize.utils import CardClass
from module.atom.image_grid import ImageGrid


def parse_rule(rule: str) -> list[CardClass]:
    """
    反正不管用的是第一个
    :param rule:
    :return:
    """
    values = ['太鼓6', '太鼓5', '太鼓4', '太鼓3', '斗鱼6', '斗鱼5', '斗鱼4', '斗鱼3', '太阴6', '太阴5', '太阴4', '太阴3',
              '太阴2', '太阴1']
    match = {
        '太鼓6': CardClass.TAIKO6,
        '太鼓5': CardClass.TAIKO5,
        '太鼓4': CardClass.TAIKO4,
        '太鼓3': CardClass.TAIKO3,
        '斗鱼6': CardClass.FISH6,
        '斗鱼5': CardClass.FISH5,
        '斗鱼4': CardClass.FISH4,
        '斗鱼3': CardClass.FISH3,
        '太阴6': CardClass.MOON6,
        '太阴5': CardClass.MOON5,
        '太阴4': CardClass.MOON4,
        '太阴3': CardClass.MOON3,
        '太阴2': CardClass.MOON2,
        '太阴1': CardClass.MOON1,
    }
    rule = rule.replace(' ', '').replace('\n', '')
    # 正则表达式 分离 ">"
    rule = re.split(r'>', rule)
    rule = [item for item in rule if item in values]
    result = [match[item] for item in rule]
    return result

# def parse_targets(cards: list[CardClass]) -> ImageGrid:
#     """
#     从卡片列表中解析出目标
#     :param cards:
#     :return:
#     """
#     pass

# print(parse_rule("太鼓5 > 斗鱼5 > 太鼓4 > 斗鱼4 > 太鼓3 > 斗鱼3"))


def parse_hourly_rate(text: str, resource: str) -> int | None:
    """完整核对每小时收益；仅对明确超出合法上限的 `/`→`7`/`1`/`I`/`L` OCR 误识做受控修复。"""
    text = re.sub(r'\s+', '', unicodedata.normalize('NFKC', text)).upper()
    match = re.fullmatch(re.escape(resource) + r'\+([1-9][0-9]*)/H', text)
    if match:
        return int(match.group(1))
    # 实机偶发将 `/` 误识为 `7`/`1`/`I`/`L`/`|`（如 勾玉+7/h -> 勾玉+77h）；
    # 仅在合法单小时产出范围内还原（太鼓 5-9/h、斗鱼 10-25/h），避免猜测其他格式。
    if resource == '勾玉':
        m_jade = re.fullmatch(r'勾玉\+([5-9])[71IL|]H', text)
        if m_jade:
            return int(m_jade.group(1))
    elif resource == '体力':
        m_ap = re.fullmatch(r'体力\+(1[0-9]|2[0-5])[71IL|]H', text)
        if m_ap:
            return int(m_ap.group(1))
    return None
