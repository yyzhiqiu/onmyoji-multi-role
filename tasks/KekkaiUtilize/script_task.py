# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import importlib.util
from pathlib import Path
import re
import sys
import time
from cached_property import cached_property
from datetime import timedelta, datetime, timezone

from module.base.timer import Timer
from module.atom.image import RuleImage
from module.atom.image_grid import ImageGrid
from module.logger import logger
from module.exception import FosterPreflightUnclear, GamePageUnknownError, GameStuckError, GameTooManyClickError, TaskEnd

try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)

try:
    from module.role_clock import now_naive_shanghai
except ImportError:
    _rc_spec = importlib.util.spec_from_file_location(
        '_kekkai_utilize_role_clock',
        Path(__file__).resolve().parents[2] / 'module' / 'role_clock.py',
    )
    _rc_mod = importlib.util.module_from_spec(_rc_spec)
    sys.modules[_rc_spec.name] = _rc_mod
    _rc_spec.loader.exec_module(_rc_mod)
    now_naive_shanghai = _rc_mod.now_naive_shanghai

try:
    from module.ocr.vision_ocr import box_bounds, clamp_roi, prepare_bgr_crop
except ImportError:
    _vo_spec = importlib.util.spec_from_file_location(
        '_kekkai_utilize_vision_ocr',
        Path(__file__).resolve().parents[2] / 'module' / 'ocr' / 'vision_ocr.py',
    )
    _vo_mod = importlib.util.module_from_spec(_vo_spec)
    sys.modules[_vo_spec.name] = _vo_mod
    _vo_spec.loader.exec_module(_vo_mod)
    box_bounds = _vo_mod.box_bounds
    clamp_roi = _vo_mod.clamp_roi
    prepare_bgr_crop = _vo_mod.prepare_bgr_crop

try:
    from tasks.KekkaiUtilize.rules import (
        MAX_RESOURCE_INDEX,
        RESOURCE_PRESETS,
        choose_foster_candidate as _choose_foster_candidate,
        decide_optimal_resource,
        dedupe_card_rows,
        is_ignored_card_text,
        is_taiko_first_rule,
        order_targets as _order_targets_list,
        parse_card_num_text,
        should_early_stop,
        should_inspect_card_template,
    )
except ImportError:
    _ru_spec = importlib.util.spec_from_file_location(
        '_kekkai_utilize_rules_fallback',
        Path(__file__).resolve().parent / 'rules.py',
    )
    _ru_mod = importlib.util.module_from_spec(_ru_spec)
    sys.modules[_ru_spec.name] = _ru_mod
    _ru_spec.loader.exec_module(_ru_mod)
    MAX_RESOURCE_INDEX = _ru_mod.MAX_RESOURCE_INDEX
    RESOURCE_PRESETS = _ru_mod.RESOURCE_PRESETS
    _choose_foster_candidate = _ru_mod.choose_foster_candidate
    decide_optimal_resource = _ru_mod.decide_optimal_resource
    dedupe_card_rows = _ru_mod.dedupe_card_rows
    is_ignored_card_text = _ru_mod.is_ignored_card_text
    is_taiko_first_rule = _ru_mod.is_taiko_first_rule
    _order_targets_list = _ru_mod.order_targets
    parse_card_num_text = _ru_mod.parse_card_num_text
    should_early_stop = _ru_mod.should_early_stop
    should_inspect_card_template = _ru_mod.should_inspect_card_template

try:
    from tasks.KekkaiUtilize.cross_role import (
        UtilizePolicy as _UtilizePolicy,
        build_utilize_yield_record as _build_utilize_yield_record,
        rank_cross_role_candidates as _rank_cross_role_candidates,
    )
except ImportError:
    _cr_spec = importlib.util.spec_from_file_location(
        '_kekkai_utilize_cross_role_fallback',
        Path(__file__).resolve().parent / 'cross_role.py',
    )
    _cr_mod = importlib.util.module_from_spec(_cr_spec)
    sys.modules[_cr_spec.name] = _cr_mod
    _cr_spec.loader.exec_module(_cr_mod)
    _UtilizePolicy = _cr_mod.UtilizePolicy
    _build_utilize_yield_record = _cr_mod.build_utilize_yield_record
    _rank_cross_role_candidates = _cr_mod.rank_cross_role_candidates

from tasks.GameUi.game_ui import GameUi
from tasks.Utils.config_enum import ShikigamiClass
from tasks.KekkaiUtilize.assets import KekkaiUtilizeAssets
from tasks.KekkaiUtilize.config import UtilizeRule, SelectFriendList
from tasks.KekkaiUtilize.utils import CardClass, target_to_card_class
from tasks.Component.ReplaceShikigami.replace_shikigami import ReplaceShikigami
from tasks.GameUi.default_pages import friend_foster_list
from tasks.GameUi.page import page_main, page_guild, page_own_growth, page_own_realm, page_friend_realm, page_friend_growth
from module.base.utils import point2str
import random

""" 结界蹭卡 """

FOSTER_FALLBACK_NAMES = ('N', 'MATERIAL', 'R', 'SR', 'SSR', 'SP')


# 庭院小纸人每日签到（每日一签）模板，图片在 tasks/KekkaiUtilize/daily_checkin/。
# 实测流程（2026-11-24，角色“角色戊”庭院）：庭院小纸人头顶发光图标
# → 点图标打开“庭院事务”面板（日常页，偶有惠比寿引导气泡“点击任意位置继续”）
# → 列表里“每日一签”行点右边“完成” → 弹出今日运签面板即已领取（无单独领取按钮，
# 解签只是看签文、补签是补领错过的，都不用点）→ 点运签面板右上角 X 关闭
# → 回到庭院事务列表，“每日一签”行消失 → 关面板回庭院，发光图标消失。
# 阈值按实测帧标定（CCOEFF）：发光图标未签到 1.0、已签到 0.84，取 0.9；
# “每日一签”行在场 1.0、领取后 0.59，取 0.8；其余取 0.8。
# 教训（2026-11-25 00:02）：签到已刷新但发光图标不亮，只认图标会漏领，
# 所以“有没有签到”以庭院事务日常页里“每日一签”行在不在为准；面板可能默认
# 停在“特殊”页签，打开后要显式点“日常”再找行。事务按钮（不带光环）模板
# 按 2026-11-25 00:10 无光环帧裁切，无光环帧 1.0、面板内 0.40，取 0.8。
# 教训（2026-11-25 01:21/03:38/04:41）：62×62 裁切里大半是庭院背景，到别的
# 角色庭院背景一变就认不出（实测换背景后普通匹配只有 0.49–0.62），面板打不开，
# 三个角色漏签。改用掩码匹配（dc_affairs_btn_mask.png，只留徽章圆盘内的卷轴
# 与边框、背景不参与），换背景后仍 1.0；掩码文件与模板同目录、只部署在服务器。
# 改版（2026-11-25 用户确认）：庭院事务日常页右下角有圆形“一键完成”按钮，
# 点它会把面板里可完成的行一起做了（每日首抽免费、宠物喂养、每日一签），不用再
# 逐行找签到行。流程改为先点一键完成，再看运签面板、确认签到行消失；一键完成找
# 不到、或点完签到行还在，才回退到旧的逐行点“每日一签”完成按钮。定位用 OCR：
# 按钮文字是上下两行的“一键/完成”，“完成”模板在它身上匹配不到（probe_onekey.py
# 实测：行按钮 0.98–1.0，一键完成处无匹配）。注意：一键完成会同时执行宠物喂养
# （消耗 2000 金币 + 60 寿司），是用户定好的行为。
DC_ICON = RuleImage(roi_front=(799, 410, 58, 56), roi_back=(0, 0, 1280, 720), threshold=0.9, method="Template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_icon.png")
DC_AFFAIRS_BTN = RuleImage(roi_front=(798, 397, 62, 62), roi_back=(0, 0, 1280, 720), threshold=0.8, method="Masked template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_affairs_btn.png")
DC_AFFAIRS_TITLE = RuleImage(roi_front=(375, 65, 214, 74), roi_back=(0, 0, 1280, 720), threshold=0.8, method="Template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_affairs_title.png")
DC_SIGN_ROW = RuleImage(roi_front=(455, 545, 214, 74), roi_back=(200, 100, 900, 620), threshold=0.8, method="Template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_sign_row.png")
DC_COMPLETE_BTN = RuleImage(roi_front=(1033, 545, 90, 66), roi_back=(900, 100, 380, 620), threshold=0.8, method="Template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_complete_btn.png")
DC_FORTUNE_CLOSE = RuleImage(roi_front=(872, 110, 60, 64), roi_back=(0, 0, 1280, 720), threshold=0.8, method="Template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_fortune_close.png")
DC_AFFAIRS_BACK = RuleImage(roi_front=(37, 43, 70, 70), roi_back=(0, 0, 1280, 720), threshold=0.8, method="Template matching", file="./tasks/KekkaiUtilize/daily_checkin/dc_affairs_back.png")


