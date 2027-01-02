from __future__ import annotations

import ppocronnx.predict_system


def compute_safe_det_pad(
    height: int,
    width: int,
    *,
    max_aspect: float = 2.0,
) -> tuple[int, int]:
    """Return ``(pad_bottom, pad_right)`` needed so PP-OCR's ``limit_type='min'`` resize
    never explodes memory on extreme-aspect-ratio strip crops.

    ``ppocronnx``'s default ``DetResizeForTest`` scales the *shorter* side up to 960 px.
    A wide thin strip such as ``1280x95`` (aspect 13.5:1) gets upscaled to ``12928x960``,
    allocating >4 GB inside ONNXRuntime and triggering an instant cgroup OOM kill.
    Padding only the bottom/right preserves every detected ``(x, y)`` box coordinate in the
    original crop unchanged while capping the resized canvas around ~1920x960 (<120 MB).
    """
    h = int(height)
    w = int(width)
    if h <= 0 or w <= 0:
        return 0, 0
    pad_bottom = 0
    pad_right = 0
    if w > h * max_aspect:
        pad_bottom = max(0, int((w / max_aspect) - h + 0.999))
    elif h > w * max_aspect:
        pad_right = max(0, int((h / max_aspect) - w + 0.999))
    return pad_bottom, pad_right


class TextSystem(ppocronnx.predict_system.TextSystem):
    def __init__(
            self,
            use_angle_cls=False,
            box_thresh=0.6,
            unclip_ratio=1.6,
            rec_model_path=None,
            det_model_path=None,
            ort_providers=None
    ):
        super().__init__(
            use_angle_cls=use_angle_cls,
            box_thresh=box_thresh,
            unclip_ratio=unclip_ratio,
            rec_model_path=rec_model_path,
            det_model_path=det_model_path,
            ort_providers=ort_providers
        )

    def detect_and_ocr(self, img, drop_score=0.5, unclip_ratio=None, box_thresh=None):
        shape = getattr(img, 'shape', None)
        if shape is None or len(shape) < 2:
            return super().detect_and_ocr(
                img,
                drop_score=drop_score,
                unclip_ratio=unclip_ratio,
                box_thresh=box_thresh,
            )
        h, w = int(shape[0]), int(shape[1])
        pad_bottom, pad_right = compute_safe_det_pad(h, w)
        if pad_bottom == 0 and pad_right == 0:
            return super().detect_and_ocr(
                img,
                drop_score=drop_score,
                unclip_ratio=unclip_ratio,
                box_thresh=box_thresh,
            )
        import cv2

        padded = cv2.copyMakeBorder(
            img,
            0,
            pad_bottom,
            0,
            pad_right,
            cv2.BORDER_CONSTANT,
            value=(0, 0, 0),
        )
        results = super().detect_and_ocr(
            padded,
            drop_score=drop_score,
            unclip_ratio=unclip_ratio,
            box_thresh=box_thresh,
        )
        if not results:
            return results
        kept = []
        for item in results:
            box = getattr(item, 'box', None)
            if box is None:
                kept.append(item)
                continue
            try:
                xs = [float(p[0]) for p in box]
                ys = [float(p[1]) for p in box]
                cx = sum(xs) / len(xs)
                cy = sum(ys) / len(ys)
                if 0.0 <= cx <= w and 0.0 <= cy <= h:
                    kept.append(item)
            except Exception:
                kept.append(item)
        return kept


def sorted_boxes(dt_boxes):
    """
    Sort text boxes in order from top to bottom, left to right
    args:
        dt_boxes(array):detected text boxes with shape [4, 2]
    return:
        sorted boxes(array) with shape [4, 2]
    """
    num_boxes = dt_boxes.shape[0]
    sorted_boxes = sorted(dt_boxes, key=lambda x: (x[0][1], x[0][0]))
    _boxes = list(sorted_boxes)

    for i in range(num_boxes - 1):
        for j in range(i, -1, -1):
            if abs(_boxes[j + 1][0][1] - _boxes[j][0][1]) < 10 and \
                    (_boxes[j + 1][0][0] < _boxes[j][0][0]):
                tmp = _boxes[j]
                _boxes[j] = _boxes[j + 1]
                _boxes[j + 1] = tmp
            else:
                break
    return _boxes

# sorted_boxes() from PaddleOCR 2.6, newer and better than the one in ppocr-onnx
ppocronnx.predict_system.sorted_boxes = sorted_boxes
