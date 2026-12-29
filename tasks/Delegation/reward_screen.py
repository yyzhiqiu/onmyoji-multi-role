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

CHOICE_BUBBLE_BOX = (620, 150, 1240, 545)
CHOICE_BUBBLE_STEP = 4
CHOICE_BUBBLE_MIN_AREA = 8000
CHOICE_BUBBLE_MIN_WIDTH = 180
CHOICE_BUBBLE_MIN_HEIGHT = 55
CHOICE_BUBBLE_MAX_HEIGHT = 260
CHOICE_BUBBLE_MIN_ASPECT = 1.5
CHOICE_OCR_CONFIDENCE = 0.70
_CHOICE_FORBIDDEN_KEYWORDS = (
    '勾玉', '完成任务', '委派式神', '再考虑', '召回', '返回', '取消', '确认', '购买', '跳过',
)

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


def _is_parchment_rgb(r: int, g: int, b: int) -> bool:
    """判定像素是否属于委派剧情选项气泡的米黄羊皮纸底色（标准约 RGB 223,204,168）。"""
    return (
        195 <= r <= 245
        and 178 <= g <= 230
        and 140 <= b <= 198
        and 8 <= (r - g) <= 35
        and 18 <= (g - b) <= 55
    )


def _parchment_grid(image, box=CHOICE_BUBBLE_BOX, step=CHOICE_BUBBLE_STEP):
    """下采样提取候选区内的米黄气泡二值网格；非气泡帧直接短路返回 None。"""
    x1, y1, x2, y2 = box
    min_cells = max(1, CHOICE_BUBBLE_MIN_AREA // (step * step))
    if hasattr(image, 'dtype') and hasattr(np, 'int16'):
        roi = image[y1:y2:step, x1:x2:step]
        if getattr(roi, 'size', 0) == 0:
            return None
        r = roi[:, :, 0].astype(np.int16)
        g = roi[:, :, 1].astype(np.int16)
        b = roi[:, :, 2].astype(np.int16)
        mask = (
            (r >= 195) & (r <= 245)
            & (g >= 178) & (g <= 230)
            & (b >= 140) & (b <= 198)
            & ((r - g) >= 8) & ((r - g) <= 35)
            & ((g - b) >= 18) & ((g - b) <= 55)
        )
        if int(mask.sum()) < min_cells:
            return None
        return mask.tolist()
    if hasattr(image, 'rgb_at'):
        grid = []
        hits = 0
        for py in range(y1, y2, step):
            row = []
            for px in range(x1, x2, step):
                r, g, b = image.rgb_at(px, py)
                ok = _is_parchment_rgb(int(r), int(g), int(b))
                if ok:
                    hits += 1
                row.append(ok)
            grid.append(row)
        return grid if hits >= min_cells else None
    return None


def _find_bubble_components(grid, x1: int, y1: int, step: int = CHOICE_BUBBLE_STEP):
    """在 4px 下采样网格上用 8 邻域连通域提取符合委派对话气泡尺寸的候选框。"""
    if not grid or not grid[0]:
        return []
    gh = len(grid)
    gw = len(grid[0])
    min_cells = max(1, CHOICE_BUBBLE_MIN_AREA // (step * step))
    visited = [[False] * gw for _ in range(gh)]
    candidates = []
    for sy in range(gh):
        row = grid[sy]
        vrow = visited[sy]
        for sx in range(gw):
            if not row[sx] or vrow[sx]:
                continue
            stack = [(sx, sy)]
            vrow[sx] = True
            count = 0
            sum_x = 0
            sum_y = 0
            min_x = max_x = sx
            min_y = max_y = sy
            while stack:
                cx, cy = stack.pop()
                count += 1
                sum_x += cx
                sum_y += cy
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nx, ny = cx + dx, cy + dy
                    if 0 <= ny < gh and 0 <= nx < gw and grid[ny][nx] and not visited[ny][nx]:
                        visited[ny][nx] = True
                        stack.append((nx, ny))
            if count < min_cells:
                continue
            bx1 = x1 + min_x * step
            by1 = y1 + min_y * step
            bx2 = x1 + (max_x + 1) * step
            by2 = y1 + (max_y + 1) * step
            bw = bx2 - bx1
            bh = by2 - by1
            if bw < CHOICE_BUBBLE_MIN_WIDTH:
                continue
            if not (CHOICE_BUBBLE_MIN_HEIGHT <= bh <= CHOICE_BUBBLE_MAX_HEIGHT):
                continue
            aspect = bw / max(bh, 1)
            if aspect < CHOICE_BUBBLE_MIN_ASPECT:
                continue
            area = count * step * step
            cent_x = int(x1 + (sum_x / count) * step)
            cent_y = int(y1 + (sum_y / count) * step)
            candidates.append((aspect, area, bx1, by1, bx2, by2, cent_x, cent_y))
    # 优先检验更水平、面积更大的气泡，OCR 稳定性最高
    candidates.sort(key=lambda item: (-item[0], -item[1]))
    return [(bx1, by1, bx2, by2, cx, cy) for _, _, bx1, by1, bx2, by2, cx, cy in candidates]


def find_choice_bubble_rects(image):
    """在委派剧情右侧区域定位米黄色对话选项气泡候选框。"""
    if _valid_frame_shape(image) is None:
        return []
    grid = _parchment_grid(image, CHOICE_BUBBLE_BOX, CHOICE_BUBBLE_STEP)
    if grid is None:
        return []
    x1, y1, _, _ = CHOICE_BUBBLE_BOX
    return _find_bubble_components(grid, x1, y1, CHOICE_BUBBLE_STEP)


def dialogue_choice(task):
    """通用识别委派剧情右侧弹出的米黄色对话选项气泡（不依赖写死的单句台词截图）。

    多重安全门控：
    1. 必须在剧情态（右上角 I_REWARDS_CHAT 可见 + 底部暗色对白栏存在）；
    2. 排除委派详情/结算按钮（I_REWARDS_DONE / I_D_BACK 均不可见）；
    3. 右侧区域检出符合尺寸的大块羊皮纸色气泡；
    4. 气泡内 OCR 读出有效中文选项文本，且不含勾玉/收费/确认/返回等敏感按钮词。
    命中返回 ((click_x, click_y), cleaned_text)，否则返回 None。
    """
    if not task.appear(DelegationAssets.I_REWARDS_CHAT):
        return None
    if task.appear(DelegationAssets.I_REWARDS_DONE) or task.appear(DelegationAssets.I_D_BACK):
        return None
    image = getattr(getattr(task, 'device', None), 'image', None)
    shape = _valid_frame_shape(image)
    if shape is None:
        return None
    panel = image[600:690, 300:960]
    if panel is None or getattr(panel, 'size', 1) == 0:
        return None
    if np.median(panel.max(axis=2)) > 75:
        return None
    rects = find_choice_bubble_rects(image)
    if not rects:
        return None
    from module.ocr.models import get_ocr_model
    ocr = get_ocr_model()
    for bx1, by1, bx2, by2, cx, cy in rects:
        clamped = clamp_roi(shape, bx1 - 4, by1 - 4, bx2 + 4, by2 + 4)
        if clamped is None:
            continue
        px1, py1, px2, py2 = clamped
        crop = np.ascontiguousarray(image[py1:py2, px1:px2, ::-1])
        if getattr(crop, 'size', 1) == 0:
            continue
        words = ocr.detect_and_ocr(crop) or []
        kept = [w for w in words if float(getattr(w, 'score', 0.0) or 0.0) >= CHOICE_OCR_CONFIDENCE]
        if not kept:
            continue
        kept.sort(key=_word_sort_key)
        raw_text = ''.join(str(getattr(w, 'ocr_text', '') or '') for w in kept)
        compact = re.sub(r'\s+', '', raw_text)
        if any(kw in compact for kw in _CHOICE_FORBIDDEN_KEYWORDS):
            continue
        cleaned = _clean_dialogue(raw_text, min_cjk=1, allow_ellipsis=False)
        if not cleaned:
            continue
        centers = []
        for word in kept:
            bounds = box_bounds(getattr(word, 'box', None))
            if bounds is not None:
                centers.append((px1 + bounds[4], py1 + bounds[5]))
        if centers:
            avg_x = sum(pt[0] for pt in centers) / len(centers)
            avg_y = sum(pt[1] for pt in centers) / len(centers)
            click_x = int(max(bx1 + 20, min(bx2 - 20, round(avg_x))))
            click_y = int(max(by1 + 15, min(by2 - 15, round(avg_y))))
        else:
            click_x, click_y = cx, cy
        return (click_x, click_y), cleaned
    return None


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
