"""识别切号时覆盖庭院的游戏公告，只操作已确认的具体弹窗。输入为 1280×720 BGR 截图。"""
from functools import lru_cache
import importlib.util
from pathlib import Path
import threading
import time

import cv2
import numpy as np

try:
    from module.ocr.vision_ocr import box_bounds, clamp_roi
except ImportError:
    import sys as _sys
    _vo_spec = importlib.util.spec_from_file_location(
        '_login_notices_vision_ocr',
        Path(__file__).resolve().parent / 'ocr' / 'vision_ocr.py',
    )
    _vo_mod = importlib.util.module_from_spec(_vo_spec)
    _sys.modules[_vo_spec.name] = _vo_mod
    _vo_spec.loader.exec_module(_vo_mod)
    box_bounds = _vo_mod.box_bounds
    clamp_roi = _vo_mod.clamp_roi


@lru_cache(maxsize=None)
def _marker(name):
    path = Path(__file__).resolve().parents[1] / 'rotation_reference' / (name + '.png')
    marker = cv2.imread(str(path))
    if marker is None:
        raise RuntimeError('登录弹窗图片缺失：' + name)
    return marker


def _matches(im, name, x, y):
    if im is None or getattr(im, 'shape', None) is None or len(im.shape) < 2:
        return False
    marker = _marker(name)
    h, w = marker.shape[:2]
    clamped = clamp_roi(im.shape, x - 4, y - 4, x + w + 4, y + h + 4)
    if clamped is None:
        return False
    x1, y1, x2, y2 = clamped
    if (y2 - y1) < h or (x2 - x1) < w:
        return False
    region = im[y1:y2, x1:x2]
    return cv2.matchTemplate(region, marker, cv2.TM_SQDIFF_NORMED).min() < .035


def _reads(im, tight, wide, expected):
    from module.ocr.models import get_ocr_model
    model = get_ocr_model()
    y, Y, x, X = tight
    text, score = model.ocr_single_line(np.ascontiguousarray(im[y:Y, x:X]))
    if score >= .80 and text.replace(' ', '') == expected:
        return True
    # 游戏字体与缩放会影响单行识别。复用已在实机识别成功的整段文字校验。
    y, Y, x, X = wide
    parts = model.detect_and_ocr(np.ascontiguousarray(im[y:Y, x:X]))
    return expected == ''.join(w.ocr_text.replace(' ', '') for w in parts if w.score >= .72)


_NOTICE_RGB_TLS = threading.local()


def _to_rgb_shared(im):
    cached = getattr(_NOTICE_RGB_TLS, 'entry', None)
    if cached is not None and cached[0] is im:
        return cached[1]
    rgb = np.ascontiguousarray(im[:, :, ::-1])
    if getattr(_NOTICE_RGB_TLS, 'active', False):
        _NOTICE_RGB_TLS.entry = (im, rgb)
    return rgb


