# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import re
import time
from time import sleep

from enum import Enum
from cached_property import cached_property
from datetime import datetime, timedelta

from module.logger import logger
from module.exception import GameStuckError, TaskEnd
from module.base.timer import Timer

from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.DemonEncounter.config import BossType, DemonEncounter, convert_to_general_battle_config
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.courtyard_hud import town_landmarks
from tasks.GameUi.page import page_town, page_demon_encounter_realworld, page_shikigami_records
from tasks.DemonEncounter.assets import DemonEncounterAssets
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.DemonEncounter.data.answer import Answer


class LanternClass(Enum):
    BATTLE = 0  # 打怪  --> 无法判断因为怪的图片不一样，用排除法
    BOX = 1  # 开宝箱
    MAIL = 2  # 邮件答题
    REALM = 3  # 打结界
    EMPTY = 4  # 空
    MYSTERY = 5  # 神秘任务
    BOSS = 6  # 大鬼王


class ScriptTask(GameUi, GeneralBattle, DemonEncounterAssets, SwitchSoul):
    conf: DemonEncounter = None
    unstarted_boss = '现世探索剩余 0/4；首领次数未读清，未发起挑战'
    remaining_boss_marker = '15 分钟后继续剩余首领'
    unverified_boss_retry_marker = '15 分钟后复查剩余首领'
    MAX_UNVERIFIED_BOSS_RETRIES = 2
    saved_lantern_warnings = None
    resume_remaining_boss = False
    previous_boss_remaining = None
    unverified_boss_retries = 0

    def _dismiss_blocking_overlay(self) -> bool:
        """清理覆盖在逢魔地图上的登录推广页、公告等顶层弹窗（避免遮挡次数读数与返回按钮）。"""
        img = getattr(getattr(self, 'device', None), 'image', None)
        if img is None or getattr(img, 'shape', None) is None or len(img.shape) != 3:
            return False
        try:
            import numpy as np
            from module.login_notices import _login_close, _notice
            bgr = np.ascontiguousarray(img[:, :, ::-1])
            hit = _login_close(bgr) or _notice(bgr)
        except Exception:
            return False
        if hit is None:
            return False
        label, point = hit
        logger.info(f'逢魔之时：检测到遮挡弹窗「{label}」，点击关闭 {point}')
        self.device.click(x=int(point[0]), y=int(point[1]), control_name=label)
        time.sleep(1.0)
        return True

    def _register_unknown_closers(self):
        nav = getattr(self, 'navigator', None)
        closers = getattr(nav, 'local_unknown_closers', None)
        if isinstance(closers, list) and self._dismiss_blocking_overlay not in closers:
            closers.insert(0, self._dismiss_blocking_overlay)

    def resume_unstarted_boss(self, saved_result):
        # 接受本日“四次探索用完、首领未发起”、“大退托管后仍有剩余首领”或“同日首领复查”的结果，跳过重复探索。
        previous = str(saved_result or '').partition('；收尾未完成')[0]
        if previous == self.unstarted_boss:
            self.saved_lantern_warnings = []
            self.resume_remaining_boss = False
            self.previous_boss_remaining = None
            self.unverified_boss_retries = 0
        elif previous.startswith(self.unstarted_boss + '；'):
            self.saved_lantern_warnings = [previous[len(self.unstarted_boss) + 1:]]
            self.resume_remaining_boss = False
            self.previous_boss_remaining = None
            self.unverified_boss_retries = 0
        elif self.remaining_boss_marker in previous:
            self.saved_lantern_warnings = []
            self.resume_remaining_boss = True
            self.unverified_boss_retries = 0
            m = re.search(r'原剩余\s*(\d+)\s*/\s*(\d+)', previous)
            self.previous_boss_remaining = int(m.group(1)) if m else None
            tail = previous.split(self.remaining_boss_marker, 1)[1]
            if tail.startswith('；') and tail[1:]:
                self.saved_lantern_warnings = [tail[1:]]
        elif self.unverified_boss_retry_marker in previous:
            self.saved_lantern_warnings = []
            self.resume_remaining_boss = True
            self.previous_boss_remaining = None
            m = re.search(r'第\s*(\d+)\s*/\s*\d+\s*次', previous)
            self.unverified_boss_retries = int(m.group(1)) if m else 1
            tail = previous.split(self.unverified_boss_retry_marker, 1)[1]
            tail = re.sub(r'^[（(]第\s*\d+\s*/\s*\d+\s*次[）)]', '', tail)
            if tail.startswith('；') and tail[1:]:
                self.saved_lantern_warnings = [tail[1:]]

    def _retry_unverified_boss_or_finish(self):
        """21:55 窗口内首领结果未核实时安排 15 分钟后复查（最多 2 次），不再直接顺延到次日漏打。"""
        now = datetime.now()
        next_target = now + timedelta(minutes=15)
        window_close = now.replace(hour=21, minute=55, second=0, microsecond=0)
        next_retry = int(getattr(self, 'unverified_boss_retries', 0) or 0) + 1
        if next_retry <= self.MAX_UNVERIFIED_BOSS_RETRIES and next_target < window_close:
            message = (
                f'现世探索剩余 0/4；首领结果未核实，'
                f'{self.unverified_boss_retry_marker}（第 {next_retry}/{self.MAX_UNVERIFIED_BOSS_RETRIES} 次）'
            )
            if getattr(self, 'lantern_warnings', None):
                message += '；' + '、'.join(dict.fromkeys(self.lantern_warnings))
            self.result_message = message
            logger.warning(message)
            self.set_next_run(task='DemonEncounter', target=next_target, server=False)
            raise TaskEnd('DemonEncounter')
        self.finish_daily('现世探索剩余 0/4；首领结果未核实，按失败间隔复查', False)

    def _finish_force_quit_boss(self, before):
        current, total = before if before is not None else (1, 1)
        now = datetime.now()
        next_target = now + timedelta(minutes=15)
        window_close = now.replace(hour=21, minute=55, second=0, microsecond=0)
        should_followup = (
            before is not None
            and current > 1
            and (self.previous_boss_remaining is None or current < self.previous_boss_remaining)
            and next_target < window_close
        )
        base_msg = f'现世探索剩余 0/4；首领已进战大退托管（原剩余 {current}/{total}，奖励由邮箱发放）'
        if should_followup:
            message = f'{base_msg}；{self.remaining_boss_marker}'
            if getattr(self, 'lantern_warnings', None):
                message += '；' + '、'.join(dict.fromkeys(self.lantern_warnings))
            self.result_message = message
            logger.info(message)
            self.set_next_run(task='DemonEncounter', target=next_target, server=False)
            raise TaskEnd('DemonEncounter')
        self.finish_daily(base_msg, True)

    def run(self):
        self.conf = self.config.demon_encounter
        if not self.check_time():
            logger.warning('Time is not right')
            raise TaskEnd('DemonEncounter')
        self._register_unknown_closers()
        # 切换御魂
        soul_config = self.config.demon_encounter.demon_soul_config
        best_soul_config = self.config.demon_encounter.best_demon_soul_config
        if soul_config.enable or best_soul_config.enable:
            self.goto_page(page_shikigami_records)
            self.checkout_soul()
        self.goto_page(page_demon_encounter_realworld)
        # 右下角是探索次数，顶部是首领挑战次数。两者独立结算。
        self.lantern_warnings = list(self.saved_lantern_warnings or ())
        self._lantern_boss_before = None
        if self.saved_lantern_warnings is None:
            lantern_outcome = self.execute_lantern()
            if lantern_outcome == 'force_quit':
                self._finish_force_quit_boss(self._lantern_boss_before)
            self.goto_page(page_demon_encounter_realworld)
        elif self.resume_remaining_boss:
            logger.info('本日四次探索已核实，继续挑战剩余逢魔首领')
        else:
            logger.info('本日四次探索已核实，这次只补尚未发起的首领挑战')
        before = self.read_boss_count()
        if before is None:
            self.finish_daily(self.unstarted_boss, False)
        current, total = before
        if self.saved_lantern_warnings is not None:
            if not self.resume_remaining_boss and current != total:
                # 用户也可能从其他设备打过首领。非双次续排场景下仅在挑战次数仍满时补一次。
                self.finish_daily(f'本轮只补首领；游戏内剩余 {current}/{total}，已停止补挑战', False)
            for _ in range(2):
                self.screenshot()
                if not self.appear(self.I_DE_LOCATION) or self.O_DE_COUNTER.ocr(self.device.image) != (0, 4, 4):
                    self.finish_daily('本轮只补首领；未能核实探索剩余 0/4，未发起挑战', False)
                time.sleep(.5)
        if current == 0:
            self.finish_daily(f'现世探索剩余 0/4；首领剩余 0/{total}，本轮未发起挑战', True)

        boss_outcome = self.execute_boss()
        if boss_outcome == 'force_quit':
            self._finish_force_quit_boss(before)
        self.goto_page(page_demon_encounter_realworld)
        after = self.read_boss_count()
        if after is None or after[1] != total or after[0] >= current:
            self._retry_unverified_boss_or_finish()
        self.finish_daily(f'现世探索剩余 0/4；首领挑战已核实，剩余次数 {current}/{total} → {after[0]}/{total}', True)

    def finish_daily(self, message: str, success: bool):
        if self.lantern_warnings:
            success = False
            message += '；' + '、'.join(dict.fromkeys(self.lantern_warnings))
        self.result_message = message
        (logger.info if success else logger.warning)(message)
        self.set_next_run(task='DemonEncounter', success=success, finish=False)
        raise TaskEnd('DemonEncounter')

    def read_map_boss_counter(self):
        current, _, total = self.O_DE_CHALLENGE_COUNT.ocr(self.device.image)
        if total > 0 and 0 <= current <= total:
            return current, total
        # 部分画面窄框只读出一个数字。完整标签和分隔符都匹配时才采信。
        from module.ocr.models import get_ocr_model
        crop = self.device.image[67:102, 530:756, ::-1].copy()
        text, score = get_ocr_model().ocr_single_line(crop)
        match = re.fullmatch(r'今日挑战次数[:：]([0-9]{1,2})[/／]([0-9]{1,2})', text.replace(' ', ''))
        if match and score >= .86:
            current, total = map(int, match.groups())
            if 0 <= current <= total and total > 0:
                return current, total
        return None

    def read_boss_count(self):
        deadline = time.monotonic() + 25
        previous = None
        town_frames = 0
        empty_map_frames = 0
        reentered = False
        while time.monotonic() < deadline:
            self.screenshot()
            count = None
            if self.appear(self.I_DE_LOCATION):
                town_frames = 0
                count = self.read_map_boss_counter()
                if count is not None:
                    empty_map_frames = 0
                    if previous == count:
                        logger.info(f'首领今日剩余挑战次数 {count[0]}/{count[1]}')
                        return count
                else:
                    empty_map_frames += 1
                    if empty_map_frames >= 3 and self._dismiss_blocking_overlay():
                        empty_map_frames = 0
                        previous = None
                        continue
            elif not reentered and town_landmarks(self):
                town_frames += 1
                if town_frames >= 2:
                    # 战斗收尾可能先闪过地图，再退回町中。沿已有导航重新进图一次。
                    logger.info('核对次数时已退回町中，重新进入逢魔地图')
                    self.goto_page(page_demon_encounter_realworld)
                    reentered = True
                    deadline = time.monotonic() + 25
            else:
                town_frames = 0
                if self._dismiss_blocking_overlay():
                    previous = None
                    continue
            previous = count
            time.sleep(.7)
        return None

    def checkout_soul(self):
        """
        切换御魂
        """
        select_best_demon = getattr(self.conf.best_demon_boss_config, f'{self.boss_type}_select', False)
        if select_best_demon:
            raw = getattr(self.conf.best_demon_soul_config, self.boss_type, '')
        else:
            raw = getattr(self.conf.demon_soul_config, self.boss_type, '')
        if not isinstance(raw, str) or ',' not in raw:
            logger.error(f'Unknown switch soul conf: raw[{raw!r}]')
            return
        group, team = (part.strip() for part in raw.split(',', 1))
        if group and team:
            self.run_switch_soul_by_name(group, team)
            return
        logger.error(f'Unknown switch soul conf: group[{group}], team[{team}]')

    def execute_boss(self):
        """
        打boss
        :return:
        """
        logger.hr('开始首领挑战', 1)

        def find_boss():
            search_button = self.I_DE_BOSS_BEST if self.best_demon_enable else self.I_DE_BOSS
            boss_name = '极逢魔首领' if self.best_demon_enable else '普通逢魔首领'
            find_deadline = time.monotonic() + 240

            # 每轮搜索前若中央有未购买的宝箱展示, 先点左下角定位(小指针)把它挪开;
            # 一整轮(2次搜索)都没找到则重进逢魔之时清状态, 最多3轮。
            for reenter_round in range(1, 4):
                if time.monotonic() >= find_deadline:
                    raise GameStuckError(f'Searching for {boss_name} exceeded 240s deadline')
                self.screenshot()
                if self.appear(self.I_DE_BOX_CENTER):
                    logger.info(
                        f'Box display at map center, click location to reset view '
                        f'(round {reenter_round}/3)'
                    )
                    self.appear_then_click(self.I_DE_LOCATION, interval=2)
                    time.sleep(1)

                # 最多重新执行三轮“逢魔/极逢魔 -> 地图中央首领”的完整流程。
                for search_attempt in range(1, 4):
                    if time.monotonic() >= find_deadline:
                        raise GameStuckError(f'Searching for {boss_name} exceeded 240s deadline')
                    self.device.click_record_clear()
                    self.screenshot()
                    if self.appear(self.I_BOSS_FIRE) or self.appear(self.I_BEST_BOSS_FIRE):
                        return True
                    # 没找到boss但地图中央出现宝箱, 导致点击宝箱出现50勾玉购买界面(事后补救)
                    if self.appear(self.I_JADE_50):
                        self.ui_click_until_smt_disappear(self.I_DE_FIND, self.I_JADE_50, interval=1, timeout=15)
                        continue
                    search_wait = time.monotonic() + 6
                    clicked_search = False
                    while time.monotonic() < search_wait:
                        if self.appear(search_button):
                            self.click(search_button)
                            clicked_search = True
                            break
                        time.sleep(0.3)
                        self.screenshot()
                    if not clicked_search:
                        raise GameStuckError(f'Cannot find {boss_name} search button')
                    logger.info(
                        f'Finding {boss_name}, attempt {search_attempt}/3 '
                        f'(re-enter round {reenter_round}/3)...'
                    )
                    time.sleep(1)

                    # 每轮点击地图中央框选的红色“集结”区域至多三次，
                    # 每次等待集结挑战标志5秒。
                    for center_attempt in range(1, 4):
                        self.click(self.C_DM_BOSS_CLICK, interval=2)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            self.screenshot()
                            if self.appear(self.I_BOSS_FIRE) or self.appear(self.I_BEST_BOSS_FIRE):
                                logger.info(
                                    f'{boss_name} gather appeared after center click '
                                    f'{center_attempt}/3'
                                )
                                return True
                            time.sleep(0.2)
                        logger.warning(
                            f'{boss_name} gather did not appear after center click '
                            f'{center_attempt}/3'
                        )

                    # 本轮失败，返回逢魔地图，重新点击逢魔/极逢魔进行下一轮搜寻。
                    self.screenshot()
                    if self.appear(self.I_UI_BACK_RED):
                        self.appear_then_click(self.I_UI_BACK_RED, interval=2)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            self.screenshot()
                            if self.appear(search_button):
                                break
                            time.sleep(0.2)

                # 3次搜索都没找到: 重进地图清状态, 最多3轮
                logger.info(f'Boss not found, re-enter demon encounter map (round {reenter_round}/3)')
                self.goto_page(page_town)
                self.goto_page(page_demon_encounter_realworld)

            raise GameStuckError(
                f'Cannot enter {boss_name} after 3 re-enter rounds'
            )

        fail_count = 0
        while True:
            if fail_count >= 5:
                self.finish_daily('现世探索剩余 0/4；五次首领集结均已满员', False)
            if not find_boss():
                continue
            if self.join_boss():
                break
            fail_count += 1

        logger.info('进入首领结果核对流程')
        time.sleep(5)
        saved_timer = self.device.stuck_timer_long
        # 小车队（<6 人）极·逢魔单局可达 9~13 分钟；放宽长战斗卡死阈值至 780s（外层仍有 18 分钟总超时兜底）。
        self.device.stuck_timer_long = Timer(780, count=780).start()
        try:
            return self.wait_boss_battle()
        finally:
            self.device.stuck_timer_long = saved_timer
            saved_timer.reset()

    def _force_quit_enabled(self) -> bool:
        fq = getattr(self.conf, 'fast_quit_config', None)
        return bool(getattr(fq, 'force_quit_after_battle', False))

    def boss_fight_visible(self):
        # 集结倒计时可能很短，下一帧已进入准备、战斗或结算，不能只等集结标志。
        return (self.appear(self.I_PREPARE_HIGHLIGHT)
                or self.appear(self.I_PREPARE_DARK)
                or self.is_in_real_battle(False)
                or self.appear(self.I_DE_WIN)
                or self.appear(self.I_WIN)
                or self.appear(self.I_FALSE)
                or self.appear(self.I_REWARD))

    def boss_wait_failed(self, message):
        from pathlib import Path
        from PIL import Image
        try:
            from module.role_store import D
            path = D / 'diagnostics'
        except Exception:
            path = Path('config/rotation/diagnostics')
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            image = path / ('demon-boss-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.png')
            Image.fromarray(self.device.image).save(image)
            image.chmod(0o600)
            logger.warning(f'首领等待异常，现场截图已保存：{image}')
        except Exception as exc:
            logger.warning(f'首领异常截图保存失败：{type(exc).__name__}')
        raise GameStuckError(message)

    def join_boss(self):
        logger.info('已找到首领，准备加入集结')
        deadline = time.monotonic() + 90
        clicks = 0
        next_click = 0
        last_click_at = 0.0
        map_frames = 0
        last_phase = None
        people = self.O_DE_BEST_BOSS_PEOPLE if self.best_demon_enable else self.O_DE_BOSS_PEOPLE
        while time.monotonic() < deadline:
            self.screenshot()
            if (self.appear(self.I_BOSS_GATHER) or self.appear(self.I_BOSS_DONE_CHECK)
                    or self.appear(self.I_BOSS_WAIT) or self.boss_fight_visible()):
                logger.info('已识别集结、战斗或结算画面，接续核对首领结果')
                return True
            if clicks and self._dismiss_blocking_overlay():
                map_frames = 0
                continue
            # 点击后需经过短暂停顿并连续 3 帧确认回到纯地图再转次数核对，防止弹窗/转场误判。
            if clicks and (time.monotonic() - last_click_at >= 4.0) and self.appear(self.I_DE_LOCATION):
                map_frames += 1
                if map_frames >= 3:
                    logger.warning('加入首领后已返回地图，转为核对剩余挑战次数')
                    return True
            else:
                map_frames = 0
            now = time.monotonic()
            if self.appear(self.I_BOSS_CONFIRM):
                phase = '首领确认弹窗'
                # 每帧重新识别。取消嵌套死等，弹窗消失后可直接接续战斗。
                if self.appear(self.I_BOSS_SELECTED):
                    self.appear_then_click(self.I_BOSS_CONFIRM, interval=8)
                elif self.appear(self.I_BOSS_NO_SELECT):
                    self.appear_then_click(self.I_BOSS_NO_SELECT, interval=8)
            elif self.appear(self.I_BOSS_FIRE) or self.appear(self.I_BEST_BOSS_FIRE):
                phase = '首领详情页'
                current, _, total = people.ocr(self.device.image)
                if total == 300 and current >= 290:
                    logger.info('首领集结人数已接近上限，返回地图重新选择')
                    if not self.ui_click(self.I_UI_BACK_RED, self.I_DE_LOCATION, interval=6, timeout=25):
                        self.boss_wait_failed('首领集结满员，25 秒内未能返回地图')
                    return False
                if now >= next_click:
                    if clicks >= 5:
                        if not self.ui_click(self.I_UI_BACK_RED, self.I_DE_LOCATION, interval=6, timeout=25):
                            self.boss_wait_failed('加入首领五次无响应，未能安全返回地图')
                        self.finish_daily('现世探索剩余 0/4；五次尝试均未进入首领集结，未确认挑战', False)
                    if (self.appear_then_click(self.I_BOSS_FIRE, interval=12)
                            or self.appear_then_click(self.I_BEST_BOSS_FIRE, interval=12)):
                        clicks += 1
                        last_click_at = now
                        next_click = now + 12
                        logger.info(f'已点击加入首领（第 {clicks}/5 次），等待页面切换')
            else:
                phase = '加入首领后的过渡画面'
            if phase != last_phase:
                logger.info(f'首领进场：{phase}')
                last_phase = phase
            time.sleep(.7)
        self.boss_wait_failed(f'加入首领等待 90 秒仍未完成，最后阶段：{last_phase}；未确认挑战结果')

    def wait_boss_battle(self):
        preset_switched = won = False
        last_phase = None
        deadline = time.monotonic() + 18 * 60
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_DE_LOCATION):
                return
            in_lobby = self.appear(self.I_BOSS_GATHER)
            # 「阵容预设」在战前、战后都存在。看到胜利后回到这里应退出并核对次数。
            covered_map = won and self.appear(self.I_CHAT_CLOSE_BUTTON) and self.appear(self.I_DE_FIND)
            if self.appear(self.I_BOSS_DONE_CHECK) or (won and in_lobby) or covered_map:
                self.leave_finished_lobby()
                return
            if in_lobby:
                phase = '首领集结中，等待游戏倒计时'
                self.device.stuck_record_clear()
                self.device.stuck_record_add('BATTLE_STATUS_S')
            elif self.boss_fight_visible():
                if not preset_switched:
                    preset_switched = True
                    self.current_count = 0
                    if self.best_demon_enable:
                        conf = convert_to_general_battle_config(self.boss_type,
                            best_demon_battle_conf=self.conf.best_demon_battle_config)
                    else:
                        conf = convert_to_general_battle_config(self.boss_type,
                            demon_battle_conf=self.conf.demon_battle_config)
                    if self._force_quit_enabled():
                        fq_state = self.confirm_battle_started_for_force_quit(
                            conf,
                            settle_seconds=5.0,
                            timeout=65.0,
                        )
                        if fq_state == 'started':
                            self.force_quit_handoff = True
                            logger.info('逢魔首领已确认进战，触发大退交接，奖励将由邮箱发放')
                            return 'force_quit'
                    won = self.run_general_battle(config=conf)
                else:
                    won = self.run_general_battle()
                last_phase = None
                continue
            elif self.appear(self.I_BOSS_WAIT):
                phase = '等待游戏返回首领战斗'
                self.device.stuck_record_clear()
                self.device.stuck_record_add('BATTLE_STATUS_S')
            else:
                phase = '等待首领准备或结算画面'
            if phase != last_phase:
                logger.info(phase)
                last_phase = phase
            time.sleep(1)
        raise GameStuckError('未能在限定时间内确认首领战斗结果')

    def leave_finished_lobby(self):
        logger.info('已看到首领结算，返回逢魔地图核对次数')
        deadline = time.monotonic() + 100
        leaving = False
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_DE_LOCATION):
                return
            in_lobby = self.appear(self.I_BOSS_GATHER) or self.appear(self.I_BOSS_DONE_CHECK)
            if (in_lobby or self.appear(self.I_DE_FIND)) and self.appear_then_click(self.I_CHAT_CLOSE_BUTTON, interval=4):
                logger.info('已收起遮挡结算界面的聊天栏')
                continue
            if in_lobby and self.appear_then_click(self.I_BOSS_BACK_WHITE, interval=6):
                leaving = True
                continue
            if leaving:
                self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=3)
        raise GameStuckError('首领结算后的地图尚未确认，未再次发起挑战')


    def exploration_location_issue(self):
        """仅检查本次探索依赖的定位权限，不授予后台权限或伪造位置。"""
        if getattr(self.device, 'is_desktop', False):
            return None
        try:
            enabled = self.device.adb_shell(
                ['cmd', 'location', 'is-location-enabled', '--user', '0']).strip()
            if enabled == 'false':
                return '模拟器定位总开关未开启'
            if enabled != 'true':
                return '未能核实模拟器定位开关'
            package = self.config.script.device.package_name
            package = package.value if hasattr(package, 'value') else package
            permissions = self.device.adb_shell(['dumpsys', 'package', package])
            for permission in ('ACCESS_COARSE_LOCATION', 'ACCESS_FINE_LOCATION'):
                if not re.search(r'android\.permission\.' + permission + r': granted=true\b', permissions):
                    return '阴阳师定位权限未允许'
            operation = self.device.adb_shell(['cmd', 'appops', 'get', package, 'FINE_LOCATION'])
            if re.search(r'FINE_LOCATION:\s*(ignore|deny|errored)\b', operation):
                return '阴阳师定位访问被系统拒绝'
        except Exception as exc:
            logger.warning(f'读取定位权限失败：{type(exc).__name__}')
            return '未能读取模拟器定位权限'
        return None

    def location_prompt_visible(self):
        from module.ocr.models import get_ocr_model
        from module.ocr.vision_ocr import prepare_bgr_crop
        # 该提示约一秒后消失；保留当前帧，不能再截图后才识别。
        crop = prepare_bgr_crop(getattr(self.device, 'image', None), (548, 218, 736, 262), color='rgb')
        if crop is None:
            return False
        text, score = get_ocr_model().ocr_single_line(crop)
        return score >= .90 and text.replace(' ', '') == '请打开定位'

    def defer_exploration(self, reason, remaining):
        now = datetime.now()
        target = now + timedelta(minutes=15)
        if target.hour >= 23:
            target = (now + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
        self.result_message = (f'逢魔探索暂缓：{reason}；最近确认剩余 {remaining}/4，'
                               f'安排 {target:%m-%d %H:%M} 自动重试')
        logger.warning(self.result_message)
        # 明确尚在探索地图，未触发首领。只延期当前任务，不暂停整个角色。
        self.set_next_run(task='DemonEncounter', success=False, finish=True,
                          server=False, target=target)
        raise TaskEnd('DemonEncounter')

    def explore_world(self):
        last_count = None
        observed_count = None
        stable_frames = 0
        checked_location = False
        clicks = total_clicks = 0
        next_click = 0
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            self.screenshot()
            if total_clicks and self.location_prompt_visible():
                self.defer_exploration('游戏提示“请打开定位”', last_count)
            on_map = self.appear(self.I_DE_LOCATION) and self.appear(self.I_DE_FIND)
            cu, remaining, total = self.O_DE_COUNTER.ocr(self.device.image)
            valid_count = on_map and total == 4 and 0 <= cu <= 4 and remaining == 4 - cu
            if not valid_count or (last_count is not None and cu > last_count):
                observed_count = None
                stable_frames = 0
                continue
            stable_frames = stable_frames + 1 if cu == observed_count else 1
            observed_count = cu
            if stable_frames < 2:
                continue
            if last_count is None or cu < last_count:
                logger.info(f'现世逢魔剩余探索次数 {cu}/4')
                last_count = cu
                clicks = 0
                deadline = time.monotonic() + 90
            if cu == 0:
                return
            if not checked_location:
                issue = self.exploration_location_issue()
                if issue:
                    self.defer_exploration(issue, cu)
                checked_location = True
            if time.monotonic() < next_click:
                continue
            # 原来每 2.5 秒点一次，会先撞上十次连点保护，掩盖定位错误。
            # 同一计数最多三次；只有两帧确认进展，才允许继续下一次探索。
            if clicks >= 3 or total_clicks >= 8:
                self.defer_exploration('探索按钮未产生可确认的进展，已停止重复点击', cu)
            if self.appear_then_click(self.I_DE_FIND):
                clicks += 1
                total_clicks += 1
                next_click = time.monotonic() + 15
        if observed_count is not None and stable_frames >= 2:
            self.defer_exploration('探索画面持续无进展', observed_count)
        raise GameStuckError('90 秒内未能核实逢魔探索画面，已停止点击')

    def _claim_red_dharma(self, timeout: float = 15.0) -> bool:
        """领取现世逢魔红达摩奖励；若点击后直接进入已领取态（I_DE_AWARD）则立即结束，避免 10 秒假超时。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.screenshot()
            if self.ui_reward_appear_click():
                dismiss_deadline = min(deadline, time.monotonic() + 6.0)
                time.sleep(0.5)
                while time.monotonic() < dismiss_deadline:
                    self.screenshot()
                    if not self.appear(self.I_UI_REWARD, threshold=0.6):
                        logger.info('已领取现世逢魔红达摩奖励')
                        return True
                    self.ui_reward_appear_click()
                logger.info('现世逢魔红达摩领奖横幅已处理')
                return True
            if self.appear(self.I_DE_AWARD):
                logger.info('已确认现世逢魔红达摩处于已领取状态')
                return True
            self.appear_then_click(self.I_DE_RED_DHARMA, interval=1.5)
        logger.warning('现世逢魔红达摩奖励领取超时，继续检查后续灯笼')
        return False

    def execute_lantern(self):
        self.explore_world()
        logger.info('已核实四次现世探索均已使用，开始处理奖励和灯笼事件')
        # 然后领取红色达摩
        self.screenshot()
        if not self.appear(self.I_DE_AWARD):
            self._claim_red_dharma(timeout=15.0)
        self.wait_until_appear(self.I_DE_AWARD, wait_time=15)
        # 然后到四个灯笼
        match_click = {
            1: self.C_DE_1,
            2: self.C_DE_2,
            3: self.C_DE_3,
            4: self.C_DE_4,
        }
        deferred_boss_lanterns = []
        for i in range(1, 5):
            logger.hr(f'Check lantern {i}', 3)
            lantern_type = self.check_lantern(i)
            match lantern_type:
                case LanternClass.BOX:
                    self._box(match_click[i])
                case LanternClass.MAIL:
                    self._mail(match_click[i])
                case LanternClass.REALM:
                    self._realm(match_click[i])
                case LanternClass.EMPTY:
                    logger.warning(f'Lantern {i} is empty')
                case LanternClass.BATTLE:
                    self._battle(match_click[i])
                case LanternClass.MYSTERY:
                    self._mystery(match_click[i])
                case LanternClass.BOSS:
                    # 推迟到其他灯笼全部收完再打，避免首领进战大退导致后面的宝箱/答题被提前中止。
                    deferred_boss_lanterns.append(match_click[i])
            time.sleep(1)

        for target_click in deferred_boss_lanterns:
            self._lantern_boss_before = self.read_boss_count()
            if self._boss(target_click) == 'force_quit':
                return 'force_quit'
        return None

    def check_lantern(self, index: int = 1):
        """
        检查灯笼的类型
        :param index: 四个灯笼，从1开始
        :return:
        """
        # 分类模板的搜索区(须容纳完整灯笼图案), 与点击区 C_DE_* 分离:
        # 点击区只包住内部图形, 模板放不进搜索区会全部误判成 battle
        match_roi = {
            1: self.C_DE_MATCH_1.roi_front,
            2: self.C_DE_MATCH_2.roi_front,
            3: self.C_DE_MATCH_3.roi_front,
            4: self.C_DE_MATCH_4.roi_front,
        }
        match_empty = {
            1: self.I_DE_DEFEAT_1,
            2: self.I_DE_DEFEAT_2,
            3: self.I_DE_DEFEAT_3,
            4: self.I_DE_DEFEAT_4,
        }
        self.I_DE_BOX.roi_back = match_roi[index]
        self.I_DE_LETTER.roi_back = match_roi[index]
        self.I_DE_MYSTERY.roi_back = match_roi[index]
        self.I_DE_REALM.roi_back = match_roi[index]
        self.I_DE_FIND_BOSS.roi_back = match_roi[index]
        target_box = self.I_DE_BOX
        target_letter = self.I_DE_LETTER
        target_mystery = self.I_DE_MYSTERY
        target_realm = self.I_DE_REALM
        target_find_boss = self.I_DE_FIND_BOSS
        target_empty = match_empty[index]

        # 开始判断
        self.screenshot()
        if self.appear(target_box):
            logger.info(f'Lantern {index} is box')
            return LanternClass.BOX
        elif self.appear(target_letter):
            logger.info(f'Lantern {index} is letter')
            return LanternClass.MAIL
        elif self.appear(target_mystery):
            logger.info(f'Lantern {index} is mystery task')
            return LanternClass.MYSTERY
        elif self.appear(target_realm):
            logger.info(f'Lantern {index} is realm')
            return LanternClass.REALM
        elif self.appear(target_empty):
            logger.info(f'Lantern {index} is empty')
            return LanternClass.EMPTY
        elif self.appear(target_find_boss):
            logger.info(f'Lantern {index} is boss')
            return LanternClass.BOSS
        else:
            # 无法判断是否是战斗的还是结界的
            logger.info(f'Lantern {index} is battle')
            return LanternClass.BATTLE

    def _box(self, target_click):
        box_buy_config = self.config.demon_encounter.box_buy_config
        buy_amulet = getattr(box_buy_config, 'box_buy_amulet', False)
        if not (buy_amulet or box_buy_config.box_buy_sushi):
            logger.info('按本角色配置跳过勾玉宝箱')
            return
        open_timer = Timer(20).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_JADE_50):
                break
            if open_timer.reached():
                logger.warning('Open jade box timeout')
                return
            if self.click(target_click, interval=1.5):
                continue
        buy_timer = Timer(25).start()
        while 1:
            self.screenshot()
            if buy_timer.reached():
                logger.warning('Jade box buy timeout, closing')
                self.appear_then_click(self.I_DE_FIND, interval=1.5)
                break
            if not (buy_amulet and self.appear(self.I_MYSTERY_AMULET)) and not (box_buy_config.box_buy_sushi and self.appear(self.I_SUSHI)):
                if self.appear_then_click(self.I_DE_FIND, interval=2.5):
                    break
            if buy_amulet and self.appear(self.I_MYSTERY_AMULET):
                logger.info('Buy a mystery amulet for 50 jade')
                self.click(self.I_JADE_50, interval=1.5)
                continue
            # 可选购买体力
            if box_buy_config.box_buy_sushi and self.appear(self.I_SUSHI):
                logger.info('Buy one hundred sushi for 50 jade')
                self.click(self.I_JADE_50, interval=1.5)
                continue

    def _mail(self, target_click):
        """只在确认题目、奖励或地图发生变化后，才推进下一步。"""
        hard_stop = time.monotonic() + 220
        progress_until = time.monotonic() + 75
        step = last_button = pending_question = current_question = None
        choices = {}
        rewarded = set()
        retries = 0
        retry_at = 0
        entered = False
        map_since = None

        while time.monotonic() < min(hard_stop, progress_until):
            self.screenshot()
            now = time.monotonic()
            if self.appear(self.I_UI_REWARD, threshold=.6):
                entered = True
                map_since = None
                if current_question is not None and current_question not in rewarded:
                    rewarded.add(current_question)
                    logger.info(f'已看到第 {len(rewarded)} 道密信的答题奖励')
                next_step, button = ('奖励', current_question), self.I_UI_REWARD
            elif self.appear(self.I_LETTER_CLOSE):
                entered = True
                map_since = None
                prompt = self.read_mail_question()
                if prompt is None or prompt in rewarded:
                    continue
                # 阅读同一题的两帧，避免把换题动画或空白画面当成下一题。
                if prompt != pending_question:
                    pending_question = prompt
                    continue
                if prompt not in choices:
                    if len(choices) == 3:
                        continue
                    choices[prompt] = self.choose_mail_answer(*prompt)
                current_question = prompt
                next_step, button = ('答题', prompt), choices[prompt]
            elif self.appear(self.I_DE_LOCATION) and self.appear(self.I_DE_FIND):
                if entered:
                    if map_since is None:
                        map_since = now
                    elif now - map_since >= 3:
                        logger.info(f'逢魔密信已返回地图，本轮看到 {len(rewarded)} 道题的奖励')
                        return
                    continue
                next_step, button = ('打开密信', None), target_click
            else:
                map_since = None
                continue

            if next_step != step:
                # 上一步已被下一题或奖励证实。不让已完成题目的同名按钮累计到下一题。
                if last_button is not None:
                    self.device.click_record_remove(last_button.name)
                step, last_button = next_step, button
                retries, retry_at = 0, 0
                progress_until = now + 75
            limit = 3 if step[0] == '奖励' else 2
            if retries < limit and now >= retry_at:
                if step[0] == '奖励':
                    sent = self.ui_reward_appear_click()
                else:
                    # BaseTask.click 未传 interval 时返回 False，但点击已经发送。
                    # 这里由 retry_at 负责间隔，不能用该返回值判断是否需要重试。
                    self.click(button)
                    sent = True
                if sent:
                    retries += 1
                    retry_at = now + 12

        # 密信是单个探索事件。只关闭已识别的密信，回到地图才继续首领。
        self.exit_mail()

    def exit_mail(self):
        # 关闭点击可能在换题动画中丢失；只重试仍被识别到的关闭按钮，并核实地图稳定。
        end = time.monotonic() + 65
        next_click = 0
        attempts = stable = 0
        while time.monotonic() < end:
            self.screenshot()
            close_visible = self.appear(self.I_LETTER_CLOSE)
            if self.appear(self.I_DE_LOCATION) and self.appear(self.I_DE_FIND) and not close_visible:
                stable += 1
                if stable >= 3:
                    self.lantern_warnings.append('逢魔密信未能完整核对')
                    logger.warning('密信未能完整核对，已回到地图继续其他事件')
                    return
                time.sleep(.7)
                continue
            stable = 0
            if close_visible and attempts < 3 and time.monotonic() >= next_click:
                self.click(self.I_LETTER_CLOSE)
                attempts += 1
                next_click = time.monotonic() + 12
                logger.info(f'关闭密信，第 {attempts} 次，等待地图恢复')
            time.sleep(.7)
        # 保留失败现场，避免下一角色恢复页面后丢失排障证据。
        try:
            import cv2
            from module.role_store import D
            target = D / 'diagnostics'
            target.mkdir(mode=0o700, exist_ok=True)
            ok, data = cv2.imencode('.png', self.device.image[:, :, ::-1])
            if ok:
                p = target / f'demon-mail-{time.time_ns()}.png'
                with p.open('xb') as f:
                    f.write(data.tobytes())
                p.chmod(0o600)
        except (OSError, cv2.error) as exc:
            logger.warning(f'密信排障截图未保存：{exc}')
        raise GameStuckError('密信退出后未确认返回地图，已停止点击')

    def read_mail_question(self):
        image = self.device.image
        question = (self.O_LETTER_QUESTION.detect_text(image) or '').strip().rstrip('?？')
        if not question:
            return None
        fields = (self.O_LETTER_ANSWER_1, self.O_LETTER_ANSWER_2, self.O_LETTER_ANSWER_3)
        options = tuple((field.detect_text(image) or '').strip() for field in fields)
        return (question, options) if all(options) else None

    def choose_mail_answer(self, question, options):
        if '其余选项皆对' in options:
            index = options.index('其余选项皆对') + 1
        else:
            index = Answer().answer_one(question=question, options=list(options)) or 1
        logger.info(f'逢魔密信「{question}」，选择第 {index} 项')
        return (self.C_ANSWER_1, self.C_ANSWER_2, self.C_ANSWER_3)[index - 1]

    def _battle(self, target_click):
        self.fight_lantern(target_click, self.I_DE_SMALL_FIRE)

    def _realm(self, target_click):
        self.fight_lantern(target_click, self.I_DE_REALM_FIRE)

    def fight_lantern(self, target_click, challenge):
        """选择灯笼、确认挑战、进入战斗。选择后地图仍可见，不能以地图消失判断点击失败。"""
        deadline = time.monotonic() + 75
        selected = joined = 0
        next_select = next_join = 0.0
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_PREPARE_HIGHLIGHT) or self.is_in_battle(False) or self.appear(self.I_DE_WIN):
                logger.info('已确认进入灯笼战斗')
                if self.run_general_battle():
                    logger.info('灯笼战斗胜利')
                else:
                    self.lantern_warnings.append('灯笼战斗未获胜')
                return

            now = time.monotonic()
            if self.appear(challenge):
                if joined < 2 and now >= next_join and self.appear_then_click(challenge):
                    joined += 1
                    next_join = now + 18
                continue
            # 确认挑战后等待游戏切场景；再点右侧灯笼会打断正在加载的战斗。
            if not joined and selected < 2 and now >= next_select and self.appear(self.I_DE_LOCATION):
                self.click(target_click)
                selected += 1
                next_select = now + 18
        if self.appear(self.I_DE_LOCATION):
            self.lantern_warnings.append('一个灯笼战斗未确认进入')
            logger.warning('仍在逢魔地图，本灯笼已停止点击，继续其他事件')
            return
        raise GameStuckError('等待灯笼战斗超时，当前画面未确认')

    def _mystery(self, target_click):
        # 神秘任务， 不做
        pass

    def _boss(self, target_click):
        # 运气爆表，点灯笼出现大鬼王
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_BOSS_KILLED):
                # 这个大鬼王已经击败
                logger.warning('Boss already killed')
                self.ui_click_until_disappear(self.I_UI_BACK_RED)
                return
            if self.appear(self.I_BOSS_FIRE):
                return self.execute_boss()
            if self.click(target_click, interval=2.3):
                continue
        logger.warning('Lantern boss open timeout')
        return None

    def check_time(self):
        """
        检查时间是否正确，
        如果正确就继续
        如果不在17:00到23:00之间,就推迟到下一个 17:00
        :return:
        """
        now = datetime.now()
        if now.hour < 17:
            # 17点之前，推迟到当天的17点整
            logger.info('Before 17:00, wait to 17:00')
            target_time = datetime(now.year, now.month, now.day, 17, 0, 0)
            self.set_next_run(task='DemonEncounter', success=False, finish=False, target=target_time)
            return False
        elif now.hour >= 23:
            # 23点之后，推迟到第二天的17:00
            logger.info('After 23:00, wait to 17:00')
            target_time = datetime(now.year, now.month, now.day, 17, 0, 0) + timedelta(days=1)
            self.set_next_run(task='DemonEncounter', success=False, finish=False, target=target_time)
            return False
        else:
            return True

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        # 重写
        from tasks.Component.GeneralBattle.battle_stuck_guard import BattleStuckGuard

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

        guard = BattleStuckGuard(max_extensions=10)
        guard.arm(self.device)
        self.device.click_record_clear()
        # 战斗过程 随机点击和滑动 防封
        logger.info("Start battle process")
        check_timer = None
        saw_win = False
        deadline = time.monotonic() + 18 * 60
        _set_screenshot_interval('combat')
        try:
            while time.monotonic() < deadline:
                self.screenshot()
                guard.keep_alive(self.device)
                if self.appear(self.I_DE_WIN):
                    _set_screenshot_interval()
                    logger.info('Appear [demon encounter] win button')
                    self.ui_click_until_disappear(self.I_DE_WIN)
                    guard.keep_alive(self.device)
                    saw_win = True
                    check_timer = Timer(3)
                    check_timer.start()
                    continue
                if self.appear_then_click(self.I_WIN, interval=1):
                    _set_screenshot_interval()
                    logger.info('Appear win button')
                    guard.keep_alive(self.device)
                    saw_win = True
                    check_timer = Timer(3)
                    check_timer.start()
                    continue
                if self.appear(self.I_REWARD):
                    _set_screenshot_interval()
                    logger.info('Win battle')
                    self.ui_click_until_disappear(self.I_REWARD)
                    return True

                # 失败的
                if self.appear(self.I_FALSE):
                    _set_screenshot_interval()
                    logger.warning('False battle')
                    self.ui_click_until_disappear(self.I_FALSE)
                    return False
                # 胜利结算后若已回到逢魔地图/首领界面或 3s 内无额外奖励弹窗，直接视为正常结算
                if saw_win and (
                    self.appear(self.I_DE_LOCATION)
                    or self.appear(self.I_BOSS_BACK_WHITE)
                    or (check_timer and check_timer.reached())
                ):
                    logger.info('DemonEncounter battle win settled')
                    return True
            raise GameStuckError('逢魔战斗等待超过 18 分钟仍未结束')
        finally:
            _set_screenshot_interval()

    @property
    def boss_type(self) -> str:
        boss_name = BossType(datetime.now().weekday()).name
        if self.best_demon_enable:
            return f'best_demon_{boss_name}'
        return f'demon_{boss_name}'

    @property
    def best_demon_enable(self) -> bool:
        boss_name = BossType(datetime.now().weekday()).name
        return getattr(self.conf.best_demon_boss_config, f'best_demon_{boss_name}_select', False)

    def wait_and_click(self, target) -> bool:
        """
        等待目标出现并点击，然后返回True
        :param target: 图片规则
        :return: 点击成功返回True
        """
        from module.base.timer import Timer
        from module.exception import TaskEnd
        timeout = 60
        timer = Timer(timeout)
        timer.start()
        while not timer.reached():
            self.screenshot()
            if self.appear(target):
                if self.appear_then_click(target, interval=1):
                    return True
        logger.warning(f'wait_and_click {target.name} timeout')
        return False


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('du')
    d = Device(c)
    t = ScriptTask(c, d)

    t.run()
    # t.battle_wait(True)
