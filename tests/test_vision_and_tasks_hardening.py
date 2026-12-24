"""Comprehensive pure-Python hardening tests for Track 2 vision and game task fixes.

Uses ``tests._helpers.isolated_modules`` so stubbed dependencies never leak across
test cases or test files. Runs without real ``cv2``, ``numpy``, or ``pydantic``.
"""
from __future__ import annotations

import ast
from datetime import timedelta
import functools
import os
import sys
import types
import unittest
from unittest.mock import patch

from tests._helpers import isolated_modules, load_module_from_path, repo_path


class _GridImage:
    """Pure-Python 3D HxWxC image supporting slicing and RGB<->BGR channel reversal."""

    def __init__(self, height: int, width: int, fill=(10, 20, 30)):
        self.height = height
        self.width = width
        self.shape = (height, width, len(fill))
        self.ndim = 3
        self.size = height * width * len(fill)
        self._pixel = tuple(fill)

    def __getitem__(self, key):
        if not isinstance(key, tuple):
            return self
        ys = key[0] if len(key) > 0 else slice(None)
        xs = key[1] if len(key) > 1 else slice(None)
        cs = key[2] if len(key) > 2 else slice(None)
        y_start, y_stop, _ = ys.indices(self.height) if isinstance(ys, slice) else (ys, ys + 1, 1)
        x_start, x_stop, _ = xs.indices(self.width) if isinstance(xs, slice) else (xs, xs + 1, 1)
        nh = max(0, y_stop - y_start)
        nw = max(0, x_stop - x_start)
        px = self._pixel[cs] if isinstance(cs, slice) else (self._pixel[cs],)
        return _GridImage(nh, nw, fill=px)

    def copy(self):
        return _GridImage(self.height, self.width, fill=self._pixel)


class _Word:
    def __init__(self, text: str, score: float = 0.96, box=None):
        self.ocr_text = text
        self.score = score
        self.box = box


class _FakeTimer:
    def __init__(self, limit: float, count: int = 0):
        self.limit = limit
        self.count = count
        self._started = False
        self._checks = 0
        self._reach_after = 2

    def start(self):
        self._started = True
        self._checks = 0
        return self

    def started(self):
        return self._started

    def reset(self):
        self._started = True
        self._checks = 0
        return self

    def reached(self):
        self._checks += 1
        return self._checks > self._reach_after

    def reached_and_reset(self):
        if self.reached():
            self.reset()
            return True
        return False


def _stub_mod(name: str, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _logger_stub():
    return types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        critical=lambda *a, **k: None,
        hr=lambda *a, **k: None,
        attr=lambda *a, **k: None,
    )


class TestVisionOcrAndParser(unittest.TestCase):
    def test_vision_ocr_clamp_box_bounds_and_bgr_flip(self):
        with isolated_modules():
            vo = load_module_from_path("module.ocr.vision_ocr", repo_path("module", "ocr", "vision_ocr.py"))

            tok = vo.OcrToken("测试", 0.95, 50.0, 60.0, 10.0, 20.0, 90.0, 100.0)
            self.assertEqual((tok.text, tok.cx, tok.cy), ("测试", 50.0, 60.0))
            self.assertEqual(vo.normalize_ocr_text(" ６星　体力 + 151 "), "6星体力+151")

            self.assertEqual(vo.clamp_roi((720, 1280, 3), -20, -10, 50, 40), (0, 0, 50, 40))
            self.assertEqual(vo.clamp_roi((720, 1280, 3), 1250, 700, 1400, 800), (1250, 700, 1280, 720))
            self.assertIsNone(vo.clamp_roi((720, 1280, 3), 500, 100, 500, 200))
            self.assertIsNone(vo.clamp_roi((720, 1280, 3), 1300, 100, 1400, 200))
            self.assertIsNone(vo.clamp_roi(None, 0, 0, 10, 10))

            # box_bounds handles normal, reversed/skewed, empty, None, non-finite, and .mean stub
            self.assertEqual(
                vo.box_bounds([[90, 40], [10, 40], [10, 10], [90, 10]]),
                (10.0, 10.0, 90.0, 40.0, 50.0, 25.0),
            )
            self.assertIsNone(vo.box_bounds([]))
            self.assertIsNone(vo.box_bounds(None))
            self.assertIsNone(vo.box_bounds([[float("nan"), 1.0]]))
            stub_box = types.SimpleNamespace(mean=lambda axis=0: (123.0, 456.0))
            self.assertEqual(vo.box_bounds(stub_box), (123.0, 456.0, 123.0, 456.0, 123.0, 456.0))

            # prepare_bgr_crop flips RGB -> BGR and guards invalid inputs
            rgb = _GridImage(720, 1280, fill=(10, 20, 30))
            bgr = vo.prepare_bgr_crop(rgb, (-10, 10, 110, 60), color="rgb")
            self.assertIsNotNone(bgr)
            self.assertEqual(bgr.shape, (50, 110, 3))
            self.assertEqual(bgr._pixel, (30, 20, 10))

            kept_bgr = vo.prepare_bgr_crop(rgb, (0, 0, 20, 20), color="bgr")
            self.assertEqual(kept_bgr._pixel, (10, 20, 30))

            self.assertIsNone(vo.prepare_bgr_crop(None))
            self.assertIsNone(vo.prepare_bgr_crop(types.SimpleNamespace(shape=(720, 1280), ndim=2)))
            self.assertIsNone(vo.prepare_bgr_crop(rgb, (1400, 0, 1500, 100)))
            with self.assertRaises(ValueError):
                vo.prepare_bgr_crop(rgb, color="hsv")

    def test_role_vision_parser_helpers(self):
        with isolated_modules():
            rvp = load_module_from_path("module.role_vision_parser", repo_path("module", "role_vision_parser.py"))

            self.assertTrue(rvp.parse_title_fallback(["进入", "游戏"], ["公告"]))
            self.assertFalse(rvp.parse_title_fallback(["开始"], ["账号"]))
            self.assertFalse(rvp.parse_title_fallback(["进入游戏"], ["无关"]))

            self.assertIsNone(rvp.detect_auth_prompt_tokens(["Logging in...", "正在登录"]))
            qq = rvp.detect_auth_prompt_tokens(["QQ授权登录", "请使用QQ手机版扫码"])
            self.assertEqual(qq["provider"], "QQ")
            self.assertEqual(qq["kind"], "qr")
            expired = rvp.detect_auth_prompt_tokens(["登录状态已失效", "请重新授权"])
            self.assertEqual(expired["kind"], "expired")
            self.assertIsNone(rvp.detect_auth_prompt_tokens(["服务器维护", "登录已过期"]))

            name, uid = rvp.parse_profile_identity_tokens(
                [("编号12345678", 240, 350), ("昵称晴明大人", 300, 300)]
            )
            self.assertEqual((name, uid), ("晴明大人", "12345678"))


