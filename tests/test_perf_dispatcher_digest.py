"""Pure-Python regression tests for:
1. Pillar 1: LoginNotices OCR gating, role_vision smart OCR skip + stall fallback, and Wanhua modal escalation.
2. Pillar 2: Dispatcher zero-spin pre-exec skip backoff, same-role lookahead coalescing, and diagnostics/meta pruning.
3. Pillar 3: role_board.compute_harvest_digest() Shanghai day/week boundaries & status classification.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import functools
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path


class _GridImage:
    def __init__(self, height: int = 720, width: int = 1280, fill=(10, 20, 30)):
        self.height = height
        self.width = width
        self.shape = (height, width, len(fill))
        self.ndim = 3
        self.size = height * width * len(fill)
        self._pixel = tuple(fill)

    def __getitem__(self, key):
        return self

    def copy(self):
        return self


class _Word:
    def __init__(self, text: str, cx: float, cy: float, score: float = 0.96):
        self.ocr_text = text
        self.score = score
        self.box = [[cx - 20, cy - 10], [cx + 20, cy - 10], [cx + 20, cy + 10], [cx - 20, cy + 10]]


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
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
        exception=lambda *a, **k: None,
        hr=lambda *a, **k: None,
    )


class TestPillar1VisionOcrGatingAndWanhuaEscalation(unittest.TestCase):
    def test_login_notices_allow_ocr_false_runs_template_and_skips_ocr(self):
        ocr_calls = {"n": 0}

        def fake_ocr(_im):
            ocr_calls["n"] += 1
            return [
                _Word("服务器压力过大，请稍后重试", 640, 300),
                _Word("确认", 760, 480),
            ]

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
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=fake_ocr),
            ),
        }

        with isolated_modules(stubs):
            ln = load_module_from_path("module.login_notices", REPO_ROOT / "module" / "login_notices.py")
            img = _GridImage()
            taps = []

            # Template notice ALWAYS runs even when allow_ocr=False
            ln._notice = lambda im: ("协助悬赏封印", (865, 474))
            notices = ln.LoginNotices()
            self.assertTrue(notices.handle(img, lambda x, y: taps.append((x, y)), allow_ocr=False))
            self.assertEqual(taps, [(865, 474)])
            self.assertEqual(ocr_calls["n"], 0)

            # Without template notice, allow_ocr=False skips expensive detect_and_ocr
            ln._notice = lambda im: None
            taps.clear()
            notices2 = ln.LoginNotices()
            self.assertFalse(notices2.handle(img, lambda x, y: taps.append((x, y)), allow_ocr=False))
            self.assertEqual(ocr_calls["n"], 0)
            self.assertEqual(taps, [])

            # Enabling allow_ocr=True runs OCR and clicks confirm
            self.assertTrue(notices2.handle(img, lambda x, y: taps.append((x, y)), allow_ocr=True))
            self.assertEqual(ocr_calls["n"], 1)
            self.assertEqual(taps, [(760, 480)])

    def test_role_vision_should_scan_ocr_and_fast_paths(self):
        stubs = {
            "cv2": _stub_mod("cv2", TM_SQDIFF_NORMED=1, TM_CCOEFF_NORMED=5, COLOR_BGR2RGB=4, imread=lambda *a: None),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
        }
        with isolated_modules(stubs):
            rv = load_module_from_path("module.role_vision", REPO_ROOT / "module" / "role_vision.py")

            # Clean known pages skip OCR before stall threshold, escalate at >= 4.0s
            for pg in ("center", "login", "list", "roles", "role_confirm", "profile"):
                self.assertFalse(rv.should_scan_login_ocr(pg, entering_game=False, stalled_seconds=0.0))
                self.assertTrue(rv.should_scan_login_ocr(pg, entering_game=False, stalled_seconds=4.0))

            # Unknown page always scans OCR
            self.assertTrue(rv.should_scan_login_ocr("other", entering_game=False, stalled_seconds=0.0))

            # Reached non-yard target always skips OCR immediately
            self.assertFalse(rv.should_scan_login_ocr("list", entering_game=False, stalled_seconds=10.0, targets={"list"}))

            # Entering game keeps OCR active on yard and title
            self.assertTrue(rv.should_scan_login_ocr("yard", entering_game=True, stalled_seconds=0.0, targets={"yard"}))
            self.assertTrue(rv.should_scan_login_ocr("title", entering_game=True, stalled_seconds=0.0, targets={"yard"}))

            # Verify follow_login_link passes allow_ocr=False on clean source -> target, then True on stall
            seen_allow_ocr = []

            class _FakeNotices:
                def handle(self, im, tap_fn, *, allow_login_close=False, allow_ocr=True):
                    seen_allow_ocr.append(allow_ocr)
                    return False

            sys.modules["module.login_notices"] = _stub_mod("module.login_notices", LoginNotices=_FakeNotices)
            pages = iter(["profile", "center"])
            taps = []
            now = {"t": 100.0}
            rv.frame = lambda: _GridImage()
            rv.kind = lambda im: next(pages)
            rv.tap = lambda x, y: taps.append((x, y))
            with patch.object(rv.time, "monotonic", side_effect=lambda: now["t"]), patch.object(rv.time, "sleep"):
                pg, _ = rv.follow_login_link("profile", {"center"}, (250, 480), "打开用户中心")
            self.assertEqual(pg, "center")
            self.assertEqual(taps, [(250, 480)])
            self.assertEqual(seen_allow_ocr, [False, False])

            # Verify wait_profile_identity skips OCR on clean profile frames and returns on 2 matching reads
            seen_allow_ocr.clear()
            rv.kind = lambda im: "profile"
            rv.verify_profile = lambda im, *a: ("角色甲", "12345678")
            with patch.object(rv.time, "monotonic", side_effect=lambda: now["t"]), patch.object(rv.time, "sleep"):
                name, uid = rv.wait_profile_identity("角色甲")
            self.assertEqual((name, uid), ("角色甲", "12345678"))
            self.assertEqual(seen_allow_ocr, [False, False])

    def test_wanhua_modal_escalates_after_two_cancel_clicks(self):
        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name="img")),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=object),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "tasks": _stub_mod("tasks", __path__=[str(REPO_ROOT / "tasks")]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {})),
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
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.ReplaceShikigami": _stub_mod("tasks.Component.ReplaceShikigami", __path__=[]),
            "tasks.Component.ReplaceShikigami.replace_shikigami": _stub_mod(
                "tasks.Component.ReplaceShikigami.replace_shikigami",
                ReplaceShikigami=type("RS", (), {}),
            ),
            "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
            "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=types.SimpleNamespace(N="N")),
            "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[str(REPO_ROOT / "tasks" / "KekkaiUtilize")]),
            "tasks.KekkaiUtilize.assets": _stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("A", (), {})),
            "tasks.KekkaiUtilize.config": _stub_mod(
                "tasks.KekkaiUtilize.config",
                UtilizeRule=object,
                SelectFriendList=types.SimpleNamespace(SAME_SERVER="S"),
            ),
            "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a: None),
        }

        with isolated_modules(stubs):
            load_module_from_path("module.exception", REPO_ROOT / "module" / "exception.py")
            ku = load_module_from_path("tasks.KekkaiUtilize.script_task", REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py")
            task = ku.ScriptTask.__new__(ku.ScriptTask)
            clicks = []
            task.device = types.SimpleNamespace(
                image=_GridImage(),
                click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
            )
            task.screenshot = lambda: None
            hits = [
                ("wanhua_modal", (525, 438)),
                ("wanhua_modal", (525, 438)),
                ("wanhua_modal", (525, 438)),  # 3rd hit -> must escalate to X (1186, 62)!
                ("wanhua_modal", (525, 438)),  # 4th hit -> must escalate to blank (80, 360)!
                None,
            ]
            task._detect_expansion_or_wanhua = lambda: hits.pop(0) if hits else None
            with patch.object(ku.time, "sleep"):
                self.assertTrue(task._dismiss_expansion_download_prompt())
            self.assertEqual(
                clicks,
                [
                    (525, 438, "取消万华牌弹窗"),
                    (525, 438, "取消万华牌弹窗"),
                    (1186, 62, "关闭获得万华牌"),
                    (80, 360, "关闭获得万华牌（点空白处）"),
                ],
            )


class TestPillar2DispatcherAntiSpinLookaheadAndPruning(unittest.TestCase):
    def _load_dispatcher(self, rot_dir: Path, db_fn=None):
        stubs = {
            "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a: None),
            "module.config": _stub_mod("module.config", __path__=[]),
            "module.config.config": _stub_mod("module.config.config", Config=object),
            "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
            "module.config.utils": _stub_mod(
                "module.config.utils",
                read_file=lambda p: {},
                write_file=lambda p, d: None,
                convert_to_underscore=lambda s: s.lower(),
            ),
            "module.role_store": _stub_mod(
                "module.role_store",
                D=rot_dir,
                database=db_fn or (lambda: None),
                device_lock=lambda **k: _DummyLock(),
                verified=lambda *a, **k: None,
            ),
            "module.role_profiles": _stub_mod("module.role_profiles", D=rot_dir),
            "module.role_board": _stub_mod("module.role_board", add=lambda *a, **k: None, record=lambda *a, **k: None, reason=str),
            "module.role_displacement": _stub_mod("module.role_displacement", cooling=lambda: {}, service_pause=lambda: None),
        }
        return stubs

    def test_anti_spin_backoff_and_same_role_lookahead_boundaries(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            stubs = self._load_dispatcher(rot_dir)
            with isolated_modules(stubs):
                from module import role_clock
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")

                # Pre-exec skip triggers backoff even when disk next_run already moved/differs from cache
                with patch.object(rd, "_task_due_unchanged", return_value=False):
                    self.assertEqual(
                        rd._should_apply_noop_backoff("r1", "KekkaiActivation", "2026-12-25 06:30:00", end_detail="任务设置或到期时间已变，本轮跳过"),
                        (True, "pre_exec_skip"),
                    )
                    self.assertEqual(
                        rd._should_apply_noop_backoff("r1", "KekkaiActivation", "2026-12-25 06:30:00", end_detail="任务已进入免打扰时段（夜间），本轮跳过"),
                        (True, "pre_exec_skip"),
                    )
                    self.assertEqual(
                        rd._should_apply_noop_backoff("r1", "KekkaiActivation", "2026-12-25 06:30:00", end_detail="结界挂卡完成"),
                        (False, ""),
                    )

                # Same-role lookahead coalescing
                now_dt = datetime(2026, 12, 25, 14, 0, 0)
                now_ep = role_clock.shanghai_timestamp(now_dt)
                acct_map = {"pid_a": "acct_a", "pid_b": "acct_b"}
                other_choice = (now_dt - timedelta(minutes=2), 3, "acct_b", "Z2", "pid_b", "AreaBoss")
                plan = {
                    "service": None,
                    "waiting": [{"pid": "pid_a", "task": "KekkaiUtilize", "due": int(now_ep + 45)}],
                }
                # 1) Switching away when acct_a has a task in 45s -> hold 45s!
                self.assertAlmostEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, plan, "acct_a", other_choice, account_by_pid=acct_map),
                    45.0,
                )
                # 2) Idle (choice=None) when acct_a has a task in 45s -> hold 45s so role_idle doesn't log out!
                self.assertAlmostEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, plan, "acct_a", None, account_by_pid=acct_map),
                    45.0,
                )
                # 3) Already choosing acct_a -> 0s (run immediately)
                same_choice = (now_dt, 3, "acct_a", "Z1", "pid_a", "Delegation")
                self.assertEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, plan, "acct_a", same_choice, account_by_pid=acct_map),
                    0.0,
                )
                # 4) Other role's DemonEncounter is never delayed
                demon_choice = (now_dt, 1, "acct_b", "Z2", "pid_b", "DemonEncounter")
                self.assertEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, plan, "acct_a", demon_choice, account_by_pid=acct_map),
                    0.0,
                )
                # 5) Other role overdue > 10 minutes is never delayed
                overdue_choice = (now_dt - timedelta(minutes=12), 3, "acct_b", "Z2", "pid_b", "AreaBoss")
                self.assertEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, plan, "acct_a", overdue_choice, account_by_pid=acct_map),
                    0.0,
                )
                # 6) Waiting item > 90s away -> 0s
                far_plan = {"service": None, "waiting": [{"pid": "pid_a", "task": "KekkaiUtilize", "due": int(now_ep + 120)}]}
                self.assertEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, far_plan, "acct_a", other_choice, account_by_pid=acct_map),
                    0.0,
                )
                # 7) Backed-off no-op waiting item must NOT hold switch
                bo_plan = {"service": None, "waiting": [{"pid": "pid_a", "task": "KekkaiActivation", "due": int(now_ep + 30), "noop_backoff": True}]}
                self.assertEqual(
                    rd.same_role_lookahead_wait_seconds(now_ep, bo_plan, "acct_a", other_choice, account_by_pid=acct_map),
                    0.0,
                )

    def test_prune_old_diagnostics_and_extended_meta_keys(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            diag_dir = rot_dir / "diagnostics"
            diag_dir.mkdir()
            old_diag = diag_dir / "r1-AreaBoss.png"
            new_diag = diag_dir / "r2-Hunt.png"
            old_now = rot_dir / "now.png"
            keep_unknown = rot_dir / "last-unknown.png"
            for f in (old_diag, new_diag, old_now, keep_unknown):
                f.write_bytes(b"PNG")
            old_ts = time.time() - 40 * 86400
            for f in (old_diag, old_now, keep_unknown):
                os.utime(f, (old_ts, old_ts))

            db_path = rot_dir / "accounts.sqlite"
            init_c = sqlite3.connect(db_path)
            init_c.executescript(
                """
                CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE history(task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT);
                """
            )
            init_c.commit()
            init_c.close()

            @contextmanager
            def fake_db():
                c = sqlite3.connect(db_path)
                c.row_factory = sqlite3.Row
                try:
                    with c:
                        yield c
                finally:
                    c.close()

            today_sh = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
            with fake_db() as db:
                db.execute("INSERT INTO meta VALUES('daily_checkin_done:r1', '2026-01-01')")
                db.execute("INSERT INTO meta VALUES('gift_room_free_done:r1', '2026-01-01')")
                db.execute("INSERT INTO meta VALUES('daily_checkin_slot:r1', '2026-01-01|pm')")
                db.execute("INSERT INTO meta VALUES('gift_room_free_done:r2', ?)", (today_sh,))
                db.execute("INSERT INTO meta VALUES('daily_checkin_slot:r2', ?)", (f"{today_sh}|eve",))

            stubs = self._load_dispatcher(rot_dir, db_fn=fake_db)
            with isolated_modules(stubs):
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")
                d_res = rd.prune_old_diagnostics(rot_dir, keep_days=30)
                self.assertEqual(d_res, {"diagnostics": 1, "scratch": 1})
                self.assertFalse(old_diag.exists())
                self.assertFalse(old_now.exists())
                self.assertTrue(new_diag.exists())
                self.assertTrue(keep_unknown.exists())

                db_res = rd.prune_old_db_records(keep_days=30)
                self.assertEqual(db_res, {"history": 0, "checkin_meta": 3})
                with fake_db() as db:
                    left = sorted(r[0] for r in db.execute("SELECT k FROM meta").fetchall())
                self.assertEqual(left, ["daily_checkin_slot:r2", "gift_room_free_done:r2"])


class TestPillar3HarvestDigest(unittest.TestCase):
    def test_compute_harvest_digest_shanghai_day_week_boundaries_and_overview(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.config.utils": _stub_mod(
                    "module.config.utils",
                    read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                    write_file=lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8"),
                ),
                "module.server.i18n": _stub_mod("module.server.i18n", I18n=types.SimpleNamespace(load_zh_cn=lambda: {})),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_board, role_profiles, role_store

                role_profiles.CONFIG = cfg_dir
                pid1 = "r" + "1" * 24
                pid2 = "r" + "2" * 24
                (cfg_dir / f"{pid1}.json").write_text(
                    json.dumps(
                        {
                            "kekkai_utilize": {"scheduler": {"enable": True}, "utilize_config": {"gift_room_daily_free": True}},
                            "area_boss": {"scheduler": {"enable": True}},
                            "demon_encounter": {"scheduler": {"enable": True}},
                            "rich_man": {"scheduler": {"enable": True}},
                            "weekly_trifles": {"scheduler": {"enable": True}},
                        }
                    ),
                    encoding="utf-8",
                )
                (cfg_dir / f"{pid2}.json").write_text(
                    json.dumps(
                        {
                            "kekkai_utilize": {"scheduler": {"enable": True}, "utilize_config": {"gift_room_daily_free": False}},
                            "area_boss": {"scheduler": {"enable": False}},
                            "demon_encounter": {"scheduler": {"enable": True}},
                            "rich_man": {"scheduler": {"enable": True}},
                            "weekly_trifles": {"scheduler": {"enable": False}},
                        }
                    ),
                    encoding="utf-8",
                )

                with role_store.database() as db:
                    db.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS workspace(
                            id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL,
                            enabled INTEGER NOT NULL, problem TEXT NOT NULL DEFAULT '',
                            running TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT ''
                        );
                        CREATE TABLE IF NOT EXISTS schedule_events(
                            id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL,
                            task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL
                        );
                        """
                    )
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a1','l1','A1',1)")
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a2','l2','A2',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a1','Z1','角1','1',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a2','Z2','角2','2',1)")
                    db.execute("INSERT INTO workspace VALUES(?, 'a1', 'Z1', 1, '', '', '')", (pid1,))
                    db.execute("INSERT INTO workspace VALUES(?, 'a2', 'Z2', 1, '', '', '')", (pid2,))

                    # Reference time: Fri 2026-12-25 14:00:00 +08:00 (Monday = 2026-12-21 00:00 +08:00 = 2026-12-20 16:00 UTC)
                    # Day start: 2026-12-25 00:00 +08:00 = 2026-12-24 16:00:00 UTC
                    db.execute("INSERT INTO meta VALUES(?, '2026-12-25')", (f"daily_checkin_done:{pid1}",))
                    db.execute("INSERT INTO meta VALUES(?, '2026-12-25')", (f"gift_room_free_done:{pid1}",))
                    # Yesterday's checkin must NOT count as today's done
                    db.execute("INSERT INTO meta VALUES(?, '2026-12-24')", (f"daily_checkin_done:{pid2}",))

                    # AreaBoss: pid1 succeeded at 2026-12-24 16:30:00 UTC (== 2026-12-25 00:30 SH -> TODAY!)
                    db.execute(
                        "INSERT INTO history(task,due,a,zone,status,stamp) VALUES('AreaBoss','d1','a1','Z1','胜利','2026-12-24 16:30:00')"
                    )
                    # DemonEncounter: pid1 finished exploration only -> still pending boss!
                    db.execute(
                        "INSERT INTO history(task,due,a,zone,status,stamp) VALUES('DemonEncounter','d2','a1','Z1','现世探索剩余 0/4；未开始首领挑战','2026-12-25 09:05:00')"
                    )
                    # RichMan: pid1 ran on Tuesday (2026-12-22 02:00 UTC) -> counts as THIS WEEK!
                    db.execute(
                        "INSERT INTO history(task,due,a,zone,status,stamp) VALUES('RichMan','d3','a1','Z1','每周商店完成','2026-12-22 02:00:00')"
                    )
                    # WeeklyTrifles: pid1 skipped today -> warn!
                    db.execute(
                        "INSERT INTO history(task,due,a,zone,status,stamp) VALUES('WeeklyTrifles','d4','a1','Z1','已跳过：页面超时','2026-12-25 03:00:00')"
                    )
                    # RichMan last week (Sun 2026-12-20 15:59:59 UTC == Sun 23:59:59 SH) -> must NOT count for this week!
                    db.execute(
                        "INSERT INTO history(task,due,a,zone,status,stamp) VALUES('RichMan','d5','a2','Z2','每周商店完成','2026-12-20 15:59:59')"
                    )

                class _FixedDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime(2026, 12, 25, 14, 0, 0, tzinfo=tz)

                with patch.object(role_board, "datetime", _FixedDT):
                    ov = role_board.overview()

                self.assertIn("digest", ov)
                dg = ov["digest"]
                self.assertEqual(dg["date"], "2026-12-25")
                self.assertEqual(dg["week_start"], "2026-12-21")
                by_pid = {r["pid"]: r["items"] for r in dg["rows"]}

                self.assertEqual(by_pid[pid1]["checkin"]["state"], "done")
                self.assertEqual(by_pid[pid1]["gift"]["state"], "done")
                self.assertEqual(by_pid[pid1]["area_boss"]["state"], "done")
                self.assertEqual(by_pid[pid1]["demon"]["state"], "pending")
                self.assertEqual(by_pid[pid1]["rich_man"]["state"], "done")
                self.assertEqual(by_pid[pid1]["weekly"]["state"], "warn")

                self.assertEqual(by_pid[pid2]["checkin"]["state"], "pending")
                self.assertEqual(by_pid[pid2]["gift"]["state"], "off")
                self.assertEqual(by_pid[pid2]["area_boss"]["state"], "off")
                self.assertEqual(by_pid[pid2]["demon"]["state"], "pending")
                self.assertEqual(by_pid[pid2]["rich_man"]["state"], "pending")
                self.assertEqual(by_pid[pid2]["weekly"]["state"], "off")

                # Verify human-readable reason() translations for sp_down & 2-button battle reward ping-pong
                self.assertIn(
                    "杂货铺",
                    role_board.reason("GameTooManyClickError: Too many click for a button: sp_down"),
                )
                self.assertIn(
                    "战斗结算",
                    role_board.reason("GameTooManyClickError: Too many click between 2 buttons: GB_REWARD, GB_REWARD_GOLD"),
                )


