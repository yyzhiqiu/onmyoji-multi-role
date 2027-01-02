from __future__ import annotations

import threading
import time
from typing import Dict, Optional

from module.base.decorator import cached_property
from module.logger import logger
from module.ocr.ppocr import TextSystem
from module.ocr.rpc import ModelProxy
from module.server.setting import State


class OcrModel:
    @cached_property
    def ch(self):
        return TextSystem()


OCR_MODEL = OcrModel()

_OCR_PROXY_CACHE: Dict[str, "FallbackOcrModel"] = {}
_LOCAL_OCR_LOCK = threading.Lock()


class FallbackOcrModel:
    """Routes OCR calls to the shared local OCR server and transparently falls back
    to in-process ``TextSystem`` if the server is unavailable or transiently errors.
    """

    is_proxy = True

    def __init__(self, address: str, lang: str = "ch", retry_interval: float = 30.0) -> None:
        self.address = address
        self.lang = lang
        self.retry_interval = float(retry_interval)
        self._proxy: Optional[ModelProxy] = None
        self._next_retry_mono: float = 0.0
        self._proxy_lock = threading.Lock()

    @property
    def connected_to_server(self) -> bool:
        return self._proxy is not None

    def _get_proxy(self) -> Optional[ModelProxy]:
        with self._proxy_lock:
            if self._proxy is not None:
                return self._proxy
            now = time.monotonic()
            if now < self._next_retry_mono:
                return None
            try:
                self._proxy = ModelProxy(self.address)
                return self._proxy
            except Exception as exc:
                self._next_retry_mono = now + self.retry_interval
                logger.warning(f"OCR 服务暂不可用 ({self.address})，自动回退本地进程内模型: {exc}")
                return None

    def _drop_proxy(self, exc: Exception) -> None:
        with self._proxy_lock:
            if self._proxy is not None:
                self._proxy.close()
                self._proxy = None
            self._next_retry_mono = time.monotonic() + self.retry_interval
        logger.warning(f"OCR 服务调用失败 ({self.address})，本次回退本地模型: {exc}")

    def _local(self):
        return getattr(OCR_MODEL, self.lang)

    def ocr_single_line(self, image):
        proxy = self._get_proxy()
        if proxy is not None:
            try:
                return proxy.ocr_single_line(image)
            except Exception as exc:
                self._drop_proxy(exc)
        with _LOCAL_OCR_LOCK:
            return self._local().ocr_single_line(image)

    def detect_and_ocr(self, image, drop_score: float = 0.5, unclip_ratio=None, box_thresh=None, vertical: bool = False):
        proxy = self._get_proxy()
        if proxy is not None:
            try:
                return proxy.detect_and_ocr(
                    image,
                    drop_score=drop_score,
                    unclip_ratio=unclip_ratio,
                    box_thresh=box_thresh,
                    vertical=vertical,
                )
            except Exception as exc:
                self._drop_proxy(exc)
        with _LOCAL_OCR_LOCK:
            local = self._local()
            if not vertical:
                return local.detect_and_ocr(
                    image,
                    drop_score=drop_score,
                    unclip_ratio=unclip_ratio,
                    box_thresh=box_thresh,
                )
            import numpy as np

            text_recognizer = local.text_recognizer

            def _rot(im):
                h, w = im.shape[0:2]
                return np.rot90(im) if (h * 1.0 / w >= 1.5) else im

            local.text_recognizer = lambda crops: text_recognizer([_rot(c) for c in crops])
            try:
                return local.detect_and_ocr(
                    image,
                    drop_score=drop_score,
                    unclip_ratio=unclip_ratio,
                    box_thresh=box_thresh,
                )
            finally:
                local.text_recognizer = text_recognizer


def get_ocr_model(lang: str = "ch"):
    deploy_config = State.deploy_config
    if deploy_config.UseOcrServer:
        address = deploy_config.OcrClientAddress or "127.0.0.1:22268"
        cache_key = f"{address}|{lang}"
        if cache_key not in _OCR_PROXY_CACHE:
            _OCR_PROXY_CACHE[cache_key] = FallbackOcrModel(address, lang=lang)
        return _OCR_PROXY_CACHE[cache_key]
    return getattr(OCR_MODEL, lang)
