# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from functools import lru_cache
from pathlib import Path
from module.atom.ocr import RuleOcr
from module.atom.image import RuleImage
from module.base.timer import Timer
from module.logger import logger

from tasks.base_task import BaseTask
from tasks.Utils.config_enum import ShikigamiClass
from tasks.Component.ReplaceShikigami.assets import ReplaceShikigamiAssets
import time
from module.exception import GameStuckError


@lru_cache(maxsize=1)
def _growth_in_use_badge():
    import cv2
    badge = cv2.imread(str(Path(__file__).parent / 'rs/growth-roster-in-use.png'))
    if badge is None:
        raise GameStuckError('缺少育成中标记图片')
    return cv2.cvtColor(badge, cv2.COLOR_BGR2RGB)


class ReplaceShikigami(BaseTask, ReplaceShikigamiAssets):


    def in_shikigami_growth(self, screenshot=False) -> bool:
        # 判定是否在式神育成界面
        # 判定的依据是是否出现了 式神录 这个图片
        if screenshot:
            self.screenshot()
        return self.appear(self.I_RS_RECORDS_SHIKI)

    filter_all = RuleImage(roi_front=(36,634,56,32), roi_back=(23,620,82,59), threshold=.90,
                           method="Template matching",
                           file="./tasks/Component/ReplaceShikigami/rs/filter_all.png")

    def rarity_button_visible(self):
        return self.appear(self.filter_all) or any(
            self.appear(getattr(self, f'I_RS_{item.value}_SELECTED')) for item in ShikigamiClass
        )

    def rarity_menu_open(self):
        # 已选稀有度和扇形选项共用字样；同时看到 R 和 SR 才认定菜单展开。
        return self.appear(self.I_RS_R) and self.appear(self.I_RS_SR)

    def switch_shikigami_class(self, shikigami_class: ShikigamiClass = ShikigamiClass.N, *, can_select=None):
        selected = getattr(self, f'I_RS_{shikigami_class.value}_SELECTED')
        target = getattr(self, f'I_RS_{shikigami_class.value}')
        deadline = time.monotonic() + 75
        next_toggle = next_select = 0
        toggles = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if can_select is not None and not can_select():
                return False
            menu_open = self.rarity_menu_open() if can_select is not None else None
            if self.appear(selected) and not menu_open:
                logger.info('已选择式神稀有度：%s', shikigami_class.value)
                return True
            now = time.monotonic()
            if menu_open is not False and self.appear(target):
                if now >= next_select and self.wait_until_pos_stable(target, stable_time=.7, timeout=12):
                    # 等待稳定会重新取帧；点击前再次确认仍是可操作的好友育成页。
                    if can_select is not None and not (can_select() and self.rarity_menu_open()):
                        return False
                    self.click(target)
                    next_toggle = next_select = time.monotonic() + 12
                continue
            if menu_open or now < next_toggle:
                continue
            if can_select is not None and toggles >= 2:
                raise GameStuckError('筛选按钮已点两次，仍未出现可核实的稀有度选项')
            self.click(self.C_SHIKIGAMI_SWITCH_1)
            toggles += 1
            next_toggle = time.monotonic() + 12
        raise GameStuckError('未确认所选式神稀有度')


    def unset_shikigami_max_lv(self):
        """
        要求在式神育成的界面
        拉下满级的式神，留空位置
        :return:
        """
        attempts = {}
        next_click = {}
        end = time.monotonic() + 100
        while time.monotonic() < end:
            self.screenshot()
            if not self.appear(self.I_RS_LEVEL_MAX):
                # 等动画稳定后再确认一次，避免漏掉还未加载的格子。
                time.sleep(1)
                self.screenshot()
                if not self.appear(self.I_RS_LEVEL_MAX):
                    logger.info('已确认育成栏没有待卸下的满级式神')
                    return
            x,y,w,h = self.I_RS_LEVEL_MAX.roi_front
            marker_x = x+w//2
            slot = round((marker_x-69)/214)
            if not 0 <= slot < 6 or abs(marker_x-(69+214*slot)) > 22:
                raise GameStuckError('满级标记不在六个育成位内，已停止操作')
            if time.monotonic() < next_click.get(slot,0):
                continue
            if attempts.get(slot,0) >= 3:
                raise GameStuckError(f'第 {slot+1} 个满级育成位未能卸下，请查看游戏画面')
            # 各格独立计数，每次只点已识别的满级卡片，下次点击前重新读图。
            self.device.click(x=marker_x+38, y=y+h//2+50, control_name=f'卸下第{slot+1}位满级式神')
            attempts[slot] = attempts.get(slot,0) + 1
            next_click[slot] = time.monotonic() + 6
        raise GameStuckError('等待满级育成位卸下超时')

    def set_shikigami(self, shikigami_order=7):
        """按指定稀有度补育成空位。以空位减少为准，无合适候选时保留空位。"""
        import cv2
        badge = _growth_in_use_badge()
        confirm_small = getattr(self, 'I_U_CONFIRM_SMALL', None)
        order = list(range(shikigami_order,0,-1)) + list(range(7,shikigami_order,-1))
        attempted = set()
        last_empty = None
        deadline = time.monotonic()+120
        while time.monotonic()<deadline:
            self.screenshot()
            empty = self.empty_growth_slots()
            if not empty:
                time.sleep(1)
                self.screenshot()
                if not self.empty_growth_slots() and self.appear(self.I_RS_RECORDS_SHIKI):
                    logger.info('已确认六个育成位全部放入式神')
                    return
                continue
            if empty != last_empty:
                attempted.clear()
                last_empty = empty
            img = self.device.image
            img_h, img_w = (img.shape[:2] if img is not None and getattr(img, 'shape', None) is not None else (0, 0))
            for slot in order:
                if slot in attempted:
                    continue
                target = getattr(self, f'C_SHIKIGAMI_LEFT_{slot}')
                x,y,w,h = target.roi_front
                center = x + w//2
                y1, y2 = max(0, 571), min(img_h, 648)
                x1, x2 = max(0, center + 1), min(img_w, center + 66)
                zone = img[y1:y2, x1:x2] if (y2 > y1 and x2 > x1) else None
                if (zone is not None and zone.shape[0] >= badge.shape[0] and zone.shape[1] >= badge.shape[1]
                        and cv2.matchTemplate(zone, badge, cv2.TM_CCOEFF_NORMED).max() > .78):
                    continue
                attempted.add(slot)
                self.device.click(x=center,y=y+h//2,control_name=f'育成候选第{slot}位')
                # 游戏有重新排序和确认动画。在看见空位变化前，不连续点击同一个候选。
                wait = time.monotonic()+6
                while time.monotonic()<wait:
                    self.screenshot()
                    if confirm_small is not None and self.appear_then_click(confirm_small, interval=2):
                        continue
                    if self.empty_growth_slots()!=empty:
                        break
                break
            else:
                logger.info(f'当前候选没有可补入的式神，保留 {len(empty)} 个空位')
                return
        raise GameStuckError('育成位置未稳定，请核对式神育成页')

    def empty_growth_slots(self):
        return tuple(i for i in range(1,7) if self.appear(getattr(self,f'I_DETECT_EMPTY_{i}')))

    def detect_no_shikigami(self) -> bool:
        self.screenshot()
        return bool(self.empty_growth_slots())

