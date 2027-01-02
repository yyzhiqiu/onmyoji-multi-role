"""Piggyback daily resource snapshot collector executed in-yard after a role's first task.

Workflow (zero extra account switches, ~6-8s when triggered once per role per day):
1. From courtyard (``page_main``), open bottom scroll (if closed) and tap ``纳物库``.
2. Verify top-left header reads ``纳物库``.
3. Read top-bar currencies (``金币`` directly from top bar; get dynamic icon X/Y for ``体力`` and ``勾玉``)
   and read right-panel ``神秘的符咒`` (蓝票) ``持有: N``.
4. Tap top-bar ``体力`` icon -> OCR tooltip popup ``体力`` / ``已拥有: N``.
5. Tap top-bar ``勾玉`` icon -> OCR tooltip popup ``勾玉`` / ``已拥有: N``.
6. Tap top-left back button to return cleanly to courtyard and persist snapshot in SQLite.

Any transient OCR/UI failure is swallowed and logged as a warning so it NEVER affects
or delays the already-completed game task.
"""
from __future__ import annotations

import time
from typing import Any

from module.logger import logger
from module.ocr.vision_ocr import OcrToken, extract_ocr_tokens, prepare_bgr_crop
from module.role_resources import (
    can_attempt_capture_today,
    find_bag_entry_point,
    is_bag_page,
    parse_amulet_panel,
    parse_owned_popup,
    parse_top_bar_currencies,
    record_capture_attempt,
    save_resource_snapshot,
)

# Safe fallback coordinates (1280x720). Top-bar currency popups are ONLY clicked when
# OCR locates the numeric token so we never accidentally tap the adjacent '+' purchase button.
_FALLBACK_BACK_BTN = (58, 36)
_FALLBACK_SCROLL_TOGGLE = (1195, 650)


def _ocr_frame_tokens(image: Any, roi: tuple[int, int, int, int] | None = None, *, min_score: float = 0.45) -> list[OcrToken]:
    from module.ocr.models import get_ocr_model

    if image is None:
        return []
    ox, oy = (float(roi[0]), float(roi[1])) if roi is not None else (0.0, 0.0)
    bgr = prepare_bgr_crop(image, roi=roi, color="rgb")
    if bgr is None:
        return []
    words = get_ocr_model().detect_and_ocr(bgr) or []
    return extract_ocr_tokens(words, min_score=min_score, offset=(ox, oy))


def _frame_dims(image: Any) -> tuple[int, int]:
    shape = getattr(image, "shape", None)
    if shape is not None and len(shape) >= 2:
        return int(shape[1]), int(shape[0])
    return 1280, 720


def _tap(device: Any, x: int, y: int, label: str) -> None:
    device.click(x=int(x), y=int(y), control_name=label)


