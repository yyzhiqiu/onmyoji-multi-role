"""委派奖励详情既有聊天控制又有完成按钮；动作前核对按钮的完整文字。"""
import re

import numpy as np

from tasks.Delegation.assets import DelegationAssets

DIALOGUE_OCR_CONFIDENCE = 0.72
DIALOGUE_DETECT_BOX = (290, 605, 980, 695)

DONE_RECT = (933, 265, 1190, 385)
DONE_INNER_RECT = (970, 295, 1150, 368)
BACK_RECT = (915, 381, 1132, 495)
BACK_INNER_RECT = (955, 416, 1065, 465)
RECALL_RECT = (928, 279, 1160, 390)
RECALL_INNER_RECT = (955, 298, 1135, 372)


def _box_center(box):
    if box is None:
        return (0.0, 0.0)
    try:
        cx, cy = box.mean(axis=0)
        return (float(cx), float(cy))
    except AttributeError:
        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        return (sum(xs) / len(xs), sum(ys) / len(ys))


def exact_button(image, rect, expected, inner_rect=None):
    from module.ocr.models import get_ocr_model
    x, y, right, bottom = rect
    crop = np.ascontiguousarray(image[y:bottom, x:right, ::-1])
    words = get_ocr_model().detect_and_ocr(crop) or []
    candidates = []
    for word in words:
        cx, cy = _box_center(getattr(word, 'box', None))
        ax, ay = x + cx, y + cy
        if inner_rect is not None:
            ix1, iy1, ix2, iy2 = inner_rect
            if not (ix1 <= ax <= ix2 and iy1 <= ay <= iy2):
                continue
        candidates.append((word, ax, ay))
    if len(candidates) != 1:
        return None
    word, ax, ay = candidates[0]
    if word.score < .88 or word.ocr_text.strip() != expected:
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
        if image is None:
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
    # 日常列表、结算按钮没有这个暗色底栏；避免把地图文字当成对白。
    panel = image[600:690, 300:960]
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
