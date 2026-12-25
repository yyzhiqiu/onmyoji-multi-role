"""Pure-Python OCR parser for optional Onmyoji expansion-pack download modals.

When entering screens like 式神录, 图鉴, or 庭院, the game client may pop up an
optional resource-pack dialog such as ``「式神音频」扩展包下载`` or
``「万华卡集」扩展包下载`` containing a ``30天内不再提醒，可在设置界面进行下载``
checkbox and ``[取消]`` / ``[下载]`` buttons.

Clicking ``[下载]`` starts a multi-GB download and disrupts automation, so this
module strictly locates ``[取消]`` (left half of screen) and, when present, the
``30天内不再提醒`` radio circle to silence the prompt for 30 days.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from module.ocr.vision_ocr import box_bounds, normalize_ocr_text


@dataclass(frozen=True)
class ExpansionDownloadModal:
    """Detected optional expansion-pack download dialog and safe click targets."""

    cancel_point: tuple[int, int]
    suppress_checkbox_point: tuple[int, int] | None = None
    title: str = ""


def parse_expansion_download_modal(
    words: Iterable[object] | None,
    *,
    min_score: float = 0.65,
) -> ExpansionDownloadModal | None:
    """Detect an optional expansion-pack download dialog from OCR detections.

    Returns an :class:`ExpansionDownloadModal` pointing at ``取消`` (and, when
    present, the ``30天内不再提醒`` radio circle) or ``None`` if no such dialog
    is visible. Never returns coordinates on the right-hand ``下载`` button.
    """
    kept: list[tuple[str, tuple[float, float, float, float, float, float]]] = []
    for word in words or ():
        try:
            score = float(getattr(word, "score", 0.0))
        except (TypeError, ValueError):
            continue
        if score < min_score:
            continue
        text = normalize_ocr_text(getattr(word, "ocr_text", ""))
        if not text:
            continue
        bounds = box_bounds(getattr(word, "box", None))
        if bounds is None:
            continue
        kept.append((text, bounds))

    if not kept:
        return None

    joined = "".join(text for text, _ in kept)
    is_expansion = (
        "扩展包下载" in joined
        or ("支持后台下载" in joined and "是否下载" in joined)
        or ("万华卡集" in joined and "是否下载" in joined)
        or ("扩展包" in joined and "是否下载" in joined)
    )
    if not is_expansion:
        return None

    cancel_point: tuple[int, int] | None = None
    suppress_point: tuple[int, int] | None = None
    title = ""

    for text, (left, top, right, bottom, cx, cy) in kept:
        if not title and "扩展包下载" in text and 120 <= cy <= 280:
            title = text
        if text in ("取消", "否", "暂不下载") and cx < 640 and 340 <= cy <= 580:
            cancel_point = (int(round(cx)), int(round(cy)))
        if (
            suppress_point is None
            and ("30天内不再提醒" in text or "不再提醒" in text)
            and 340 <= cy <= 480
            and left >= 380
        ):
            # On 1280x720 the radio circle sits ~40px left of the label text
            # (measured on live screenshot: text x1=474, circle cx=433.5, cy=417.5).
            # If OCR includes the leading circle glyph ("○30天..." / "O30天..."),
            # aim slightly inside the left edge of the text box instead.
            if text[:1] in ("○", "〇", "O", "o", "0") and (
                "30天" in text[1:] or "不再提醒" in text[1:]
            ):
                cb_x = int(round(left + 16))
            else:
                cb_x = int(round(left - 40))
            cb_x = max(360, min(520, cb_x))
            suppress_point = (cb_x, int(round(cy)))

    if cancel_point is None:
        return None

    return ExpansionDownloadModal(
        cancel_point=cancel_point,
        suppress_checkbox_point=suppress_point,
        title=title,
    )