class ScriptTask(GameUi, ReplaceShikigami, KekkaiUtilizeAssets):
    last_best_index = 99
    utilize_add_count = 0
    ap_max_num = 0
    jade_max_num = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.excluded_friends = set()

    def run(self):
        self._register_unknown_closers()
        self._checkin_note = self.maybe_daily_checkin()
        con = self.config.kekkai_utilize.utilize_config
        if getattr(con, 'daily_mail_claim', True):
            mail_note = self.maybe_daily_mail_claim()
            if mail_note:
                self._checkin_note = (
                    f'{self._checkin_note}；{mail_note}' if self._checkin_note else mail_note
                )
        if getattr(con, 'gift_room_daily_free', False):
            gift_note = self.maybe_daily_gift_room_free()
            if gift_note:
                self._checkin_note = (
                    f'{self._checkin_note}；{gift_note}' if self._checkin_note else gift_note
                )
        self.goto_page(page_guild)

        # 进入寮结界
        self.goto_realm()
        # 育成界面去蹭卡
        if con.utilize_enable and not self.check_utilize_add():
            self.back_guild()
            self.goto_page(page_main)
            self._append_checkin_note()
            raise TaskEnd('本轮无合适结界卡，已安排复查')

        # 查看育成满级
        self.check_max_lv(con.shikigami_class)
        # 检查蹭卡收获
        self.check_utilize_harvest()
        # 收体力盒子或者是经验盒子
        self.check_box_ap_or_exp(con.box_ap_enable, con.box_exp_enable, con.box_exp_waste)

        # 先从自己的结界返回寮大厅，再让公共导航处理庭院。
        self.back_guild()
        self.recive_guild_ap_or_assets(con.harvest_guild_max_times)
        if not con.utilize_enable:
            self.set_next_run(task='KekkaiUtilize', finish=True, success=True)
        self._append_checkin_note()
        raise TaskEnd

    def _append_checkin_note(self):
        note = getattr(self, '_checkin_note', None)
        if not note:
            return
        if getattr(self, 'result_message', None):
            if note not in self.result_message:
                self.result_message += f'；{note}'
        else:
            self.result_message = note

    def maybe_daily_checkin(self):
        """庭院小纸人每日签到：跑寄养前先看庭院，有发光图标就领签到，没有就跳过。

        任何一步失败只记日志，不影响寄养。返回签到结果说明（供 result_message 追加），
        未领到或已签到返回 None。
        """
        try:
            return self._daily_checkin()
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日签到未完成，继续寄养：{exc}')
            return None

    def _wait_appear(self, target, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.screenshot()
            if self.appear(target):
                return True
            time.sleep(0.5)
        return False

    def _dismiss_affairs_guide(self):
        """庭院事务打开后偶有惠比寿引导气泡（“点击任意位置继续”），有就点任意处关掉。"""
        try:
            from module.ocr.models import get_ocr_model
            self.screenshot()
            bgr = prepare_bgr_crop(self.device.image, color='rgb')
            if bgr is None:
                return
            words = get_ocr_model().detect_and_ocr(bgr)
            if any('点击任意位置继续' in v.ocr_text for v in words):
                self.device.click(x=640, y=480, control_name='关闭庭院事务引导')
                time.sleep(1)
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日签到：引导气泡检查失败，继续：{exc}')

    def _match_complete_button(self, row_y):
        """在庭院事务列表里找所有“完成”按钮，取与目标行纵坐标最接近的一个。

        列表每行各一个完成按钮（x≈1033），右下角还有“一键完成”（x≈1178），
        后者不在行按钮的横坐标范围内，予以排除。
        """
        import cv2
        rule = DC_COMPLETE_BTN
        x, y, w, h = rule.roi_back
        source = self.device.image[y:y + h, x:x + w]
        mat = rule.image
        if mat is None or source is None or source.size == 0:
            return None
        res = cv2.matchTemplate(source, mat, cv2.TM_CCOEFF_NORMED)
        best = None
        work = res.copy()
        for _ in range(6):
            _, high, _, pos = cv2.minMaxLoc(work)
            if high <= rule.threshold:
                break
            cx = x + pos[0] + mat.shape[1] // 2
            cy = y + pos[1] + mat.shape[0] // 2
            if 950 <= cx <= 1120 and (best is None or abs(cy - row_y) < abs(best[1] - row_y)):
                best = (cx, cy)
            work[max(0, pos[1] - 40):pos[1] + mat.shape[0] + 40,
                 max(0, pos[0] - 40):pos[0] + mat.shape[1] + 40] = -1.0
        return best

    def _find_max_level_extract_cancel(self):
        """识别“您在结界中放置的式神已满级，请确认是否提取？”弹窗，返回「取消」按钮中心。"""
        bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
        if bgr is None:
            return None
        try:
            from module.ocr.models import get_ocr_model
            words = get_ocr_model().detect_and_ocr(bgr)
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日签到：满级提取确认弹窗 OCR 检查失败：{exc}')
            return None
        kept = [w for w in words if getattr(w, 'score', 0) >= 0.72]
        joined = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        if not (
            ('式神已满' in joined and '提取' in joined)
            or ('结界' in joined and '满级' in joined and '提取' in joined)
            or '请确认是否提取' in joined
        ):
            return None
        for w in kept:
            if w.ocr_text.replace(' ', '') == '取消':
                bounds = box_bounds(getattr(w, 'box', None))
                if bounds is None:
                    continue
                _, _, _, _, cx, cy = bounds
                if 350 <= cy <= 500:
                    return int(cx), int(cy)
        return None

    def _dismiss_max_level_extract_prompt(self):
        """一键完成后偶现结界满级式神提取确认框，自动点「取消」不中断后续日常与运签。"""
        dismissed = False
        for attempt in range(2):
            self.screenshot()
            point = self._find_max_level_extract_cancel()
            if point is None:
                return dismissed
            logger.info(f'每日签到：检测到结界满级式神提取确认弹窗，第 {attempt + 1} 次点击「取消」')
            self.device.click(x=point[0], y=point[1], control_name='取消提取结界满级式神')
            dismissed = True
            time.sleep(2)
        self.screenshot()
        if self._find_max_level_extract_cancel() is not None:
            logger.warning('每日签到：结界满级式神提取确认弹窗点击取消 2 次后仍在')
        return dismissed

    def _find_modal_cancel_point(self, kept=None):
        """仅依据 OCR 明确识别的「取消/否」按钮定位顶层确认弹窗，避免 I_UI_CANCEL 模板误匹配万华牌纹理。"""
        if kept is None:
            bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
            if bgr is None:
                return None
            try:
                from module.ocr.models import get_ocr_model
                words = get_ocr_model().detect_and_ocr(bgr)
                kept = [w for w in words if getattr(w, 'score', 0) >= 0.72]
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception:
                return None
        for w in kept:
            if w.ocr_text.replace(' ', '') in ('取消', '否'):
                bounds = box_bounds(getattr(w, 'box', None))
                if bounds is None:
                    continue
                _, _, _, _, cx, cy = bounds
                if 340 <= cy <= 550 and cx < 640:
                    return int(cx), int(cy)
        return None

    def _detect_expansion_or_wanhua(self):
        """单次 OCR 识别「扩展包下载」弹窗、「获得万华牌」顶层确认框（均优先点取消）或结算页（点右上角 X）。"""
        bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
        if bgr is None:
            return None
        try:
            from module.ocr.models import get_ocr_model
            words = get_ocr_model().detect_and_ocr(bgr)
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日签到：扩展包/万华牌弹窗 OCR 检查失败：{exc}')
            return None
        kept = [w for w in words if getattr(w, 'score', 0) >= 0.72]
        joined = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        self._last_wanhua_ocr_snippet = joined[:80]
        if (
            '扩展包下载' in joined
            or ('万华卡集' in joined and '是否下载' in joined)
            or ('支持后台下载' in joined and '是否下载' in joined)
        ):
            return ('expansion', self._find_modal_cancel_point(kept) or (485, 468))
        if (
            '获得万华牌' in joined
            or ('万华牌数量' in joined and '前往查看' in joined)
            or '自动开启随机万华牌' in joined
        ):
            cancel_pt = self._find_modal_cancel_point(kept)
            if cancel_pt is not None:
                return ('wanhua_modal', cancel_pt)
            return ('wanhua', (1186, 62))
        return None

    def _close_wanhua_or_expansion_unknown_page(self) -> bool:
        """注册到 navigator.local_unknown_closers：未知页恢复时优先取消万华牌/扩展包弹窗，防止误点 I_UI_CONFIRM。"""
        hit = self._detect_expansion_or_wanhua()
        if hit is None:
            self._nav_wanhua_modal_hits = 0
            return False
        kind, point = hit
        if kind == 'expansion':
            self._nav_wanhua_modal_hits = 0
            logger.info('未知页恢复：检测到扩展包下载弹窗，点击「取消」')
            self.device.click(x=point[0], y=point[1], control_name='取消扩展包下载')
        elif kind == 'wanhua_modal' and getattr(self, '_nav_wanhua_modal_hits', 0) < 2:
            self._nav_wanhua_modal_hits = getattr(self, '_nav_wanhua_modal_hits', 0) + 1
            logger.info('未知页恢复：检测到万华牌顶层确认弹窗，点击「取消」')
            self.device.click(x=point[0], y=point[1], control_name='取消万华牌弹窗')
        else:
            seq = getattr(self, '_nav_wanhua_idx', 0)
            taps = (
                ((1186, 62), '关闭获得万华牌'),
                ((80, 360), '关闭获得万华牌（点空白处）'),
                ((640, 360), '关闭获得万华牌（点卡牌）'),
            )
            tap_pt, ctrl = taps[seq % len(taps)]
            self._nav_wanhua_idx = seq + 1
            logger.info(f'未知页恢复：检测到获得万华牌页面，尝试 {ctrl}')
            self.device.click(x=tap_pt[0], y=tap_pt[1], control_name=ctrl)
        return True

    def _register_unknown_closers(self):
        nav = getattr(self, 'navigator', None)
        closers = getattr(nav, 'local_unknown_closers', None)
        if isinstance(closers, list) and self._close_wanhua_or_expansion_unknown_page not in closers:
            closers.insert(0, self._close_wanhua_or_expansion_unknown_page)

    def _dismiss_expansion_download_prompt(self):
        """处理一键完成领到万华牌后弹出的顶层确认框、「扩展包下载」与「获得万华牌」页面。
        若获得万华牌上方叠有标准 [取消][确定] 弹窗，最多点 2 次「取消」，若仍停留则立刻升级按 X -> 空白处 -> 卡牌关闭。"""
        dismissed = False
        wanhua_taps = (
            ((1186, 62), '关闭获得万华牌'),
            ((80, 360), '关闭获得万华牌（点空白处）'),
            ((640, 360), '关闭获得万华牌（点卡牌）'),
            ((1186, 62), '关闭获得万华牌'),
        )
        wanhua_idx = 0
        wanhua_modal_hits = 0
        for attempt in range(6):
            self.screenshot()
            hit = self._detect_expansion_or_wanhua()
            if hit is None:
                return dismissed
            kind, point = hit
            if kind == 'expansion':
                logger.info(f'每日签到：检测到扩展包下载弹窗，第 {attempt + 1} 次点击「取消」')
                self.device.click(x=point[0], y=point[1], control_name='取消扩展包下载')
            elif kind == 'wanhua_modal' and wanhua_modal_hits < 2:
                wanhua_modal_hits += 1
                logger.info(f'每日签到：检测到万华牌顶层确认弹窗，第 {wanhua_modal_hits} 次点击「取消」')
                self.device.click(x=point[0], y=point[1], control_name='取消万华牌弹窗')
            else:
                if wanhua_idx >= len(wanhua_taps):
                    break
                tap_pt, ctrl = wanhua_taps[wanhua_idx]
                wanhua_idx += 1
                if kind == 'wanhua_modal':
                    logger.info(f'每日签到：万华牌取消点击 2 次后仍在，升级为 {ctrl}')
                else:
                    logger.info(f'每日签到：检测到获得万华牌页面，第 {wanhua_idx} 次尝试（{ctrl}）')
                self.device.click(x=tap_pt[0], y=tap_pt[1], control_name=ctrl)
            dismissed = True
            # 软渲染环境下关闭顶层确认框约需 2.5s；仅等 1.5s 会截到未关完的旧帧，
            # 识别完再补点同一坐标会点到底层「获得万华牌」页面重新触发弹窗，故等足 3.5s。
            time.sleep(3.5)
        self.screenshot()
        remaining = self._detect_expansion_or_wanhua()
        if remaining is not None:
            snippet = getattr(self, '_last_wanhua_ocr_snippet', '')
            logger.warning(f'每日签到：扩展包下载/获得万华牌弹窗多次关闭后仍在（{remaining[0]}，OCR={snippet!r}）')
        return dismissed

    def _fortune_blank_close_text(self):
        """当前帧里有没有“点击空白处关闭”版运签面板：OCR 认“点击空白处关闭”
        或“解签”。X 按钮模板认不出的那版面板就靠这个认。"""
        try:
            from module.ocr.models import get_ocr_model
            bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
            if bgr is None:
                return False
            words = get_ocr_model().detect_and_ocr(bgr)
            joined = ''.join(w.ocr_text.replace(' ', '') for w in words if getattr(w, 'score', 0) >= 0.72)
            return '点击空白处关闭' in joined or '解签' in joined
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            return False

    def _close_fortune_by_blank_area(self):
        """点面板外空白处关掉“点击空白处关闭”版运签面板，最多 3 次。
        点击点 (80, 360)：画面最左侧中部，远离居中的运签面板，不会误点
        面板里的“解签”。关掉后复查是否回到庭院事务。"""
        for _ in range(3):
            self.device.click(x=80, y=360, control_name='关闭运签面板（点空白处）')
            time.sleep(1.5)
            self.screenshot()
            if not self._fortune_blank_close_text() and not self.appear(DC_FORTUNE_CLOSE):
                return self._wait_appear(DC_AFFAIRS_TITLE, timeout=5)
        logger.warning('每日签到：运签面板点空白处 3 次仍在')
        return False

    def _close_fortune_slip(self, timeout=15, _retry_after_popup=True):
        """等运签面板出现并关掉，确认回到庭院事务才算关好。

        两种面板：
        - 旧版：右上角 X 按钮（DC_FORTUNE_CLOSE 模板），点 X 关掉。
        - 新版（2026-11-27 04:01 实测，角色丙寄养签到后弹出）：X 按钮模板
          匹配 -0.097、根本认不出，面板底部写“点击空白处关闭”，用 OCR
          认出后点面板外空白处关掉。
        2026-11-26 08:22 实测：点“一键完成”后运签面板要处理一串奖励才弹出，
        5 秒等不到 X 就跳过关面板，面板留在屏上把寄养导航卡死（Page detect
        miss 循环、最后触发连点保护延后 15 分钟）。所以等久一点、点完要复查：
        X 还在就再点，最多 3 次。面板始终没出现返回 False（调用方继续查行）；
        出现却关不掉也返回 False（调用方不认领）。
        """
        if not self._wait_appear(DC_FORTUNE_CLOSE, timeout=timeout):
            # X 没出现：可能是“点击空白处关闭”版面板，或延迟弹出的满级提取/扩展包下载弹窗。
            if self._fortune_blank_close_text():
                return self._close_fortune_by_blank_area()
            if _retry_after_popup and (
                self._dismiss_max_level_extract_prompt()
                or self._dismiss_expansion_download_prompt()
            ):
                return self._close_fortune_slip(timeout=timeout, _retry_after_popup=False)
            return False
        # 2026-12-25 07:01 实测：「获得万华牌」右上角 X (1186,62) 会误匹配 DC_FORTUNE_CLOSE (1195,55)，
        # 先核对并清理万华牌/扩展包弹窗，避免对着万华牌 X 空点 3 次导致签到不认领。
        if self._detect_expansion_or_wanhua() is not None:
            if self._dismiss_expansion_download_prompt():
                if self._wait_appear(DC_AFFAIRS_TITLE, timeout=5):
                    return True
                if _retry_after_popup:
                    return self._close_fortune_slip(timeout=timeout, _retry_after_popup=False)
                return False
        checked_expansion = False
        for attempt in range(3):
            if attempt == 2:
                # 连续 2 次点 X 仍未退出，兜底点击左侧空白处关闭。
                self.device.click(x=80, y=360, control_name='关闭运签面板（点空白处兜底）')
            else:
                self.appear_then_click(DC_FORTUNE_CLOSE)
            time.sleep(1.5)
            if self._wait_appear(DC_AFFAIRS_TITLE, timeout=5):
                return True
            self.screenshot()
            if not self.appear(DC_FORTUNE_CLOSE):
                return self._wait_appear(DC_AFFAIRS_TITLE, timeout=5)
            # X 仍存在：可能是顶层盖了「扩展包下载」弹窗挡住 X（例如获得万华牌页），本轮最多尝试清理一次。
            if not checked_expansion:
                checked_expansion = True
                if self._dismiss_expansion_download_prompt():
                    if self._wait_appear(DC_AFFAIRS_TITLE, timeout=5):
                        return True
                    self.screenshot()
                    if not self.appear(DC_FORTUNE_CLOSE):
                        return self._wait_appear(DC_AFFAIRS_TITLE, timeout=5)
        logger.warning('每日签到：运签面板关不掉（X 点了 3 次仍在）')
        return False

    def _close_affairs(self):
        """关掉庭院事务面板，回到庭院。关不掉也不报错，由后续导航恢复。"""
        try:
            self._dismiss_max_level_extract_prompt()
            self._dismiss_expansion_download_prompt()
            if self.appear(DC_FORTUNE_CLOSE):
                # 运签面板还开着时返回键没用，先关运签。
                self._close_fortune_slip(timeout=5)
            if self.appear_then_click(DC_AFFAIRS_BACK):
                time.sleep(1)
            self.goto_page(page_main)
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日签到：关闭庭院事务面板失败：{exc}')

    def _open_affairs_panel(self):
        """打开庭院事务面板。发光图标是快捷入口，亮环会闪烁，取 3 帧任一命中
        就点图标打开；没图标不代表已签到（2026-11-25 00:02 实测：签到已刷新
        但图标不亮，只认图标会漏领），改用不带光环的事务按钮模板定位再点。
        两个入口都找不到才返回 False。"""
        for _ in range(3):
            self.screenshot()
            if self.appear(DC_ICON):
                return self.appear_then_click(DC_ICON)
            time.sleep(0.6)
        self.screenshot()
        if self.appear(DC_AFFAIRS_BTN):
            return self.appear_then_click(DC_AFFAIRS_BTN)
        logger.info('每日签到：庭院无发光图标、无事务按钮，打不开庭院事务，跳过')
        return False

    def _click_onekey_complete(self):
        """点庭院事务日常页右下角的圆形“一键完成”按钮，找不到返回 False。

        按钮文字是上下两行的“一键/完成”，OCR 会拆成两个词（实测帧：
        “一键”在 (1164,611)、“完成”在 (1160,659)），取右下区域（x>1120）
        里含“一键”或“完成”的词的中心均值去点；行按钮的“完成”在 x≈1041，
        不会误命中。找不到、或 OCR 异常时返回 False，由调用方回退逐行领取。
        """
        try:
            from module.ocr.models import get_ocr_model
            self.screenshot()
            bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
            if bgr is None:
                return False
            words = get_ocr_model().detect_and_ocr(bgr)
            hits = []
            for v in words:
                if '一键' not in v.ocr_text and '完成' not in v.ocr_text:
                    continue
                bounds = box_bounds(getattr(v, 'box', None))
                if bounds is None:
                    continue
                _, _, _, _, cx, cy = bounds
                if cx > 1120:
                    hits.append((cx, cy))
            if not hits:
                return False
            xs = [p[0] for p in hits]
            ys = [p[1] for p in hits]
            self.device.click(x=int(sum(xs) / len(xs)), y=int(sum(ys) / len(ys)),
                              control_name='庭院事务一键完成')
            time.sleep(2)
            return True
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日签到：一键完成查找失败，回退逐行领取：{exc}')
            return False

    @staticmethod
    def _now_shanghai() -> datetime:
        return datetime.now(timezone(timedelta(hours=8)))

    @staticmethod
    def _today_shanghai_str() -> str:
        return datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')

    @staticmethod
    def _affairs_refresh_slot(hour: int) -> str | None:
        """返回午间/晚间补领时段槽位（12:00-19:59 -> 'pm'，20:00-23:59 -> 'eve'，上午返回 None）。"""
        if 12 <= hour < 20:
            return 'pm'
        if 20 <= hour <= 23:
            return 'eve'
        return None

    def _has_checkin_templates(self) -> bool:
        from pathlib import Path
        tpl_dir = Path(__file__).resolve().parent / 'daily_checkin'
        return (tpl_dir / 'dc_icon.png').exists() and (tpl_dir / 'dc_affairs_btn.png').exists()

    def _checkin_role_pid(self) -> str:
        cfg = getattr(self, 'config', None)
        name = str(getattr(cfg, 'config_name', '') or '')
        return name if re.fullmatch(r'r[0-9a-f]{24}', name) else ''

    def _is_daily_checkin_done_today(self) -> bool:
        pid = self._checkin_role_pid()
        if not pid:
            return False
        try:
            from module.role_store import database
            with database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', (f'daily_checkin_done:{pid}',)).fetchone()
            return bool(row and row[0] == self._today_shanghai_str())
        except Exception as exc:
            logger.warning(f'每日签到：读取今日签到缓存失败，继续检查：{exc}')
            return False

    def _is_affairs_slot_done(self, slot_token: str) -> bool:
        pid = self._checkin_role_pid()
        if not pid or not slot_token:
            return False
        try:
            from module.role_store import database
            with database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', (f'daily_checkin_slot:{pid}',)).fetchone()
            return bool(row and row[0] == slot_token)
        except Exception:
            return False

    def _mark_affairs_slot_done(self, slot_token: str) -> None:
        pid = self._checkin_role_pid()
        if not pid or not slot_token:
            return
        try:
            from module.role_store import database
            with database() as db:
                db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (f'daily_checkin_slot:{pid}', slot_token))
        except Exception as exc:
            logger.warning(f'庭院事务补领：写入时段缓存失败：{exc}')

    def _mark_daily_checkin_done_today(self) -> None:
        pid = self._checkin_role_pid()
        if not pid:
            return
        try:
            from module.role_store import database
            now_sh = self._now_shanghai()
            today = now_sh.strftime('%Y-%m-%d')
            slot = self._affairs_refresh_slot(now_sh.hour)
            with database() as db:
                db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (f'daily_checkin_done:{pid}', today))
                if slot:
                    db.execute(
                        'INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',
                        (f'daily_checkin_slot:{pid}', f'{today}:{slot}'),
                    )
        except Exception as exc:
            logger.warning(f'每日签到：写入今日签到缓存失败：{exc}')

    def _is_gift_room_free_done_today(self) -> bool:
        pid = self._checkin_role_pid()
        if not pid:
            return False
        try:
            from module.role_store import database
            with database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', (f'gift_room_free_done:{pid}',)).fetchone()
            return bool(row and row[0] == self._today_shanghai_str())
        except Exception as exc:
            logger.warning(f'礼包屋每日礼包：读取今日缓存失败，继续检查：{exc}')
            return False

    def _mark_gift_room_free_done_today(self) -> None:
        pid = self._checkin_role_pid()
        if not pid:
            return
        try:
            from module.role_store import database
            today = self._today_shanghai_str()
            with database() as db:
                db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (f'gift_room_free_done:{pid}', today))
        except Exception as exc:
            logger.warning(f'礼包屋每日礼包：写入今日缓存失败：{exc}')

    def _is_mail_claim_done_today(self) -> bool:
        pid = self._checkin_role_pid()
        if not pid:
            return False
        try:
            from module.role_store import database
            with database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', (f'mail_claim_done:{pid}',)).fetchone()
            return bool(row and row[0] == self._today_shanghai_str())
        except Exception as exc:
            logger.warning(f'每日领邮箱：读取今日缓存失败，继续检查：{exc}')
            return False

    def _mark_mail_claim_done_today(self) -> None:
        pid = self._checkin_role_pid()
        if not pid:
            return
        try:
            from module.role_store import database
            today = self._today_shanghai_str()
            with database() as db:
                db.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)', (f'mail_claim_done:{pid}', today))
        except Exception as exc:
            logger.warning(f'每日领邮箱：写入今日缓存失败：{exc}')

    def maybe_daily_mail_claim(self):
        """每日首次跑结界蹭卡时顺手在庭院打开邮箱并一键领取附件奖励（含逢魔/阴界大退邮箱奖励）。

        按角色记录北京时间当日幂等标记：当天已巡检领取则 0 毫秒直接跳过；绝不点击删除已读。
        """
        if self._is_mail_claim_done_today():
            return None
        try:
            from module.ocr.models import get_ocr_model
            from tasks.KekkaiUtilize.mail_logic import (
                PT_MAIL_CLOSE_X,
                PT_MAIL_REWARD_DISMISS,
                PT_YARD_MAIL_ICON,
                parse_mail_panel_state,
            )

            self.goto_page(page_main)
            self.device.click(x=PT_YARD_MAIL_ICON[0], y=PT_YARD_MAIL_ICON[1], control_name='庭院邮箱入口')

            def _scan_mail():
                self.screenshot()
                bgr = prepare_bgr_crop(getattr(self.device, 'image', None), color='rgb')
                if bgr is None:
                    return parse_mail_panel_state(())
                words = get_ocr_model().detect_and_ocr(bgr) or []
                return parse_mail_panel_state(words)

            # 1. Wait up to 8s for Mailbox panel to open, then allow up to 2.5s
            #    for the bottom-left 「一键领取」 paper-doll sign & mail list to finish animating in.
            mail_state = None
            open_deadline = time.monotonic() + 8.0
            while time.monotonic() < open_deadline:
                time.sleep(0.8)
                st = _scan_mail()
                if st.is_open:
                    mail_state = st
                    break
            if mail_state is None:
                logger.info('每日领邮箱：未检测到邮箱界面，跳过本轮')
                return None

            if mail_state.claim_point is None and not mail_state.empty_hint:
                for _ in range(2):
                    time.sleep(1.1)
                    st2 = _scan_mail()
                    if st2.is_open:
                        mail_state = st2
                    if mail_state.claim_point is not None or mail_state.empty_hint:
                        break

            claimed = False
            aborting = False
            try:
                if mail_state.claim_point is not None and not mail_state.empty_hint:
                    cx, cy = mail_state.claim_point
                    logger.info(f'每日领邮箱：点击「一键领取」({cx}, {cy})')
                    self.device.click(x=cx, y=cy, control_name='邮箱一键领取')
                    claimed = True
                    settle_deadline = time.monotonic() + 10.0
                    hard_settle_deadline = time.monotonic() + 35.0
                    confirm_clicked = False
                    while time.monotonic() < settle_deadline:
                        time.sleep(1.0)
                        st = _scan_mail()
                        if st.confirm_point is not None and not confirm_clicked:
                            logger.info(f'每日领邮箱：确认一键领取弹窗 {st.confirm_point}')
                            self.device.click(
                                x=st.confirm_point[0],
                                y=st.confirm_point[1],
                                control_name='邮箱一键领取确认',
                            )
                            confirm_clicked = True
                            # 点完确认后领奖横幅动画才开始出现，补足等待窗口（受总上限约束）
                            settle_deadline = min(hard_settle_deadline, max(settle_deadline, time.monotonic() + 10.0))
                            continue
                        if self.appear(self.I_UI_REWARD) or st.reward_visible:
                            logger.info('每日领邮箱：关闭获得奖励弹窗')
                            if hasattr(self.device, 'click_record_clear'):
                                self.device.click_record_clear()
                            self.device.click(
                                x=PT_MAIL_REWARD_DISMISS[0],
                                y=PT_MAIL_REWARD_DISMISS[1],
                                control_name='邮箱奖励关闭',
                            )
                            settle_deadline = min(hard_settle_deadline, max(settle_deadline, time.monotonic() + 6.0))
                            time.sleep(0.8)
                            continue
                        if st.empty_hint or (st.is_open and st.claim_point is None):
                            break
                        if confirm_clicked and st.is_open:
                            break
                else:
                    logger.info('每日领邮箱：当前无可一键领取的邮件附件')
                self._mark_mail_claim_done_today()
                return '邮箱已一键领取' if claimed else None
            except CRITICAL_TASK_EXCEPTIONS:
                aborting = True
                raise
            finally:
                if not aborting:
                    close_deadline = time.monotonic() + 25.0
                    returned_main = False
                    while time.monotonic() < close_deadline:
                        self.screenshot()
                        if page_main.recognizer.evaluate(self):
                            returned_main = True
                            break
                        if self.appear_then_click(self.I_UI_REWARD, interval=1.0):
                            if hasattr(self.device, 'click_record_clear'):
                                self.device.click_record_clear()
                            time.sleep(0.7)
                            continue
                        if self.appear_then_click(self.I_UI_BACK_RED, interval=1.5):
                            time.sleep(1.0)
                            continue
                        self.device.click(x=PT_MAIL_CLOSE_X[0], y=PT_MAIL_CLOSE_X[1], control_name='关闭邮箱')
                        time.sleep(1.2)
                    if not returned_main:
                        try:
                            self.goto_page(page_main, timeout=20)
                        except CRITICAL_TASK_EXCEPTIONS:
                            raise
                        except Exception as close_exc:
                            logger.warning(f'每日领邮箱收尾返回庭院未完成：{close_exc}')
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'每日领邮箱未完成，继续寄养：{exc}')
            return None

    def maybe_daily_gift_room_free(self):
        """每日首次跑结界蹭卡时顺手去礼包屋领取免费「每日礼包」（累计 50 天领整黑蛋）。

        按角色记录北京时间当日幂等标记：当天已领过或已确认领完则 0 毫秒直接跳过，
        绝不重复进商店，也绝不因异常阻塞结界蹭卡。
        """
        if self._is_gift_room_free_done_today():
            return None
        try:
            from tasks.DailyTrifles.script_task import ScriptTask as DailyTriflesTask

            dt = DailyTriflesTask(self.config, self.device)
            note = dt.run_store_sign()
            try:
                self.goto_page(page_main)
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception as exc:
                logger.warning(f'礼包屋每日礼包：返回庭院失败，交由后续导航恢复：{exc}')

            if note in ('礼包屋每日礼包已领取', '礼包屋每日礼包今日已领'):
                self._mark_gift_room_free_done_today()
                return '礼包屋免费礼包已领' if note == '礼包屋每日礼包已领取' else None
            return None
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'礼包屋每日礼包未完成，继续寄养：{exc}')
            return None

    def _maybe_refresh_affairs_if_glowing(self):
        """午间(12-20点)/晚间(20-24点)若庭院事务发光红点重新亮起，顺手一键补领体力/寮包/周末加成。"""
        now_sh = self._now_shanghai()
        slot = self._affairs_refresh_slot(now_sh.hour)
        if not slot:
            return None
        slot_token = f"{now_sh.strftime('%Y-%m-%d')}:{slot}"
        if self._is_affairs_slot_done(slot_token):
            return None
        if not self._has_checkin_templates():
            return None
        self.goto_page(page_main)
        glowing = False
        for _ in range(2):
            self.screenshot()
            if self.appear(DC_ICON):
                glowing = True
                break
            time.sleep(0.5)
        if not glowing:
            return None
        logger.info(f'庭院事务：检测到午晚发光红点（{slot}），顺手打开一键补领')
        if not self.appear_then_click(DC_ICON):
            return None
        if not self._wait_appear(DC_AFFAIRS_TITLE, timeout=10):
            return None
        aborting = False
        try:
            self._dismiss_affairs_guide()
            self.device.click(x=1155, y=180, control_name='庭院事务日常页签')
            time.sleep(1.2)
            if self._click_onekey_complete():
                self._dismiss_max_level_extract_prompt()
                self._dismiss_expansion_download_prompt()
                self._close_fortune_slip(timeout=3)
                self._mark_affairs_slot_done(slot_token)
                label = '庭院事务午间补领' if slot == 'pm' else '庭院事务晚间补领'
                logger.info(f'{label}完成')
                return label
            # 发光但未找到一键完成，标记本时段避免反复打开
            self._mark_affairs_slot_done(slot_token)
            return None
        except CRITICAL_TASK_EXCEPTIONS:
            aborting = True
            raise
        finally:
            if not aborting:
                self._close_affairs()

    def _sign_row_already_completed(self, row_y: int) -> bool:
        """检查「每日一签」行右侧按钮区域是否已盖「已完成」章（新版列表签到后行仍保留）。"""
        img = getattr(self.device, 'image', None)
        if img is None:
            return False
        try:
            from module.ocr.models import get_ocr_model
            y1 = max(0, int(row_y) - 45)
            y2 = min(720, int(row_y) + 45)
            crop = prepare_bgr_crop(img, (900, y1, 1160, y2), color='rgb')
            if crop is None:
                return False
            words = get_ocr_model().detect_and_ocr(crop)
            joined = ''.join(w.ocr_text.replace(' ', '') for w in words if getattr(w, 'score', 0) >= 0.65)
            return any(k in joined for k in ('已完成', '已领取', '已签到')) and '未完成' not in joined
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            return False

    def _daily_checkin(self):
        if self._is_daily_checkin_done_today():
            refreshed = self._maybe_refresh_affairs_if_glowing()
            if refreshed:
                return refreshed
            logger.info('每日签到：今日已记录完成，跳过重复检查')
            return None
        # 模板缺失时不要静默跳过（会被误读成“今日已签到”），明确记一条警告。
        if not self._has_checkin_templates():
            logger.warning('每日签到：模板图片缺失（tasks/KekkaiUtilize/daily_checkin/），跳过签到')
            return None
        # 1. 确认在庭院，打开庭院事务面板（发光图标或事务按钮）。
        self.goto_page(page_main)
        if not self._open_affairs_panel():
            logger.warning('每日签到：庭院事务面板未打开，跳过')
            return None
        # 2. 等面板打开，关掉可能出现的惠比寿引导气泡。
        if not self._wait_appear(DC_AFFAIRS_TITLE, timeout=10):
            logger.warning('每日签到：庭院事务面板未打开，跳过')
            return None

        aborting = False
        try:
            self._dismiss_affairs_guide()
            # 3. 面板可能默认停在“特殊”页签，显式点“日常”再找行。
            self.device.click(x=1155, y=180, control_name='庭院事务日常页签')
            time.sleep(1.5)
            # 4. 优先点右下角“一键完成”：改版后它会顺带领掉每日一签，不用再逐行找行；
            #    同时会把面板里其他可完成的行（如每日首抽免费、宠物喂养）一起做了。
            #    先记下签到行在不在、是否已显示“已完成”，点完行消失或变为“已完成”才算完成。
            self.screenshot()
            row_before = self.appear(DC_SIGN_ROW)
            row_already_done = False
            if row_before:
                _, pre_y = DC_SIGN_ROW.coord()
                if self._match_complete_button(pre_y) is None and self._sign_row_already_completed(pre_y):
                    row_already_done = True
            if self._click_onekey_complete():
                # 结界满级式神提取确认框、万华牌扩展包下载弹窗会直接压在列表上；先清理再等运签面板。
                self._dismiss_max_level_extract_prompt()
                self._dismiss_expansion_download_prompt()
                # 运签面板可能在“一键完成”处理完一串奖励后才弹出；若此前已显示已完成则仅短暂探查。
                slip_timeout = 3 if row_already_done else 15
                slip_closed = self._close_fortune_slip(timeout=slip_timeout)
                if not slip_closed:
                    self.screenshot()
                    if self.appear(DC_FORTUNE_CLOSE):
                        logger.warning('每日签到：一键完成后运签面板关不掉，签到不认领')
                        return None
                self.screenshot()
                row_after = self.appear(DC_SIGN_ROW)
                after_done = not row_after
                if row_after:
                    _, post_y = DC_SIGN_ROW.coord()
                    if self._match_complete_button(post_y) is None and (
                        slip_closed or self._sign_row_already_completed(post_y)
                    ):
                        after_done = True
                if after_done:
                    self._mark_daily_checkin_done_today()
                    if row_before and not row_already_done:
                        logger.info('每日签到：一键完成已领取')
                        return '每日签到已完成'
                    logger.info('每日签到：一键完成已执行（今日签到此前已完成）')
                    return None
                logger.info('每日签到：一键完成后“每日一签”行还在，回退逐行领取')
            # 5. 回退：找“每日一签”行，点同行的完成按钮。若首次点击被延迟弹出的万华牌/扩展包弹窗打断，
            #    清完弹窗后“每日一签”行仍带有完成按钮，最多补点 1 次避免漏签。
            for row_attempt in range(2):
                self.screenshot()
                if not self.appear(DC_SIGN_ROW):
                    logger.info('每日签到：庭院事务里没有“每日一签”，可能已签到')
                    self._mark_daily_checkin_done_today()
                    return '每日签到已完成' if row_attempt > 0 else None
                row_x, row_y = DC_SIGN_ROW.coord()
                button = self._match_complete_button(row_y)
                if button is None:
                    if row_already_done or self._sign_row_already_completed(row_y):
                        logger.info('每日签到：“每日一签”行显示已完成，记录今日已签到')
                        self._mark_daily_checkin_done_today()
                        return '每日签到已完成' if row_attempt > 0 else None
                    logger.warning('每日签到：未找到“每日一签”行的完成按钮')
                    return None
                self.device.click(x=button[0], y=button[1], control_name='每日一签完成')
                # 6. 运签面板弹出即已领取（无单独领取按钮），点右上角 X 关闭并复查。
                if not self._close_fortune_slip(timeout=15):
                    logger.warning('每日签到：运签面板未出现或关不掉，签到结果未确认')
                    return None
                # 7. 回到庭院事务，确认“每日一签”行已消失或已变为“已完成”。
                self.screenshot()
                if not self.appear(DC_SIGN_ROW):
                    break
                _, end_y = DC_SIGN_ROW.coord()
                still_unclaimed = (
                    self._match_complete_button(end_y) is not None
                    or not self._sign_row_already_completed(end_y)
                )
                if not still_unclaimed:
                    break
                if row_attempt == 0:
                    logger.info('每日签到：关闭弹窗后“每日一签”行仍未领，补点 1 次确认')
                    self._dismiss_max_level_extract_prompt()
                    self._dismiss_expansion_download_prompt()
                    continue
                logger.warning('每日签到：领取后“每日一签”行还在，结果未确认')
                return None
            self._mark_daily_checkin_done_today()
            logger.info('每日签到：已完成')
            return '每日签到已完成'
        except CRITICAL_TASK_EXCEPTIONS:
            aborting = True
            raise
        finally:
            if not aborting:
                self._close_affairs()

    def recive_guild_ap_or_assets(self, max_tries: int = 3):
        conf = self.config.kekkai_utilize.utilize_config
        if max_tries <= 0 or not (conf.guild_ap_enable or conf.guild_assets_enable):
            self.goto_page(page_main)
            return
        for i in range(1, max_tries+1):
            self.screenshot()
            if not (self.appear(self.I_GUILD_REALM) or self.appear(self.I_GUILD_INFO)):
                self.goto_page(page_guild)
            result = self.check_guild_ap_or_assets(conf.guild_ap_enable, conf.guild_assets_enable)
            self.goto_page(page_main)
            if result == 'empty':
                logger.info('阴阳寮当前没有可领的奖励，本轮检查结束')
                return
            if result == 'collected':
                logger.info('已领取阴阳寮奖励')
                return
            logger.info(f'第 {i} 次尝试领取阴阳寮奖励，未得到确认')

    def check_utilize_add(self):
        # 首次点击式神是可能产生寄养的边界。之后失败，不能记为“尚未提交”。
        self.foster_selection_attempted = False
        try:
            return self.find_foster_slot()
        except (GameStuckError, GameTooManyClickError, GamePageUnknownError) as exc:
            if self.foster_selection_attempted or getattr(self, 'result_message', None):
                raise
            raise FosterPreflightUnclear(str(exc)) from exc

    def find_foster_slot(self):
        con = self.config.kekkai_utilize.utilize_config
        scopes = ((SelectFriendList.SAME_SERVER, SelectFriendList.DIFFERENT_SERVER)
                  if con.select_friend_list == SelectFriendList.SAME_THEN_CROSS else (con.select_friend_list,))
        if not self.own_slot_empty():
            return self.record_utilize_time(con)
        for scope in scopes:
            label = '同区' if scope == SelectFriendList.SAME_SERVER else '跨区'
            logger.info(f'开始检查{label}好友的结界卡')
            self.ap_max_num = self.jade_max_num = 0
            self._confirm_fallback_attempts = 0
            self.excluded_friends = set()
            for _ in range(12):
                self.screenshot()
                if not self.friend_list_open():
                    if not self.own_slot_empty():
                        return self.record_utilize_time(con)
                    if not self.grown_goto_utilize():
                        raise GameStuckError('未能打开好友列表，无法判断是否有卡')
                result = self.run_utilize(scope, con.shikigami_class, con.shikigami_order)
                if result == 'no_shikigami':
                    self.return_to_own_growth()
                    if not self.own_slot_empty():
                        return self.record_utilize_time(con)
                    return self.defer_foster_no_candidate(
                        '当前可见候选没有可用的未满级寄养式神（已依次检查 N/素材/R/SR/SSR/SP）',
                        no_shikigami=True,
                    )
                if result == 'no_candidate':
                    logger.info(f'{label}列表本轮未发现符合条件的可寄养卡')
                    break
                if result is True or result == 'occupied':
                    self.return_to_own_growth()
                    if not self.own_slot_empty():
                        return self.record_utilize_time(con, newly_placed=result is True)
                    if getattr(self, 'candidate_friend', None):
                        self.excluded_friends.add(self.candidate_friend)
                    logger.info('已回自己的育成页确认寄养位仍为空，跳过该好友')
                    continue
                # 第一遍扫描记录最佳收益，回到列表顶部后才可再次定位最佳好友。
                if not self.friend_list_open():
                    self.return_to_own_growth()
                    continue
            else:
                logger.warning(f'{label}列表已达到本轮尝试上限')
        return self.defer_foster_no_candidate('未找到符合条件的可寄养卡')

    def own_slot_empty(self):
        """在自己的育成页连续核对空位；如果画面退回结界，用公共导航重新进入。"""
        deadline = time.monotonic() + 85
        last_empty, since = None, 0
        transitions = 0
        last_page = '未识别的画面'
        while time.monotonic() < deadline:
            self.screenshot()
            if page_own_growth.recognizer.evaluate(self):
                last_page = '自己的式神育成'
                empty = bool(self.appear(self.I_UTILIZE_ADD))
                if empty != last_empty:
                    last_empty, since = empty, time.monotonic()
                elif time.monotonic() - since >= 3:
                    return empty
                continue

            last_empty = None
            if page_own_realm.recognizer.evaluate(self):
                last_page = '自己的结界'
                if transitions < 2:
                    transitions += 1
                    logger.info(f'从自己的结界进入式神育成，第 {transitions} 次核实寄养位')
                    self.goto_page(page_own_growth, timeout=45)
            else:
                last_page = '好友列表' if self.friend_list_open() else '未识别的画面'
        raise GameStuckError(f'无法核实自己的寄养位，最后画面：{last_page}')

    def return_to_own_growth(self):
        self.goto_page(page_own_growth, skip_first_screenshot=False, timeout=90)

    def record_utilize_time(self, con, newly_placed=False):
        self.result_message = '已核实新寄养位被占用' if newly_placed else '已有寄养，已复查寄养位'
        remaining = self.read_foster_countdown()
        now_sh = now_naive_shanghai()
        if not isinstance(remaining, timedelta) or remaining.total_seconds() <= 0:
            self.result_message = '未读到有效寄养倒计时，5分钟后复查'
            logger.warning(self.result_message)
            next_time = now_sh + timedelta(minutes=5)
            duration_hours = 0.0
        else:
            self.result_message += f'，剩余 {remaining}'
            logger.info(self.result_message)
            next_time = now_sh + max(remaining, con.min_run_interval or timedelta())
            duration_hours = remaining.total_seconds() / 3600.0
        last_card = getattr(self, '_last_utilized_card', None) or {}
        if newly_placed and last_card.get('friend_key'):
            self._record_cross_role_claim(last_card['friend_key'])
        self._persist_kekkai_yield(
            card_type=last_card.get('card_type', 'unknown'),
            hourly_rate=int(last_card.get('hourly_rate', 0) or 0),
            duration_hours=duration_hours,
            newly_placed=bool(newly_placed),
            status='active',
        )
        self.set_next_run(task='KekkaiUtilize', target=next_time, server=False)
        return True

    def _utilize_role_pid(self) -> str:
        cfg = getattr(self, 'config', None)
        return str(getattr(cfg, 'config_name', '') or '').strip()

    def _utilize_friend_key(self, avatar_hash) -> str:
        if not isinstance(avatar_hash, (bytes, bytearray)):
            return ''
        raw = avatar_hash.hex()
        pid = self._utilize_role_pid()
        if not pid:
            return raw
        zone = getattr(self, '_cached_utilize_zone', None)
        if zone is None:
            zone = ''
            try:
                from module import role_profiles as profiles
                info = profiles.get(pid) if hasattr(profiles, 'get') else None
                if isinstance(info, dict):
                    zone = str(info.get('zone') or '').strip()
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception:
                zone = ''
            self._cached_utilize_zone = zone
        return f'{zone}:{raw}' if zone else raw

    def _load_cross_role_context(self) -> tuple[dict, dict, dict[str, float]]:
        """Lazily load cross-role policies, claims, and enabled next_run timestamps without top-level imports."""
        import json
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZoneInfo

        pid = self._utilize_role_pid()
        if not pid:
            return {}, {}, {}
        claims = {}
        policies = {}
        due_timestamps: dict[str, float] = {}
        try:
            from module import role_store
            with role_store.database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', ('kekkai_cross_claims',)).fetchone()
                if row and row[0]:
                    parsed = json.loads(row[0])
                    if isinstance(parsed, dict):
                        claims = parsed
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            claims = {}

        def _parse_shanghai_ts(raw_val) -> float | None:
            if not raw_val:
                return None
            if isinstance(raw_val, (int, float)):
                return float(raw_val)
            try:
                from module.role_clock import parse_shanghai_iso
                return float(parse_shanghai_iso(str(raw_val)).timestamp())
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception:
                try:
                    dt = _dt.fromisoformat(str(raw_val).strip())
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=_ZoneInfo('Asia/Shanghai'))
                    else:
                        dt = dt.astimezone(_ZoneInfo('Asia/Shanghai'))
                    return float(dt.timestamp())
                except Exception:
                    return None

        try:
            from module import role_profiles as profiles
            cfg_root = getattr(profiles, 'CONFIG', None)
            if cfg_root is None and getattr(profiles, 'D', None):
                cfg_root = Path(profiles.D).parent
            if cfg_root is None:
                cfg_root = Path('config')
            for item in profiles.available():
                if not isinstance(item, dict):
                    continue
                if item.get('enabled') is not None and not item.get('enabled'):
                    continue
                rpid = str(item.get('id') or '')
                if not rpid:
                    continue
                cfg_data = None
                if hasattr(profiles, 'read'):
                    cfg_data = profiles.read(rpid)
                else:
                    cfg_path = Path(cfg_root) / f'{rpid}.json'
                    if cfg_path.is_file():
                        cfg_data = json.loads(cfg_path.read_text(encoding='utf-8'))
                ku = (cfg_data or {}).get('kekkai_utilize') or {}
                uc = ku.get('utilize_config') or {}
                sched = ku.get('scheduler') or {}
                policies[rpid] = _UtilizePolicy(
                    pid=rpid,
                    role_priority=int(uc.get('role_priority', 10) or 10),
                    prefer_rule=str(uc.get('utilize_rule', 'default') or 'default'),
                    min_star=5,
                    reserve_top_for_priority=bool(uc.get('reserve_top_for_priority', False)),
                )
                if bool(sched.get('enable', False)):
                    due_ts = _parse_shanghai_ts(sched.get('next_run'))
                    if due_ts is not None:
                        due_timestamps[rpid] = due_ts
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception:
            policies = {}
            due_timestamps = {}
        return policies, claims, due_timestamps

    def _record_cross_role_claim(self, friend_key: str) -> None:
        import json

        pid = self._utilize_role_pid()
        if not pid or not friend_key:
            return
        now_ts = time.time()
        try:
            from module import role_store
            with role_store.database() as db:
                row = db.execute('SELECT v FROM meta WHERE k=?', ('kekkai_cross_claims',)).fetchone()
                claims = json.loads(row[0]) if row and row[0] else {}
                if not isinstance(claims, dict):
                    claims = {}
                # Prune expired claims older than 1h
                claims = {
                    k: v for k, v in claims.items()
                    if isinstance(v, dict) and (now_ts - float(v.get('claimed_at', 0) or 0)) < 3600.0
                }
                claims[str(friend_key)] = {'pid': pid, 'claimed_at': now_ts, 'ttl_seconds': 3600.0}
                db.execute(
                    'INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',
                    ('kekkai_cross_claims', json.dumps(claims, ensure_ascii=False, separators=(',', ':'))),
                )
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'写入跨号蹭卡占位记录失败（不影响主流程）: {exc}')

    def _cross_role_allows_candidate(self, card_type: str, card_value: int, friend_key: str) -> bool:
        pid = self._utilize_role_pid()
        if not pid:
            return True
        uc = getattr(getattr(getattr(self, 'config', None), 'kekkai_utilize', None), 'utilize_config', None)
        reserve_opt = bool(getattr(uc, 'reserve_top_for_priority', False))
        policies, claims, due_timestamps = self._load_cross_role_context()
        has_matching_claim = bool(friend_key and friend_key in claims)
        if not reserve_opt and not has_matching_claim:
            return True
        if pid not in policies:
            policies[pid] = _UtilizePolicy(
                pid=pid,
                role_priority=int(getattr(uc, 'role_priority', 10) or 10),
                prefer_rule=str(getattr(getattr(uc, 'utilize_rule', 'default'), 'value', getattr(uc, 'utilize_rule', 'default'))),
                min_star=1,
                reserve_top_for_priority=reserve_opt,
            )
        else:
            existing = policies[pid]
            policies[pid] = _UtilizePolicy(
                pid=existing.pid,
                role_priority=existing.role_priority,
                prefer_rule=existing.prefer_rule,
                min_star=1,
                reserve_top_for_priority=reserve_opt,
            )
        ranked = _rank_cross_role_candidates(
            [{'friend_key': friend_key or '__anon__', 'card_type': card_type, 'hourly_rate': int(card_value)}],
            role_pid=pid,
            all_policies=policies,
            active_claims=claims,
            now_ts=time.time(),
            due_timestamps=due_timestamps,
            reserve_window_minutes=int(getattr(uc, 'reserve_window_minutes', 30) or 30),
        )
        return bool(ranked)

    def _persist_kekkai_yield(
        self,
        *,
        card_type: str = 'unknown',
        hourly_rate: int = 0,
        duration_hours: float = 0.0,
        newly_placed: bool = False,
        status: str = 'active',
        base_dir: Path | None = None,
    ):
        """Lazily persist KekkaiUtilize yield record to JSONL + SQLite meta.

        On routine rechecks (``newly_placed=False`` with unknown card info), preserves the
        previously recorded card type/rate in SQLite meta instead of clobbering it with ``unknown/0``.
        """
        import json

        pid = self._utilize_role_pid()
        if not pid and base_dir is None:
            return None
        pid = pid or 'unknown'
        now_sh = now_naive_shanghai()

        is_unknown_recheck = (
            not newly_placed
            and (str(card_type or '').strip().lower() in ('', 'unknown', '未知') or int(hourly_rate or 0) <= 0)
        )
        if is_unknown_recheck:
            try:
                from module import role_store
                meta_key = f'kekkai_yield:{pid}'
                with role_store.database() as db:
                    row = db.execute('SELECT v FROM meta WHERE k=?', (meta_key,)).fetchone()
                    if row and row[0]:
                        prev = json.loads(row[0])
                        if isinstance(prev, dict) and int(prev.get('hourly_rate', 0) or 0) > 0:
                            prev['at'] = now_sh.strftime('%Y-%m-%d %H:%M:%S')
                            prev['remaining_hours'] = round(max(0.0, float(duration_hours or 0.0)), 2)
                            prev['status'] = status
                            db.execute(
                                'INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',
                                (meta_key, json.dumps(prev, ensure_ascii=False, separators=(',', ':'))),
                            )
                            return prev
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception as exc:
                logger.warning(f'复查保留已有蹭卡收益记录失败（不影响主流程）: {exc}')

        record = _build_utilize_yield_record(
            pid=pid,
            date_str=now_sh.strftime('%Y-%m-%d'),
            at_str=now_sh.strftime('%Y-%m-%d %H:%M:%S'),
            card_type=card_type,
            hourly_rate=hourly_rate,
            duration_hours=duration_hours,
            newly_placed=newly_placed,
            status=status,
        )

        if base_dir is None:
            try:
                from module import role_profiles as profiles
                target_dir = Path(profiles.D)
            except CRITICAL_TASK_EXCEPTIONS:
                raise
            except Exception:
                target_dir = Path('config') / 'rotation'
        else:
            target_dir = Path(base_dir)

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            rec_file = target_dir / 'kekkai_records.jsonl'
            line = json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n'
            with rec_file.open('a', encoding='utf-8') as fh:
                try:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                except Exception:
                    pass
                fh.write(line)
                fh.flush()
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'写入蹭卡收益记录文件失败（不影响主流程）: {exc}')

        try:
            from module import role_store
            meta_key = f'kekkai_yield:{pid}'
            with role_store.database() as db:
                db.execute(
                    'INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',
                    (meta_key, json.dumps(record, ensure_ascii=False, separators=(',', ':'))),
                )
        except CRITICAL_TASK_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.warning(f'写入蹭卡收益 SQLite meta 失败（不影响主流程）: {exc}')
        return record

    @staticmethod
    def parse_foster_countdown(raw):
        # 有时识别为 005:45:36，或漏掉两个冒号变成 054536。始终保留时、分、秒三段。
        text = raw.strip().replace('：', ':').replace(' ', '')
        m = re.fullmatch(r'(0?\d{1,2}):?([0-5]\d):?([0-5]\d)', text)
        if not m:
            return None
        hours, minutes, seconds = map(int, m.groups())
        if hours > 48:
            return None
        return timedelta(hours=hours, minutes=minutes, seconds=seconds)

    def read_foster_countdown(self):
        from module.ocr.models import get_ocr_model
        previous = None
        x, y, w, h = self.O_UTILIZE_RES_TIME.roi
        end = time.monotonic() + 30
        while time.monotonic() < end:
            self.screenshot()
            if not page_own_growth.recognizer.evaluate(self):
                continue
            # 去除图标边缘，避免识别器把背景当成倒计时的一部分。
            image = prepare_bgr_crop(self.device.image, (x + 4, y + 2, x + w, y + h - 1), color='rgb')
            if image is None:
                continue
            raw, confidence = get_ocr_model().ocr_single_line(image)
            value = self.parse_foster_countdown(raw) if confidence > .65 else None
            if value is None:
                continue
            now = time.monotonic()
            if previous is not None:
                before, started = previous
                tick = (before-value).total_seconds()
                if 0 < tick and abs(tick-(now-started)) <= 3:
                    return value
            previous = value, now
            time.sleep(1)
        return None

    def check_max_lv(self, shikigami_class: ShikigamiClass = ShikigamiClass.N):
        """
        在结界界面，进入式神育成，检查是否有满级的，如果有就换下一个
        退出的时候还是结界界面
        :return:
        """
        self.screenshot()
        if not page_own_growth.recognizer.evaluate(self):
            self.goto_page(page_own_growth, timeout=65)
        if self.appear(self.I_RS_LEVEL_MAX):
            logger.info('发现满级式神，开始替换')
            self.unset_shikigami_max_lv()
        if self.detect_no_shikigami():
            for rarity in self.foster_rarity_order(shikigami_class):
                if not self.detect_no_shikigami():
                    break
                self.switch_shikigami_class(rarity)
                self.set_shikigami(shikigami_order=7)
        else:
            logger.info('育成位已占满，无需补位')

        self.goto_realm()

    def check_guild_ap_or_assets(self, ap_enable: bool = True, assets_enable: bool = True) -> str:
        """
        在寮的主界面 检查是否有收取体力或者是收取寮资金
        如果有就顺带收取
        :return:
        """
        timer_check = Timer(2.5)
        timer_check.start()
        attempted = False
        collected = False
        end = time.monotonic() + 40
        while time.monotonic()<end:
            self.screenshot()

            # 获得奖励
            if self.ui_reward_appear_click():
                collected = attempted or collected
                timer_check.reset()
                continue

            if collected and not self.appear(self.I_GUILD_AP) and not self.appear(self.I_UI_REWARD):
                return "collected"

            # 关闭展开的寮活动横幅
            if self.appear_then_click(self.I_GUILD_EXPAND):
                timer_check.reset()
                continue

            # 资金收取确认
            if assets_enable and self.appear_then_click(self.I_GUILD_ASSETS_RECEIVE, interval=1):
                attempted = True
                time.sleep(1)
                timer_check.reset()
                continue

            # 收资金
            if assets_enable and self.appear_then_click(self.I_GUILD_ASSETS, interval=1.5, threshold=0.6):
                attempted = True
                timer_check.reset()
                continue

            # 收体力
            if ap_enable and self.appear_then_click(self.I_GUILD_AP, interval=1):
                attempted = True
                # 等待1秒，看到获得奖励
                time.sleep(1)
                logger.info('已点击阴阳寮体力')
                if self.ui_reward_appear_click(True):
                    logger.info('已领取阴阳寮奖励')
                    collected = True
                    timer_check.reset()
                continue
            if timer_check.reached():
                break
        if collected:
            return "collected"
        return "retry" if attempted else "empty"

    def goto_realm(self):
        """从寮大厅或自己的育成页到结界；每次只操作当前画面上可确认的入口。"""
        deadline = time.monotonic() + 100
        next_input = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if page_own_realm.recognizer.evaluate(self):
                return
            if time.monotonic() < next_input:
                continue
            if self.appear_then_click(self.I_PLANT_TREE_CLOSE):
                pass
            elif self.appear_then_click(self.I_GUILD_REALM):
                logger.info('当前在阴阳寮大厅，进入自己的结界')
            elif self.friend_list_open():
                self.device.click(x=65, y=394, control_name='关闭好友列表')
            elif page_own_growth.recognizer.evaluate(self) and self.appear_then_click(self.I_UI_BACK_BLUE):
                logger.info('已从自己的式神育成页返回，等待结界加载')
            else:
                continue
            next_input = time.monotonic() + 5.0
        raise GameStuckError('100 秒内未能确认自己的结界')

    def check_box_ap_or_exp(self, ap_enable=True, exp_enable=True, exp_waste=True):
        if ap_enable:
            self.collect_realm_box('体力盒', (self.I_BOX_AP,), self.I_AP_EXTRACT)
        if exp_enable:
            self.collect_realm_box('经验盒', (self.I_BOX_EXP_MAX, self.I_BOX_EXP), self.I_EXP_EXTRACT, exp_waste)

    def collect_realm_box(self, name, icons, extract, exp_waste=None):
        # 入口和领取按钮会同时匹配半透明弹窗。打开弹窗后只处理弹窗，不再点击底图。
        deadline = time.monotonic() + 55
        open_attempts = 0
        next_open = 0
        stray_closes = 0
        stray_close_at = 0
        panel_seen = False
        requested = False
        confirmed = False
        extract_clicked_at = 0.0
        reclick_extract_done = False
        exp_initial_current = None
        realm_settle_since = None
        outcome = '未确认领取'
        while time.monotonic() < deadline:
            self.screenshot()
            now = time.monotonic()
            if requested and self.appear(self.I_UI_REWARD):
                self.appear_then_click(self.I_UI_REWARD, self.C_UI_REWARD)
                outcome = '已看到领取奖励'
                break
            if (requested and exp_waste is not None and self.appear(self.I_UI_CONFIRM)
                and self.appear(self.I_UI_CANCEL)):
                if not confirmed:
                    self.click(self.I_UI_CONFIRM if exp_waste else self.I_UI_CANCEL)
                    confirmed = True
                    if not exp_waste:
                        outcome = '按配置取消溢出领取'
                        break
                continue

            if open_attempts and self.appear(extract):
                panel_seen = True
                realm_settle_since = None
                if requested:
                    if exp_waste is not None:
                        values = self.O_BOX_EXP.ocr(self.device.image)
                        if isinstance(values, (list, tuple)) and len(values) == 3:
                            current, remaining, maximum = values
                            if (current, remaining, maximum) != (0, 0, 0):
                                if exp_initial_current is not None and current > exp_initial_current:
                                    outcome = '已提取经验'
                                    break
                                if current == maximum and remaining == 0:
                                    outcome = '达到今日上限'
                                    break
                    if (
                        not reclick_extract_done
                        and not confirmed
                        and extract_clicked_at > 0
                        and now - extract_clicked_at >= 6.0
                    ):
                        self.click(extract)
                        reclick_extract_done = True
                        extract_clicked_at = now
                    continue
                if exp_waste is not None:
                    values = self.O_BOX_EXP.ocr(self.device.image)
                    if not isinstance(values, (list, tuple)) or len(values) != 3:
                        continue
                    current, remaining, maximum = values
                    if (current, remaining, maximum) == (0, 0, 0):
                        continue
                    if current == maximum and remaining == 0:
                        outcome = '达到今日上限'
                        break
                    exp_initial_current = current
                self.click(extract)
                requested = True
                extract_clicked_at = now
                continue

            if self.appear(self.I_UI_BACK_RED):
                if open_attempts:
                    panel_seen = True
                    realm_settle_since = None
                elif stray_closes < 2 and now >= stray_close_at:
                    logger.info(f'{name}前发现未关闭的结界弹窗，先关闭返回结界')
                    self.click(self.I_UI_BACK_RED)
                    stray_closes += 1
                    stray_close_at = now + 5
                continue
            if not open_attempts:
                plant_close = getattr(self, 'I_PLANT_TREE_CLOSE', None)
                if plant_close is not None and stray_closes < 2 and now >= stray_close_at and self.appear(plant_close):
                    logger.info(f'{name}前发现种树活动弹窗，先关闭返回结界')
                    self.click(plant_close)
                    stray_closes += 1
                    stray_close_at = now + 5
                    continue
                back_blue = getattr(self, 'I_UI_BACK_BLUE', None)
                if (
                    back_blue is not None
                    and stray_closes < 2
                    and now >= stray_close_at
                    and page_own_growth.recognizer.evaluate(self)
                    and self.appear(back_blue)
                ):
                    logger.info(f'{name}前仍在式神育成页，点击返回结界')
                    self.click(back_blue)
                    stray_closes += 1
                    stray_close_at = now + 5
                    continue
            if not page_own_realm.recognizer.evaluate(self):
                continue
            if panel_seen:
                if not requested:
                    break
                if exp_waste is not None:
                    if not self.appear(self.I_BOX_EXP_MAX):
                        outcome = '已提取经验'
                        break
                    if realm_settle_since is None:
                        realm_settle_since = now
                        continue
                    if now - realm_settle_since < 3.0:
                        continue
                    outcome = '已确认提取经验（弹窗已关闭）' if confirmed else '已执行提取（弹窗已关闭，盒内可能仍有余量）'
                    break
                if not any(self.appear(m) for m in icons):
                    outcome = '已提取体力'
                    break
                if realm_settle_since is None:
                    realm_settle_since = now
                    continue
                if now - realm_settle_since < 3.0:
                    continue
                break
            if now < next_open:
                continue
            marker = next((m for m in icons if self.appear(m)), None)
            if marker is None and not open_attempts:
                logger.info(f'结界里未发现可领取的{name}')
                return
            if marker is None or open_attempts >= 2:
                break
            self.click(marker)
            open_attempts += 1
            next_open = now + 13
        if not open_attempts:
            raise GameStuckError(f'{name}未能确认结界画面，未操作')
        self.close_realm_box(name, requested)
        if outcome == '未确认领取':
            self.cleanup_warning = True
            logger.warning(f'{name}未确认领取，已退出，留到下轮复查')
            if getattr(self, 'result_message', None):
                self.result_message += f'；{name}未确认领取'
        else:
            logger.info(f'{name}：{outcome}')

    def close_realm_box(self, name, requested):
        deadline = time.monotonic() + 50
        next_click = 0
        while time.monotonic() < deadline:
            self.screenshot()
            now = time.monotonic()
            if requested and self.appear(self.I_UI_REWARD):
                if now >= next_click:
                    self.appear_then_click(self.I_UI_REWARD, self.C_UI_REWARD)
                    next_click = now + 8
            elif self.appear(self.I_UI_BACK_RED):
                if now >= next_click:
                    self.click(self.I_UI_BACK_RED)
                    next_click = now + 8
            elif page_own_realm.recognizer.evaluate(self):
                return
        raise GameStuckError(f'{name}未返回自己的结界')

    def check_utilize_harvest(self) -> bool:
        """
        在寮结界界面检查是否有收获
        :return: 如果没有返回False, 如果有就收菜返回True
        """
        self.screenshot()
        appear = self.appear(self.I_UTILIZE_EXP)
        if not appear:
            logger.info('暂无可领取的寄养收益')
            return False

        # 收获
        self.ui_get_reward(self.I_UTILIZE_EXP)
        return True

    def friend_list_open(self):
        return friend_foster_list.evaluate(self)

    def grown_goto_utilize(self):
        # 弹出的好友列表没有盖住右上角的加号。反复点加号会从弹窗外把列表关掉。
        self.screenshot()
        if self.friend_list_open():
            return True
        if not self.appear(self.I_UTILIZE_ADD):
            return False
        self.appear_then_click(self.I_UTILIZE_ADD)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            self.screenshot()
            if self.friend_list_open():
                logger.info('已打开好友寄养列表')
                return True
        logger.warning('等待好友寄养列表 45 秒仍未打开')
        return False

    def switch_friend_list(self, friend: SelectFriendList = SelectFriendList.SAME_SERVER) -> bool:
        same = friend == SelectFriendList.SAME_SERVER
        wanted = self.I_UTILIZE_FRIEND_GROUP if same else self.I_UTILIZE_ZONES_GROUP
        other = self.I_UTILIZE_ZONES_GROUP if same else self.I_UTILIZE_FRIEND_GROUP
        logger.info('准备查看%s', '同区好友' if same else '跨区好友')
        deadline = time.monotonic() + 45
        next_click = 0.0
        clicks = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(wanted):
                return True
            if self.appear(other) and time.monotonic() >= next_click and clicks < 2:
                x, y = wanted.coord()
                self.device.click(x=x, y=y, control_name=wanted.name)
                next_click = time.monotonic() + 8
                clicks += 1
        logger.warning('未确认好友列表标签，结束本次查找')
        return False

    @cached_property
    def order_targets(self) -> ImageGrid:
        rule = self.config.kekkai_utilize.utilize_config.utilize_rule
        try:
            items = _order_targets_list(
                rule,
                fish_6=self.I_U_FISH_6,
                fish_5=self.I_U_FISH_5,
                taiko_6=self.I_U_TAIKO_6,
                taiko_5=self.I_U_TAIKO_5,
            )
        except ValueError:
            logger.error('未知的结界卡筛选规则')
            raise
        return ImageGrid(items)

    def run_utilize(self, friend: SelectFriendList = SelectFriendList.SAME_SERVER,
                    shikigami_class: ShikigamiClass = ShikigamiClass.N,
                    shikigami_order: int = 7):
        """
        执行寄养
        :param shikigami_class:
        :param friend:
        :param rule:
        :return:
        """
        if not isinstance(getattr(self, 'excluded_friends', None), set):
            self.excluded_friends = set()
        logger.hr('开始蹭卡（好友寄养）')
        # 游戏保留列表滚动位置；每次扫描（包括换好友后）都通过切换标签回到开头。
        other = (SelectFriendList.DIFFERENT_SERVER if friend == SelectFriendList.SAME_SERVER
                 else SelectFriendList.SAME_SERVER)
        if not self.switch_friend_list(other) or not self.switch_friend_list(friend):
            raise GameStuckError('好友列表未能回到初始位置，未开始选卡')

        # --------------- 结界卡选择 ---------------
        if not self._select_optimal_resource_card():
            return False if self.ap_max_num or self.jade_max_num else 'no_candidate'

        # 找到卡,重置次数
        self.utilize_add_count = 0
        logger.info('开始确认好友的寄养位')
        if not self.friend_slot_ready():
            if getattr(self, 'candidate_friend', None):
                self.excluded_friends.add(self.candidate_friend)
            return 'occupied'
        for rarity in self.foster_rarity_order(shikigami_class):
            if not self.switch_shikigami_class(rarity, can_select=self.can_choose_foster):
                logger.info('选择稀有度前，好友页面或可用寄养位已变化，返回核实')
                return 'occupied'
            submitted = self.submit_foster(shikigami_order, rarity)
            if submitted == 'no_shikigami':
                logger.info(f'{rarity.value} 稀有度无可用未满级式神，继续尝试下一稀有度')
                continue
            if not submitted:
                return 'occupied'
            return True
        return 'no_shikigami'

    def friend_has_controls(self):
        return (self.appear(self.I_U_ADD_1) or self.appear(self.I_U_ADD_2)) and self.rarity_button_visible()

    def can_choose_foster(self):
        return page_friend_growth.recognizer.evaluate(self) and self.friend_has_controls()

    def friend_slot_ready(self):
        """好友列表可能直接进入育成，也可能停在外景；只在真实可选的育成页结束。"""
        deadline = time.monotonic() + 95
        next_list_click = 0
        list_clicks = 0
        realm_visits = 0
        view = None
        since = 0
        while time.monotonic() < deadline:
            self.screenshot()
            now = time.monotonic()
            if page_friend_growth.recognizer.evaluate(self):
                ready = bool(self.friend_has_controls())
                if view != ready:
                    view, since = ready, now
                elif now - since >= (3 if ready else 7):
                    if ready:
                        logger.info('已确认好友育成页、可用寄养位和稀有度筛选按钮')
                    else:
                        logger.info('好友育成页没有可操作的寄养位，跳过这位好友')
                    return ready
                continue
            if page_friend_realm.recognizer.evaluate(self):
                if not self.appear_multi_scale(self.I_SHI_GROWN):
                    if view != 'no entrance':
                        view, since = 'no entrance', now
                    elif now - since >= 6:
                        logger.info('已确认好友外景，但没有识别到可点的育成入口，跳过该好友')
                        return False
                    continue
                if realm_visits < 2:
                    realm_visits += 1
                    view = None
                    logger.info('当前在好友结界外景，已确认入口，进入式神育成')
                    self.goto_page(page_friend_growth, timeout=45)
                continue
            view = None
            if (now >= next_list_click and list_clicks < 2 and self.friend_list_open()
                and self.appear_then_click(self.I_U_ENTER_REALM)):
                list_clicks += 1
                next_list_click = time.monotonic() + 15
        raise GameStuckError('未稳定到达好友的式神育成页，未选择式神')


    @cached_property
    def foster_roster_templates(self):
        import cv2
        from pathlib import Path
        here = Path(__file__).parent
        paths = (
            here / 'utilize/foster-roster-max.png',
            here / 'utilize/foster-diamond-frame.png',
            here.parent / 'Component/ReplaceShikigami/rs/growth-roster-in-use.png',
        )
        images = tuple(cv2.imread(str(p)) for p in paths)
        if any(image is None for image in images):
            raise GameStuckError('寄养候选识别图片不完整，未选择式神')
        return images

    @staticmethod
    def foster_rarity_order(preferred):
        chain = [item for item in (getattr(ShikigamiClass, name, None) for name in FOSTER_FALLBACK_NAMES)
                 if item is not None]
        if preferred in chain:
            return chain[chain.index(preferred):]
        return ([preferred] + chain) if preferred is not None else chain

    @staticmethod
    def _slot_is_empty(image, x, w):
        import cv2
        shape = getattr(image, 'shape', None)
        body_box = clamp_roi(shape, x, 505, x + w, 630)
        edge_box = clamp_roi(shape, x, 505, x + w, 668)
        if body_box is None or edge_box is None:
            return False
        bx1, by1, bx2, by2 = body_box
        ex1, ey1, ex2, ey2 = edge_box
        body_gray = cv2.cvtColor(image[by1:by2, bx1:bx2], cv2.COLOR_BGR2GRAY)
        card_edges = cv2.Canny(cv2.cvtColor(image[ey1:ey2, ex1:ex2], cv2.COLOR_BGR2GRAY), 50, 150)
        return float((card_edges > 0).mean()) < 0.11 and float(body_gray.std()) < 28.0

    def foster_candidate_states(self):
        """在当前稀有度选择栏调用；识别满级、占用、空槽和白色等级数字。"""
        import cv2
        import numpy as np
        maximum, frame, busy = self.foster_roster_templates
        raw_img = getattr(self.device, 'image', None)
        if raw_img is None or getattr(raw_img, 'shape', None) is None or len(raw_img.shape) != 3:
            return {slot: 'unknown' for slot in range(1, 8)}
        image = cv2.cvtColor(raw_img, cv2.COLOR_RGB2BGR)
        img_shape = image.shape
        edges = cv2.Canny(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 40, 110)
        yy, xx = np.indices(edges.shape)
        # 等级数字随式神变化，只比较菱形边框，随后确认内部确有白色等级文字。
        mask = ((abs(xx-18.5) + abs(yy-18.5)) > 11).astype('uint8') * 255
        states = {}
        for slot in range(1, 8):
            x, y, w, h = getattr(self, f'C_SHIKIGAMI_LEFT_{slot}').roi_front
            lvl_box = clamp_roi(img_shape, x - 24, 474, x + 58, 534)
            if lvl_box is None:
                states[slot] = 'unknown'
                continue
            lx1, ly1, lx2, ly2 = lvl_box
            level = image[ly1:ly2, lx1:lx2]
            if (level.shape[0] < maximum.shape[0] or level.shape[1] < maximum.shape[1]
                    or level.shape[0] < edges.shape[0] or level.shape[1] < edges.shape[1]):
                states[slot] = 'unknown'
                continue
            max_score = float(cv2.matchTemplate(level, maximum, cv2.TM_CCOEFF_NORMED).max())
            if max_score >= .82:
                states[slot] = 'max'
                continue
            found = cv2.matchTemplate(
                cv2.Canny(cv2.cvtColor(level, cv2.COLOR_BGR2GRAY), 40, 110),
                edges, cv2.TM_CCORR_NORMED, mask=mask)
            found = np.nan_to_num(found, nan=0, posinf=0, neginf=0)
            _, score, _, pos = cv2.minMaxLoc(found)
            cx, cy = lx1 + pos[0] + 19, ly1 + pos[1] + 19
            col_box = clamp_roi(img_shape, cx - 10, cy - 10, cx + 10, cy + 10)
            if col_box is None:
                states[slot] = 'unknown'
                continue
            colour = cv2.cvtColor(image[col_box[1]:col_box[3], col_box[0]:col_box[2]], cv2.COLOR_BGR2HSV)
            white = int(((colour[:, :, 1] < 95) & (colour[:, :, 2] > 145)).sum())
            green = int(
                ((colour[:, :, 0] >= 35) & (colour[:, :, 0] <= 90)
                 & (colour[:, :, 1] >= 70) & (colour[:, :, 2] >= 90)).sum()
            )
            dig_box = clamp_roi(img_shape, cx - 10, cy - 8, cx + 11, cy + 12)
            # 2026-11-25 角色丙现场帧：3 张 1 级 N 卡边框分 0.489–0.545、白像素 31，
            # 单字“1”笔画细，白像素本来就少；0.50/30 的门槛刚好卡住。放宽后仍由
            # 下面的 OCR 双读数一致把关，不会把非等级区域认成可用。
            if score >= .45 and white < 20 and max_score >= .65 and dig_box is not None:
                from module.ocr.models import get_ocr_model
                digits = image[dig_box[1]:dig_box[3], dig_box[0]:dig_box[2]]
                model = get_ocr_model()
                level_text, confidence = model.ocr_single_line(digits)
                enlarged = cv2.resize(digits, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                checked, checked_confidence = model.ocr_single_line(enlarged)
                if (level_text.strip() == '满' and checked.strip() == '满'
                        and min(confidence, checked_confidence) >= .85):
                    states[slot] = 'max'
                    continue
            # 2026-12-29 现场帧：新抽到的 1 级 N 卡左上角显示绿色「新」角标而非白色数字
            # （实测 max=0.360, edge=0.505, white=4, green=223, 双 OCR 均为 '新' @ 0.991）。
            is_new_lv1 = False
            if score >= .45 and green >= 40 and max_score < .60 and dig_box is not None:
                from module.ocr.models import get_ocr_model
                digits = image[dig_box[1]:dig_box[3], dig_box[0]:dig_box[2]]
                model = get_ocr_model()
                level_text, confidence = model.ocr_single_line(digits)
                enlarged = cv2.resize(digits, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                checked, checked_confidence = model.ocr_single_line(enlarged)
                if (level_text.strip() == '新' and checked.strip() == '新'
                        and min(confidence, checked_confidence) >= .80):
                    is_new_lv1 = True
            if not is_new_lv1:
                if score < .45 or white < 20:
                    states[slot] = 'empty' if self._slot_is_empty(image, x, w) else 'unknown'
                    continue
                if dig_box is None:
                    states[slot] = 'unknown'
                    continue
                # 边框受动画和压缩影响，不能仅凭边缘分数认定可用。读取框内真实等级。
                from module.ocr.models import get_ocr_model
                digits = image[dig_box[1]:dig_box[3], dig_box[0]:dig_box[2]]
                model = get_ocr_model()
                level_text, confidence = model.ocr_single_line(digits)
                enlarged = cv2.resize(digits, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                checked, checked_confidence = model.ocr_single_line(enlarged)
                level_text = level_text.strip()
                # 小字号在原始帧上的分数偏低；原图、放大图必须同读出合法等级，外层还会核对两帧状态。
                # 2026-11-25 & 2026-12-18 现场帧：1 级 N 卡（max_score=0.300, white=31）双读数一致
                # 均为 "1"，但放大图单字置信度为 0.581；当明确非满级（max_score < 0.50）时，
                # 放宽双读数门槛到 0.45，满级卡（max_score >= 0.95, white <= 1）绝不会误判。
                min_conf = .45 if max_score < .50 else .60
                if (min(confidence, checked_confidence) < min_conf or checked.strip() != level_text
                        or not re.fullmatch(r'(?:[1-9]|[1-5][0-9])', level_text)):
                    states[slot] = 'unknown'
                    continue
            centre = x + w // 2
            lbl_box = clamp_roi(img_shape, centre + 1, 571, centre + 66, 648)
            if lbl_box is None:
                states[slot] = 'unknown'
                continue
            label = image[lbl_box[1]:lbl_box[3], lbl_box[0]:lbl_box[2]]
            if label.shape[0] < busy.shape[0] or label.shape[1] < busy.shape[1]:
                states[slot] = 'unknown'
                continue
            states[slot] = ('busy' if cv2.matchTemplate(
                label, busy, cv2.TM_CCOEFF_NORMED).max() > .78 else 'available')
        return states

    @staticmethod
    def choose_foster_candidate(preferred, states):
        return _choose_foster_candidate(preferred, states)

    FOSTER_NO_CARD_BACKOFF_MINUTES = (30, 60, 90)

    def _foster_no_card_backoff_minutes(self) -> int:
        pid = getattr(getattr(self, 'config', None), 'config_name', '') or ''
        if not pid:
            return self.FOSTER_NO_CARD_BACKOFF_MINUTES[0]
        try:
            from module.role_store import database
            with database() as db:
                rows = db.execute(
                    """
                    SELECT h.status FROM history AS h
                    JOIN workspace AS w ON w.account=h.a AND w.zone=h.zone
                    WHERE w.id=? AND h.task='KekkaiUtilize' AND h.status != '待核对'
                    ORDER BY h.stamp DESC, h.rowid DESC LIMIT 5
                    """,
                    (pid,),
                ).fetchall()
            consecutive = 0
            for row in rows:
                status = row[0] if isinstance(row, (tuple, list)) else row['status']
                if not str(status or '').startswith('未找到符合条件的可寄养卡'):
                    break
                consecutive += 1
            idx = min(consecutive, len(self.FOSTER_NO_CARD_BACKOFF_MINUTES) - 1)
            return self.FOSTER_NO_CARD_BACKOFF_MINUTES[idx]
        except Exception:
            return self.FOSTER_NO_CARD_BACKOFF_MINUTES[0]

    def defer_foster_no_candidate(self, reason, *, no_shikigami: bool = False):
        if no_shikigami:
            self.result_message = reason + '，已安排一天后复查'
            target = datetime.now() + timedelta(days=1)
        else:
            minutes = self._foster_no_card_backoff_minutes()
            self.result_message = f'{reason}，已安排 {minutes} 分钟后复查'
            target = datetime.now() + timedelta(minutes=minutes)
        logger.info(self.result_message)
        self.set_next_run(task='KekkaiUtilize', server=False, target=target)
        self.goto_realm()
        return False

    def submit_foster(self, order, shikigami_class):
        buttons = [getattr(self, f'C_SHIKIGAMI_LEFT_{i}') for i in range(1, 8)]
        if not 1 <= order <= len(buttons):
            raise ValueError('无效的寄养式神位置')
        # 选择、确认、回自己的寄养位核验是单向步骤；提交后不能换一个式神重试。
        deadline = time.monotonic() + 65
        selected = confirmed = 0
        next_select = last_confirm = 0
        dialog_clicks = {}
        previous_states = None
        empty_since = None
        chosen = None
        while time.monotonic() < deadline:
            self.screenshot()
            now = time.monotonic()
            # 候补式神会叠加第二层「是否育成候补式神」(I_UI_CONFIRM)，
            # 此时底层「确认寄养所选式神？」(I_U_CONFIRM_SMALL) 变暗但仍可匹配，
            # 必须优先点击上层弹窗，并按弹窗分别记录点击次数避免误重提或卡死。
            dialog = selected and next((item for item in (
                self.I_UI_CONFIRM, self.I_UI_CONFIRM_SAMLL, self.I_U_CONFIRM_SMALL)
                if self.appear(item)), None)
            if dialog:
                dkey = id(dialog)
                clicks = dialog_clicks.get(dkey, 0)
                can_click = (
                    (clicks == 0 and (not confirmed or now - last_confirm >= 1.5))
                    or (clicks == 1 and now - last_confirm >= 10)
                )
                if can_click:
                    self.click(dialog)
                    dialog_clicks[dkey] = clicks + 1
                    confirmed += 1
                    last_confirm = now
                    logger.info('已点击寄养确认，等待结果，只回自己的寄养位核对')
                continue
            if confirmed:
                if now-last_confirm >= 5:
                    return True
                continue
            selected_filter = getattr(self, f'I_RS_{shikigami_class.value}_SELECTED')
            available = (self.can_choose_foster() and self.appear(selected_filter)
                         and not self.rarity_menu_open())
            if not available:
                if selected and now >= next_select:
                    return True
                if not selected:
                    return False
                continue
            if now < next_select:
                continue
            if chosen is None:
                states = self.foster_candidate_states()
                if states != previous_states:
                    previous_states = states
                    empty_since = None
                    continue
                if all(state == 'unknown' for state in states.values()):
                    empty_since = None
                    continue
                chosen = self.choose_foster_candidate(order, states)
                if chosen is None and 'unknown' in states.values():
                    # 仍有无法识别的候选时继续只读确认，不能当作无候选而跳过。
                    empty_since = None
                    continue
                if chosen is None:
                    if all(state == 'empty' for state in states.values()):
                        if empty_since is None:
                            empty_since = now
                            continue
                        if now - empty_since < 3.0:
                            continue
                    logger.info(f'当前可见 {shikigami_class.value} 卡均已满级、占用或无更多式神，停止本稀有度重试')
                    return 'no_shikigami'
                empty_since = None
                if chosen != order:
                    reason = {'max': '已满级', 'busy': '已占用', 'empty': '无式神',
                              'unknown': '未确认可用'}[states[order]]
                    logger.info(f'首选第 {order} 个 {shikigami_class.value} 卡{reason}，改选第 {chosen} 个未满级 {shikigami_class.value} 卡')
            if selected >= 2:
                logger.info('未出现提交确认，回自己的寄养位核对')
                return True
            if selected:
                # 点选后列表可能重新排序；原位置不再可用就先核对结果，不能接着换选。
                if self.foster_candidate_states().get(chosen) != 'available':
                    return True
            self.foster_selection_attempted = True
            self.click(buttons[chosen-1])
            selected += 1
            next_select = now + 9
            logger.info(f'已选择第 {chosen} 个式神，等待寄养确认')
        if confirmed:
            raise GameStuckError('寄养确认弹窗持续未关闭，请核对游戏连接；未再次提交')
        if not selected and chosen is None:
            raise GameStuckError(f'未能稳定识别 {shikigami_class.value} 卡候选等级，未选择式神')
        return bool(selected)

    RESOURCE_PRESETS = RESOURCE_PRESETS
    MAX_RESOURCE_INDEX = MAX_RESOURCE_INDEX

    @staticmethod
    def _is_taiko_first_rule(rule) -> bool:
        return is_taiko_first_rule(rule)

    def _current_utilize_rule(self):
        cfg = getattr(getattr(getattr(self, 'config', None), 'kekkai_utilize', None), 'utilize_config', None)
        return getattr(cfg, 'utilize_rule', UtilizeRule.DEFAULT)

    @classmethod
    def _pick_optimal_resource(cls, rule, ap_max: int, jade_max: int):
        """按收益档位选出最佳结界卡；同档位时依规则偏好决定斗鱼或太鼓优先。"""
        return decide_optimal_resource(rule, ap_max, jade_max, log=logger)

    @classmethod
    def _should_early_stop(cls, rule, card_type: str, card_value: int, current_max: int) -> bool:
        """同档优先太鼓时遇到 151 斗鱼不提前截断，继续寻找可能存在的 76 太鼓。"""
        return should_early_stop(rule, card_type, card_value, current_max)

    def _select_optimal_resource_card(self):
        """整合后的智能选卡主逻辑（无嵌套函数版）"""
        rule = self._current_utilize_rule()
        self.screenshot()

        # 第一阶段：初始记录获取
        if self.ap_max_num == 0 and self.jade_max_num == 0:
            logger.hr('第一阶段：初始记录获取', 2)
            if self._current_select_best():
                logger.info(f'已识别最高档候选卡，准备进入好友结界')
                self.ap_max_num, self.jade_max_num = 0, 0
                return True
            logger.info(f'📝 记录最佳值 | 斗鱼:{self.ap_max_num} 太鼓:{self.jade_max_num}')
            return False

        logger.hr('第二阶段：资源优先级判断', 2)
        picked = self._pick_optimal_resource(rule, self.ap_max_num, self.jade_max_num)
        if picked is None:
            logger.warning('🔄 斗鱼和太鼓均低于预设，重置初始记录')
            self.ap_max_num, self.jade_max_num = 0, 0
            return False

        res_type, target = picked
        logger.info(f'⚖️ 选择{res_type}卡 | 目标: {target}')

        # 第三阶段：执行选卡操作
        logger.hr('第三阶段：执行选卡操作', 2)
        if self._current_select_best(res_type, target, selected_card=True):
            logger.info(f'✅ {res_type}卡确认成功，重置状态')
            self.ap_max_num, self.jade_max_num = 0, 0
            self._confirm_fallback_attempts = 0
            return True

        # 目标卡在第一阶段到第三阶段期间可能刚被别人抢走：不要直接整表判无卡，
        # 按第三阶段实测到的同类次优值（严格低于已消失的 target）降级复选，并保留另一资源记录。
        observed = int(getattr(self, '_last_confirm_observed_max', 0) or 0)
        downgraded = observed if 0 < observed < target else 0
        if res_type == '斗鱼':
            self.ap_max_num = downgraded
        elif res_type == '太鼓':
            self.jade_max_num = downgraded
        fallback_attempts = int(getattr(self, '_confirm_fallback_attempts', 0) or 0)
        if (
            fallback_attempts < 2
            and (self.ap_max_num > 0 or self.jade_max_num > 0)
            and self._pick_optimal_resource(rule, self.ap_max_num, self.jade_max_num) is not None
        ):
            self._confirm_fallback_attempts = fallback_attempts + 1
            logger.warning(
                f'❌ {res_type}@{target} 已消失，按本轮实测次优候选降级复选'
                f'（第 {self._confirm_fallback_attempts}/2 次 | 斗鱼:{self.ap_max_num} 太鼓:{self.jade_max_num}）'
            )
            return False

        logger.warning(f'❌ {res_type}卡确认失败，重置状态')
        self.ap_max_num, self.jade_max_num = 0, 0
        return False

    def _current_select_best(self, best_card_type=None, best_card_num=0, selected_card=False):
        """结界卡选择核心逻辑（集成版）
        功能：滑动屏幕寻找最优资源卡，支持两种模式：
        - 探索模式：记录当前遇到的最佳结界卡数值
        - 确认模式：根据给定条件选择指定类型结界卡

        :param best_card_type: 目标卡类型('太鼓'/'斗鱼')
        :param best_card_num:  要求的最低数值
        :param selected_card:  是否处于确认选择模式
        :return: 找到符合条件返回True，否则None
        """
        if not isinstance(getattr(self, 'excluded_friends', None), set):
            self.excluded_friends = set()
        # ============== 配置常量 ==============#
        RESOURCE_CONFIG = {
            '斗鱼': {'max': 151, 'record_attr': 'ap_max_num'},
            '太鼓': {'max': 76, 'record_attr': 'jade_max_num'}
        }
        MAX_SWIPES = 20  # 最大滑动次数
        CONSEC_MISS = 2  # 允许连续无卡次数（连续 3 次无卡即早停）
        TIMEOUT = 180  # 包含好友列表滑动和识别用时

        # ============== 初始化阶段 ==============#
        logger.info(f'启动{"探索模式" if not selected_card else f"确认模式 | 目标: {best_card_type} @ {best_card_num}"}')
        rule = self._current_utilize_rule()
        timer = Timer(TIMEOUT).start()
        miss_count = 0  # 连续无卡计数器
        seen_in_pass: set[bytes] = set()
        prev_page_avatars: frozenset[bytes] | None = None
        if selected_card:
            self._last_confirm_observed_max = 0

        def _row_avatar_hash(frame_img, area) -> bytes | None:
            import cv2
            import numpy as np
            y = int(area[1] + area[3] / 2)
            av_box = clamp_roi(getattr(frame_img, 'shape', None), 244, y - 16, 274, y + 16)
            if av_box is None:
                return None
            avatar = frame_img[av_box[1]:av_box[3], av_box[0]:av_box[2]]
            grey = cv2.resize(cv2.cvtColor(avatar, cv2.COLOR_RGB2GRAY), (8, 8))
            return np.packbits(grey > grey.mean()).tobytes()

        # ============== 主滑动循环 ==============#
        for swipe_count in range(MAX_SWIPES + 1):
            # 超时检测
            if timer.reached():
                logger.warning('⏰ 操作超时，终止流程')
                return None

            # ------ 步骤1: 截图识别结界卡 ------#
            self.screenshot()
            list_image = self.device.image
            cards = dedupe_card_rows(self.order_targets.find_everyone(list_image))

            # 处理无卡情况
            if not cards:
                miss_count += 1
                logger.info(f'第{swipe_count}次滑动 | 未检测到结界卡' if swipe_count > 0 else '初始界面 | 未检测到结界卡')
                # 连续无卡超过阈值则终止
                if miss_count > CONSEC_MISS:
                    logger.info(f'本轮列表扫描结束：连续 {miss_count} 次未读到结界卡，继续按已记录的候选处理')
                    return None
                # 执行滑动操作
                self.perform_swipe_action()
                continue

            miss_count = 0  # 重置无卡计数器

            # 计算当前屏全部检测行的头像指纹，用于检测列表滑到底部（避免反复重扫末页直到超时）
            row_hashes = [_row_avatar_hash(list_image, area) for _, _, area in cards]
            page_avatars = frozenset(h for h in row_hashes if h is not None)
            if swipe_count > 0 and page_avatars and page_avatars == prev_page_avatars:
                logger.info(f'第{swipe_count}次滑动 | 好友列表已到底部（画面未变化），结束扫描')
                return None
            if page_avatars:
                prev_page_avatars = page_avatars

            # ------ 步骤2: 处理识别到的结界卡 ------
            cards_list = [target for target, _, _ in cards]
            logger.info((f'第{swipe_count}次滑动' if swipe_count > 0 else '初始界面') + f' | 检测到结界卡：{cards_list}')

            # 遍历所有结界卡（已按位置排序）
            for (target_name, _, area), avatar_hash in zip(cards, row_hashes):
                if timer.reached():
                    logger.warning('⏰ 操作超时，终止流程')
                    return None
                if not should_inspect_card_template(
                    target_name,
                    rule=rule,
                    selected_card=selected_card,
                    best_card_type=best_card_type,
                    ap_max=self.ap_max_num,
                    jade_max=self.jade_max_num,
                ):
                    continue
                if avatar_hash is not None:
                    if avatar_hash in self.excluded_friends or avatar_hash in seen_in_pass:
                        continue
                    seen_in_pass.add(avatar_hash)
                    self.candidate_friend = avatar_hash
                else:
                    self.candidate_friend = None
                # 设置点击区域并获取结界卡详情（复用 list_image 省去每卡一次冗余截图）
                self.C_SELECT_CARD.roi_front = area
                self.click(self.C_SELECT_CARD)
                time.sleep(0.65)  # 等待结界卡详情加载

                # 解析结界卡类型和数值；已知非目标卡（金币/随机奖励/经验等）立即跳过，
                # 仅在识别为空/未知时补等 0.4s 重读一次，避免无效等待和日志刷屏。
                card_type, card_value = self.check_card_num()
                if card_type == 'ignored':
                    continue
                if card_type == 'unknown' or card_value <= 0:
                    time.sleep(0.4)
                    card_type, card_value = self.check_card_num()

                # 跳过无效或非目标结界卡
                if card_type in ('unknown', 'ignored') or card_value <= 0 or card_type not in RESOURCE_CONFIG:
                    if card_type != 'ignored':
                        logger.info(f'⏭️ 跳过无效卡: {card_type}@{card_value}')
                    continue

                friend_key = self._utilize_friend_key(avatar_hash)
                if not self._cross_role_allows_candidate(card_type, card_value, friend_key):
                    logger.info(f'⏭️ 跨号优先规则跳过候选卡: {card_type}@{card_value}')
                    continue

                # ====== 模式分支处理 ======#
                current_max = RESOURCE_CONFIG[card_type]['max']
                record_attr = RESOURCE_CONFIG[card_type]['record_attr']
                current_record = getattr(self, record_attr, 0)
                logger.info(f'🔍 识别卡片: {card_type} | 当前值: {card_value}, 最优值: {current_record}')

                # 更新最佳记录
                if card_value > current_record:
                    logger.info(f'📈 更新记录: {card_type} | {current_record} → {card_value}')
                    setattr(self, record_attr, card_value)

                if selected_card:  # 确认选择模式
                    if card_type == best_card_type and card_value > int(getattr(self, '_last_confirm_observed_max', 0) or 0):
                        self._last_confirm_observed_max = card_value
                    # 检查是否符合选择条件
                    if (card_type == best_card_type) and (card_value >= best_card_num):
                        logger.info(f'已核对候选卡: {card_type} | 当前值: {card_value} ≥ 目标值: {best_card_num}')
                        self._last_utilized_card = {
                            'card_type': card_type,
                            'hourly_rate': int(card_value),
                            'friend_key': friend_key,
                        }
                        self.save_image(push_flag=False, wait_time=0, content=f'已核对候选卡（{card_type}: {card_value}）')
                        return True
                else:  # 探索记录模式
                    # 发现最高优先级满档卡直接返回
                    if self._should_early_stop(rule, card_type, card_value, current_max):
                        message = f'找到最高档候选卡 | {card_type}: {card_value}'
                        logger.info(message)
                        self._last_utilized_card = {
                            'card_type': card_type,
                            'hourly_rate': int(card_value),
                            'friend_key': friend_key,
                        }
                        self.save_image(push_flag=False, wait_time=0, content=message)
                        return True

            # ------ 步骤3: 滑动到下一屏 ------#
            self.perform_swipe_action()

        # ============== 终止处理 ==============#
        logger.warning(f'⚠️ 已达到最大滑动次数{MAX_SWIPES}, 终止流程')
        return None

    def perform_swipe_action(self):
        """统一滑动操作"""
        duration = 1.2
        safe_pos_x = random.randint(340, 600)
        safe_pos_y = random.randint(500, 565)
        p1 = (safe_pos_x, safe_pos_y)
        p2 = (safe_pos_x, safe_pos_y - 416)
        logger.info('滑动 %s → %s，耗时 %s 秒' % (point2str(*p1), point2str(*p2), duration))
        self.device.swipe_adb(p1, p2, duration=duration)

        # self.swipe(self.S_U_UP, duration=1, wait_up_time=1)
        self.device.click_record_clear()
        time.sleep(0.65)

    def check_card_num(self) -> tuple[str, int]:
        """优化版数值提取方法，返回结界卡类型及对应数值"""
        self.screenshot()
        # OCR识别
        raw_text = self.O_CARD_NUM.ocr(self.device.image)
        if is_ignored_card_text(raw_text):
            logger.info(f'⏭️ 非目标结界卡，跳过: {raw_text}')
            return 'ignored', 0
        card_type, value = parse_card_num_text(raw_text)
        if card_type == 'unknown':
            logger.warning(f'结界卡类型识别失败，原始内容: {raw_text}')
            return 'unknown', 0
        if value <= 0:
            self.push_notify(content=f'数值异常: {raw_text} -> 解析值: {value}')
            return card_type, 0
        return card_type, value

    def back_guild(self):
        """从自己的结界逐层返回，避免加载期间又点一次返回而越过寮大厅。"""
        deadline = time.monotonic() + 110
        next_click = 0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_GUILD_REALM) or self.appear(self.I_GUILD_INFO):
                return
            if time.monotonic() < next_click:
                continue
            if (self.appear_then_click(self.I_PLANT_TREE_CLOSE)
                or self.appear_then_click(self.I_UI_BACK_RED)
                or self.appear_then_click(self.I_UI_BACK_BLUE)
                or self.appear_then_click(self.I_UI_BACK_YELLOW)):
                next_click = time.monotonic() + 4.5
        raise GameStuckError('从结界返回时未能确认阴阳寮大厅')

if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    c = Config('switch')
    d = Device(c)
    t = ScriptTask(c, d)
    for i in range(10):
        t.perform_swipe_action()
    t.recive_guild_ap_or_assets()
    # t.check_utilize_add()
    # t.check_card_num('勾玉', 67)
    # t.screenshot()
    # print(t.appear(t.I_BOX_EXP, threshold=0.6))
    # print(t.appear(t.I_BOX_EXP_MAX, threshold=0.6))