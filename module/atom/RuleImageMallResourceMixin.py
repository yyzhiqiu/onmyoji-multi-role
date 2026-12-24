# module/atom/image/image_mall_resource.py

from module.logger import logger
from module.atom.ocr import RuleOcr


class RuleImageMallResourceMixin:
    """
    RuleImage 的 mall_resource 能力扩展
    """

    # mall_resource 专用偏移参数
    MALL_RESOURCE_X_OFFSET = 40
    MALL_RESOURCE_RIGHT_EXTEND = 70

    def match_and_get_roi(self, image, threshold=None):
        """
        - match 成功 → 返回 (x, y, w, h)
        - match 失败 / 异常 → 返回 None
        """
        try:
            ok = self.match(image, threshold)
        except Exception as e:
            logger.error(f"match exception: {e}")
            return None

        if not ok:
            return None

        try:
            mat = self.image
            if mat is None or mat.shape[0] == 0 or mat.shape[1] == 0:
                return None

            h, w = mat.shape[:2]
            x = int(self.roi_front[0])
            y = int(self.roi_front[1])

            return (x, y, int(w), int(h))
        except Exception:
            return None

    def get_mall_resource_text_roi(self, image, threshold=None):
        """
        mall_resource 专用：
        - 定位 icon
        - 推导文本 OCR ROI（匹配失败时返回 None，让上层回退到固定位置 OCR）

        return: roi or None
        """
        try:
            icon_roi = self.match_and_get_roi(image, threshold)
            if icon_roi is None:
                return None
            ix, iy, iw, ih = icon_roi

            x = max(0, int(ix) + self.MALL_RESOURCE_X_OFFSET)
            y = max(0, int(iy))
            w = max(1, int(iw) + self.MALL_RESOURCE_RIGHT_EXTEND)
            h = max(1, int(ih))
            shape = getattr(image, "shape", None)
            if shape is not None and len(shape) >= 2:
                img_h, img_w = int(shape[0]), int(shape[1])
                if x >= img_w or y >= img_h:
                    return None
                w = min(w, img_w - x)
                h = min(h, img_h - y)
                if w <= 0 or h <= 0:
                    return None

            return (x, y, w, h)
        except Exception:
            return None

    def build_mall_resource_ocr(self, image, threshold=None, name="mall_resource"):
        """
        mall_resource 专用快捷方法：
        - 定位 icon
        - 推导 OCR ROI
        - 构造 RuleOcr

        return: RuleOcr | None
        """
        try:
            roi = self.get_mall_resource_text_roi(image, threshold)
            if roi is None:
                return None

            return RuleOcr(
                roi=roi,
                area=roi,
                mode="Quantity",
                method="Default",
                keyword="",
                name=name
            )
        except Exception:
            return None
