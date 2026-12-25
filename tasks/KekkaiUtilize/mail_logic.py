"""Pure-Python OCR state parser for Onmyoji in-game Mailbox (邮箱) UI.

Verified on live 1280x720 courtyard + mailbox frames:
- Courtyard top-right mail button: ``(1152, 36)``
- Mailbox open markers: ``邮箱`` header near top-center (``cy <= 140``),
  right-side ``系统邮件`` tab, bottom buttons ``一键已读`` / ``删除已读``.
- Bottom-left ``一键领取`` wooden sign held by paper doll: OCR splits into
  ``一键`` (~(112, 595)) + ``领取`` (~(106, 619)), strictly ``cx <= 185``.
- NEVER targets ``一键已读`` (cx~246) or ``删除已读`` (cx~400).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from module.ocr.vision_ocr import box_bounds, normalize_ocr_text


PT_YARD_MAIL_ICON = (1152, 36)
PT_MAIL_CLOSE_X = (1176, 114)
PT_MAIL_REWARD_DISMISS = (640, 580)


@dataclass(frozen=True)
class MailPanelState:
    """Parsed state of the Onmyoji mailbox screen from a single OCR pass."""

    is_open: bool = False
    claim_point: tuple[int, int] | None = None
    confirm_point: tuple[int, int] | None = None
    reward_visible: bool = False
    empty_hint: bool = False


def parse_mail_panel_state(
    words: Iterable[object] | None,
    *,
    min_score: float = 0.65,
) -> MailPanelState:
    """Parse mailbox screen markers and safe click points from OCR detections."""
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
        return MailPanelState()

    joined = "".join(text for text, _ in kept)
    has_header = any(
        text == "邮箱" and 520 <= cx <= 760 and 30 <= cy <= 140
        for text, (_, _, _, _, cx, cy) in kept
    )
    has_tabs_or_footer = (
        "系统邮件" in joined
        and any(k in joined for k in ("一键已读", "删除已读", "选择一封邮件", "特别邮件"))
    )
    is_open = has_header or has_tabs_or_footer

    reward_visible = (
        "获得奖励" in joined
        or "点击屏幕继续" in joined
        or "点击任意位置继续" in joined
    )
    empty_hint = any(k in joined for k in ("没有可领取", "无可领取", "暂无邮件", "暂无可领取"))

    # Bottom-left 「一键领取」 button (paper doll sign): strictly x <= 185, y in [540, 675].
    claim_hits: list[tuple[float, float]] = []
    for text, (_, _, _, _, cx, cy) in kept:
        if cx > 185 or not (540 <= cy <= 675):
            continue
        if text in ("一键领取", "全部领取", "一键", "领取"):
            claim_hits.append((cx, cy))
    claim_point: tuple[int, int] | None = None
    if is_open and claim_hits:
        avg_x = sum(p[0] for p in claim_hits) / len(claim_hits)
        avg_y = sum(p[1] for p in claim_hits) / len(claim_hits)
        claim_point = (int(round(avg_x)), int(round(avg_y)))

    # Optional confirmation popup after clicking 一键领取 (must NOT be an expansion/jade dialog).
    confirm_point: tuple[int, int] | None = None
    is_forbidden_dialog = any(
        k in joined for k in ("扩展包下载", "是否下载", "勾玉", "魂玉", "消耗", "删除")
    )
    has_left_cancel = any(
        text in ("取消", "否") and cx < 640 and 340 <= cy <= 580
        for text, (_, _, _, _, cx, cy) in kept
    )
    if (
        not is_forbidden_dialog
        and has_left_cancel
        and any(k in joined for k in ("领取", "附件", "邮件"))
    ):
        for text, (_, _, _, _, cx, cy) in kept:
            if text in ("确定", "确认") and cx > 640 and 340 <= cy <= 580:
                confirm_point = (int(round(cx)), int(round(cy)))
                break

    return MailPanelState(
        is_open=is_open,
        claim_point=claim_point,
        confirm_point=confirm_point,
        reward_visible=reward_visible,
        empty_hint=empty_hint,
    )
