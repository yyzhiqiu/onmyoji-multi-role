# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from datetime import datetime, timedelta
import time
import re
import cv2
from pathlib import Path

from module.logger import logger
from module.exception import GameStuckError, GameTooManyClickError, TaskEnd
try:
    from module.exception import CRITICAL_TASK_EXCEPTIONS
except ImportError:
    CRITICAL_TASK_EXCEPTIONS = (TaskEnd,)
from tasks.Delegation.reward_screen import result_buttons, dialogue_text, raw_dialogue_ocr
try:
    from tasks.Delegation.reward_screen import settlement_continue_point
except ImportError:
    def settlement_continue_point(_task):
        return None
try:
    from tasks.Delegation.reward_screen import dialogue_choice
except ImportError:
    def dialogue_choice(_task):
        return None
from module.base.timer import Timer

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_delegation
from tasks.Delegation.config import DelegationConfig
from tasks.Delegation.assets import DelegationAssets


class ScriptTask(GameUi, DelegationAssets):

    def run(self):
        self.goto_page(page_delegation)
        try:
            claimed = self.check_reward()
        except (GameStuckError, GameTooManyClickError) as exc:
            # 此时还没有执行本轮的新派遣。下次重读游戏里的“完成”状态，不重放上次点击。
            minutes = self._reward_recheck_minutes()
            self.result_message = f'委派奖励待复查：{exc}。本轮未派遣，{minutes} 分钟后重读列表'
            self.cleanup_warning = True
            logger.warning(self.result_message)
            self.set_next_run(task='Delegation', target=datetime.now()+timedelta(minutes=minutes), server=False)
            raise TaskEnd
        self.started_names = []
        self.active_names = []
        con: DelegationConfig = self.config.delegation.delegation_config
        desired = self._enabled_delegation_names(con)
        self._dispatch_enabled_delegations(desired)

        started = '、'.join(self.started_names) or '本轮没有新出发'
        self.result_message = f'式神委派检查结束；完成列表已核对，处理 {claimed} 项；派遣：{started}'
        if self.active_names:
            self.result_message += '；已在执行：' + '、'.join(self.active_names)
        self.set_next_run(task='Delegation', success=True, finish=True)
        raise TaskEnd

    def delegation_timeout(self, name: str, stage: str):
        # 截取触发超时的这一帧，避免另抓一帧时弹窗或转场已消失。
        path = Path("log/screenshots") / f"delegation-{datetime.now():%Y%m%d-%H%M%S-%f}.png"
        logger.warning(f"委派「{name}」在{stage}阶段超时")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.device.image_save(path)
            logger.info(f"委派超时截图：{path}")
        except OSError as err:
            logger.warning(f"保存委派超时截图失败：{err}")
        self.result_message = f'委派「{name}」在{stage}阶段超时，按该角色的失败间隔复查'
        self.set_next_run(task="Delegation", success=False, finish=True)
        raise TaskEnd

    _COUNTDOWN_RE = re.compile(
        r'[^\w\u4e00-\u9fff]*(\d+(?:小时|时)(?:\d+(?:分钟|分))?|\d+(?:分钟|分))[^\w\u4e00-\u9fff]*'
    )

    @staticmethod
    def _enabled_delegation_names(con: DelegationConfig) -> list[str]:
        desired: list[str] = []
        if con.miyoshino_painting:
            desired.append('画')
        if con.bird_feather:
            desired.append('鸟之羽')
        if con.find_earring:
            desired.append('寻找耳环')
        if con.cat_boss:
            desired.append('猫老大')
        if con.miyoshino:
            desired.append('接送')
        if con.strange_trace:
            desired.append('痕迹')
        return desired

    @staticmethod
    def _find_list_title_word_in_words(words, name: str):
        for w in words or ():
            if getattr(w, 'score', 1.0) >= 0.8 and name in w.ocr_text.replace(' ', ''):
                return w
        return None

    def _find_list_title_word(self, name: str):
        """在当前委派列表屏中做严格子串匹配，避免 OAS Full.filter 退化为单字匹配（如“猫老大”误中“与猫谈判”）。"""
        words = self.O_D_NAME.detect_and_ocr(self.device.image, logDisplay=False) or []
        return self._find_list_title_word_in_words(words, name)

    def _active_countdown_from_words(self, words, name: str):
        # 在列表同一张卡上同时读到目标名称和剩余时长，才跳过这项正在执行的委派。
        titles = [w.box.mean(axis=0) for w in words or () if w.score >= .8 and name in w.ocr_text.replace(' ', '')]
        timers = []
        for w in words or ():
            if w.score < .8:
                continue
            m = self._COUNTDOWN_RE.fullmatch(w.ocr_text.replace(' ', ''))
            if m:
                timers.append((m.group(1), w.box.mean(axis=0)))
        hits = [text for x, y in titles for text, (tx, ty) in timers if 80 <= x - tx <= 260 and abs(y - ty) <= 25]
        return hits[0] if len(titles) == 1 and len(hits) == 1 else None

    def active_countdown(self, name):
        words = self.O_D_NAME.detect_and_ocr(self.device.image, logDisplay=False) or []
        return self._active_countdown_from_words(words, name)

    def _clear_scroll_stuck_guard(self):
        dev = getattr(self, 'device', None)
        if hasattr(dev, 'stuck_record_clear'):
            dev.stuck_record_clear()
        if hasattr(dev, 'click_record_clear'):
            dev.click_record_clear()

    def _list_names(self):
        """读当前一屏委派列表里的全部名称（去重后的 OCR 文本集合），并记下供下次比对。"""
        words = self.O_D_NAME.detect_and_ocr(self.device.image, logDisplay=False) or []
        names = {w.ocr_text.strip() for w in words if w.score >= .8 and w.ocr_text.strip()}
        self._last_list_names = names
        return names

    def scroll_list_up(self):
        """在委派列表上滑一屏，露出下面的卡片。内容变化返回 True，到顶/到底返回 False。"""
        before = getattr(self, '_last_list_names', None)
        if before is None:
            before = self._list_names()
        self._clear_scroll_stuck_guard()
        self.device.swipe_adb((1020, 550), (1020, 220), duration=0.8)
        time.sleep(0.35)
        self.screenshot()
        return before != self._list_names()

    def scroll_list_to_top(self):
        """下滑回列表顶部。内容不再变化即停，最多 3 次。"""
        for _ in range(3):
            before = getattr(self, '_last_list_names', None)
            if before is None:
                before = self._list_names()
            self._clear_scroll_stuck_guard()
            self.device.swipe_adb((1020, 220), (1020, 550), duration=0.8)
            time.sleep(0.35)
            self.screenshot()
            if before == self._list_names():
                return

    def _dispatch_enabled_delegations(self, desired: list[str]) -> None:
        """从顶到底逐屏扫描并按优先级处理全部已启用委派，避免首项缺席把列表翻到底后漏掉前屏任务。"""
        if not desired:
            return
        self._last_list_names = None
        self.screenshot()
        self.scroll_list_to_top()

        remaining = list(desired)
        for sweep in range(2):
            dispatched_this_sweep = False
            scrolled = False
            for _ in range(4):
                while remaining:
                    self.screenshot()
                    words = self.O_D_NAME.detect_and_ocr(self.device.image, logDisplay=False) or []
                    self._last_list_names = {
                        w.ocr_text.strip() for w in words if getattr(w, 'score', 1.0) >= 0.8 and w.ocr_text.strip()
                    }
                    matched_name = next(
                        (name for name in remaining if self._find_list_title_word_in_words(words, name) is not None),
                        None,
                    )
                    if matched_name is None:
                        break
                    remaining.remove(matched_name)
                    remaining_time = self._active_countdown_from_words(words, matched_name)
                    if remaining_time:
                        self.active_names.append(matched_name)
                        logger.info(f'「{matched_name}」已在执行，剩余 {remaining_time}，跳过')
                        continue
                    self._clear_scroll_stuck_guard()
                    if self._enter_visible_delegation(matched_name, check_active=False):
                        self._select_shikigami_and_start(matched_name)
                        dispatched_this_sweep = True
                    # 派完或退回后列表可能重排或回顶，清空缓存名称重新读当前屏。
                    self._last_list_names = None
                if not remaining:
                    return
                if not self.scroll_list_up():
                    break
                scrolled = True
            if not remaining or not dispatched_this_sweep or sweep >= 1:
                break
            if scrolled:
                self._last_list_names = None
                self.scroll_list_to_top()

    def enter_delegation(self, name: str) -> bool:
        logger.hr('Delegation one', 2)
        self.O_D_NAME.keyword = name
        # 顺着列表往下找，最多再翻两屏；内容不变就到底了，直接停。
        # 注意：不要在这里回顶部——连续滑动而画面不变会触发设备的卡死检测。
        found = False
        for _ in range(3):
            self.screenshot()
            if self._find_list_title_word(name) is not None:
                found = True
                break
            if not self.scroll_list_up():
                break
        if not found:
            logger.info(f'Delegation: {name} not found')
            return False
        return self._enter_visible_delegation(name, check_active=True)

    def _enter_visible_delegation(self, name: str, *, check_active: bool = True) -> bool:
        logger.hr('Delegation one', 2)
        self.O_D_NAME.keyword = name
        if check_active:
            remaining = self.active_countdown(name)
            if remaining:
                self.active_names.append(name)
                logger.info(f'「{name}」已在执行，剩余 {remaining}，跳过')
                return False
        deadline = Timer(55).start()
        waiting_for_team = False
        confirm_retries = 0
        next_confirm_retry = 0.0
        next_card_click = 0.0
        while True:
            self.screenshot()
            if self.appear(self.I_D_START):
                logger.info(f'委派「{name}」已识别选人页的「出发」按钮')
                return True
            if deadline.reached():
                self.delegation_timeout(name, '等待选人页' if waiting_for_team else '打开任务或跳过剧情')

            if self.appear_then_click(self.I_UI_CANCEL, interval=1):
                continue
            if self.appear(self.I_D_BACK):
                self.active_names.append(name)
                logger.info(f'「{name}」已在执行，返回委派列表')
                self.goto_page(page_delegation, skip_first_screenshot=False, timeout=65)
                return False
            if waiting_for_team:
                now = time.monotonic()
                if confirm_retries < 2 and now >= next_confirm_retry and self.appear(self.I_D_CONFIRM):
                    self.click(self.I_D_CONFIRM)
                    confirm_retries += 1
                    next_confirm_retry = now + 3.0
                    logger.info(f'委派「{name}」重试点击「委派式神」（第 {confirm_retries}/2 次）')
                continue
            if self.appear_then_click(self.I_D_SKIP, interval=0.8):
                continue
            if self.appear_then_click(self.I_D_CONFIRM, interval=0.8):
                # 选人页单独计时，同一确认画面停留时不续期，但允许对吞掉的点击重试最多 2 次。
                waiting_for_team = True
                confirm_retries = 0
                next_confirm_retry = time.monotonic() + 3.0
                deadline = Timer(35).start()
                logger.info(f'委派「{name}」已点「委派式神」，开始等待选人页（35 秒）')
                continue
            now = time.monotonic()
            if now >= next_card_click:
                hit = self._find_list_title_word(name)
                if hit is not None:
                    box = getattr(hit, 'box', None)
                    roi = getattr(self.O_D_NAME, 'roi', None)
                    if box is not None and roi is not None:
                        cx, cy = box.mean(axis=0)
                        self.device.click(
                            x=int(roi[0] + cx),
                            y=int(roi[1] + cy),
                            control_name=f'委派卡片:{name}',
                        )
                        next_card_click = now + 3.0
                    else:
                        self.ocr_appear_click(self.O_D_NAME, interval=3)
                        next_card_click = now + 3.0

    def _select_shikigami_and_start(self, name: str):
        for index, (slot, selected) in enumerate((
            (self.C_D_1, self.I_D_SELECT_1),
            (self.C_D_2, self.I_D_SELECT_2),
            (self.C_D_3, self.I_D_SELECT_3),
            (self.C_D_4, self.I_D_SELECT_4),
        ), start=1):
            timer = Timer(20).start()
            while True:
                self.screenshot()
                if self.appear(selected):
                    break
                if timer.reached():
                    self.delegation_timeout(name, f'选择第 {index} 位式神')
                self.click(slot, interval=1.5)

        self.start_delegation(name)

    def delegate_one(self, name: str):
        if not self.enter_delegation(name):
            return
        self._select_shikigami_and_start(name)

    def start_delegation(self, name):
        """选人动画结束后再出发；最终以列表倒计时核验，输入最多两次。"""
        deadline = time.monotonic() + 90
        attempts = 0
        fifth_slot_checked = False
        next_start = 0
        while time.monotonic() < deadline:
            self.screenshot()
            now = time.monotonic()
            if attempts and self.appear(self.I_CHECK_DELEGATION) and not self.appear(self.I_D_START):
                remaining = self.active_countdown(name)
                if remaining:
                    self.started_names.append(name)
                    logger.info(f'委派「{name}」已核实出发，列表剩余 {remaining}')
                    return
                continue
            if self.appear_then_click(self.I_UI_CANCEL, interval=1):
                self.delegation_timeout(name, '出发出现额外确认，已取消')
                return
            if not self.appear(self.I_D_START):
                continue
            if not fifth_slot_checked:
                fifth_slot_checked = True
                if not self.appear(self.I_D_SELECT_5):
                    self.click(self.C_D_5)
                    next_start = now + 6
                    continue
            if attempts >= 2 or now < next_start:
                continue
            if self.appear_then_click(self.I_D_START, interval=1.8):
                attempts += 1
                next_start = now + 20
                logger.info(f'委派「{name}」第 {attempts} 次点击出发，等待列表倒计时核验')
        self.delegation_timeout(name, '90 秒内未核实出发倒计时')

    def completed_card(self):
        results = self.O_D_DONE.detect_and_ocr(self.device.image, logDisplay=False)
        for word in results or ():
            if word.ocr_text.strip().replace(' ', '') not in ('完成', '已完成') or word.score < .80:
                continue
            x, y, w, h = cv2.boundingRect(word.box.astype('int32'))
            left, top, _, _ = self.O_D_DONE.roi
            target = (int(left+x+w/2), int(top+y+h*1.5))
            if left <= target[0] < 1275 and top <= target[1] < 670:
                return target
        return None

    REWARD_RECHECK_BACKOFF = (10, 30, 60, 180)

    def _reward_recheck_minutes(self) -> int:
        pid = getattr(getattr(self, 'config', None), 'config_name', '') or ''
        if not pid:
            return self.REWARD_RECHECK_BACKOFF[0]
        try:
            from module.role_store import database
            with database() as db:
                rows = db.execute(
                    """
                    SELECT h.status FROM history AS h
                    JOIN workspace AS w ON w.account=h.a AND w.zone=h.zone
                    WHERE w.id=? AND h.task='Delegation' AND h.status != '待核对'
                    ORDER BY h.stamp DESC, h.rowid DESC LIMIT 5
                    """,
                    (pid,),
                ).fetchall()
            consecutive = 0
            for row in rows:
                status = row[0] if isinstance(row, (tuple, list)) else row['status']
                if not str(status or '').startswith('委派奖励待复查'):
                    break
                consecutive += 1
            idx = min(consecutive, len(self.REWARD_RECHECK_BACKOFF) - 1)
            return self.REWARD_RECHECK_BACKOFF[idx]
        except Exception:
            return self.REWARD_RECHECK_BACKOFF[0]

    def _save_reward_stuck_frame(self, tag: str = 'timeout'):
        stuck_path = Path("log/screenshots") / f"delegation-stuck-{tag}-{datetime.now():%Y%m%d-%H%M%S-%f}.png"
        try:
            stuck_path.parent.mkdir(parents=True, exist_ok=True)
            self.device.image_save(stuck_path)
            logger.warning(f'委派奖励异常截图（{tag}）：{stuck_path}')
        except OSError as err:
            logger.warning(f'保存委派卡住截图失败：{err}')
        raw = raw_dialogue_ocr(self)
        if raw:
            logger.warning(f'委派卡住时对白区 OCR 原文：{raw}')

    def check_reward(self):
        deadline = time.monotonic() + 240
        last_progress = time.monotonic()
        previous = None
        attempts = 0
        next_input = 0
        quiet_since = None
        opened_from_completed = False
        confirming = False
        claimed = 0
        dialogue_clicks = 0
        next_dialogue_read = 0
        while time.monotonic() < deadline:
            try:
                self.screenshot()
            except GameStuckError:
                # 点开已完成委派后画面长时间没有可识别的变化（例如卡片没反应、
                # 或打开了脚本不认识的界面）：先把这帧存下来，下次就知道卡在哪了，
                # 再尝试回到委派列表，让本轮继续派新委派，不要整单失败。
                self._save_reward_stuck_frame('device_stuck')
                logger.warning(f'委派奖励复查时画面长时间无可识别变化，本轮已处理 {claimed} 项，继续派新委派')
                try:
                    self.goto_page(page_delegation)
                except CRITICAL_TASK_EXCEPTIONS:
                    raise
                except Exception as err:
                    logger.warning(f'卡住后返回委派列表失败：{err}')
                return claimed
            now = time.monotonic()
            dialogue = None
            choice_label = None
            buttons = result_buttons(self)
            if buttons:
                if not opened_from_completed:
                    raise GameStuckError('未核实来自已完成的委派，未操作领奖按钮')
                action, point = '完成任务', buttons[0]
            elif self.appear(self.I_REWARDS_DONE):
                # 可能仍在转场，也可能显示收费文字；不能退回到“聊天”分支连续点击。
                quiet_since = None
                continue
            elif opened_from_completed and self.appear(self.I_UI_CONFIRM) and self.appear(self.I_UI_CANCEL):
                self.appear_then_click(self.I_UI_CANCEL)
                raise GameStuckError('委派结算出现额外确认，已取消，未继续操作')
            elif self.appear(self.I_REWARDS_GET):
                action, point = '领取结果', self.I_REWARDS_GET
            elif self.appear(self.I_REWARDS_FALSE):
                action, point = '查看结算', self.I_REWARDS_FALSE
            elif self.appear(self.I_CHECK_DELEGATION) or self.appear(self.I_REWARDS_MIN):
                if confirming:
                    claimed += 1
                    confirming = False
                    dialogue_clicks = 0
                    self._clear_scroll_stuck_guard()
                    last_progress = now
                    # 每领完一单已完成的委派，为后续长剧情委派续期预算，避免连领多单撞 240s 总上限
                    deadline = max(deadline, now + 180)
                point = self.completed_card()
                if point is None:
                    if quiet_since is None:
                        quiet_since = now
                    elif now - quiet_since >= 3:
                        logger.info(f'已核实委派列表没有待领取项，本轮处理 {claimed} 项')
                        return claimed
                    continue
                action = '打开已完成委派'
                if not opened_from_completed:
                    last_progress = now
                opened_from_completed = True
            elif opened_from_completed:
                if now - last_progress >= 90:
                    self._save_reward_stuck_frame('no_progress')
                    raise GameStuckError('委派奖励页面在限定时间内未回到可核实的列表')
                # 选项与对白分别处理。右上角图标只是剧情锚点，不能当作通用推进按钮。
                point = next((m for m in (self.I_CHAT_1, self.I_CHAT_2) if self.appear(m)), None)
                if point is not None:
                    action = '委派剧情选项'
                else:
                    if now < next_dialogue_read:
                        continue
                    next_dialogue_read = now + 2.0
                    continue_pt = settlement_continue_point(self)
                    if continue_pt is not None:
                        action, point = '继续委派结算', continue_pt
                    else:
                        choice = dialogue_choice(self)
                        if choice is not None:
                            point, choice_label = choice
                            action = '委派剧情选项'
                        else:
                            dialogue = dialogue_text(self)
                            if not dialogue and dialogue_clicks >= 1:
                                dialogue = dialogue_text(self, min_cjk=1, allow_ellipsis=True)
                            if not dialogue:
                                quiet_since = None
                                continue
                            action, point = '继续委派对白', (950, 650)
            else:
                quiet_since = None
                continue
            quiet_since = None
            if dialogue:
                key = (action, dialogue)
            elif choice_label:
                key = (action, choice_label)
            else:
                key = (action, point[1] // 32 if isinstance(point, tuple) else point.name)
            if key != previous:
                attempts, next_input = 0, 0
                if action in ('继续委派对白', '委派剧情选项'):
                    # 对白或选项已推进到新一步：重置设备连点记录，避免连领多单委派时误触连点保护。
                    # 同一步卡死仍由 attempts >= 2 与单次 dialogue_clicks >= 16 双重守住。
                    self._clear_scroll_stuck_guard()
            if now < next_input:
                continue
            if attempts >= 2:
                self._save_reward_stuck_frame('no_effect')
                raise GameStuckError(f'「{action}」点击后画面没有可确认的进展')
            if dialogue:
                if dialogue_clicks >= 16:
                    self._save_reward_stuck_frame('dialogue_limit')
                    raise GameStuckError('委派对白已达到本轮推进上限，停止重复操作')
                dialogue_clicks += 1
                logger.info(f'继续委派对白：{dialogue}')
            elif choice_label:
                if dialogue_clicks >= 16:
                    self._save_reward_stuck_frame('dialogue_limit')
                    raise GameStuckError('委派对白已达到本轮推进上限，停止重复操作')
                dialogue_clicks += 1
                logger.info(f'选择委派剧情选项：{choice_label}')
            if action == '完成任务' and attempts == 0:
                logger.info('已核实免费的「完成任务」按钮，处理已完成委派')
                confirming = True
            if isinstance(point, tuple):
                self.device.click(x=point[0], y=point[1], control_name=action)
            else:
                self.click(point)
            last_progress = now
            retry_gap = 6 if action in ('继续委派对白', '委派剧情选项') else 10
            previous, attempts, next_input = key, attempts + 1, now + retry_gap
        self._save_reward_stuck_frame('timeout')
        raise GameStuckError('委派奖励页面在限定时间内未回到可核实的列表')


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)

    # t.delegate_one('弥助的画')
    t.run()