def _open_bag_from_yard(device: Any) -> bool:
    """Open 纳物库 from courtyard via bottom scroll OCR lookup."""
    from tasks.GameUi.assets import GameUiAssets

    img = device.screenshot()
    fw, fh = _frame_dims(img)
    if is_bag_page(_ocr_frame_tokens(img, roi=(0, 0, int(fw * 0.35), int(fh * 0.14))), frame_w=fw, frame_h=fh):
        return True

    # 1. Check whether bottom scroll already exposes 纳物库
    bottom_roi = (0, int(fh * 0.72), fw, fh)
    pt = find_bag_entry_point(_ocr_frame_tokens(img, roi=bottom_roi), frame_w=fw, frame_h=fh)

    if pt is None:
        # Expand bottom scroll if closed
        scroll_closed = False
        try:
            scroll_closed = bool(GameUiAssets.I_MAIN_SCROLL_CLOSE.match(img))
        except Exception:
            scroll_closed = False
        if scroll_closed:
            rx, ry, rw, rh = GameUiAssets.I_MAIN_SCROLL_CLOSE.roi_front
            _tap(device, rx + rw // 2, ry + rh // 2, "展开庭院卷轴")
        else:
            _tap(device, _FALLBACK_SCROLL_TOGGLE[0], _FALLBACK_SCROLL_TOGGLE[1], "展开庭院卷轴兜底")

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            time.sleep(0.7)
            img = device.screenshot()
            fw, fh = _frame_dims(img)
            bottom_roi = (0, int(fh * 0.72), fw, fh)
            pt = find_bag_entry_point(_ocr_frame_tokens(img, roi=bottom_roi), frame_w=fw, frame_h=fh)
            if pt is not None:
                break
            # Some courtyard layouts place 纳物库 slightly higher or in top-right; scan full frame on last retry
            if deadline - time.monotonic() < 1.2:
                pt = find_bag_entry_point(_ocr_frame_tokens(img), frame_w=fw, frame_h=fh)
                if pt is not None:
                    break

    if pt is None:
        logger.warning("资源盘点 | 庭院未找到「纳物库」入口，跳过本次盘点")
        return False

    time.sleep(0.4)
    _tap(device, pt[0], pt[1], "打开纳物库")
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        time.sleep(0.65)
        img = device.screenshot()
        fw, fh = _frame_dims(img)
        hdr_toks = _ocr_frame_tokens(img, roi=(0, 0, int(fw * 0.35), int(fh * 0.14)))
        if is_bag_page(hdr_toks, frame_w=fw, frame_h=fh):
            return True
    logger.warning("资源盘点 | 点击纳物库后未进入纳物库界面")
    return False


def _ensure_amulet_selected_and_read(device: Any, img: Any) -> int | None:
    fw, fh = _frame_dims(img)
    right_roi = (int(fw * 0.56), int(fh * 0.10), fw, int(fh * 0.55))
    right_toks = _ocr_frame_tokens(img, roi=right_roi)
    val = parse_amulet_panel(right_toks, frame_w=fw, frame_h=fh)
    if val is not None:
        return val

    # If another tab or item is selected, click 资源 -> 综合 -> first grid cell
    left_roi = (int(fw * 0.08), int(fh * 0.20), int(fw * 0.28), int(fh * 0.92))
    left_toks = _ocr_frame_tokens(img, roi=left_roi)
    for kw in ("资源", "综合"):
        hit = next((t for t in left_toks if kw in t.text), None)
        if hit is not None:
            _tap(device, int(hit.cx), int(hit.cy), f"纳物库切换{kw}")
            time.sleep(0.55)
            img = device.screenshot()
            fw, fh = _frame_dims(img)
            right_toks = _ocr_frame_tokens(img, roi=(int(fw * 0.56), int(fh * 0.10), fw, int(fh * 0.55)))
            val = parse_amulet_panel(right_toks, frame_w=fw, frame_h=fh)
            if val is not None:
                return val
            left_toks = _ocr_frame_tokens(img, roi=left_roi)

    # Tap top-left item slot in the grid relative to the '最近' sidebar button (never touches '使用')
    recent_tok = next((t for t in left_toks if "最近" in t.text), None)
    if recent_tok is not None:
        slot_x = int(min(fw * 0.42, recent_tok.right + fw * 0.06))
        slot_y = int(recent_tok.cy + fh * 0.02)
        _tap(device, slot_x, slot_y, "选中神秘的符咒")
        time.sleep(0.55)
        img = device.screenshot()
        fw, fh = _frame_dims(img)
        right_toks = _ocr_frame_tokens(img, roi=(int(fw * 0.56), int(fh * 0.10), fw, int(fh * 0.55)))
        return parse_amulet_panel(right_toks, frame_w=fw, frame_h=fh)
    return None


def _read_top_bar_popup(
    device: Any,
    kind: str,
    click_xy: tuple[int, int],
    *,
    fallback_val: int | None = None,
) -> int | None:
    label = "体力" if kind == "ap" else "勾玉"
    for attempt in range(2):
        _tap(device, click_xy[0], click_xy[1], f"点击顶栏{label}")
        time.sleep(0.75)
        img = device.screenshot()
        fw, fh = _frame_dims(img)
        popup_roi = (int(fw * 0.28), int(fh * 0.10), int(fw * 0.92), int(fh * 0.58))
        val = parse_owned_popup(_ocr_frame_tokens(img, roi=popup_roi), kind, frame_w=fw, frame_h=fh)
        if val is not None:
            return val
        if attempt == 0:
            # A previous tooltip may have absorbed the first click; retry once directly
            time.sleep(0.25)
    return fallback_val


def _exit_bag_to_yard(config: Any, device: Any) -> bool:
    from module.role_vision import frame as vision_frame, kind as vision_kind
    from tasks.GameUi.game_ui import GameUi
    from tasks.GameUi.page import page_main

    # Dismiss any active currency tooltip first, then tap top-left back button
    for _ in range(3):
        _tap(device, _FALLBACK_BACK_BTN[0], _FALLBACK_BACK_BTN[1], "退出纳物库")
        time.sleep(0.75)
        try:
            if vision_kind(vision_frame()) == "yard":
                return True
        except Exception:
            pass
        img = device.screenshot()
        fw, fh = _frame_dims(img)
        if not is_bag_page(_ocr_frame_tokens(img, roi=(0, 0, int(fw * 0.35), int(fh * 0.14))), frame_w=fw, frame_h=fh):
            try:
                if vision_kind(vision_frame()) == "yard":
                    return True
            except Exception:
                return True
    try:
        device.stuck_record_clear()
        device.click_record_clear()
        GameUi(config, device).goto_page(page_main)
        return True
    except Exception as exc:
        logger.warning(f"资源盘点 | 退出纳物库回庭院异常: {exc}")
        return False


def capture_resources_in_bag(config: Any, device: Any) -> dict[str, int | None] | None:
    """Open 纳物库 from courtyard, read 蓝票/金币/体力/勾玉, and return to courtyard."""
    if not _open_bag_from_yard(device):
        return None

    try:
        img = device.screenshot()
        fw, fh = _frame_dims(img)

        # 1. Read top-bar currencies (gives exact/scaled 金币 + dynamic click coords for 体力 & 勾玉)
        top_roi = (int(fw * 0.30), 0, fw, int(fh * 0.11))
        top_toks = _ocr_frame_tokens(img, roi=top_roi)
        bar = parse_top_bar_currencies(top_toks, frame_w=fw, frame_h=fh)

        gold = bar.get("gold", {}).get("value")
        ap_fallback = bar.get("ap", {}).get("value")
        jade_fallback = bar.get("jade", {}).get("value")

        # 2. Read 蓝票 (神秘的符咒) from right detail panel before opening any popup
        blue_tickets = _ensure_amulet_selected_and_read(device, img)

        # 3. Click 体力 icon (strictly left of number to avoid '+' purchase button)
        ap_slot = bar.get("ap")
        if ap_slot is not None:
            ap = _read_top_bar_popup(
                device, "ap", (ap_slot["icon_x"], ap_slot["icon_y"]), fallback_val=ap_fallback
            )
        else:
            ap = ap_fallback

        # 4. Click 勾玉 icon (strictly left of number to avoid '+' purchase button)
        jade_slot = bar.get("jade")
        if jade_slot is not None:
            jade = _read_top_bar_popup(
                device, "jade", (jade_slot["icon_x"], jade_slot["icon_y"]), fallback_val=jade_fallback
            )
        else:
            jade = jade_fallback

        return {
            "jade": jade,
            "ap": ap,
            "blue_tickets": blue_tickets,
            "gold": gold,
        }
    finally:
        _exit_bag_to_yard(config, device)


def maybe_capture_daily_resources(
    pid: str,
    config: Any,
    device: Any,
    *,
    row: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Piggyback daily resource snapshot once per role per day right after a task ends in yard.

    Never raises: any error is caught and logged so normal scheduling is never impacted.
    """
    if not pid or device is None:
        return None
    try:
        if not can_attempt_capture_today(pid):
            return None
        attempt = record_capture_attempt(pid)
        role_label = ""
        if isinstance(row, dict):
            role_label = f"{row.get('zone', '')} · {row.get('manual_name') or row.get('name') or pid[:6]}".strip(" ·")
        logger.info(f"资源盘点 | {role_label or pid[:6]} | 今日首次任务收尾，顺路进纳物库记录资源 (第 {attempt} 次尝试)")
        captured = capture_resources_in_bag(config, device)
        if not captured or all(captured.get(k) is None for k in ("jade", "ap", "blue_tickets", "gold")):
            logger.warning(f"资源盘点 | {role_label or pid[:6]} | 本次未识别到有效资源数值")
            return None
        saved = save_resource_snapshot(
            pid,
            jade=captured.get("jade"),
            ap=captured.get("ap"),
            blue_tickets=captured.get("blue_tickets"),
            gold=captured.get("gold"),
            source="bag",
        )
        logger.info(
            f"资源盘点 | {role_label or pid[:6]} | 已保存快照: "
            f"勾玉={saved['jade']} 体力={saved['ap']} 蓝票={saved['blue_tickets']} 金币={saved['gold']}"
        )
        return saved
    except Exception as exc:
        logger.warning(f"资源盘点 | {pid[:6]} | 顺路采集异常已跳过（不影响原任务）: {exc}")
        return None
