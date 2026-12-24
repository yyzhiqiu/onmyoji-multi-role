"""Pure-Python OCR token parsers for role_vision (zero cv2/numpy dependencies)."""
from __future__ import annotations

import re
from typing import Iterable, Sequence
import unicodedata


_TITLE_SIDEBAR_TOKENS = ("账号", "修复", "公告", "扫码", "用户中心")
_AUTH_LOADING_TOKENS = frozenset(
    {
        "loggingin",
        "loggingin.",
        "loggingin..",
        "loggingin...",
        "正在登录",
        "正在登录中",
        "加载中",
        "加载中...",
    }
)


def _norm(text: object) -> str:
    if text is None:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text)))


def _token_text(item: object) -> str:
    if isinstance(item, str):
        return _norm(item)
    if isinstance(item, (tuple, list)) and item:
        return _norm(item[0])
    if hasattr(item, "text"):
        return _norm(getattr(item, "text"))
    if hasattr(item, "ocr_text"):
        return _norm(getattr(item, "ocr_text"))
    return _norm(item)


def parse_title_fallback(
    center_tokens: Iterable[object],
    sidebar_tokens: Iterable[object],
) -> bool:
    """Determine title screen from bottom '进入游戏' and right sidebar OCR tokens."""
    center = "".join(_token_text(item) for item in (center_tokens or ()))
    if "进入游戏" not in center:
        return False
    sidebar = [_token_text(item) for item in (sidebar_tokens or ())]
    return any(token in _TITLE_SIDEBAR_TOKENS for token in sidebar)


def detect_auth_prompt_tokens(tokens: Iterable[object]) -> dict | None:
    """Classify third-party auth expiration / QR login screens from OCR tokens."""
    texts = [t for t in (_token_text(item) for item in (tokens or ())) if t]
    if not texts:
        return None
    if all(t.lower() in _AUTH_LOADING_TOKENS for t in texts):
        return None

    compact = "".join(texts)
    upper = compact.upper()
    scanned = any(
        k in compact
        for k in ("已扫码", "扫描成功", "请在手机上确认", "请在手机端确认", "确认登录")
    )
    qr_expired = any(
        k in compact
        for k in ("二维码已失效", "二维码已过期", "已失效", "点击刷新")
    )

    if (
        "QQ授权登录" in upper
        or "使用QQ手机版扫码" in upper
        or (
            "QQ" in upper
            and any(k in compact for k in ("扫码授权", "扫码登录", "授权登录", "手机版扫码"))
        )
    ):
        return {
            "kind": "qr",
            "provider": "QQ",
            "message": "QQ 授权已过期，需要重新扫码授权登录",
            "scanned": scanned,
            "qr_expired": qr_expired,
            "crop": (340, 0, 940, 480),
        }
    if "微信" in compact and any(k in compact for k in ("授权登录", "扫码登录", "扫一扫", "二维码")):
        return {
            "kind": "qr",
            "provider": "微信",
            "message": "微信授权已过期，需要重新扫码授权登录",
            "scanned": scanned,
            "qr_expired": qr_expired,
            "crop": (0, 0, 1280, 648),
        }
    if any(k in compact for k in ("扫码授权登录", "扫码登录", "扫一扫登录", "使用手机扫码")):
        return {
            "kind": "qr",
            "provider": "扫码",
            "message": "账号授权已过期，需要重新扫码登录",
            "scanned": scanned,
            "qr_expired": qr_expired,
            "crop": (0, 0, 1280, 648),
        }
    if (
        "维护" not in compact
        and "更新" not in compact
        and any(
            k in compact
            for k in (
                "授权已过期",
                "授权过期",
                "授权失效",
                "登录已过期",
                "登录状态已失效",
                "重新授权",
            )
        )
    ):
        return {
            "kind": "expired",
            "provider": "账号",
            "message": "账号登录授权已过期，需要重新授权登录",
            "scanned": False,
            "qr_expired": False,
            "crop": (0, 0, 1280, 648),
        }
    return None


def parse_profile_identity_tokens(
    words: Sequence[object],
) -> tuple[str | None, str | None]:
    """Extract ``(role_name, uid)`` from profile-panel OCR words or OcrTokens.

    Each item may be either an ``OcrToken`` or a ``(text, x, y, ...)`` tuple.
    """
    uid: str | None = None
    name: str | None = None

    for item in words or ():
        if hasattr(item, "text") and hasattr(item, "cx") and hasattr(item, "cy"):
            text = _norm(getattr(item, "text"))
            x = float(getattr(item, "cx"))
            y = float(getattr(item, "cy"))
        elif isinstance(item, (tuple, list)) and len(item) >= 3:
            text = _norm(item[0])
            x = float(item[1])
            y = float(item[2])
        else:
            continue

        if uid is None:
            match = re.search(r"(?:编号)?(\d{6,12})", text)
            if match:
                uid = match.group(1)

        if name is None and 276 < y < 332 and x >= 226 and "生日" not in text and text != "昵称":
            cleaned = re.sub(r"^.*?昵称", "", text)
            if cleaned:
                name = cleaned

    return (name or None, uid)