def _notice(im):
    if im is None or im.shape[:2] != (720, 1280):
        return None
    # 内容区和背景会变化。独立匹配公告标题和右上角的关闭图标。
    if _matches(im, 'arrival-heading', 472, 65) and _matches(im, 'arrival-close', 1063, 84):
        return '新式神公告', (1080, 100)
    # 闲庭教学会在进入庭院后延迟出现。必须同时识别该页正文和“继续”提示。
    banner = cv2.inRange(im[254:266, 477:850], (130, 160, 188), (218, 244, 255))
    if (cv2.countNonZero(banner) > banner.size * .85
        and _reads(im, (294,324,454,837), (292,326,451,841), '出的「闲庭模式」按钮，进入闲')
        and _reads(im, (463,489,548,731), (458,494,541,738), '点击任意位置继续')):
        return '庭院闲庭模式说明', (640, 476)
    # 协助悬赏封印：接受 + 拒绝同时在场才算，出现就直接接受。必须放在下面
    # 的颜色门之前——协助弹窗的按钮不在那两块颜色区里，否则会被提前 return None。
    _NOTICE_RGB_TLS.active = True
    _NOTICE_RGB_TLS.entry = None
    try:
        assist = _assist_invite(im)
        if assist is not None:
            return assist
        # 误点庭院人物弹出的“闲庭模式/切换角色”菱形操作菜单：压暗背景且不在下面颜色门内，
        # 点击左上空白天空区可一次安全收起，避免交接卡死在 page_courtyard_actions。
        actions_menu = _courtyard_actions_menu(im)
        if actions_menu is not None:
            return actions_menu
        # 庭院「加成」开关面板（觉醒/御魂/经验/金币加成弹窗）遮挡庭院中心导致切号与空闲退出
        # 识别不到 page_main；点击左侧面板外空白天空 (140, 260) 即可一次安全收起。
        buff_panel = _courtyard_buff_panel(im)
        if buff_panel is not None:
            return buff_panel
    finally:
        _NOTICE_RGB_TLS.active = False
        _NOTICE_RGB_TLS.entry = None
    left = im[580:638, 369:577]
    right = im[580:638, 704:912]
    # 先核对左右按钮的颜色，再识别标题和关闭推荐的文字，不能误点右侧「确认」。
    red = cv2.inRange(left, (0, 0, 125), (125, 125, 255))
    green = cv2.inRange(right, (35, 105, 0), (180, 240, 120))
    if cv2.countNonZero(red) < red.size * .4 or cv2.countNonZero(green) < green.size * .4:
        return None
    if (_reads(im, (76,125,487,800), (64,137,468,813), '个性化内容推荐')
        and _reads(im, (583,634,365,580), (570,653,345,595), '关闭个性化推荐')):
        return '关闭个性化推荐', (470, 610)
    return None


