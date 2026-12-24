"""庭院与町中的识别标志。两处共用顶部操作栏，场景判断必须区分。"""
from functools import lru_cache
from pathlib import Path

import cv2

from tasks.GameUi.assets import GameUiAssets

# 取按钮内部，避开玩家头像、昵称、红点和动态背景。
# 右上角使用固定的聊天按钮核心区（避开红点），避免花合战/活动头像换季变图。
MARKERS = {"chat": (1203, 22), "activity": (1186, 150), "buff": (364, 38)}

# 夜庭院（默认皮肤夜里样子：深蓝底、大月亮、灯笼）下顶部按钮的夜版模板，
# 与白天模板同尺寸、同坐标裁出。文件名如 chat-night.png。
NIGHT_SUFFIX = "-night"
# 平方差阈值：白天模板与夜版模板共用。平方差保留亮度差异，
# 弹窗遮罩后的背景不应命中，夜版模板不放宽这一条。
SQDIFF_LIMIT = 0.045


def _load_template(directory, name):
    path = directory / f"{name}.png"
    if not path.exists():
        return None
    raw = cv2.imread(str(path))
    if raw is None:
        return None
    return cv2.cvtColor(raw, cv2.COLOR_BGR2RGB)


@lru_cache(maxsize=1)
def references():
    """[(point, day_template, night_template|None)]，夜版缺失时为 None。"""
    directory = Path(__file__).parent / "page" / "courtyard_hud"
    return [(point, _load_template(directory, name), _load_template(directory, name + NIGHT_SUFFIX))
            for name, point in MARKERS.items()]


def _matches(region, template):
    if template is None:
        return False
    if template.shape[0] > region.shape[0] or template.shape[1] > region.shape[1]:
        return False
    error = cv2.matchTemplate(region, template, cv2.TM_SQDIFF_NORMED).min()
    return error <= SQDIFF_LIMIT


def town_landmarks(task):
    """町中的场景标志和通往庭院的木牌均只出现在町中。"""
    frame = task.device.image
    if frame is None or frame.shape[:2] != (720, 1280):
        return False
    return bool(GameUiAssets.I_CHECK_TOWN.match(frame) or GameUiAssets.I_TOWN_GOTO_MAIN.match(frame))


def courtyard_controls(task):
    frame = task.device.image
    if frame is None or frame.shape[:2] != (720, 1280):
        return False
    img_h, img_w = frame.shape[:2]
    for (x, y), day, night in references():
        ref_tpl = day if day is not None else night
        if ref_tpl is None:
            return False
        height, width = ref_tpl.shape[:2]
        y1 = max(0, y - 6)
        y2 = min(img_h, y + height + 6)
        x1 = max(0, x - 6)
        x2 = min(img_w, x + width + 6)
        region = frame[y1:y2, x1:x2]
        # 白天模板或夜版模板命中其一即可；两边都用平方差，不放宽弹窗防护。
        if not (_matches(region, day) or _matches(region, night)):
            return False
    return True

@lru_cache(maxsize=1)
def _action_labels():
    directory = Path(__file__).parent / "page" / "courtyard_hud"
    loaded = []
    for n in ("action-switch", "action-idle"):
        raw = cv2.imread(str(directory / (n + ".png")))
        loaded.append(cv2.cvtColor(raw, cv2.COLOR_BGR2RGB) if raw is not None else None)
    return tuple(loaded)


def courtyard_actions(task):
    """庭院人物的操作菜单。核对两个相对位置固定的文字，避免在正常庭院触发。"""
    image = task.device.image
    if image is None or image.shape[:2] != (720, 1280):
        return False
    switch, idle = _action_labels()
    if switch is None or idle is None:
        return False
    search = image[215:605, 300:1220]
    if search.shape[0] < switch.shape[0] or search.shape[1] < switch.shape[1]:
        return False
    error, _, point, _ = cv2.minMaxLoc(cv2.matchTemplate(search, switch, cv2.TM_SQDIFF_NORMED))
    if error > .045:
        return False
    x, y = point[0] + 300 - 68, point[1] + 215 - 77
    h, w = idle.shape[:2]
    img_h, img_w = image.shape[:2]
    y1 = max(0, y - 5)
    y2 = min(img_h, y + h + 5)
    x1 = max(0, x - 5)
    x2 = min(img_w, x + w + 5)
    if (y2 - y1) < h or (x2 - x1) < w:
        return False
    return cv2.matchTemplate(image[y1:y2, x1:x2], idle, cv2.TM_SQDIFF_NORMED).min() < .05
