"""委派奖励详情既有聊天控制又有完成按钮；动作前核对按钮的完整文字。"""
import importlib.util
from pathlib import Path
import re
import sys

import numpy as np

from tasks.Delegation.assets import DelegationAssets

try:
    from module.ocr.vision_ocr import box_bounds, clamp_roi
except ImportError:
    _vo_spec = importlib.util.spec_from_file_location(
        '_delegation_reward_vision_ocr',
        Path(__file__).resolve().parents[2] / 'module' / 'ocr' / 'vision_ocr.py',
    )
    _vo_mod = importlib.util.module_from_spec(_vo_spec)
    sys.modules[_vo_spec.name] = _vo_mod
    _vo_spec.loader.exec_module(_vo_mod)
    box_bounds = _vo_mod.box_bounds
    clamp_roi = _vo_mod.clamp_roi

DIALOGUE_OCR_CONFIDENCE = 0.72
DIALOGUE_DETECT_BOX = (290, 605, 980, 695)
SETTLEMENT_CONTINUE_BOX = (460, 655, 820, 718)
SETTLEMENT_CONTINUE_CONFIDENCE = 0.80

DONE_RECT = (933, 265, 1190, 385)
DONE_INNER_RECT = (970, 295, 1150, 368)
BACK_RECT = (915, 381, 1132, 495)
BACK_INNER_RECT = (955, 416, 1065, 465)
RECALL_RECT = (928, 279, 1160, 390)
RECALL_INNER_RECT = (955, 298, 1135, 372)


def _valid_frame_shape(image):
    if image is None:
        return None
    shape = getattr(image, 'shape', getattr(image, '_shape', None))
    if shape is None:
        return None
    try:
        if len(shape) < 2:
            return None
        h, w = int(shape[0]), int(shape[1])
    except (TypeError, ValueError):
        return None
    if (h, w) != (720, 1280):
        return None
    return (h, w)


def _box_center(box):
    bounds = box_bounds(box)
    if bounds is None:
        return (0.0, 0.0)
    _, _, _, _, cx, cy = bounds
    return (cx, cy)


def exact_button(image, rect, expected, inner_rect=None):
    shape = _valid_frame_shape(image)
    if shape is None:
        return None
    clamped = clamp_roi(shape, *rect)
    if clamped is None:
        return None
    from module.ocr.models import get_ocr_model
    x, y, right, bottom = clamped
    crop = np.ascontiguousarray(image[y:bottom, x:right, ::-1])
    if getattr(crop, 'size', 1) == 0:
        return None
    words = get_ocr_model().detect_and_ocr(crop) or []
    candidates = []
    for word in words:
        bounds = box_bounds(getattr(word, 'box', None))
        if bounds is None:
            continue
        _, _, _, _, cx, cy = bounds
        ax, ay = x + cx, y + cy
        if inner_rect is not None:
            ix1, iy1, ix2, iy2 = inner_rect
            if not (ix1 <= ax <= ix2 and iy1 <= ay <= iy2):
                continue
        candidates.append((word, ax, ay))
    if len(candidates) != 1:
        return None
    word, ax, ay = candidates[0]
    if getattr(word, 'score', 0) < .88 or getattr(word, 'ocr_text', '').strip() != expected:
        return None
    return int(ax), int(ay)


def result_buttons(task):
    if not task.appear(DelegationAssets.I_REWARDS_DONE):
        return None
    image = task.device.image
    done = exact_button(image, DONE_RECT, '完成任务', inner_rect=DONE_INNER_RECT)
    back = exact_button(image, BACK_RECT, '返回', inner_rect=BACK_INNER_RECT)
    return (done, back) if done and back else None


def detail_back(task):
    buttons = result_buttons(task)
    if buttons:
        return buttons[1]
    if not task.appear(DelegationAssets.I_D_BACK):
        return None
    # 在途委派的“完成（30 勾玉）”“召回”“返回”相邻，导航只认可最后一个。
    image = task.device.image
    if not exact_button(image, RECALL_RECT, '召回', inner_rect=RECALL_INNER_RECT):
        return None
    return exact_button(image, BACK_RECT, '返回', inner_rect=BACK_INNER_RECT)


