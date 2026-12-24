"""Pure-Python OCR geometry, ROI clamping, and BGR crop preparation helpers.

Designed to stay importable without ``cv2`` or ``numpy`` so unit tests can
exercise ROI validation, polygon bounds extraction, and text normalization in
minimal Python environments.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Iterable, Sequence
import unicodedata


@dataclass(frozen=True)
class OcrToken:
    """Normalized OCR detection item with axis-aligned bounds and center."""

    text: str
    score: float
    cx: float
    cy: float
    left: float
    top: float
    right: float
    bottom: float


def normalize_ocr_text(text: object) -> str:
    """Normalize OCR text with NFKC and strip all whitespace."""
    if text is None:
        return ""
    normalized = unicodedata.normalize("NFKC", str(text))
    return re.sub(r"\s+", "", normalized)


def clamp_roi(
    shape: Sequence[int] | None,
    x1: float | int,
    y1: float | int,
    x2: float | int,
    y2: float | int,
) -> tuple[int, int, int, int] | None:
    """Clamp ``(x1, y1, x2, y2)`` into image bounds ``shape[:2]``.

    Returns ``None`` when ``shape`` is invalid or the clamped rectangle is empty.
    """
    if shape is None:
        return None
    try:
        if len(shape) < 2:
            return None
        height = int(shape[0])
        width = int(shape[1])
    except (TypeError, ValueError):
        return None
    if height <= 0 or width <= 0:
        return None
    try:
        rx1 = max(0, min(width, int(x1)))
        ry1 = max(0, min(height, int(y1)))
        rx2 = max(0, min(width, int(x2)))
        ry2 = max(0, min(height, int(y2)))
    except (TypeError, ValueError):
        return None
    if rx2 <= rx1 or ry2 <= ry1:
        return None
    return (rx1, ry1, rx2, ry2)


def box_bounds(box: object) -> tuple[float, float, float, float, float, float] | None:
    """Safely extract ``(left, top, right, bottom, cx, cy)`` from an OCR box.

    Supports numpy ndarrays, nested sequences of ``(x, y)`` coordinates, and
    lightweight stubs exposing ``.mean(axis=0)``. Returns ``None`` on ``None``,
    empty, malformed, or non-finite inputs instead of raising.
    """
    if box is None:
        return None

    raw = box
    tolist = getattr(box, "tolist", None)
    if callable(tolist):
        try:
            raw = tolist()
        except Exception:
            raw = box

    if isinstance(raw, (list, tuple)):
        xs: list[float] = []
        ys: list[float] = []
        for pt in raw:
            if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                continue
            try:
                fx = float(pt[0])
                fy = float(pt[1])
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(fx) and math.isfinite(fy)):
                continue
            xs.append(fx)
            ys.append(fy)
        if xs:
            left = min(xs)
            right = max(xs)
            top = min(ys)
            bottom = max(ys)
            cx = sum(xs) / len(xs)
            cy = sum(ys) / len(ys)
            return (left, top, right, bottom, cx, cy)
        return None

    mean_fn = getattr(box, "mean", None)
    if callable(mean_fn):
        try:
            center = mean_fn(axis=0)
            if center is not None and len(center) >= 2:
                cx = float(center[0])
                cy = float(center[1])
                if math.isfinite(cx) and math.isfinite(cy):
                    return (cx, cy, cx, cy, cx, cy)
        except Exception:
            return None

    return None


def prepare_bgr_crop(
    image: object,
    roi: Sequence[int | float] | None = None,
    *,
    color: str = "rgb",
):
    """Validate ``image``, clamp ``roi``, and convert RGB->BGR when requested.

    Returns ``None`` if ``image`` is ``None``, not a 3-channel HxWxC array, or
    the clamped crop is empty.
    """
    if image is None:
        return None
    shape = getattr(image, "shape", None)
    if shape is None:
        return None
    try:
        ndim = int(getattr(image, "ndim", len(shape)))
        if ndim != 3 or len(shape) != 3:
            return None
        height, width, channels = int(shape[0]), int(shape[1]), int(shape[2])
    except (TypeError, ValueError):
        return None
    if height <= 0 or width <= 0 or channels < 3:
        return None

    mode = str(color or "").lower()
    if mode not in ("rgb", "bgr"):
        raise ValueError(f"Unsupported color format: {color!r}")

    if roi is not None:
        try:
            if len(roi) != 4:
                return None
            x1, y1, x2, y2 = roi
        except TypeError:
            return None
        clamped = clamp_roi(shape, x1, y1, x2, y2)
        if clamped is None:
            return None
        cx1, cy1, cx2, cy2 = clamped
        crop = image[cy1:cy2, cx1:cx2]
    else:
        crop = image

    if crop is None or getattr(crop, "size", 1) == 0:
        return None

    if mode == "rgb":
        crop = crop[:, :, ::-1]

    try:
        import numpy as np

        as_contig = getattr(np, "ascontiguousarray", None)
        if callable(as_contig):
            return as_contig(crop)
    except ImportError:
        pass

    copy_fn = getattr(crop, "copy", None)
    return copy_fn() if callable(copy_fn) else crop


def extract_ocr_tokens(
    words: Iterable[object] | None,
    *,
    min_score: float = 0.0,
    offset: tuple[float, float] = (0.0, 0.0),
) -> list[OcrToken]:
    """Convert raw OCR result objects into typed :class:`OcrToken` instances."""
    ox, oy = float(offset[0]), float(offset[1])
    tokens: list[OcrToken] = []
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
        left, top, right, bottom, cx, cy = bounds
        tokens.append(
            OcrToken(
                text=text,
                score=score,
                cx=cx + ox,
                cy=cy + oy,
                left=left + ox,
                top=top + oy,
                right=right + ox,
                bottom=bottom + oy,
            )
        )
    return tokens