class TestProductionBugFixes(unittest.TestCase):
    def test_richman_swipe_travel_click_clear_and_bottom_stall(self):
        # 1) S_SP_DOWN travel in assets.py and swipe.json must be >= 300px
        swipe_data = json.loads((REPO_ROOT / "tasks" / "RichMan" / "mall" / "special" / "swipe.json").read_text(encoding="utf-8"))
        fy = int(swipe_data[0]["roiFront"].split(",")[1])
        by = int(swipe_data[0]["roiBack"].split(",")[1])
        self.assertGreaterEqual(fy - by, 300)
        assets_src = (REPO_ROOT / "tasks" / "RichMan" / "assets.py").read_text(encoding="utf-8")
        self.assertIn("S_SP_DOWN = RuleSwipe(roi_front=(320,520,460,24), roi_back=(320,190,460,24)", assets_src)

        # 2) Mall.execute_mall clears click_record before each shop
        mall_src = (REPO_ROOT / "tasks" / "RichMan" / "mall" / "mall.py").read_text(encoding="utf-8")
        self.assertIn("click_record_clear", mall_src)
        self.assertGreaterEqual(mall_src.count("_reset_clicks()"), 8)

        # 3) _mall_shelf_unchanged detects identical vs changed shelf frames
        class _FakeArr:
            def __init__(self, val):
                self.shape = (720, 1280, 3)
                self._val = val

            def __getitem__(self, item):
                return self

            def astype(self, _dt):
                return self

            def __sub__(self, other):
                return _FakeDiff(abs(self._val - other._val))

        class _FakeDiff:
            def __init__(self, d):
                self._d = d

            def mean(self):
                return float(self._d)

        stubs = {
            "numpy": _stub_mod("numpy", int16=int, abs=lambda x: x),
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_guild=object()),
            "tasks.RichMan": _stub_mod("tasks.RichMan", __path__=[]),
            "tasks.RichMan.assets": _stub_mod("tasks.RichMan.assets", RichManAssets=object),
            "tasks.RichMan.config": _stub_mod("tasks.RichMan.config", SpecialRoom=object),
            "tasks.RichMan.mall": _stub_mod("tasks.RichMan.mall", __path__=[]),
            "tasks.RichMan.mall.navbar": _stub_mod("tasks.RichMan.mall.navbar", MallNavbar=type("MN", (), {})),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.Buy": _stub_mod("tasks.Component.Buy", __path__=[]),
            "tasks.Component.Buy.buy": _stub_mod("tasks.Component.Buy.buy", Buy=type("B", (), {})),
        }
        with isolated_modules(stubs):
            sp = load_module_from_path("tasks.RichMan.mall.special", REPO_ROOT / "tasks" / "RichMan" / "mall" / "special.py")
            self.assertTrue(sp._mall_shelf_unchanged(_FakeArr(100), _FakeArr(101)))
            self.assertFalse(sp._mall_shelf_unchanged(_FakeArr(100), _FakeArr(140)))
            self.assertFalse(sp._mall_shelf_unchanged(None, _FakeArr(100)))

    def test_demon_encounter_long_battle_timer_and_general_battle_unified_reward(self):
        # 1) DemonEncounter raises stuck_timer_long to 780s for small-room long boss fights
        de_src = (REPO_ROOT / "tasks" / "DemonEncounter" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("Timer(780, count=780).start()", de_src)

        # 2) GeneralBattle reward settlement uses unified control_name & single timer (no GB_REWARD/GB_REWARD_GOLD ping-pong)
        gb_src = (REPO_ROOT / "tasks" / "Component" / "GeneralBattle" / "general_battle.py").read_text(encoding="utf-8")
        self.assertIn("reward_timer = Timer(1.5)", gb_src)
        self.assertIn("control_name=self.I_REWARD.name", gb_src)
        self.assertNotIn("appear_then_click(self.I_REWARD_GOLD", gb_src)

    def test_close_fortune_slip_dismisses_wanhua_first_and_falls_back_to_blank_area(self):
        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name="img")),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=object),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "tasks": _stub_mod("tasks", __path__=[str(REPO_ROOT / "tasks")]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {})),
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
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.ReplaceShikigami": _stub_mod("tasks.Component.ReplaceShikigami", __path__=[]),
            "tasks.Component.ReplaceShikigami.replace_shikigami": _stub_mod(
                "tasks.Component.ReplaceShikigami.replace_shikigami",
                ReplaceShikigami=type("RS", (), {}),
            ),
            "tasks.Utils": _stub_mod("tasks.Utils", __path__=[]),
            "tasks.Utils.config_enum": _stub_mod("tasks.Utils.config_enum", ShikigamiClass=types.SimpleNamespace(N="N")),
            "tasks.KekkaiUtilize": _stub_mod("tasks.KekkaiUtilize", __path__=[str(REPO_ROOT / "tasks" / "KekkaiUtilize")]),
            "tasks.KekkaiUtilize.assets": _stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("A", (), {})),
            "tasks.KekkaiUtilize.config": _stub_mod(
                "tasks.KekkaiUtilize.config",
                UtilizeRule=object,
                SelectFriendList=types.SimpleNamespace(SAME_SERVER="S"),
            ),
            "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a: None),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", REPO_ROOT / "module" / "exception.py")
            ku = load_module_from_path("tasks.KekkaiUtilize.script_task", REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py")

            # Case 1: Wanhua X falsely matched DC_FORTUNE_CLOSE -> dismisses Wanhua and returns True!
            task = ku.ScriptTask.__new__(ku.ScriptTask)
            dismissed_calls = []
            task.device = types.SimpleNamespace(image=_GridImage(), click=lambda *a, **k: None)
            task.screenshot = lambda: None
            task._wait_appear = lambda target, timeout=5: True
            task._detect_expansion_or_wanhua = lambda: ("wanhua_modal", (525, 438))
            task._dismiss_expansion_download_prompt = lambda: (dismissed_calls.append(1), True)[1]
            with patch.object(ku.time, "sleep"):
                self.assertTrue(task._close_fortune_slip(timeout=5))
            self.assertEqual(dismissed_calls, [1])

            # Case 2: Genuine DC_FORTUNE_CLOSE X unclickable twice -> 3rd attempt taps blank area (80, 360)!
            task2 = ku.ScriptTask.__new__(ku.ScriptTask)
            clicks = []
            affairs_visible = [False, False, True]
            task2.device = types.SimpleNamespace(
                image=_GridImage(),
                click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
            )
            task2.screenshot = lambda: None
            task2.appear = lambda target: True
            task2.appear_then_click = lambda target: clicks.append(("X", target))
            task2._detect_expansion_or_wanhua = lambda: None
            task2._dismiss_expansion_download_prompt = lambda: False

            def fake_wait(target, timeout=5):
                if target is ku.DC_FORTUNE_CLOSE:
                    return True
                return affairs_visible.pop(0) if affairs_visible else True

            task2._wait_appear = fake_wait
            with patch.object(ku.time, "sleep"):
                self.assertTrue(task2._close_fortune_slip(timeout=5))
            self.assertEqual(clicks[-1], (80, 360, "关闭运签面板（点空白处兜底）"))

    def test_thousand_things_locked_borrow_caps_clicks_and_skips_gracefully(self):
        stubs = {
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "tasks": _stub_mod("tasks", __path__=[str(REPO_ROOT / "tasks")]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_travel=object()),
            "tasks.RichMan": _stub_mod("tasks.RichMan", __path__=[str(REPO_ROOT / "tasks" / "RichMan")]),
            "tasks.RichMan.assets": _stub_mod("tasks.RichMan.assets", RichManAssets=type("A", (), {})),
            "tasks.RichMan.config": _stub_mod("tasks.RichMan.config", ThousandThings=object),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", REPO_ROOT / "module" / "exception.py")
            tt_mod = load_module_from_path(
                "tasks.RichMan.thousand_things",
                REPO_ROOT / "tasks" / "RichMan" / "thousand_things.py",
            )
            tt = tt_mod.ThousandThings.__new__(tt_mod.ThousandThings)
            tt.I_TT_CONFIGURE = "cfg"
            tt.I_TT_CONFIRM = "cfm"
            tt.I_TT_BORROW = "borrow"
            tt.device = types.SimpleNamespace(click_record_clear=lambda: None)
            tt.screenshot = lambda: None
            tt.appear = lambda target: False
            clicks = []
            tt.appear_then_click = lambda target, interval=None: (clicks.append(target), True)[1]
            tt._tt_exit_borrow = lambda: None

            # Case 1: Toast OCR detects locked borrow after 1st click -> immediate graceful skip!
            tt._tt_ocr_region_text = lambda roi: "拥有15个6星式神时才可进入唤妖借处"
            with patch.object(tt_mod.time, "sleep"):
                self.assertEqual(tt.tt_earn_money(), "skipped")
            self.assertEqual(clicks, ["borrow"])

            # Case 2: Even if toast OCR misses, click count is strictly capped at 3 (< 10 TooManyClick threshold)
            clicks.clear()
            tt._tt_ocr_region_text = lambda roi: ""
            t_val = {"now": 100.0}

            def tick():
                t_val["now"] += 1.0
                return t_val["now"]

            with patch.object(tt_mod.time, "monotonic", side_effect=tick), patch.object(tt_mod.time, "sleep"):
                self.assertEqual(tt.tt_earn_money(), "skipped")
            self.assertEqual(len(clicks), 3)

    def test_global_expansion_download_modal_parser_and_navigator_wiring(self):
        em_mod = load_module_from_path(
            "tasks.GameUi.expansion_modal",
            REPO_ROOT / "tasks" / "GameUi" / "expansion_modal.py",
        )
        parse_expansion_download_modal = em_mod.parse_expansion_download_modal

        def _box_word(text: str, x1: float, y1: float, x2: float, y2: float, score: float = 0.96):
            return types.SimpleNamespace(
                ocr_text=text,
                score=score,
                box=[[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
            )

        # 1) Exact live 「式神音频」扩展包下载 geometry (1280x720)
        audio_words = [
            _box_word("「式神音频」扩展包下载", 530, 175, 820, 205),
            _box_word("下载2135MB资源后可体验所有式神的音频资源，支持后台下载，是否下载？", 385, 260, 895, 325),
            _box_word("30天内不再提醒，可在设置界面进行下载", 474, 409, 875, 427),
            _box_word("取消", 455, 495, 515, 523),
            _box_word("下载", 763, 495, 823, 523),
        ]
        parsed = parse_expansion_download_modal(audio_words)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.cancel_point, (485, 509))
        self.assertEqual(parsed.suppress_checkbox_point, (434, 418))
        self.assertEqual(parsed.title, "「式神音频」扩展包下载")

        # 2) Leading circle glyph included in OCR text aims inside left edge of box
        glyph_words = [
            _box_word("「式神音频」扩展包下载", 530, 175, 820, 205),
            _box_word("○30天内不再提醒，可在设置界面进行下载", 416, 404, 875, 432),
            _box_word("取消", 455, 495, 515, 523),
        ]
        parsed_glyph = parse_expansion_download_modal(glyph_words)
        self.assertIsNotNone(parsed_glyph)
        self.assertEqual(parsed_glyph.suppress_checkbox_point, (432, 418))

        # 3) Variant without 30-day checkbox still locates 取消 cleanly
        wanhua_words = [
            _box_word("下载万华卡集资源，是否下载？", 410, 270, 860, 320),
            _box_word("取消", 455, 455, 515, 481),
            _box_word("下载", 760, 455, 820, 481),
        ]
        parsed_wanhua = parse_expansion_download_modal(wanhua_words)
        self.assertIsNotNone(parsed_wanhua)
        self.assertEqual(parsed_wanhua.cancel_point, (485, 468))
        self.assertIsNone(parsed_wanhua.suppress_checkbox_point)

        # 4) Never clicks right-half 下载 button or non-expansion dialogs
        self.assertIsNone(parse_expansion_download_modal([
            _box_word("「式神音频」扩展包下载", 530, 175, 820, 205),
            _box_word("下载", 763, 495, 823, 523),
        ]))
        self.assertIsNone(parse_expansion_download_modal([
            _box_word("式神录", 90, 20, 200, 60),
            _box_word("取消", 455, 495, 515, 523),
        ]))

        # 5) GameUi wires _close_optional_expansion_modal at DEFAULT_UNKNOWN_CLOSERS[0]
        #    and ticks 30-day suppress only once per 10s window before clicking 取消
        stubs = {
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.decorator": _stub_mod("module.base.decorator", run_once=lambda fn: fn),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.click": _stub_mod("module.atom.click", RuleClick=type("RC", (), {})),
            "module.atom.gif": _stub_mod("module.atom.gif", RuleGif=type("RG", (), {})),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=type("RI", (), {})),
            "module.atom.list": _stub_mod("module.atom.list", RuleList=type("RL", (), {})),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=type("RO", (), {})),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=lambda bgr: audio_words),
            ),
            "tasks": _stub_mod("tasks", __path__=[str(REPO_ROOT / "tasks")]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BaseTask", (), {})),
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
                        "I_UI_BACK_CIRCLE": "ci",
                    },
                ),
            ),
            "tasks.ActivityShikigami": _stub_mod("tasks.ActivityShikigami", __path__=[]),
            "tasks.ActivityShikigami.assets": _stub_mod("tasks.ActivityShikigami.assets", ActivityShikigamiAssets=type("ASA", (), {"I_SKIP_BUTTON": "s"})),
            "tasks.SixRealms": _stub_mod("tasks.SixRealms", __path__=[]),
            "tasks.SixRealms.assets": _stub_mod("tasks.SixRealms.assets", SixRealmsAssets=type("SRA", (), {"I_EXIT_SIXREALMS": "sr"})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[str(REPO_ROOT / "tasks" / "GameUi")]),
            "tasks.GameUi.action": _stub_mod("tasks.GameUi.action", ActionSequence=type("AS", (), {}), ConditionalAction=type("CA", (), {})),
            "tasks.GameUi.assets": _stub_mod("tasks.GameUi.assets", GameUiAssets=type("GUA", (), {"I_BACK_DAILY": "d"})),
            "tasks.GameUi.common": _stub_mod("tasks.GameUi.common", infer_tasks_category_from_parts=lambda *a, **k: "global", infer_tasks_category_from_path=lambda *a, **k: "global"),
            "tasks.GameUi.matcher": _stub_mod("tasks.GameUi.matcher", collect_rule_images=lambda *a: []),
            "tasks.GameUi.page_definition": _stub_mod("tasks.GameUi.page_definition", Page=type("Page", (), {}), Transition=type("Transition", (), {}), sort_pages_by_priority=lambda x: x),
            "tasks.GameUi.registry": _stub_mod("tasks.GameUi.registry", PageRegistry=type("PR", (), {})),
            "tasks.GameUi.session": _stub_mod("tasks.GameUi.session", NavigatorSession=type("NS", (), {})),
        }
        with isolated_modules(stubs):
            load_module_from_path("module.exception", REPO_ROOT / "module" / "exception.py")
            nav = load_module_from_path("tasks.GameUi.navigator", REPO_ROOT / "tasks" / "GameUi" / "navigator.py")
            self.assertIs(nav.GameUi.DEFAULT_UNKNOWN_CLOSERS[0], nav._close_optional_expansion_modal)

            ui = nav.GameUi.__new__(nav.GameUi)
            ui._unknown_checks_done = set()
            ui.navigator = types.SimpleNamespace(local_unknown_closers=[], unknown_close_history=[])
            ui.maybe_screenshot = lambda *a, **k: None
            ui._record_unknown_close_event = lambda ev: ui.navigator.unknown_close_history.append(ev)
            clicks = []
            ui.device = types.SimpleNamespace(
                is_desktop=False,
                image=_GridImage(),
                click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
            )

            now = {"t": 100.0}
            with patch.object(nav.time, "monotonic", side_effect=lambda: now["t"]), patch.object(nav.time, "sleep"):
                self.assertTrue(ui.close_unknown_pages(skip_first_screenshot=False))
                # Immediate retry within 10s must NOT untick 30-day suppress
                now["t"] = 102.0
                self.assertTrue(ui.close_unknown_pages(skip_first_screenshot=False))

            self.assertEqual(
                clicks,
                [
                    (434, 418, "EXPANSION_MODAL_SUPPRESS_30D"),
                    (485, 509, "EXPANSION_MODAL_CANCEL"),
                    (485, 509, "EXPANSION_MODAL_CANCEL"),
                ],
            )
            self.assertEqual(
                ui.navigator.unknown_close_history,
                ["_close_optional_expansion_modal", "_close_optional_expansion_modal"],
            )


if __name__ == "__main__":
    unittest.main()