class TestLoginNoticesCircuitBreaker(unittest.TestCase):
    def test_circuit_breaker_survives_throttled_frames_and_unifies_ocr_scan(self):
        ocr_calls = {"n": 0}
        words_state = {
            "words": [
                _Word("扩展包下载", 0.98, [[600, 200], [700, 200], [700, 230], [600, 230]]),
                _Word("取消", 0.98, [[450, 450], [520, 450], [520, 485], [450, 485]]),
            ]
        }

        def fake_ocr(im):
            ocr_calls["n"] += 1
            return list(words_state["words"])

        stubs = {
            "cv2": _stub_mod(
                "cv2",
                TM_SQDIFF_NORMED=1,
                inRange=lambda *a, **k: _GridImage(10, 10),
                countNonZero=lambda *a, **k: 0,
                matchTemplate=lambda *a, **k: types.SimpleNamespace(min=lambda: 1.0),
                imread=lambda *a, **k: None,
            ),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(repo_path("module", "ocr"))]),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=fake_ocr),
            ),
        }

        with isolated_modules(stubs):
            ln = load_module_from_path("module.login_notices", repo_path("module", "login_notices.py"))
            ln._notice = lambda im: None

            now = {"t": 100.0}
            notices = ln.LoginNotices()
            taps = []
            img = _GridImage(720, 1280)

            with patch.object(ln.time, "monotonic", side_effect=lambda: now["t"]):
                # Frame 1 (t=100): OCR scans once, taps attempt #1
                self.assertTrue(notices.handle(img, lambda x, y: taps.append((x, y))))
                self.assertEqual(ocr_calls["n"], 1)
                self.assertEqual(len(taps), 1)
                self.assertEqual(notices.attempts, 1)

                # Frames 2..4 (t=100.7, 102.0, 104.0): throttled — must NOT run OCR or reset attempts!
                for t in (100.7, 102.0, 104.0):
                    now["t"] = t
                    self.assertFalse(notices.handle(img, lambda x, y: taps.append((x, y))))
                    self.assertEqual(ocr_calls["n"], 1)
                    self.assertEqual(notices.attempts, 1)

                # Frame 5 (t=105.5): OCR runs 2nd time, taps attempt #2
                now["t"] = 105.5
                self.assertTrue(notices.handle(img, lambda x, y: taps.append((x, y))))
                self.assertEqual(ocr_calls["n"], 2)
                self.assertEqual(len(taps), 2)
                self.assertEqual(notices.attempts, 2)

                # Throttled frame at t=107.0 keeps attempts == 2
                now["t"] = 107.0
                self.assertFalse(notices.handle(img, lambda x, y: taps.append((x, y))))
                self.assertEqual(notices.attempts, 2)

                # Frame at t=111.0: popup STILL present -> circuit breaker MUST trip!
                now["t"] = 111.0
                with self.assertRaises(RuntimeError) as ctx:
                    notices.handle(img, lambda x, y: taps.append((x, y)))
                self.assertIn("扩展包下载", str(ctx.exception))

                # Once a real OCR scan sees no popup, state resets cleanly
                words_state["words"] = []
                now["t"] = 117.0
                self.assertFalse(notices.handle(img, lambda x, y: taps.append((x, y))))
                self.assertEqual(notices.attempts, 0)
                self.assertIsNone(notices.last)


class TestRoleVisionHardening(unittest.TestCase):
    def test_ref_missing_raises_dynamic_serial_and_hard_stop(self):
        stubs = {
            "cv2": _stub_mod(
                "cv2",
                TM_SQDIFF_NORMED=1,
                TM_CCOEFF_NORMED=5,
                COLOR_BGR2RGB=4,
                imread=lambda path: None,
            ),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(repo_path("module", "ocr"))]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
        }
        with isolated_modules(stubs):
            exc_mod = load_module_from_path("module.exception", repo_path("module", "exception.py"))
            rv = load_module_from_path("module.role_vision", repo_path("module", "role_vision.py"))

            self.assertIs(rv.RotationError, exc_mod.RotationError)
            self.assertIs(rv.HardStopError, exc_mod.HardStopError)
            self.assertTrue(issubclass(rv.HardStopError, rv.RotationError))

            # Missing reference image raises explicit RotationError and does not cache None
            with self.assertRaises(rv.RotationError):
                rv.ref("nonexistent-template")
            self.assertEqual(rv.ref.cache_info().currsize, 0)

            # Dynamic ANDROID_SERIAL resolution
            with patch.dict(os.environ, {"ANDROID_SERIAL": "127.0.0.1:29999"}):
                self.assertEqual(rv.get_android_serial(), "127.0.0.1:29999")

            # kind() guards None and bad shape safely
            self.assertEqual(rv.kind(None), "other")
            self.assertEqual(rv.kind(_GridImage(100, 100)), "other")