def _clean_dialogue(text, *, min_cjk: int = 4, allow_ellipsis: bool = False):
    cleaned = re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]', '', text or '')
    if len(re.findall(r'[\u4e00-\u9fff]', cleaned)) >= min_cjk:
        return cleaned
    if allow_ellipsis and re.search(r'[…\.。！？!?~～]{2,}', text or ''):
        return re.sub(r'\s+', '', text or '')
    return None


def _word_sort_key(word):
    cx, cy = _box_center(getattr(word, 'box', None))
    return (round(cy / 24), cx)


def raw_dialogue_ocr(task) -> str:
    """读取对白区原始文本供卡死日志排查，失败时返回空串。"""
    try:
        image = task.device.image
        if _valid_frame_shape(image) is None:
            return ''
        from module.ocr.models import get_ocr_model
        x1, y1, x2, y2 = DIALOGUE_DETECT_BOX
        words = get_ocr_model().detect_and_ocr(np.ascontiguousarray(image[y1:y2, x1:x2, ::-1])) or []
        return ' | '.join(
            f"{getattr(w, 'ocr_text', '')}({getattr(w, 'score', 0):.2f})"
            for w in words
        )
    except Exception:
        return ''


def dialogue_text(task, *, min_cjk: int = 4, allow_ellipsis: bool = False):
    """只在委派剧情的暗色对白框内读到明确文字时，允许点击对白继续。"""
    if not task.appear(DelegationAssets.I_REWARDS_CHAT):
        return None
    image = task.device.image
    if _valid_frame_shape(image) is None:
        return None
    # 日常列表、结算按钮没有这个暗色底栏；避免把地图文字当成对白。
    panel = image[600:690, 300:960]
    if panel is None or getattr(panel, 'size', 1) == 0:
        return None
    if np.median(panel.max(axis=2)) > 75:
        return None
    from module.ocr.models import get_ocr_model
    ocr = get_ocr_model()
    x1, y1, x2, y2 = DIALOGUE_DETECT_BOX
    # 剧情对白可能跨两行，先用完整暗框做检测拼接，再回退单行识别。
    words = ocr.detect_and_ocr(np.ascontiguousarray(image[y1:y2, x1:x2, ::-1])) or []
    kept = [w for w in words if w.score >= DIALOGUE_OCR_CONFIDENCE]
    if kept:
        kept.sort(key=_word_sort_key)
        detected = _clean_dialogue(''.join(w.ocr_text for w in kept), min_cjk=min_cjk, allow_ellipsis=allow_ellipsis)
        if detected:
            return detected
    line = np.ascontiguousarray(image[615:666, 310:955, ::-1])
    text, confidence = ocr.ocr_single_line(line)
    if confidence < DIALOGUE_OCR_CONFIDENCE:
        return None
    return _clean_dialogue(text, min_cjk=min_cjk, allow_ellipsis=allow_ellipsis)


def settlement_continue_point(task):
    """兜底识别「顺利达成/完美达成/差强人意」委派结算页底部的「点击屏幕继续」提示。

    当大号祝碗动画或暗化帧使红色巴纹模板得分略低于阈值时，若底部暗色遮罩区
    高置信度出现「点击屏幕继续」，返回其中心点以便安全推进结算（绝不触碰收费按钮）。
    """
    image = getattr(getattr(task, 'device', None), 'image', None)
    if _valid_frame_shape(image) is None:
        return None
    if task.appear(DelegationAssets.I_REWARDS_DONE):
        return None
    panel = image[655:718, 460:820]
    if panel is None or getattr(panel, 'size', 1) == 0:
        return None
    if np.median(panel.max(axis=2)) > 95:
        return None
    from module.ocr.models import get_ocr_model
    x1, y1, x2, y2 = SETTLEMENT_CONTINUE_BOX
    words = get_ocr_model().detect_and_ocr(np.ascontiguousarray(image[y1:y2, x1:x2, ::-1])) or []
    for word in words:
        score = float(getattr(word, 'score', 0.0) or 0.0)
        text = re.sub(r'\s+', '', str(getattr(word, 'ocr_text', '') or ''))
        if score >= SETTLEMENT_CONTINUE_CONFIDENCE and ('点击屏幕继续' in text or '点击继续' in text):
            bounds = box_bounds(getattr(word, 'box', None))
            if bounds is not None:
                return int(x1 + bounds[4]), int(y1 + bounds[5])
            return (640, 686)
    return None
