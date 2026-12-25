"""Battle-progress-aware stuck guard for long-running battle_wait loops.

Fixes two production bugs observed on live multi-role deployments:
1. Clicking ``I_PREPARE_HIGHLIGHT`` (or any control inside ``battle_wait``) invokes
   ``device.handle_control_check()``, which calls ``device.stuck_record_clear()`` and
   silently wipes ``'BATTLE_STATUS_S'`` from ``device.detect_record``. That collapses
   the stuck timeout from 300s down to 110s and falsely kills live battles mid-fight.
2. Legitimate >5-minute fights (e.g. DemonEncounter bosses with <6 players or slow
   Netherworld 70-wave clears) hit ``stuck_timer_long`` (300s) even while the screen
   is visibly animating and progressing.

``BattleStuckGuard`` keeps ``'BATTLE_STATUS_S'`` armed on every loop iteration and
extends ``stuck_timer_long`` ONLY when periodic downsampled frame diffs prove the
battle is actively progressing (MAD >= ``min_mad``). Truly frozen screens still
trip ``GameStuckError`` cleanly.
"""
from __future__ import annotations

import time
from typing import Any

from module.logger import logger


def downsample_gray(image: Any, stride_y: int = 20, stride_x: int = 20):
    """Return a tiny float32 grayscale thumbnail via strided slicing (no cv2 required)."""
    if image is None:
        return None
    shape = getattr(image, "shape", None)
    if not shape or len(shape) < 2:
        return None
    h, w = int(shape[0]), int(shape[1])
    if h < stride_y or w < stride_x:
        return None
    try:
        sub = image[::stride_y, ::stride_x]
        if len(shape) == 3 and int(shape[2]) >= 3:
            # Fast integer/float mean across channels (works for RGB or BGR alike)
            return sub[:, :, :3].astype("float32").mean(axis=2)
        return sub.astype("float32")
    except Exception:
        return None


def frame_mad(thumb_a: Any, thumb_b: Any) -> float | None:
    """Compute Mean Absolute Difference between two equal-shaped grayscale thumbnails."""
    if thumb_a is None or thumb_b is None:
        return None
    if getattr(thumb_a, "shape", None) != getattr(thumb_b, "shape", None):
        return None
    try:
        diff = thumb_a - thumb_b
        return float(abs(diff).mean())
    except Exception:
        return None


class BattleStuckGuard:
    """Keep ``BATTLE_STATUS_S`` armed and extend long-wait timer only while frames progress."""

    def __init__(
        self,
        *,
        marker: str = "BATTLE_STATUS_S",
        sample_interval: float = 45.0,
        extend_interval: float = 120.0,
        min_mad: float = 2.5,
        max_extensions: int = 8,
    ):
        self.marker = marker
        self.sample_interval = max(5.0, float(sample_interval))
        self.extend_interval = max(30.0, float(extend_interval))
        self.min_mad = max(0.1, float(min_mad))
        self.max_extensions = max(0, int(max_extensions))
        self.extensions_used = 0
        self._last_sample_at: float | None = None
        self._last_extend_at: float | None = None
        self._last_thumb: Any = None
        self._saw_progress_since_extend: bool = False

    def arm(self, device: Any, now: float | None = None) -> None:
        """Initial registration at battle_wait entry."""
        ts = time.monotonic() if now is None else float(now)
        self._last_extend_at = ts
        self._last_sample_at = ts
        self._last_thumb = None
        self._saw_progress_since_extend = False
        self._ensure_marker(device)

    def _ensure_marker(self, device: Any) -> None:
        detect_record = getattr(device, "detect_record", None)
        if detect_record is None or self.marker not in detect_record:
            add_fn = getattr(device, "stuck_record_add", None)
            if callable(add_fn):
                add_fn(self.marker)

    def keep_alive(self, device: Any, image: Any = None, now: float | None = None) -> bool:
        """Maintain ``BATTLE_STATUS_S`` after clicks and extend timer when frames change.

        Returns True if an extension was granted on this tick.
        """
        ts = time.monotonic() if now is None else float(now)
        if self._last_extend_at is None:
            self._last_extend_at = ts
        if self._last_sample_at is None:
            self._last_sample_at = ts

        # Always restore marker if a click (e.g. I_PREPARE_HIGHLIGHT) cleared detect_record.
        self._ensure_marker(device)

        frame = image if image is not None else getattr(device, "image", None)
        if ts - self._last_sample_at >= self.sample_interval:
            thumb = downsample_gray(frame)
            if thumb is not None:
                if self._last_thumb is not None:
                    mad = frame_mad(self._last_thumb, thumb)
                    if mad is not None and mad >= self.min_mad:
                        self._saw_progress_since_extend = True
                self._last_thumb = thumb
            self._last_sample_at = ts

        if (
            self._saw_progress_since_extend
            and self.extensions_used < self.max_extensions
            and (ts - self._last_extend_at) >= self.extend_interval
        ):
            self.extensions_used += 1
            self._last_extend_at = ts
            self._saw_progress_since_extend = False
            clear_fn = getattr(device, "stuck_record_clear", None)
            if callable(clear_fn):
                clear_fn()
            self._ensure_marker(device)
            logger.info(
                f"Battle progressing, extended stuck guard ({self.extensions_used}/{self.max_extensions})"
            )
            return True

        return False