class TestKekkaiUtilizeHardening(unittest.TestCase):
    def test_rules_parse_star_prefix_and_rank(self):
        with isolated_modules():
            rules = load_module_from_path("tasks.KekkaiUtilize.rules", repo_path("tasks", "KekkaiUtilize", "rules.py"))
            self.assertEqual(rules.parse_card_num_text("6星体力+151"), ("斗鱼", 151))
            self.assertEqual(rules.parse_card_num_text("6星勾玉+76"), ("太鼓", 76))
            self.assertEqual(rules.parse_card_num_text("5★体力134"), ("斗鱼", 134))
            self.assertEqual(rules.parse_card_num_text("６星勾玉＋６７"), ("太鼓", 67))
            self.assertEqual(rules.parse_card_num_text("6星体力"), ("斗鱼", 0))
            self.assertEqual(rules.parse_card_num_text("太阴符咒+500"), ("unknown", 0))

            self.assertEqual(rules.choose_foster_candidate(4, {1: "available", 4: "max", 3: "busy", 2: "available"}), 2)
            self.assertEqual(rules.decide_optimal_resource("taiko_first", 151, 76), ("太鼓", 76))
            self.assertEqual(rules.decide_optimal_resource("default", 151, 76), ("斗鱼", 151))

    def test_critical_exceptions_propagate_and_bgr_flip_and_finally_close(self):
        seen_pixels = []

        def fake_detect(img):
            seen_pixels.append(getattr(img, "_pixel", None))
            return []

        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name="img")),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=lambda items: items),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(repo_path("module", "ocr"))]),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=fake_detect),
            ),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {"__init__": lambda self, *a, **k: None})),
            "tasks.GameUi.default_pages": _stub_mod("tasks.GameUi.default_pages", friend_foster_list=object()),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page",
                page_main=object(),
                page_guild=object(),
                page_own_growth=object(),
                page_own_realm=object(),
                page_friend_realm=object(),
                page_friend_growth=object(),
            ),
            "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
            "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=types.SimpleNamespace(N="N")),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.ReplaceShikigami": _stub_mod("tasks.Component.ReplaceShikigami", __path__=[]),
            "tasks.Component.ReplaceShikigami.replace_shikigami": _stub_mod(
                "tasks.Component.ReplaceShikigami.replace_shikigami",
                ReplaceShikigami=type("RS", (), {}),
            ),
            "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[str(repo_path("tasks", "KekkaiUtilize"))]),
            "tasks.KekkaiUtilize.assets": _stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("Assets", (), {})),
            "tasks.KekkaiUtilize.config": _stub_mod(
                "tasks.KekkaiUtilize.config",
                UtilizeRule=types.SimpleNamespace(DEFAULT="default"),
                SelectFriendList=types.SimpleNamespace(SAME_SERVER="same", DIFFERENT_SERVER="diff", SAME_THEN_CROSS="both"),
            ),
            "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a, **k: None),
        }

        with isolated_modules(stubs):
            exc_mod = load_module_from_path("module.exception", repo_path("module", "exception.py"))
            ku = load_module_from_path("tasks.KekkaiUtilize.script_task", repo_path("tasks", "KekkaiUtilize", "script_task.py"))

            task = ku.ScriptTask.__new__(ku.ScriptTask)
            task.device = types.SimpleNamespace(image=_GridImage(720, 1280, fill=(10, 20, 30)), click=lambda *a, **k: None)
            task.screenshot = lambda: None

            # Verify RGB->BGR flip on OCR helpers
            task._dismiss_affairs_guide()
            task._find_max_level_extract_cancel()
            task._find_modal_cancel_point()
            task._detect_expansion_or_wanhua()
            task._fortune_blank_close_text()
            task._click_onekey_complete()
            task._sign_row_already_completed(545)
            self.assertEqual(len(seen_pixels), 7)
            self.assertTrue(all(px == (30, 20, 10) for px in seen_pixels))

            # Verify CRITICAL_TASK_EXCEPTIONS propagate from maybe_daily_checkin / _close_affairs / etc.
            for crit in (exc_mod.HardStopError("stop"), exc_mod.GameNotRunningError("gone"), exc_mod.OrchestratorSignalError("disp")):
                task._daily_checkin = lambda c=crit: (_ for _ in ()).throw(c)
                with self.assertRaises(type(crit)):
                    task.maybe_daily_checkin()

                task.goto_page = lambda *a, c=crit: (_ for _ in ()).throw(c)
                task.appear = lambda *a: False
                task.appear_then_click = lambda *a: False
                task._dismiss_max_level_extract_prompt = lambda: False
                task._dismiss_expansion_download_prompt = lambda: False
                with self.assertRaises(type(crit)):
                    task._close_affairs()

            # Non-critical exception is swallowed in maybe_daily_checkin
            task._daily_checkin = lambda: (_ for _ in ()).throw(RuntimeError("transient"))
            self.assertIsNone(task.maybe_daily_checkin())

            # _daily_checkin guarantees _close_affairs in finally on non-critical early exit
            task2 = ku.ScriptTask.__new__(ku.ScriptTask)
            closed = {"n": 0}
            task2.device = types.SimpleNamespace(image=_GridImage(720, 1280), click=lambda *a, **k: None)
            task2.screenshot = lambda: None
            task2.goto_page = lambda *a: None
            task2._is_daily_checkin_done_today = lambda: False
            task2._has_checkin_templates = lambda: True
            task2._open_affairs_panel = lambda: True
            task2._wait_appear = lambda *a, **k: True
            task2._dismiss_affairs_guide = lambda: None
            task2._click_onekey_complete = lambda: True
            task2._dismiss_max_level_extract_prompt = lambda: False
            task2._dismiss_expansion_download_prompt = lambda: False
            task2._close_fortune_slip = lambda **k: False
            task2._close_affairs = lambda: closed.__setitem__("n", closed["n"] + 1)
            task2.appear = lambda target: target is ku.DC_FORTUNE_CLOSE
            with patch.object(ku.time, "sleep"):
                self.assertIsNone(task2._daily_checkin())
            self.assertEqual(closed["n"], 1)


class TestKekkaiActivationHardening(unittest.TestCase):
    def test_planner_and_screening_skips_mismatching_card(self):
        with isolated_modules():
            pl = load_module_from_path("tasks.KekkaiActivation.planner", repo_path("tasks", "KekkaiActivation", "planner.py"))
            self.assertEqual(pl.card_search_plan("taiko_then_fish"), ["太鼓", "斗鱼"])
            self.assertEqual(pl.star_search_plan("6_then_5"), [6, 5])
            self.assertEqual(pl.parse_preview_hours("6星太鼓27小时"), 27)
            self.assertEqual(pl.parse_preview_exp("式神经验+2400/h"), 2400)
            self.assertTrue(pl.duration_matches_star(timedelta(hours=26), 6))
            self.assertFalse(pl.duration_matches_star(timedelta(hours=19), 6))
            self.assertTrue(pl.exp_matches_star(2000, 5))
            self.assertFalse(pl.exp_matches_star(1600, 5))

        # Test _dismiss_demount_dialog returns False on OCR failure & _make_card_click normalizes reversed quad
        class _FakeRuleClick:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=_FakeRuleClick),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=lambda items: items),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(repo_path("module", "ocr"))]),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=lambda im: []),
            ),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_guild=object(), page_own_realm=object()),
            "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
            "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=object),
            "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[]),
            "tasks.KekkaiUtilize.script_task": _stub_mod("tasks.KekkaiUtilize.script_task", ScriptTask=type("KU", (), {})),
            "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object),
            "tasks.KekkaiActivation": _stub_mod("tasks.KekkaiActivation", __path__=[str(repo_path("tasks", "KekkaiActivation"))]),
            "tasks.KekkaiActivation.assets": _stub_mod("tasks.KekkaiActivation.assets", KekkaiActivationAssets=type("Assets", (), {})),
            "tasks.KekkaiActivation.utils": _stub_mod("tasks.KekkaiActivation.utils", parse_hourly_rate=lambda *a: 8),
            "tasks.KekkaiActivation.config": _stub_mod(
                "tasks.KekkaiActivation.config",
                ActivationConfig=object,
                CardOrder=types.SimpleNamespace(HIGHEST="highest", LOWEST="lowest"),
                CardStarRule=types.SimpleNamespace(
                    STAR_6_ONLY=types.SimpleNamespace(value="6_only"),
                    STAR_6_THEN_5=types.SimpleNamespace(value="6_then_5"),
                    STAR_5_THEN_6=types.SimpleNamespace(value="5_then_6"),
                    STAR_5_ONLY=types.SimpleNamespace(value="5_only"),
                ),
                CardType=types.SimpleNamespace(
                    TAIKO=types.SimpleNamespace(value="太鼓"),
                    FISH=types.SimpleNamespace(value="斗鱼"),
                    TAIKO_THEN_FISH=types.SimpleNamespace(value="taiko_then_fish"),
                    FISH_THEN_TAIKO=types.SimpleNamespace(value="fish_then_taiko"),
                ),
            ),
        }

        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            ka = load_module_from_path("tasks.KekkaiActivation.script_task", repo_path("tasks", "KekkaiActivation", "script_task.py"))

            t = ka.ScriptTask.__new__(ka.ScriptTask)
            t.I_UI_CANCEL = "cancel"
            t.I_UI_CONFIRM_SAMLL = "confirm_small"
            t.I_UI_CONFIRM = "confirm"
            t.appear = lambda x: x == "confirm_small"
            t.appear_then_click = lambda *a, **k: False
            t.device = types.SimpleNamespace(image=_GridImage(720, 1280))
            with patch.object(ka.time, "sleep"):
                self.assertFalse(t._dismiss_demount_dialog())

            t.O_CHECK_CARD_NUMBER = types.SimpleNamespace(roi=(305, 153, 107, 481))
            reversed_res = _Word("勾玉+8/H", 0.99, [[100, 60], [20, 60], [20, 20], [100, 20]])
            click, _, _, _ = t._make_card_click(reversed_res, "勾玉", 8, 6)
            self.assertEqual(click.roi_front, (325, 173, 80, 40))

            # screening_card skips mismatching card after 2 mismatch frames instead of looping 45s
            t.config = types.SimpleNamespace(
                kekkai_activation=types.SimpleNamespace(
                    activation_config=types.SimpleNamespace(
                        card_type=stubs["tasks.KekkaiActivation.config"].CardType.TAIKO,
                        taiko_star_rule=stubs["tasks.KekkaiActivation.config"].CardStarRule.STAR_6_ONLY,
                        taiko_order=stubs["tasks.KekkaiActivation.config"].CardOrder.HIGHEST,
                    )
                )
            )
            t.I_A_ACTIVATE_YELLOW = "yellow"
            t.appear = lambda x: x == "yellow"
            t.screenshot = lambda: None
            t._select_card_type_filter = lambda ct: None
            clicked_cards = []
            t.click = lambda c: clicked_cards.append(c.roi_front)
            candidates = [
                (_FakeRuleClick(roi_front=(310, 200, 80, 30)), "勾玉", 8, 6),
                (_FakeRuleClick(roi_front=(310, 320, 80, 30)), "勾玉", 9, 6),
            ]
            t._find_card_of_star = lambda ct, star, order: (candidates.pop(0), False) if candidates else (None, False)
            preview_seq = [
                [_Word("太鼓"), _Word("19小时"), _Word("勾玉+8/H")],  # mismatch #1 on card 1
                [_Word("太鼓"), _Word("19小时"), _Word("勾玉+8/H")],  # mismatch #2 -> skip card 1
                [_Word("太鼓"), _Word("26小时"), _Word("勾玉+9/H")],  # valid card 2 -> accept!
            ]
            sys.modules["module.ocr.models"].get_ocr_model = lambda: types.SimpleNamespace(
                detect_and_ocr=lambda im: preview_seq.pop(0)
            )
            with patch.object(ka.time, "sleep"):
                t.screening_card(stubs["tasks.KekkaiActivation.config"].CardType.TAIKO)
            self.assertEqual(clicked_cards, [(310, 200, 80, 30), (310, 320, 80, 30)])


