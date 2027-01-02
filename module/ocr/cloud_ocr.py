"""Optional cloud OCR provider (Baidu AI Cloud) with strict QPS/quota guards and local fallback.

Disabled by default until explicitly enabled via ``config/rotation/ocr_cloud.json`` or
environment variables (``OAS_BAIDU_OCR_ENABLED=1``, ``OAS_BAIDU_OCR_API_KEY``,
``OAS_BAIDU_OCR_SECRET_KEY``). Any timeout, rate limit, quota cap, or HTTP error returns
``None`` so callers transparently fall back to the local ONNX PaddleOCR engine.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional

TZ_SHANGHAI = timezone(timedelta(hours=8))

_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
_ENDPOINT_URLS = {
    "general": "https://aip.baidubce.com/rest/2.0/ocr/v1/general",
    "accurate": "https://aip.baidubce.com/rest/2.0/ocr/v1/accurate",
}


@dataclass(frozen=True)
class BaiduOcrConfig:
    enabled: bool = False
    api_key: str = ""
    secret_key: str = ""
    endpoint: str = "general"  # "general" (1000/mo free) or "accurate" (500/mo free)
    min_area: int = 40_000     # Route only larger multi-box crops (>= ~200x200) to cloud
    qps_limit: float = 1.8     # Safe margin under free-tier 2 QPS limit
    monthly_limit: int = 900   # Safe margin under free-tier 1000/mo cap
    timeout: float = 1.5       # Fast timeout so fallback to local ONNX never stalls tasks

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.api_key.strip() and self.secret_key.strip())


def _default_rotation_dir() -> Path:
    env_dir = os.environ.get("OAS_ROTATION_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parents[2] / "config" / "rotation"


def load_baidu_ocr_config(config_path: Optional[Path] = None) -> BaiduOcrConfig:
    """Load Baidu OCR settings from JSON file with optional environment overrides."""
    path = Path(config_path) if config_path is not None else (_default_rotation_dir() / "ocr_cloud.json")
    raw: Dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            raw = {}

    def _bool_env(name: str, default: bool) -> bool:
        val = os.environ.get(name)
        if val is None:
            return default
        return val.strip().lower() in ("1", "true", "yes", "on")

    enabled = _bool_env("OAS_BAIDU_OCR_ENABLED", bool(raw.get("enabled", False)))
    api_key = str(os.environ.get("OAS_BAIDU_OCR_API_KEY", raw.get("api_key", "")) or "").strip()
    secret_key = str(os.environ.get("OAS_BAIDU_OCR_SECRET_KEY", raw.get("secret_key", "")) or "").strip()
    endpoint = str(os.environ.get("OAS_BAIDU_OCR_ENDPOINT", raw.get("endpoint", "general")) or "general").strip().lower()
    if endpoint not in _ENDPOINT_URLS:
        endpoint = "general"

    def _int_val(env_name: str, key: str, default: int, lo: int) -> int:
        v = os.environ.get(env_name, raw.get(key, default))
        try:
            return max(lo, int(v))
        except (TypeError, ValueError):
            return default

    def _float_val(env_name: str, key: str, default: float, lo: float) -> float:
        v = os.environ.get(env_name, raw.get(key, default))
        try:
            return max(lo, float(v))
        except (TypeError, ValueError):
            return default

    return BaiduOcrConfig(
        enabled=enabled,
        api_key=api_key,
        secret_key=secret_key,
        endpoint=endpoint,
        min_area=_int_val("OAS_BAIDU_OCR_MIN_AREA", "min_area", 40_000, 0),
        qps_limit=_float_val("OAS_BAIDU_OCR_QPS", "qps_limit", 1.8, 0.2),
        monthly_limit=_int_val("OAS_BAIDU_OCR_MONTHLY_LIMIT", "monthly_limit", 900, 1),
        timeout=_float_val("OAS_BAIDU_OCR_TIMEOUT", "timeout", 1.5, 0.3),
    )


def parse_baidu_words_result(payload: Dict[str, Any], *, drop_score: float = 0.5) -> Optional[List[Dict[str, Any]]]:
    """Convert Baidu OCR ``words_result`` JSON into ``OcrServer`` box/text/score dicts."""
    if not isinstance(payload, dict) or payload.get("error_code"):
        return None
    words = payload.get("words_result")
    if not isinstance(words, list):
        return None
    out: List[Dict[str, Any]] = []
    for item in words:
        if not isinstance(item, dict):
            continue
        text = str(item.get("words") or "")
        loc = item.get("location")
        if not text or not isinstance(loc, dict):
            continue
        try:
            x = float(loc.get("left", 0))
            y = float(loc.get("top", 0))
            w = float(loc.get("width", 0))
            h = float(loc.get("height", 0))
        except (TypeError, ValueError):
            continue
        prob = item.get("probability")
        score = 0.95
        if isinstance(prob, dict) and prob.get("average") is not None:
            try:
                score = float(prob["average"])
            except (TypeError, ValueError):
                score = 0.95
        if score < drop_score:
            continue
        box = [
            [x, y],
            [x + w, y],
            [x + w, y + h],
            [x, y + h],
        ]
        out.append({"box": box, "ocr_text": text, "score": score})
    return out


class BaiduCloudOcrClient:
    """Rate-limited, quota-guarded Baidu AI Cloud OCR client with safe fallback."""

    def __init__(
        self,
        config: Optional[BaiduOcrConfig] = None,
        *,
        usage_path: Optional[Path] = None,
        http_post=None,
    ) -> None:
        self.config = config if config is not None else load_baidu_ocr_config()
        self.usage_path = Path(usage_path) if usage_path is not None else (_default_rotation_dir() / "ocr_cloud_usage.json")
        self._http_post = http_post
        self._lock = threading.Lock()
        self._token: str = ""
        self._token_expires_at: float = 0.0
        self._last_call_mono: float = 0.0
        self._usage_month: str = ""
        self._usage_count: int = 0
        self._load_usage()

    def _current_month(self) -> str:
        return datetime.now(TZ_SHANGHAI).strftime("%Y-%m")

    def _load_usage(self) -> None:
        cur = self._current_month()
        self._usage_month = cur
        self._usage_count = 0
        if not self.usage_path.is_file():
            return
        try:
            data = json.loads(self.usage_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("month") == cur:
                self._usage_count = max(0, int(data.get("count", 0)))
        except Exception:
            pass

    def _record_usage_locked(self) -> None:
        cur = self._current_month()
        if self._usage_month != cur:
            self._usage_month = cur
            self._usage_count = 0
        self._usage_count += 1
        try:
            self.usage_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.usage_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"month": self._usage_month, "count": self._usage_count}, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, self.usage_path)
        except Exception:
            pass

    def _post(self, url: str, *, params=None, data=None, timeout: float = 1.5) -> Dict[str, Any]:
        if self._http_post is not None:
            return self._http_post(url, params=params, data=data, timeout=timeout)
        import requests

        resp = requests.post(url, params=params, data=data, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def _get_token_locked(self) -> Optional[str]:
        now = time.time()
        if self._token and now < self._token_expires_at:
            return self._token
        try:
            payload = self._post(
                _TOKEN_URL,
                params={
                    "grant_type": "client_credentials",
                    "client_id": self.config.api_key,
                    "client_secret": self.config.secret_key,
                },
                timeout=min(3.0, max(self.config.timeout, 1.5)),
            )
        except Exception:
            return None
        token = str(payload.get("access_token") or "").strip() if isinstance(payload, dict) else ""
        if not token:
            return None
        expires_in = int(payload.get("expires_in") or 2592000)
        self._token = token
        self._token_expires_at = now + max(300, expires_in - 3600)
        return token

    @staticmethod
    def _encode_jpeg(image: Any) -> Optional[bytes]:
        if isinstance(image, (bytes, bytearray)):
            return bytes(image)
        try:
            import cv2

            ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok:
                return None
            return buf.tobytes()
        except Exception:
            return None

    def try_detect_and_ocr(
        self,
        image: Any,
        *,
        drop_score: float = 0.5,
        vertical: bool = False,
    ) -> Optional[List[Dict[str, Any]]]:
        """Attempt cloud OCR for eligible large images; return ``None`` to fall back locally."""
        if not self.config.configured or vertical:
            return None
        shape = getattr(image, "shape", None)
        if shape is not None and len(shape) >= 2:
            if int(shape[0]) * int(shape[1]) < self.config.min_area:
                return None

        with self._lock:
            cur_month = self._current_month()
            if self._usage_month != cur_month:
                self._usage_month = cur_month
                self._usage_count = 0
            if self._usage_count >= self.config.monthly_limit:
                return None
            min_interval = 1.0 / max(0.2, self.config.qps_limit)
            now_mono = time.monotonic()
            if self._last_call_mono > 0 and (now_mono - self._last_call_mono) < min_interval:
                return None
            token = self._get_token_locked()
            if not token:
                return None
            self._last_call_mono = now_mono
            self._record_usage_locked()

        jpg = self._encode_jpeg(image)
        if not jpg:
            return None

        url = _ENDPOINT_URLS.get(self.config.endpoint, _ENDPOINT_URLS["general"])
        try:
            payload = self._post(
                url,
                params={"access_token": token},
                data={
                    "image": base64.b64encode(jpg).decode("ascii"),
                    "probability": "true",
                    "detect_direction": "false",
                },
                timeout=self.config.timeout,
            )
        except Exception:
            return None
        return parse_baidu_words_result(payload, drop_score=drop_score)