def _assist_invite(im):
    """协助悬赏封印：接受 + 拒绝两个按钮同时匹配才算。按各角色配置
    friend_invitation='accept'，切号等待期间出现就直接接受（任务执行期间
    同类邀请由 base_task._burst() 处理，这里补的是切号/登录等待的缺口）。
    2026-11-25 用户截图实测：接受 0.957、拒绝 0.949。"""
    from tasks.GlobalGame.assets import GlobalGameAssets
    rgb = _to_rgb_shared(im)
    accept = GlobalGameAssets.I_G_ACCEPT
    if not accept.match(rgb):
        return None
    ax, ay, aw, ah = accept.roi_front
    reject = GlobalGameAssets.I_G_REJECT
    if not reject.match(rgb):
        return None
    return '协助悬赏封印', (ax + aw // 2, ay + ah // 2)


def _courtyard_actions_menu(im):
    """庭院误点人物弹出的“闲庭模式/观察/切换角色/姿度配饰”菱形菜单：点左上空白天空区收起。"""
    try:
        from types import SimpleNamespace
        from tasks.GameUi.courtyard_hud import courtyard_actions
        rgb = _to_rgb_shared(im)
        view = SimpleNamespace(device=SimpleNamespace(image=rgb))
        if courtyard_actions(view):
            return '庭院人物操作菜单（点空白处收起）', (250, 200)
    except Exception:
        return None
    return None


def _courtyard_buff_panel(im):
    """庭院「加成」面板（觉醒/御魂/金币/经验开关弹层）：同时匹配底部云纹与任一加成项图标，
    点击面板外左侧空白天空 (140, 260) 即可幂等收起，避免遮挡 page_main 导致交接卡死。"""
    try:
        from tasks.Component.GeneralBuff.assets import GeneralBuffAssets as gba
        rgb = _to_rgb_shared(im)
        if not gba.I_CLOUD.match(rgb):
            return None
        for icon in (
            gba.I_AWAKE,
            gba.I_SOUL,
            gba.I_GOLD_50,
            gba.I_GOLD_100,
            gba.I_EXP_50,
            gba.I_EXP_100,
        ):
            if icon.match(rgb):
                return '庭院加成面板（点空白处收起）', (140, 260)
    except Exception:
        return None
    return None


def _login_close(image):
    # 直接使用 OAS 登录流程的关闭图标与匹配位置，活动更换画面后也可识别。
    from tasks.Restart.assets import RestartAssets
    button = RestartAssets.I_LOGIN_RED_CLOSE
    if button.match(np.ascontiguousarray(image[:, :, ::-1])):
        x, y, width, height = button.roi_front
        return '登录推广页（关闭）', (x + width // 2, y + height // 2)
    return None


_UPDATING_MARKERS = (
    '正在下载',
    '正在解压',
    '正在更新',
    '正在检测下载',
    '正在校验',
    '正在校检',
    '资源加载中',
    '更新资源',
)


def client_restart_update_prompt(image):
    """识别标题页“您的客户端需要更新，请重启游戏下载更新。”[确定]弹窗。"""
    if image is None or getattr(image, 'shape', None) is None or image.shape[:2] != (720, 1280):
        return None
    from module.ocr.models import get_ocr_model
    words = get_ocr_model().detect_and_ocr(np.ascontiguousarray(image))
    kept = [w for w in words if getattr(w, 'score', 0) >= .72]
    text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
    if any(k in text for k in ('应用商店', '安装包', '重新安装')):
        return None
    if not ('客户端需要更新' in text and any(k in text for k in ('重启', '更新', '下载'))):
        return None
    point = _button_center(kept, ('确定', '确认'))
    if point is None:
        return None
    return '客户端需要重启更新（点确定）', point


def is_resource_updating(image):
    """识别热更新下载/解压/校验阶段画面（主进度提示位于画面下半部分）。"""
    if image is None or image.shape[:2] != (720, 1280):
        return False
    from module.ocr.models import get_ocr_model
    model = get_ocr_model()
    words = model.detect_and_ocr(np.ascontiguousarray(image[480:720, :]))
    text = ''.join(w.ocr_text.replace(' ', '') for w in words if w.score >= .72)
    return any(marker in text for marker in _UPDATING_MARKERS)


def _button_center(kept, labels, *, min_y=360):
    """从 OCR 词列表中按顺序查找位于弹窗下半区的按钮中心坐标。"""
    for label in labels:
        for w in kept:
            if getattr(w, 'ocr_text', '').replace(' ', '') == label:
                bounds = box_bounds(getattr(w, 'box', None))
                if bounds is None:
                    continue
                _, _, _, _, cx, cy = bounds
                if cy > min_y:
                    return int(cx), int(cy)
    return None


class LoginNotices:
    def __init__(self):
        self.last = None
        self.attempts = 0
        self.next_click = 0.
        self.next_ocr_scan = 0.
        self._last_was_ocr = False
        self._in_handle = False
        self._frame_ocr = None

    def _scan_words(self, image):
        """单次 handle() 内共享全帧 OCR 结果，避免多个弹窗判定重复跑全图推理。"""
        if self._frame_ocr is not None:
            return self._frame_ocr
        from module.ocr.models import get_ocr_model
        model = get_ocr_model()
        words = model.detect_and_ocr(np.ascontiguousarray(image))
        kept = [w for w in words if getattr(w, 'score', 0) >= .72]
        if self._in_handle:
            self._frame_ocr = kept
        return kept

    def _get_ocr_words_for_detector(self, image):
        if image is None or getattr(image, 'shape', None) is None or image.shape[:2] != (720, 1280):
            return None
        if not self._in_handle:
            if time.monotonic() < self.next_ocr_scan:
                return None
            kept = self._scan_words(image)
            self.next_ocr_scan = time.monotonic() + 5
            return kept
        return self._scan_words(image)

    def _buff_panel_ocr(self, image):
        """庭院「加成」面板 OCR 兜底：若皮肤/滚动导致模板未命中，识别至少 2 条加成说明后点空白处收起。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        markers = (
            '觉醒副本掉落',
            '八岐大蛇掉落',
            '战斗胜利获得的经验增加',
            '战斗胜利获得的金币增加',
            '祈愿获得额外',
        )
        if sum(1 for m in markers if m in text) >= 2:
            return '庭院加成面板（点空白处收起）', (140, 260)
        return None

    def _fortune_slip(self, image):
        """运签面板（每日一签）：出现时点面板外空白处关掉。
        2026-11-27 04:01 实测：角色丙寄养签到后弹出此版面板，X 按钮模板
        匹配 -0.097、认不出，面板底部写“点击空白处关闭”，关不掉会把后续
        导航卡死（Page detect miss 循环、任务异常）。与服务器压力过大同一
        路数：每 5 秒最多扫一次全帧 OCR，认到“点击空白处关闭”才点空白处；
        找不到不点。点击点 (80, 360) 在画面最左侧中部，远离居中面板，不会
        误点面板里的“解签”。节流时间在 OCR 扫完后再定。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        if '点击空白处关闭' not in text:
            return None
        return '运签面板（点空白处关闭）', (80, 360)

    def _resource_update(self, image):
        """客户端热更新资源下载 / 更新完成重启确认框：自动点击「确定」继续。
        2026-12-02 实测：停留在标题入口页前弹出“客户端版本已更新，需要下载额外资源
        / 资源大小：128.7MB / 建议在wifi环境下下载”[取消][确定]。排除需要跳应用商店
        下载整包的情况；每 5 秒最多扫一次，且只点“确定/确认”，绝不误点“取消”。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        if any(k in text for k in ('应用商店', '安装包', '重新安装')):
            return None
        label = None
        if (
            '需要下载额外资源' in text
            or ('客户端版本已更新' in text and '下载' in text)
            or ('资源大小' in text and '下载' in text)
        ):
            label = '热更新资源下载（点确定）'
        elif (
            ('资源更新完成' in text or '更新完成' in text)
            and any(k in text for k in ('重启', '重新启动', '重新进入'))
        ):
            label = '热更新完成（点确定）'
        elif '客户端需要更新' in text and any(k in text for k in ('重启', '更新', '下载')):
            label = '客户端需要重启更新（点确定）'
        if label is None:
            return None
        point = _button_center(kept, ('确定', '确认'))
        if point is None:
            return None
        return label, point

    def _server_busy(self, image):
        """“服务器压力过大，请稍后重试”或网易 SDK“访问网络出错，请稍候再试！”：
        出现时点“确认”，让流程立刻继续/重试。与未完成战斗同一路数：每 5 秒最多
        扫一次全帧 OCR（单次 handle 内共用 _scan_words），认到正文且在画面下半
        部分找到“确认/确定”按钮才点；找不到按钮不点。节流时间在 OCR 扫完后再定。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        label = None
        if '服务器压力过大' in text:
            label = '服务器压力过大（点确认）'
        elif '访问网络出错' in text or (
            '网络出错' in text and any(k in text for k in ('稍候再试', '稍后再试', '重试'))
        ):
            label = '访问网络出错（点确认）'
        if label is None:
            return None
        point = _button_center(kept, ('确认', '确定'))
        if point is None:
            return None
        return label, point

    def _auto_bonus_off(self, image):
        """“是否打开大人之前被自动关闭的加成？”：出现时点“取消”，不重新打开
        加成（用户 2026-11-26 定）。与未完成战斗同一路数：每 5 秒最多扫一次
        全帧 OCR，认到“被自动关闭的加成”正文、且在画面下半部分找到“取消”
        按钮才点；找不到按钮不点。节流时间在 OCR 扫完后再定（同未完成战斗）。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        if '被自动关闭的加成' not in text:
            return None
        point = _button_center(kept, ('取消',))
        if point is None:
            return None
        return '自动关闭的加成（点取消）', point

    def _unfinished_battle(self, image):
        """未完成/刚刚的战斗提示：出现时点“否”，不继续未完成的战斗（用户 2026-11-25 定）。
        每 5 秒最多扫一次全帧 OCR，避免每帧 OCR 拖慢切号等待。支持“是否继续未完成的战斗”
        及“是否继续刚刚/正在进行的战斗”等文案变体，且在画面下半部分找到“否”或“取消”
        按钮才点；找不到按钮不点，由等待超时走原有流程。注意：节流时间要在 OCR 扫完后
        再定——扫一帧本身就可能超过 5 秒，扫前定会让节流失效。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        has_battle_prompt = (
            ('未完成' in text and '继续' in text)
            or (
                '继续' in text
                and '战斗' in text
                and any(k in text for k in ('刚刚', '未完成', '正在进行', '是否继续', '上次'))
            )
        )
        if not has_battle_prompt:
            return None
        point = _button_center(kept, ('否', '取消'))
        if point is None:
            return None
        return '未完成战斗（点否）', point

    def _expansion_download(self, image):
        """可选扩展包下载提示（例如万华卡集扩展包）：自动点击「取消」，不下载可选包。"""
        kept = self._get_ocr_words_for_detector(image)
        if kept is None:
            return None
        text = ''.join(w.ocr_text.replace(' ', '') for w in kept)
        if not (
            '扩展包下载' in text
            or ('万华卡集' in text and '是否下载' in text)
            or ('支持后台下载' in text and '是否下载' in text)
        ):
            return None
        point = _button_center(kept, ('取消',))
        if point is None:
            return None
        return '扩展包下载（点取消）', point

    def handle(self, image, tap, *, allow_login_close=False, allow_ocr=True):
        notice = _notice(image)
        if notice is None and allow_login_close:
            notice = _login_close(image)
        from_ocr = False
        ocr_ran = False
        if notice is None:
            valid_shape = (
                image is not None
                and getattr(image, 'shape', None) is not None
                and image.shape[:2] == (720, 1280)
            )
            if allow_ocr and valid_shape and time.monotonic() >= self.next_ocr_scan:
                self._in_handle = True
                self._frame_ocr = None
                try:
                    self._scan_words(image)
                    ocr_ran = True
                    # 所有 OCR 弹窗共享单一节流时间戳，并在 OCR 完成后设定，避免重复全图推理。
                    self.next_ocr_scan = time.monotonic() + 5
                    for detector in (
                        self._resource_update,
                        self._expansion_download,
                        self._unfinished_battle,
                        self._auto_bonus_off,
                        self._server_busy,
                        self._buff_panel_ocr,
                        self._fortune_slip,
                    ):
                        notice = detector(image)
                        if notice is not None:
                            from_ocr = True
                            break
                finally:
                    self._in_handle = False
                    self._frame_ocr = None
            else:
                # 本帧因 OCR 节流或已知干净页面跳过 OCR 检测：保留上一次 OCR 弹窗的熔断计数，
                # 避免非 OCR 帧把 attempts 清零导致熔断器永远不触发。
                if self.last is not None and not self._last_was_ocr:
                    self.last, self.attempts, self.next_click = None, 0, 0.
                return False

        if (notice and notice[0]) != (self.last and self.last[0]):
            self.last, self.attempts, self.next_click = notice, 0, 0.
        self._last_was_ocr = bool(notice and from_ocr)
        if notice is None:
            return False
        now = time.monotonic()
        if now >= self.next_click:
            name, point = notice
            if self.attempts >= 2:
                raise RuntimeError(f'「{name}」点击后仍在屏幕上，请在模拟器预览核对')
            from module.logger import logger
            logger.info(f'登录弹窗 | {name} | 第 {self.attempts + 1} 次点击')
            tap(*point)
            self.attempts += 1
            self.next_click = now + 3.5
        return True