class TestBaseTaskHardening(unittest.TestCase):
    def _load_base_task(self):
        class _RuleImage:
            def __init__(self, name="img"):
                self.name = name

            def coord(self):
                return (100, 200)

            def match(self, im, threshold=None):
                return True

        class _RuleClick:
            def __init__(self, name="clk", pt=(300, 400)):
                self.name = name
                self._pt = pt

            def coord(self):
                return self._pt

        class _RuleLongClick(_RuleClick):
            duration = 500

        class _RuleSwipe:
            def __init__(self, name="swp"):
                self.name = name

            def coord(self):
                return (10, 20, 30, 40)

        class _RuleOcr:
            def __init__(self, name="ocr"):
                self.name = name

            def coord(self):
                return (50, 60)

        stubs = {
            "inflection": _stub_mod("inflection", camelize=lambda s, **k: s),
            "module": _stub_mod("module", __path__=[]),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.animate": _stub_mod("module.atom.animate", RuleAnimate=type("RA", (), {})),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=_RuleClick),
            "module.atom.gif": _stub_mod("module.atom.gif", RuleGif=type("RG", (), {})),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=_RuleImage),
            "module.atom.list": _stub_mod("module.atom.list", RuleList=type("RL", (), {})),
            "module.atom.long_click": _stub_mod("module.atom.long_click", RuleLongClick=_RuleLongClick),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=_RuleOcr),
            "module.atom.swipe": _stub_mod("module.atom.swipe", RuleSwipe=_RuleSwipe),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.config": _stub_mod("module.config", __path__=[]),
            "module.config.config": _stub_mod("module.config.config", Config=object),
            "module.device": _stub_mod("module.device", __path__=[]),
            "module.device.device": _stub_mod("module.device.device", Device=object),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[]),
            "module.ocr.base_ocr": _stub_mod("module.ocr.base_ocr", OcrMode=object),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.Costume": _stub_mod("tasks.Component.Costume", __path__=[]),
            "tasks.Component.Costume.costume_base": _stub_mod("tasks.Component.Costume.costume_base", CostumeBase=type("CB", (), {})),
            "tasks.Component.config_base": _stub_mod("tasks.Component.config_base", Time=object),
            "tasks.GlobalGame": _stub_mod("tasks.GlobalGame", __path__=[]),
            "tasks.GlobalGame.assets": _stub_mod("tasks.GlobalGame.assets", GlobalGameAssets=type("GGA", (), {})),
            "tasks.GlobalGame.config_emergency": _stub_mod("tasks.GlobalGame.config_emergency", FriendInvitation=object),
        }
        return stubs, _RuleImage, _RuleClick, _RuleSwipe, _RuleOcr

    def test_wait_until_appear_then_click_stable_list_and_timeouts(self):
        stubs, RuleImage, RuleClick, RuleSwipe, RuleOcr = self._load_base_task()
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            bt_mod = load_module_from_path("tasks.base_task", repo_path("tasks", "base_task.py"))

            task = bt_mod.BaseTask.__new__(bt_mod.BaseTask)
            task.interval_timer = {}
            clicks = []
            swipes = []
            task.device = types.SimpleNamespace(
                image="img",
                click=lambda x, y, control_name=None: clicks.append((x, y, control_name)),
                swipe=lambda p1, p2, control_name=None: swipes.append((p1, p2, control_name)),
            )
            task.screenshot = lambda: "img"

            # 1) wait_until_appear_then_click passes wait_time as keyword arg & clicks action.coord()
            seen_wait = {}

            def spy_wait(target, skip_first_screenshot=False, wait_time=None):
                seen_wait["skip"] = skip_first_screenshot
                seen_wait["wait_time"] = wait_time
                return True

            task.wait_until_appear = spy_wait
            self.assertTrue(task.wait_until_appear_then_click(RuleImage("t"), action=RuleClick("a", (77, 88)), wait_time=12))
            self.assertEqual(seen_wait, {"skip": False, "wait_time": 12})
            self.assertEqual(clicks, [(77, 88, "t")])

            # 2) wait_until_stable has no mutable default Timer args
            sig = bt_mod.BaseTask.wait_until_stable.__defaults__
            self.assertEqual(sig, (None, None, True))
            img_t = RuleImage("stable")
            task.wait_until_stable(img_t)
            task.wait_until_stable(img_t)

            # 3) list_appear_click works when interval=None
            clicks.clear()
            task.list_find = lambda target, name, max_swipe=10: (111, 222)
            fake_list = types.SimpleNamespace(name="lst", array=["foo"])
            self.assertTrue(task.list_appear_click(fake_list, interval=None))
            self.assertEqual(clicks, [(111, 222, None)])

            # 4) swipe returns True when executed, False when throttled
            sw = RuleSwipe("s1")
            self.assertTrue(task.swipe(sw, interval=None))
            self.assertEqual(len(swipes), 1)
            self.assertFalse(task.swipe(sw, interval=5))  # _FakeTimer.reached() starts False on 1st call

            # 5) ui_click_until_disappear / ui_click_until_smt_disappear bound loops & pass interval for RuleOcr
            task.appear = lambda t: True
            task.appear_then_click = lambda *a, **k: False
            self.assertFalse(task.ui_click_until_disappear(RuleImage("stuck"), timeout=5))

            ocr_intervals = []
            task.click = lambda target, interval=None: ocr_intervals.append(interval) or False
            self.assertFalse(task.ui_click_until_smt_disappear(RuleOcr("o"), RuleImage("stop"), interval=2.5, timeout=5))
            self.assertTrue(ocr_intervals and all(v == 2.5 for v in ocr_intervals))


class TestBattleWaitHardening(unittest.TestCase):
    def test_no_bare_raise_anywhere_in_battle_wait(self):
        src = repo_path("tasks", "Component", "GeneralBattle", "battle_wait.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        bare_raises = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Raise) and node.exc is None
        ]
        self.assertEqual(bare_raises, [], f"Bare raise found at lines: {bare_raises}")

    def test_strategy_non_clobbering_options_merging_and_none_handler_safety(self):
        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.base.utils": _stub_mod("module.base.utils", get_color=lambda *a: (0, 0, 0), color_similar=lambda *a: False),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClickExclude=object),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BaseTask", (), {})),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.assets": _stub_mod("tasks.Component.GeneralBattle.assets", GeneralBattleAssets=type("GBA", (), {})),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.config_general_battle",
                GreenMarkType=types.SimpleNamespace(GREEN_LEFT1="left1"),
                GreenMarkEnum=types.SimpleNamespace(CHOOSE="choose", NAME="name"),
            ),
        }

        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            bw = load_module_from_path(
                "tasks.Component.GeneralBattle.battle_wait",
                repo_path("tasks", "Component", "GeneralBattle", "battle_wait.py"),
            )

            # hook2event handles underscores inside strategy names
            self.assertEqual(bw.runtime.hook2event("_bw_success_soul"), "success")
            self.assertEqual(bw.runtime.hook2event("_bw_success_my_custom"), "success")

            # update_options raises explicit ValueError (never bare raise)
            with self.assertRaises(ValueError):
                bw.runtime.update_options(None, None)

            # Decorating two methods does NOT clobber class-level battle_wait_plan
            seen_plans = []
            seen_options = []

            class _TaskA:
                @bw.battle_wait_options(prepare={"lock_team": True})
                @bw.battle_wait_strategy(success="soul")
                def battle_wait(self, battle_wait_plan=None, options=None):
                    seen_plans.append(battle_wait_plan.success)
                    seen_options.append(options)
                    return True

            class _TaskB:
                @bw.battle_wait_strategy(success="activity")
                def battle_wait(self, battle_wait_plan=None, options=None):
                    seen_plans.append(battle_wait_plan.success)
                    seen_options.append(options)
                    return True

            self.assertIsNone(bw.battle_wait_strategy.battle_wait_plan)
            _TaskA().battle_wait()
            _TaskB().battle_wait()
            self.assertEqual(seen_plans, ["soul", "activity"])
            # TaskA merged decorator options with defaults (so 'completion' etc. were NOT wiped!)
            self.assertTrue(seen_options[0]["prepare"].lock_team)
            self.assertIn("completion", seen_options[0])
            self.assertIn("randomclick", seen_options[0])
            # After TaskA finished, TaskB sees default lock_team=False
            self.assertFalse(seen_options[1]["prepare"].lock_team)
            self.assertIsNone(bw.battle_wait_strategy.battle_wait_plan)

            # battle_wait_with_strategy filters None handlers instead of crashing on None.__name__
            class _MiniBattle(bw.BattleWait):
                I_OVER_GHOST = "over"
                I_PREPARE_HIGHLIGHT = "prep"
                I_FALSE = "false"

                def screenshot(self):
                    pass

                def appear(self, *a, **k):
                    return False

                def appear_then_click(self, *a, **k):
                    return False

                def is_in_real_battle(self, *a, **k):
                    return False

                def _bw_setup_default(self, pub, pri):
                    return bw.HookSignal.DONE

                def _bw_completion_default(self, pub, pri):
                    pub.per_battle.success = bw.BattleResult.SUCCESS
                    return bw.HookSignal.DONE

                def _bw_idle_default(self, pub, pri):
                    return bw.runtime.hook_enabled_update(enable=("completion",), disable=())

            mb = _MiniBattle.__new__(_MiniBattle)
            plan = bw.BattleWaitPlan(success="nonexistent_strategy")
            bw.runtime.reset_per_battle()
            bw.runtime.update_options({e: c() for e, c in bw._OPTION_CLASSES.items()}, plan=plan)
            self.assertTrue(mb.battle_wait_with_strategy(battle_wait_plan=plan))


class TestAreaBossConsignmentRestartWeeklyDelegation(unittest.TestCase):
    def test_area_boss_ruleclick_safety_consensus_and_strategy_wrapper(self):
        # AST verify start_fight uses BOTH battle_wait_strategy and battle_wait_options
        src = repo_path("tasks", "AreaBoss", "script_task.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        cls_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ScriptTask")
        sf = next(n for n in cls_node.body if isinstance(n, ast.FunctionDef) and n.name == "start_fight")
        sf_dump = ast.dump(sf)
        self.assertIn("battle_wait_strategy", sf_dump)
        self.assertIn("battle_wait_options", sf_dump)

        class _RuleClick:
            def __init__(self, name="rc"):
                self.name = name

        stubs = {
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy"),
            "module": _stub_mod("module", __path__=[]),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=_RuleClick),
            "module.atom.swipe": _stub_mod("module.atom.swipe", RuleSwipe=object),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BT", (), {})),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})),
            "tasks.Component.GeneralBattle.battle": _stub_mod("tasks.Component.GeneralBattle.battle", Battle=type("B", (), {})),
            "tasks.Component.GeneralBattle.battle_wait": _stub_mod("tasks.Component.GeneralBattle.battle_wait", battle_wait_strategy=object, battle_wait_options=object),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_area_boss=object(), page_shikigami_records=object()),
            "tasks.AreaBoss": _stub_mod("tasks.AreaBoss", __path__=[]),
            "tasks.AreaBoss.assets": _stub_mod("tasks.AreaBoss.assets", AreaBossAssets=type("ABA", (), {})),
            "tasks.AreaBoss.config_boss": _stub_mod(
                "tasks.AreaBoss.config_boss",
                AreaBossFloor=types.SimpleNamespace(ONE="1", TEN="10", NORMAL_LV60="60", NORMAL_LV1="1"),
            ),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            ab = load_module_from_path("tasks.AreaBoss.script_task", repo_path("tasks", "AreaBoss", "script_task.py"))

            task = ab.ScriptTask.__new__(ab.ScriptTask)
            task.I_AB_CLOSE_RED = "close_red"
            task.I_FIRE = "fire"
            task.screenshot = lambda: None
            clicked = []
            opened = {"v": False}

            def fake_appear(target):
                if isinstance(target, _RuleClick):
                    raise AssertionError("appear() must NOT be called on RuleClick!")
                return opened["v"]

            def fake_click(target, **k):
                clicked.append(target)
                opened["v"] = True
                return True

            task.appear = fake_appear
            task.click = fake_click
            with patch.object(ab.time, "sleep"):
                self.assertTrue(task.open_boss_detail(_RuleClick("photo_1")))
            self.assertEqual(len(clicked), 1)

            # 2-frame consensus resists a single bad 0 OCR frame
            reps = iter([0, 12000, 12000])
            task.device = types.SimpleNamespace(image="img")
            task.O_AB_REPUTATION = types.SimpleNamespace(ocr_digit=lambda im: next(reps))
            with patch.object(ab.time, "sleep"):
                self.assertEqual(task._get_dynamic_boss_count(), 3)

    def test_consignment_and_mall_resource_mixin_fallback(self):
        stubs = {
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.atom": _stub_mod("module.atom", __path__=[str(repo_path("module", "atom"))]),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=lambda **k: k),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.Buy": _stub_mod("tasks.Component.Buy", __path__=[]),
            "tasks.Component.Buy.buy": _stub_mod("tasks.Component.Buy.buy", Buy=type("Buy", (), {})),
            "tasks.RichMan": _stub_mod("tasks.RichMan", __path__=[]),
            "tasks.RichMan.mall": _stub_mod("tasks.RichMan.mall", __path__=[]),
            "tasks.RichMan.mall.navbar": _stub_mod("tasks.RichMan.mall.navbar", MallNavbar=type("MN", (), {})),
            "tasks.RichMan.config": _stub_mod("tasks.RichMan.config", Consignment=object),
        }
        with isolated_modules(stubs):
            mixin_mod = load_module_from_path(
                "module.atom.RuleImageMallResourceMixin",
                repo_path("module", "atom", "RuleImageMallResourceMixin.py"),
            )

            class _Icon(mixin_mod.RuleImageMallResourceMixin):
                roi_front = (100, 10, 40, 40)
                image = None

                def match(self, im, threshold=None):
                    return False

            icon = _Icon()
            self.assertIsNone(icon.get_mall_resource_text_roi(_GridImage(720, 1280)))
            self.assertIsNone(icon.build_mall_resource_ocr(_GridImage(720, 1280)))

            con_mod = load_module_from_path(
                "tasks.RichMan.mall.consignment",
                repo_path("tasks", "RichMan", "mall", "consignment.py"),
            )
            c = con_mod.Consignment.__new__(con_mod.Consignment)
            c.I_CON_ENTER = "enter"
            c.I_CON_ENTER_CHECK = "check"
            c.I_CON_TICKET = "ticket"
            c._enter_consignment = lambda: True
            c.screenshot = lambda: None
            c.ui_click = lambda *a, **k: True
            c.mall_check_money_legacy = lambda idx, amt: True
            c.device = types.SimpleNamespace(image="img")
            c.O_CON_NUMBER = types.SimpleNamespace(ocr=lambda im: 4)
            calls = []
            c.buy_more = lambda btn, num=None: calls.append(("buy_more", btn, num)) or True
            c.buy_one = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call buy_one with int"))
            with patch.object(con_mod.time, "sleep"):
                c.execute_consignment(types.SimpleNamespace(enable=True, buy_sale_ticket=True))
            self.assertEqual(calls, [("buy_more", "ticket", 4)])

    def test_restart_login_non_mutating_zidu_and_login_success_and_none_profile(self):
        class _RuleClick:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        stubs = {
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=_RuleClick),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.login_notices": _stub_mod("module.login_notices", LoginNotices=lambda: types.SimpleNamespace(handle=lambda *a, **k: False)),
            "module.role_profiles": _stub_mod("module.role_profiles", PATTERN=types.SimpleNamespace(fullmatch=lambda s: True), get=lambda s: None),
            "module.role_vision": _stub_mod("module.role_vision", is_role_confirmation=lambda im: True, confirm_entry=lambda *a: None),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BT", (), {})),
            "tasks.Restart": _stub_mod("tasks.Restart", __path__=[]),
            "tasks.Restart.assets": _stub_mod("tasks.Restart.assets", RestartAssets=type("RA", (), {})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.assets": _stub_mod("tasks.GameUi.assets", GameUiAssets=type("GA", (), {})),
            "tasks.GameUi.courtyard_hud": _stub_mod("tasks.GameUi.courtyard_hud", courtyard_controls=lambda s: False, town_landmarks=lambda s: False),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBuff": _stub_mod("tasks.Component.GeneralBuff", __path__=[]),
            "tasks.Component.GeneralBuff.assets": _stub_mod("tasks.Component.GeneralBuff.assets", GeneralBuffAssets=type("GBA", (), {})),
        }

        with isolated_modules(stubs):
            exc_mod = load_module_from_path("module.exception", repo_path("module", "exception.py"))
            lg = load_module_from_path("tasks.Restart.login", repo_path("tasks", "Restart", "login.py"))

            # 1) harvest() does NOT mutate shared I_HARVEST_ZIDU.roi_front
            h = lg.LoginHandler.__new__(lg.LoginHandler)
            zidu_asset = types.SimpleNamespace(roi_front=[500, 400, 40, 40], name="zidu")
            for attr in (
                "I_UI_AWARD", "I_HARVEST_CHAT_CLOSE", "I_LOGIN_YELLOW_CLOSE", "I_HARVEST_BACK_PET_HOUSE",
                "I_UI_CONFIRM_SAMLL", "I_HARVEST_JADE", "I_HARVEST_SIGN", "I_HARVEST_SIGN_3",
                "I_HARVEST_SIGN_4", "I_HARVEST_SIGN_2", "I_HARVEST_SIGN_999", "I_HARVEST_AP",
                "I_HARVEST_SOUL", "I_HARVEST_GUILD_REWARD", "I_HARVEST_SOUL_1", "I_LOGIN_RED_CLOSE",
            ):
                setattr(h, attr, attr)
            h.I_HARVEST_ZIDU = zidu_asset
            h.config = types.SimpleNamespace(
                restart=types.SimpleNamespace(
                    harvest_config=types.SimpleNamespace(enable_courtyard_affairs=False, enable_mail=False)
                )
            )
            h.device = types.SimpleNamespace(screenshot=lambda: None, check_screen_size_sample=lambda: True)
            h._burst = lambda: False
            h.ui_reward_appear_click = lambda: False
            h.appear_then_click = lambda *a, **k: False
            zidu_frames = {"n": 0}

            def fake_appear(target, **k):
                if target is zidu_asset and zidu_frames["n"] < 2:
                    zidu_frames["n"] += 1
                    return True
                return False

            clicked_targets = []
            h.appear = fake_appear
            h.click = lambda t, **k: clicked_targets.append(t.roi_front) or True
            h.harvest()
            self.assertEqual(zidu_asset.roi_front, [500, 400, 40, 40])
            self.assertEqual(clicked_targets, [(320, 220, 1, 1), (320, 220, 1, 1)])

            # 2) _app_handle_login sets login_success=True BEFORE break on confirm_timer.reached()
            class _InstantTimer(_FakeTimer):
                def reached(self):
                    return True

            lg.Timer = _InstantTimer
            h2 = lg.LoginHandler.__new__(lg.LoginHandler)
            h2.I_UI_CANCEL_SAMLL = "cancel"
            h2.I_BUFF_1 = "buff"
            h2.I_MAIN_GOTO_SHIKIGAMI_RECORDS = "records"
            h2.config = types.SimpleNamespace(config_name="oas1")
            h2.device = types.SimpleNamespace(
                is_desktop=True,
                image=_GridImage(720, 1280),
                stuck_record_add=lambda *a: None,
                find_desktop_login_popup=lambda: False,
                get_orientation=lambda: None,
                screenshot=lambda: None,
                check_screen_size_sample=lambda: True,
            )
            h2._burst = lambda: False
            h2.appear_then_click = lambda *a, **k: False
            h2.appear = lambda t, **k: t in ("buff", "records")
            self.assertTrue(h2._app_handle_login())

            # 3) _app_handle_login raises GameStuckError when role_profile() returns None
            h3 = lg.LoginHandler.__new__(lg.LoginHandler)
            h3.config = types.SimpleNamespace(config_name="r" + "a" * 24)
            h3.device = types.SimpleNamespace(
                is_desktop=False,
                image=_GridImage(720, 1280),
                stuck_record_add=lambda *a: None,
                get_orientation=lambda: None,
                screenshot=lambda: None,
                check_screen_size_sample=lambda: True,
            )
            with self.assertRaises(exc_mod.GameStuckError):
                h3._app_handle_login()

    def test_weekly_trifles_broken_amulet_zero_guard_and_save_all_flag(self):
        stubs = {
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page",
                page_main="main",
                page_collection="col",
                page_area_boss="ab",
                page_secret_zones="sz",
                page_summon="summon",
                page_guild="guild",
                page_touch_fish="tf",
                random_click=lambda **k: "rc",
            ),
            "tasks.WeeklyTrifles": _stub_mod("tasks.WeeklyTrifles", __path__=[]),
            "tasks.WeeklyTrifles.assets": _stub_mod("tasks.WeeklyTrifles.assets", WeeklyTriflesAssets=type("WTA", (), {})),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            wt = load_module_from_path("tasks.WeeklyTrifles.script_task", repo_path("tasks", "WeeklyTrifles", "script_task.py"))

            # 1) _broken_amulet does NOT click negative coords when OCR returns (0, 0, 0, 0)
            t = wt.ScriptTask.__new__(wt.ScriptTask)
            for name in ("I_BM_CONFIRM", "I_BM_ENTER", "I_BM_AGAIN"):
                setattr(t, name, name)
            t.I_BMT_CHECK = types.SimpleNamespace(match=lambda im: True, roi_front=(400, 600, 40, 40))
            t.O_BA_AMOUNT_1 = types.SimpleNamespace(ocr=lambda im: 100)
            t.O_BA_TIMES = types.SimpleNamespace(ocr=lambda im, kw: (0, 0, 0, 0))
            dev_clicks = []
            t.device = types.SimpleNamespace(
                image="img",
                click=lambda **k: dev_clicks.append(k),
                click_record_clear=lambda: None,
            )
            t.goto_page = lambda p: None
            t.screenshot = lambda: None
            t.wait_until_appear = lambda *a, **k: True
            t.click = lambda *a, **k: True
            t.appear = lambda a, **k: a == "I_BM_AGAIN"
            t.appear_then_click = lambda a, **k: a in ("I_BM_ENTER", "I_BM_AGAIN")
            with patch.object(wt, "sleep"):
                t._broken_amulet(10)
            self.assertEqual(dev_clicks, [])

            # 2) _save_touch_fish only sets not_save_flag=False when appear_then_click returns True
            t2 = wt.ScriptTask.__new__(wt.ScriptTask)
            for name in (
                "I_WT_OPEN_FOLD_WINDOW", "I_WT_FOLD_WINDOW", "I_WT_LAST_SAVE", "I_WT_SAVE_ALL",
                "I_WT_HAPPY_GET", "I_WT_TF_CONFIRM", "I_WT_TF_SAVE_SUCCESS",
            ):
                setattr(t2, name, name)
            t2.device = types.SimpleNamespace(image="img")
            t2.O_WT_LUCKY_TICKETS = types.SimpleNamespace(ocr=lambda im: (10, 0, 10))
            t2.O_WT_SAVE_COST = types.SimpleNamespace(ocr=lambda im: 5)
            t2.goto_page = lambda p: None
            t2.screenshot = lambda: None
            t2.ui_click_until_smt_disappear = lambda *a, **k: True
            save_attempts = {"n": 0, "saved": False}

            def fake_appear(a, **k):
                if a == "I_WT_FOLD_WINDOW":
                    return True
                if a == "I_WT_SAVE_ALL":
                    return not save_attempts["saved"]
                if a == "I_WT_TF_SAVE_SUCCESS":
                    return save_attempts["saved"]
                return False

            def fake_atc(a, **k):
                if a == "I_WT_SAVE_ALL":
                    save_attempts["n"] += 1
                    if save_attempts["n"] == 1:
                        return False  # throttled on 1st attempt!
                    save_attempts["saved"] = True
                    return True
                return False

            t2.appear = fake_appear
            t2.appear_then_click = fake_atc
            with patch.object(wt, "sleep"):
                t2._save_touch_fish()
            self.assertEqual(save_attempts["n"], 2)
            self.assertTrue(save_attempts["saved"])

    def test_delegation_critical_exception_propagation_and_reward_screen_guards(self):
        stubs = {
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x, median=lambda x: 0.0),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(repo_path("module", "ocr"))]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=lambda im: [])),
            "tasks": _stub_mod("tasks", __path__=[str(repo_path("tasks"))]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main="main", page_delegation="del"),
            "tasks.Delegation": _stub_mod("tasks.Delegation", __path__=[str(repo_path("tasks", "Delegation"))]),
            "tasks.Delegation.config": _stub_mod("tasks.Delegation.config", DelegationConfig=object),
            "tasks.Delegation.assets": _stub_mod(
                "tasks.Delegation.assets",
                DelegationAssets=type("DA", (), {"I_REWARDS_CHAT": "chat", "I_REWARDS_DONE": "done", "I_D_BACK": "back"}),
            ),
        }
        with isolated_modules(stubs):
            exc_mod = load_module_from_path("module.exception", repo_path("module", "exception.py"))
            rs = load_module_from_path("tasks.Delegation.reward_screen", repo_path("tasks", "Delegation", "reward_screen.py"))
            dl = load_module_from_path("tasks.Delegation.script_task", repo_path("tasks", "Delegation", "script_task.py"))

            # reward_screen guards empty box, None image, wrong shape
            self.assertEqual(rs._box_center([]), (0.0, 0.0))
            self.assertEqual(rs._box_center(None), (0.0, 0.0))
            self.assertIsNone(rs.exact_button(None, rs.BACK_RECT, "返回"))
            self.assertIsNone(rs.exact_button(_GridImage(100, 100), rs.BACK_RECT, "返回"))

            # Delegation check_reward re-raises CRITICAL_TASK_EXCEPTIONS from goto_page recovery
            task = dl.ScriptTask.__new__(dl.ScriptTask)
            task.device = types.SimpleNamespace(image=_GridImage(720, 1280), image_save=lambda p: None)
            task._save_reward_stuck_frame = lambda tag: None
            task.screenshot = lambda: (_ for _ in ()).throw(exc_mod.GameStuckError("stuck"))
            task.goto_page = lambda p: (_ for _ in ()).throw(exc_mod.HardStopError("must not swallow"))
            with self.assertRaises(exc_mod.HardStopError):
                task.check_reward()

    def test_demon_encounter_safe_soul_split_and_bgr_location_prompt(self):
        seen_pixels = []
        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(repo_path("module", "ocr"))]),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(
                    ocr_single_line=lambda im: (seen_pixels.append(im._pixel), ("请打开定位", 0.99))[1]
                ),
            ),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod("tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.courtyard_hud": _stub_mod("tasks.GameUi.courtyard_hud", town_landmarks=lambda s: False),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_town="town", page_demon_encounter_realworld="rw", page_shikigami_records="sr"),
            "tasks.DemonEncounter": _stub_mod("tasks.DemonEncounter", __path__=[]),
            "tasks.DemonEncounter.config": _stub_mod(
                "tasks.DemonEncounter.config",
                BossType=lambda wd: types.SimpleNamespace(name="MON"),
                DemonEncounter=object,
                convert_to_general_battle_config=lambda *a, **k: None,
            ),
            "tasks.DemonEncounter.assets": _stub_mod("tasks.DemonEncounter.assets", DemonEncounterAssets=type("DEA", (), {})),
            "tasks.DemonEncounter.data": _stub_mod("tasks.DemonEncounter.data", __path__=[]),
            "tasks.DemonEncounter.data.answer": _stub_mod("tasks.DemonEncounter.data.answer", Answer=object),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            de = load_module_from_path("tasks.DemonEncounter.script_task", repo_path("tasks", "DemonEncounter", "script_task.py"))

            t = de.ScriptTask.__new__(de.ScriptTask)
            t.device = types.SimpleNamespace(image=_GridImage(720, 1280, fill=(10, 20, 30)))
            self.assertTrue(t.location_prompt_visible())
            self.assertEqual(seen_pixels, [(30, 20, 10)])

            # checkout_soul safely handles missing comma without raising ValueError
            t.conf = types.SimpleNamespace(
                best_demon_boss_config=types.SimpleNamespace(best_demon_MON_select=False, demon_MON_select=False),
                demon_soul_config=types.SimpleNamespace(demon_MON="malformed_no_comma"),
                best_demon_soul_config=types.SimpleNamespace(),
            )
            t.run_switch_soul_by_name = lambda *a: (_ for _ in ()).throw(AssertionError("should not switch"))
            t.checkout_soul()

    def test_navigator_unknown_closer_oscillation_and_single_shot_checks(self):
        stubs = {
            "module": _stub_mod("module", __path__=[]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.decorator": _stub_mod("module.base.decorator", run_once=lambda fn: fn),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=type("RC", (), {})),
            "module.atom.gif": _stub_mod("module.atom.gif", RuleGif=type("RG", (), {})),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=type("RI", (), {})),
            "module.atom.list": _stub_mod("module.atom.list", RuleList=type("RL", (), {})),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=type("RO", (), {})),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BT", (), {})),
            "tasks.Exploration": _stub_mod("tasks.Exploration", __path__=[]),
            "tasks.Exploration.assets": _stub_mod("tasks.Exploration.assets", ExplorationAssets=type("EA", (), {"I_E_EXIT_CONFIRM": "e"})),
            "tasks.GlobalGame": _stub_mod("tasks.GlobalGame", __path__=[]),
            "tasks.GlobalGame.assets": _stub_mod(
                "tasks.GlobalGame.assets",
                GlobalGameAssets=type(
                    "GGA",
                    (),
                    {
                        "I_UI_BACK_RED": "r",
                        "I_CHAT_CLOSE_BUTTON": "c",
                        "I_UI_CONFIRM_SAMLL": "cs",
                        "I_UI_CONFIRM": "cf",
                        "I_UI_BACK_YELLOW": "y",
                        "I_UI_BACK_BLUE": "b",
                        "I_UI_BACK_CIRCLE": "cr",
                    },
                ),
            ),
            "tasks.ActivityShikigami": _stub_mod("tasks.ActivityShikigami", __path__=[]),
            "tasks.ActivityShikigami.assets": _stub_mod("tasks.ActivityShikigami.assets", ActivityShikigamiAssets=type("ASA", (), {"I_SKIP_BUTTON": "s"})),
            "tasks.SixRealms": _stub_mod("tasks.SixRealms", __path__=[]),
            "tasks.SixRealms.assets": _stub_mod("tasks.SixRealms.assets", SixRealmsAssets=type("SRA", (), {"I_EXIT_SIXREALMS": "sr"})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.action": _stub_mod("tasks.GameUi.action", ActionSequence=type("AS", (), {}), ConditionalAction=type("CA", (), {})),
            "tasks.GameUi.assets": _stub_mod("tasks.GameUi.assets", GameUiAssets=type("GUA", (), {"I_BACK_DAILY": "d"})),
            "tasks.GameUi.common": _stub_mod("tasks.GameUi.common", infer_tasks_category_from_parts=lambda *a, **k: "global", infer_tasks_category_from_path=lambda *a, **k: "global"),
            "tasks.GameUi.matcher": _stub_mod("tasks.GameUi.matcher", collect_rule_images=lambda *a: []),
            "tasks.GameUi.page_definition": _stub_mod("tasks.GameUi.page_definition", Page=type("Page", (), {}), Transition=type("Transition", (), {}), sort_pages_by_priority=lambda x: x),
            "tasks.GameUi.registry": _stub_mod("tasks.GameUi.registry", PageRegistry=type("PR", (), {})),
            "tasks.GameUi.session": _stub_mod("tasks.GameUi.session", NavigatorSession=type("NS", (), {})),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", repo_path("module", "exception.py"))
            nav = load_module_from_path("tasks.GameUi.navigator", repo_path("tasks", "GameUi", "navigator.py"))

            ui = nav.GameUi.__new__(nav.GameUi)
            ui._unknown_checks_done = set()
            ui.navigator = types.SimpleNamespace(
                local_unknown_closers=[],
                unknown_close_history=["'actA'", "'actB'", "'actA'", "'actB'"],
            )
            ui.DEFAULT_UNKNOWN_CLOSERS = ["actA", "actB", "actC"]
            ui.maybe_screenshot = lambda *a: None
            tried = []
            ui._execute_action = lambda act, **k: (tried.append(act), False)[1]
            orientation_calls = {"n": 0}
            app_calls = {"n": 0}
            ui.device = types.SimpleNamespace(
                is_desktop=False,
                app_is_running=lambda: (app_calls.__setitem__("n", app_calls["n"] + 1), True)[1],
                get_orientation=lambda: orientation_calls.__setitem__("n", orientation_calls["n"] + 1),
                uninstall_minicap=lambda: None,
            )
            ui.config = types.SimpleNamespace(script=types.SimpleNamespace(device=types.SimpleNamespace(control_method="adb")))

            # 1) Oscillation skips actA and actB, tries only actC
            self.assertFalse(ui.close_unknown_pages())
            self.assertEqual(tried, ["actC"])
            self.assertEqual(app_calls["n"], 1)
            self.assertEqual(orientation_calls["n"], 1)

            # 2) Second call does NOT re-run app_check / orientation_check
            self.assertFalse(ui.close_unknown_pages())
            self.assertEqual(app_calls["n"], 1)
            self.assertEqual(orientation_calls["n"], 1)


if __name__ == "__main__":
    unittest.main()
