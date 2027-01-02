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
            self.assertIs(nav.GameUi.DEFAULT_UNKNOWN_CLOSERS[-1], nav._close_optional_expansion_modal)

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


class TestForceQuitBattleHandoff(unittest.TestCase):
    def _load_general_battle(self):
        stubs = {
            "cv2": _stub_mod("cv2"),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "module.base.utils": _stub_mod("module.base.utils", get_color=lambda *a: (0, 0, 0), color_similar=lambda *a: False),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "tasks": _stub_mod("tasks", __path__=[str(REPO_ROOT / "tasks")]),
            "tasks.base_task": _stub_mod("tasks.base_task", BaseTask=type("BaseTask", (), {})),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.assets": _stub_mod("tasks.Component.GeneralBattle.assets", GeneralBattleAssets=type("GBA", (), {})),
            "tasks.Component.GeneralBattle.battle_wait": _stub_mod("tasks.Component.GeneralBattle.battle_wait", BattleWait=type("BW", (), {})),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod(
                "tasks.Component.GeneralBattle.config_general_battle",
                GreenMarkType=types.SimpleNamespace(GREEN_MAIN="MAIN"),
                GreenMarkEnum=types.SimpleNamespace(CHOOSE="CHOOSE"),
                GeneralBattleConfig=lambda **kw: types.SimpleNamespace(
                    lock_team_enable=kw.get("lock_team_enable", False),
                    preset_enable=kw.get("preset_enable", False),
                    preset_group=kw.get("preset_group", 1),
                    preset_team=kw.get("preset_team", 1),
                    green_enable=kw.get("green_enable", False),
                    green_mark=kw.get("green_mark", None),
                ),
            ),
            "tasks.Component.GeneralBuff": _stub_mod("tasks.Component.GeneralBuff", __path__=[]),
            "tasks.Component.GeneralBuff.config_buff": _stub_mod("tasks.Component.GeneralBuff.config_buff", BuffClass=object),
            "tasks.Component.GeneralBuff.general_buff": _stub_mod("tasks.Component.GeneralBuff.general_buff", GeneralBuff=type("GBuff", (), {})),
        }
        return stubs

    def test_confirm_battle_started_for_force_quit_state_machine(self):
        with isolated_modules(self._load_general_battle()):
            gb_mod = load_module_from_path(
                "tasks.Component.GeneralBattle.general_battle",
                REPO_ROOT / "tasks" / "Component" / "GeneralBattle" / "general_battle.py",
            )

            def _make_gb(frames):
                gb = gb_mod.GeneralBattle.__new__(gb_mod.GeneralBattle)
                gb.I_WIN = "WIN"
                gb.I_DE_WIN = "DE_WIN"
                gb.I_FALSE = "FALSE"
                gb.I_REWARD = "REWARD"
                gb.I_DISABLE_7DAYS_DIFF_SOUL = "DIFF7"
                gb.I_CONFIRM_CLOSE_DIFF_SOUL = "DIFF_CFM"
                gb.I_PREPARE_HIGHLIGHT = "PREP_HI"
                gb.I_PREPARE_DARK = "PREP_DARK"
                gb.I_BUFF = "BUFF"
                gb.I_PRESET = "PRESET"
                gb.I_PRESET_WIT_NUMBER = "PRESET_NUM"
                gb.I_BATTLE_INFO = "BATTLE_INFO"
                gb.I_EXIT = "EXIT"
                idx = {"i": -1}
                clicks = []
                presets = []
                gb.device = types.SimpleNamespace(
                    detect_record=[],
                    click_record_clear=lambda: None,
                    stuck_record_clear=lambda: None,
                    stuck_record_add=lambda s: gb.device.detect_record.append(s),
                )

                def screenshot():
                    idx["i"] = min(idx["i"] + 1, len(frames) - 1)

                def cur():
                    return frames[max(0, idx["i"])]

                gb.screenshot = screenshot
                gb.appear = lambda target: target in cur()
                gb.appear_then_click = lambda target, interval=None: (clicks.append(target), True)[1] if target in cur() else False
                gb.switch_preset_team = lambda en, g, t: presets.append((en, g, t))
                gb.green_mark = lambda en, m: None
                return gb, clicks, presets

            now = {"t": 100.0}

            def tick_mono():
                now["t"] += 0.5
                return now["t"]

            # 1) Prepare -> click prepare -> prepare_dark -> 2 frames BATTLE_INFO -> settle -> 'started'
            gb, clicks, presets = _make_gb([
                {"PREP_HI"},
                {"PREP_DARK"},
                {"BATTLE_INFO"},
                {"BATTLE_INFO"},
                {"BATTLE_INFO"},
                {"BATTLE_INFO"},
            ])
            cfg = types.SimpleNamespace(lock_team_enable=False, preset_enable=True, preset_group=2, preset_team=3, green_enable=False, green_mark=None)
            with patch.object(gb_mod.time, "monotonic", side_effect=tick_mono), patch.object(gb_mod, "sleep"):
                res = gb.confirm_battle_started_for_force_quit(cfg, settle_seconds=1.0, timeout=30.0)
            self.assertEqual(res, "started")
            self.assertEqual(clicks, ["PREP_HI"])
            self.assertEqual(presets, [(True, 2, 3)])

            # 2) Locked team skips prepare straight to BATTLE_INFO -> 'started'
            gb2, clicks2, _ = _make_gb([{"BATTLE_INFO"}, {"BATTLE_INFO"}, {"BATTLE_INFO"}])
            cfg_locked = types.SimpleNamespace(lock_team_enable=True, preset_enable=False, preset_group=1, preset_team=1, green_enable=False, green_mark=None)
            with patch.object(gb_mod.time, "monotonic", side_effect=tick_mono), patch.object(gb_mod, "sleep"):
                res2 = gb2.confirm_battle_started_for_force_quit(cfg_locked, settle_seconds=0.5, timeout=30.0)
            self.assertEqual(res2, "started")
            self.assertEqual(clicks2, [])

            # 3) Victory appears during settle -> 'finished'
            gb3, _, _ = _make_gb([{"BATTLE_INFO"}, {"BATTLE_INFO"}, {"DE_WIN"}])
            with patch.object(gb_mod.time, "monotonic", side_effect=tick_mono), patch.object(gb_mod, "sleep"):
                res3 = gb3.confirm_battle_started_for_force_quit(cfg_locked, settle_seconds=2.0, timeout=30.0)
            self.assertEqual(res3, "finished")

            # 4) Never leaves prepare before timeout -> 'timeout'
            gb4, _, _ = _make_gb([{"PREP_DARK"}])
            t_fast = {"t": 100.0}

            def tick_fast():
                t_fast["t"] += 20.0
                return t_fast["t"]

            with patch.object(gb_mod.time, "monotonic", side_effect=tick_fast), patch.object(gb_mod, "sleep"):
                res4 = gb4.confirm_battle_started_for_force_quit(cfg_locked, settle_seconds=1.0, timeout=30.0)
            self.assertEqual(res4, "timeout")

    def test_demon_encounter_and_hunt_force_quit_wiring_and_digest_status(self):
        # Verify DemonEncounter & Hunt wire force_quit_handoff and digest classifies status as 'done'
        de_src = (REPO_ROOT / "tasks" / "DemonEncounter" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("confirm_battle_started_for_force_quit", de_src)
        self.assertIn("self.force_quit_handoff = True", de_src)
        self.assertIn("首领已进战大退托管", de_src)

        hunt_src = (REPO_ROOT / "tasks" / "Hunt" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("netherworld_force_quit", hunt_src)
        self.assertIn("confirm_battle_started_for_force_quit", hunt_src)
        self.assertIn("self.force_quit_handoff = True", hunt_src)
        # Kirin must NOT use force-quit
        kirin_block = hunt_src.split("def kirin(self):", 1)[1].split("def netherworld(self):", 1)[0]
        self.assertNotIn("force_quit", kirin_block)

        # Verify tracked Workbench i18n fallback contains all new force-quit keys
        i18n_js = (REPO_ROOT / "workbench" / "js" / "core" / "i18n.js").read_text(encoding="utf-8")
        for key in (
            "fast_quit_config",
            "force_quit_after_battle",
            "demon_force_quit_help",
            "netherworld_force_quit",
            "netherworld_force_quit_help",
        ):
            self.assertIn(f"{key}:", i18n_js, f"Missing workbench i18n key: {key}")

        # Verify role_board digest classifies DemonEncounter force-quit status as done
        stubs = {
            "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.config.utils": _stub_mod("module.config.utils", read_file=lambda p: {}, write_file=lambda p, d: None),
            "module.server.i18n": _stub_mod("module.server.i18n", I18n=types.SimpleNamespace(load_zh_cn=lambda: {})),
        }
        with isolated_modules(stubs):
            from module import role_board, role_profiles

            self.assertEqual(
                role_board._classify_digest_status(
                    "DemonEncounter",
                    "现世探索剩余 0/4；首领已进战大退托管（原剩余 1/1，奖励由邮箱发放）",
                ),
                "done",
            )
            sums = role_profiles.task_rule_summaries(
                {
                    "demon_encounter": {
                        "scheduler": {"enable": True},
                        "fast_quit_config": {"force_quit_after_battle": True},
                        "box_buy_config": {"box_buy_amulet": True},
                    },
                    "hunt": {
                        "scheduler": {"enable": True},
                        "hunt_time": {"kirin_time": "11:00:00", "netherworld_time": "19:00:00"},
                        "hunt_config": {"netherworld_force_quit": True},
                    },
                }
            )
            self.assertEqual(sums["DemonEncounter"], (True, "常规逢魔 · 买蓝票 · 进战大退"))
            self.assertEqual(sums["Hunt"], (True, "麒麟 11:00 · 阴界 19:00 · 阴界大退"))

    def test_unfinished_battle_popup_handles_just_now_and_in_progress_variants(self):
        stubs = {
            "cv2": _stub_mod("cv2", TM_SQDIFF_NORMED=1, inRange=lambda *a, **k: _GridImage(10, 10), countNonZero=lambda *a, **k: 0, matchTemplate=lambda *a, **k: types.SimpleNamespace(min=lambda: 1.0), imread=lambda *a, **k: None),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
        }
        for prompt_text in (
            "是否继续刚刚的战斗？",
            "检测到您有正在进行的战斗，是否继续？",
            "是否继续上次的战斗",
        ):
            words = [_Word(prompt_text, 640, 300), _Word("否", 500, 520), _Word("是", 780, 520)]
            mod_stubs = dict(stubs)
            mod_stubs["module.ocr.models"] = _stub_mod(
                "module.ocr.models",
                get_ocr_model=lambda w=words: types.SimpleNamespace(detect_and_ocr=lambda _im: w),
            )
            with isolated_modules(mod_stubs):
                ln = load_module_from_path("module.login_notices", REPO_ROOT / "module" / "login_notices.py")
                got = ln.LoginNotices()._unfinished_battle(_GridImage())
                self.assertEqual(got, ("未完成战斗（点否）", (500, 520)))

    def test_dispatcher_force_quit_handoff_stops_app_without_home_or_dirty_flag(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            db_path = rot_dir / "accounts.sqlite"
            c = sqlite3.connect(db_path)
            c.executescript(
                """
                CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE history(task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE schedule_events(id INTEGER PRIMARY KEY, at INTEGER, pid TEXT, task TEXT, phase TEXT, level TEXT, detail TEXT);
                INSERT INTO meta VALUES('emulator_login_account', 'acct_a');
                INSERT INTO meta VALUES('verified_yard_role', '{"pid":"pid1"}');
                INSERT INTO meta VALUES('emulator_needs_relaunch', '{"at":1}');
                """
            )
            c.commit()
            c.close()

            @contextmanager
            def fake_db():
                conn = sqlite3.connect(db_path)
                conn.row_factory = sqlite3.Row
                try:
                    with conn:
                        yield conn
                finally:
                    conn.close()

            events = []
            app_stops = []
            home_calls = []

            class _FakeScriptTask:
                def __init__(self, config, device):
                    self.config = config
                    self.device = device
                    self.force_quit_handoff = False
                    self.result_message = ""

                def run(self):
                    self.force_quit_handoff = True
                    self.result_message = "阴界之门已进战大退托管，奖励由邮箱发放"
                    self.config.task_delay("Hunt", success=True)

            class _FakeConfig:
                def __init__(self, pid):
                    self.pid = pid
                    self.pending_task = [types.SimpleNamespace(command="Hunt", next_run="2026-12-25 19:00:00")]
                    self.waiting_task = []
                    self.task = None
                    self._advanced = False

                def update_scheduler(self):
                    if self._advanced:
                        self.pending_task = []

                def task_delay(self, *a, **k):
                    self._advanced = True
                    _FakeConfig._shared_advanced = True

            _FakeConfig._shared_advanced = False

            def _make_cfg(pid):
                cfg = _FakeConfig(pid)
                if _FakeConfig._shared_advanced:
                    cfg.pending_task = []
                return cfg

            fake_device = types.SimpleNamespace(
                app_is_running=lambda: True,
                app_stop=lambda: app_stops.append(1),
                stuck_record_clear=lambda: None,
                click_record_clear=lambda: None,
                image=_GridImage(),
            )

            class _FakeScript:
                def __init__(self, config_name):
                    self.device = fake_device

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "script": _stub_mod(
                    "script",
                    Script=_FakeScript,
                    load_module=lambda *a, **k: types.SimpleNamespace(ScriptTask=_FakeScriptTask),
                ),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a: None),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=_make_cfg),
                "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
                "module.config.utils": _stub_mod("module.config.utils", read_file=lambda p: {}, write_file=lambda p, d: None, convert_to_underscore=lambda s: s.lower()),
                "module.role_store": _stub_mod(
                    "module.role_store",
                    D=rot_dir,
                    database=fake_db,
                    device_lock=lambda **k: _DummyLock(),
                    verified=lambda *a, **k: None,
                ),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    D=rot_dir,
                    get=lambda pid: {
                        "id": pid,
                        "account": "acct_a",
                        "zone": "Z1",
                        "name": "测试角色",
                        "manual_name": "测试角色",
                        "recognized_name": "测试角色",
                        "login": "acct_a",
                        "uid": "123456",
                        "enabled": True,
                    },
                ),
                "module.role_board": _stub_mod(
                    "module.role_board",
                    add=lambda db, pid, cmd, phase, lvl, detail: events.append((phase, lvl, detail)),
                    record=lambda *a, **k: None,
                    reason=str,
                ),
                "module.role_displacement": _stub_mod(
                    "module.role_displacement",
                    cooling=lambda: {},
                    service_pause=lambda: None,
                    prepare=lambda *a, **k: None,
                    arm=lambda *a, **k: None,
                    set_owner=lambda *a, **k: None,
                    INTERRUPTED="INTERRUPTED",
                    OFFLINE_INTERRUPTED="OFFLINE_INTERRUPTED",
                ),
                "module.role_quiet": _stub_mod(
                    "module.role_quiet",
                    active_quiet_until=lambda *a, **k: (None, None),
                    project_task_due=lambda dt, *a, **k: (dt, False, None),
                    load_windows_map=lambda: {},
                    effective_windows_by_role=lambda *a, **k: {},
                ),
                "module.role_handoff": _stub_mod(
                    "module.role_handoff",
                    HandoffUnavailable=RuntimeError,
                    prepare_switch_surface=lambda *a, **k: None,
                    return_from_known_page=lambda *a, **k: False,
                    clear_emulator_dirty=lambda db=None: db.execute("DELETE FROM meta WHERE k='emulator_needs_relaunch'") if db else None,
                    mark_emulator_dirty=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not mark dirty")),
                ),
                "module.role_vision": _stub_mod(
                    "module.role_vision",
                    AuthExpiredError=RuntimeError,
                    FrameUnavailable=RuntimeError,
                    RotationError=RuntimeError,
                    activate=lambda *a, **k: ("测试角色", "123456"),
                    frame=lambda: (home_calls.append("frame"), _GridImage())[1],
                    kind=lambda im: "other",
                    initial_page=lambda: "title",
                ),
                "tasks": _stub_mod("tasks", __path__=[]),
                "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
                "tasks.GameUi.game_ui": _stub_mod(
                    "tasks.GameUi.game_ui",
                    GameUi=lambda *a, **k: types.SimpleNamespace(goto_page=lambda *x, **y: home_calls.append("home")),
                ),
                "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object()),
                "tasks.Script": _stub_mod("tasks.Script", __path__=[]),
                "tasks.Script.config_optimization": _stub_mod("tasks.Script.config_optimization", load_module=lambda *a, **k: types.SimpleNamespace(ScriptTask=_FakeScriptTask)),
                "module.base": _stub_mod("module.base", __path__=[]),
                "module.base.utils": _stub_mod("module.base.utils", load_module=lambda *a, **k: types.SimpleNamespace(ScriptTask=_FakeScriptTask)),
            }

            with isolated_modules(stubs):
                load_module_from_path("module.exception", REPO_ROOT / "module" / "exception.py")
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")
                with patch.object(rd, "_effective_quiet_windows_for_pid", return_value=[]), \
                        patch.object(rd.time, "sleep"):
                    level, detail = rd.run_job("pid1", "Hunt", "2026-12-25 19:00:00")

            self.assertEqual(level, "信息")
            self.assertEqual(detail, "阴界之门已进战大退托管，奖励由邮箱发放")
            self.assertEqual(app_stops, [1])
            self.assertEqual(home_calls, [])
            with fake_db() as conn:
                meta = dict(conn.execute("SELECT k, v FROM meta").fetchall())
                hist = conn.execute("SELECT status FROM history WHERE task='Hunt'").fetchone()[0]
            self.assertNotIn("emulator_login_account", meta)
            self.assertEqual(meta.get("verified_yard_role"), "")
            self.assertNotIn("emulator_needs_relaunch", meta)
            self.assertEqual(hist, "阴界之门已进战大退托管，奖励由邮箱发放")


class TestDailyMailMatrixDiagnosticsAndTailSlimming(unittest.TestCase):
    def test_mail_logic_parser_live_layout_and_safety(self):
        ml = load_module_from_path(
            "tasks.KekkaiUtilize.mail_logic",
            REPO_ROOT / "tasks" / "KekkaiUtilize" / "mail_logic.py",
        )

        def _bw(text, x1, y1, x2, y2, score=0.96):
            return types.SimpleNamespace(
                ocr_text=text,
                score=score,
                box=[[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
            )

        # 1) Exact live 1280x720 mailbox OCR layout: stacked 一键 + 领取 on bottom-left
        st = ml.parse_mail_panel_state([
            _bw("邮箱", 609, 60, 671, 96, 0.77),
            _bw("系统邮件", 1199, 222, 1228, 320, 1.00),
            _bw("一键", 85, 579, 140, 611, 0.89),
            _bw("领取", 78, 601, 135, 637, 1.00),
            _bw("一键已读", 200, 611, 292, 637, 1.00),
            _bw("删除已读", 354, 611, 447, 637, 0.99),
        ])
        self.assertTrue(st.is_open)
        self.assertEqual(st.claim_point, (110, 607))
        self.assertIsNone(st.confirm_point)
        self.assertFalse(st.empty_hint)

        # 2) Never targets 一键已读 / 删除已读 when bottom-left 一键领取 is absent
        st_no_claim = ml.parse_mail_panel_state([
            _bw("邮箱", 609, 60, 671, 96, 0.90),
            _bw("系统邮件", 1199, 222, 1228, 320, 1.00),
            _bw("一键已读", 200, 611, 292, 637, 1.00),
            _bw("删除已读", 354, 611, 447, 637, 0.99),
        ])
        self.assertTrue(st_no_claim.is_open)
        self.assertIsNone(st_no_claim.claim_point)

        # 3) Confirmation popup on mail claim locates right-half 确定, refuses jade/delete/download dialogs
        st_cfm = ml.parse_mail_panel_state([
            _bw("是否一键领取所有邮件附件？", 420, 290, 860, 330),
            _bw("取消", 450, 470, 520, 510),
            _bw("确定", 760, 470, 830, 510),
        ])
        self.assertEqual(st_cfm.confirm_point, (795, 490))

        st_delete = ml.parse_mail_panel_state([
            _bw("是否删除所有已读邮件？", 420, 290, 860, 330),
            _bw("取消", 450, 470, 520, 510),
            _bw("确定", 760, 470, 830, 510),
        ])
        self.assertIsNone(st_delete.confirm_point)

        st_jade = ml.parse_mail_panel_state([
            _bw("是否消耗50勾玉领取？", 420, 290, 860, 330),
            _bw("取消", 450, 470, 520, 510),
            _bw("确定", 760, 470, 830, 510),
        ])
        self.assertIsNone(st_jade.confirm_point)

    def test_kekkai_utilize_tail_slimming_skips_redundant_page_gotos(self):
        ku_src = (REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py").read_text(encoding="utf-8")
        # 1) check_max_lv checks page_own_growth before calling goto_page
        max_lv_block = ku_src.split("def check_max_lv(", 1)[1].split("def check_guild_ap_or_assets(", 1)[0]
        self.assertIn("if not page_own_growth.recognizer.evaluate(self):", max_lv_block)
        # 2) recive_guild_ap_or_assets checks I_GUILD_REALM / I_GUILD_INFO before calling goto_page(page_guild)
        rec_block = ku_src.split("def recive_guild_ap_or_assets(", 1)[1].split("def check_utilize_add(", 1)[0]
        self.assertIn("if not (self.appear(self.I_GUILD_REALM) or self.appear(self.I_GUILD_INFO)):", rec_block)
        # 3) daily_mail_claim wired into run()
        self.assertIn("maybe_daily_mail_claim", ku_src)

    def test_diagnostics_jpeg_listing_matrix_and_health_7d_in_board_overview(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            diag_dir = rot_dir / "diagnostics"
            diag_dir.mkdir(parents=True)

            pid1 = "r" + "1" * 24
            pid2 = "r" + "2" * 24
            (cfg_dir / f"{pid1}.json").write_text(
                json.dumps({
                    "kekkai_utilize": {
                        "scheduler": {"enable": True, "next_run": "2026-12-25 18:00:00"},
                        "utilize_config": {"gift_room_daily_free": True, "daily_mail_claim": True},
                    },
                    "demon_encounter": {
                        "scheduler": {"enable": True, "next_run": "2026-12-25 17:00:00"},
                        "fast_quit_config": {"force_quit_after_battle": True},
                    },
                    "hunt": {
                        "scheduler": {"enable": False, "next_run": "2026-12-25 19:00:00"},
                        "hunt_time": {"kirin_time": "11:00:00", "netherworld_time": "19:00:00"},
                        "hunt_config": {"netherworld_force_quit": True},
                    },
                }),
                encoding="utf-8",
            )
            (cfg_dir / f"{pid2}.json").write_text(
                json.dumps({
                    "kekkai_utilize": {
                        "scheduler": {"enable": True, "next_run": "2026-12-25 20:00:00"},
                        "utilize_config": {"daily_mail_claim": False},
                    },
                }),
                encoding="utf-8",
            )

            # Create both a .jpg and an older .png for pid1-RichMan + a .png for pid1-AreaBoss
            jpg_shot = diag_dir / f"{pid1}-RichMan.jpg"
            png_shot = diag_dir / f"{pid1}-RichMan.png"
            ab_shot = diag_dir / f"{pid1}-AreaBoss.png"
            png_shot.write_bytes(b"PNGDATA")
            jpg_shot.write_bytes(b"JPGDATA12345")
            ab_shot.write_bytes(b"ABPNG")
            os.utime(png_shot, (1700000100, 1700000100))
            os.utime(jpg_shot, (1700000500, 1700000500))
            os.utime(ab_shot, (1700000300, 1700000300))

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
                # diagnostic_frame_path picks newer .jpg over older .png
                self.assertEqual(role_profiles.diagnostic_frame_path(pid1, "RichMan"), jpg_shot)
                self.assertEqual(role_profiles.diagnostic_frame_path(pid1, "AreaBoss"), ab_shot)
                listed = role_profiles.list_role_diagnostics([pid1, pid2])
                self.assertEqual([x["task"] for x in listed[pid1]], ["RichMan", "AreaBoss"])

                role_board._HEALTH_7D_CACHE.clear()
                role_board._MATRIX_ROLE_CACHE.clear()
                role_board._TASK_FLAGS_CACHE.clear()
                now_ts = int(datetime(2026, 12, 25, 14, 0, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
                with role_store.database() as db:
                    db.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS acct(id TEXT PRIMARY KEY, login TEXT, label TEXT, present INTEGER);
                        CREATE TABLE IF NOT EXISTS role(a TEXT, zone TEXT, name TEXT, uid TEXT, present INTEGER);
                        CREATE TABLE IF NOT EXISTS workspace(id TEXT PRIMARY KEY, account TEXT, zone TEXT, enabled INTEGER, running TEXT, due TEXT, problem TEXT);
                        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
                        CREATE TABLE IF NOT EXISTS history(task TEXT, due TEXT, a TEXT, zone TEXT, status TEXT, stamp TEXT);
                        CREATE TABLE IF NOT EXISTS schedule_events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, pid TEXT NOT NULL, task TEXT NOT NULL, phase TEXT NOT NULL, level TEXT NOT NULL, detail TEXT NOT NULL);
                        """
                    )
                    db.execute("INSERT INTO acct(id,login,label,present) VALUES('a1','l1','A1',1),('a2','l2','A2',1)")
                    db.execute("INSERT INTO role(a,zone,name,uid,present) VALUES('a1','Z1','甲','1',1),('a2','Z2','乙','2',1)")
                    db.execute("INSERT INTO workspace(id,account,zone,enabled,running,due,problem) VALUES(?,'a1','Z1',1,'','',''),(?,'a2','Z2',1,'','','')", (pid1, pid2))
                    db.execute("INSERT INTO meta(k,v) VALUES(?, '2026-12-25')", (f"mail_claim_done:{pid1}",))
                    db.execute("INSERT INTO history(task,due,a,zone,status,stamp) VALUES('AreaBoss','d1','a1','Z1','胜利','2026-12-25 02:00:00')")
                    db.execute("INSERT INTO history(task,due,a,zone,status,stamp) VALUES('RichMan','d2','a1','Z1','已跳过：超时','2026-12-25 03:00:00')")
                    db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'AreaBoss','准备','信息','p')", (now_ts - 500, pid1))
                    db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'AreaBoss','执行任务','信息','r')", (now_ts - 400, pid1))
                    db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?, 'AreaBoss','结束','信息','d')", (now_ts - 200, pid1))

                class _FixedDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime(2026, 12, 25, 14, 0, 0, tzinfo=tz)

                with patch.object(role_board, "datetime", _FixedDT), patch.object(role_board.time, "time", return_value=now_ts):
                    ov = role_board.overview()

                # Daily mail column in digest
                by_pid = {r["pid"]: r["items"] for r in ov["digest"]["rows"]}
                self.assertEqual(by_pid[pid1]["mail"]["state"], "done")
                self.assertEqual(by_pid[pid2]["mail"]["state"], "off")

                # Batch matrix embedded in overview
                m_rows = {r["pid"]: r["tasks"] for r in ov["matrix"]["rows"]}
                self.assertTrue(m_rows[pid1]["DemonEncounter"]["enable"])
                self.assertIn("进战大退", m_rows[pid1]["DemonEncounter"]["summary"])
                self.assertFalse(m_rows[pid1]["Hunt"]["enable"])

                # 7-day health stats embedded in overview
                h = ov["health_7d"]
                self.assertEqual(h["total_runs"], 2)
                self.assertEqual(h["ok_runs"], 1)
                self.assertEqual(h["warn_runs"], 1)
                self.assertEqual(h["success_rate"], 50.0)
                self.assertEqual(h["avg_switch_sec"], 100)
                self.assertEqual(h["diag_count"], 2)
                self.assertEqual(h["hotspots"][0]["task"], "RichMan")
                self.assertEqual([x["task"] for x in ov["diagnostics"][pid1]], ["RichMan", "AreaBoss"])

    def test_role_notify_smtp_alert_cooldown_and_attachment(self):
        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td)
            diag_dir = rot_dir / "diagnostics"
            diag_dir.mkdir(parents=True)
            pid1 = "r" + "9" * 24
            shot = diag_dir / f"{pid1}-RichMan.jpg"
            shot.write_bytes(b"\xff\xd8\xffFAKEJPG")

            notify_cfg = rot_dir / "notify.json"
            notify_cfg.write_text(
                json.dumps({
                    "enabled": True,
                    "smtp_host": "smtp.example.test",
                    "smtp_port": 465,
                    "use_ssl": True,
                    "username": "sender@example.test",
                    "password": "dummy-secret-value",
                    "recipients": ["ops@example.test"],
                    "cooldown_seconds": 1800,
                    "events": {"task_skipped": True, "auth_expired": True, "hard_stop": False},
                }),
                encoding="utf-8",
            )

            db_path = rot_dir / "accounts.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
            conn.commit()
            conn.close()

            @contextmanager
            def fake_db():
                c = sqlite3.connect(db_path)
                try:
                    with c:
                        yield c
                finally:
                    c.close()

            sent_messages = []

            class _FakeSMTP:
                def __init__(self, host, port, timeout=None):
                    self.host = host
                    self.port = port

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def login(self, user, pwd):
                    self.user = user

                def send_message(self, msg, from_addr=None, to_addrs=None):
                    sent_messages.append((msg, from_addr, to_addrs))

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=fake_db),
                "module.role_profiles": _stub_mod(
                    "module.role_profiles",
                    diagnostic_frame_path=lambda p, t: diag_dir / f"{p}-{t}.jpg",
                ),
            }
            with isolated_modules(stubs):
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")
                with patch.object(rn.smtplib, "SMTP_SSL", _FakeSMTP):
                    # 1) First alert sends & attaches JPEG screenshot
                    ok1 = rn.send_alert(
                        "task_skipped",
                        pid=pid1,
                        role_label="一区 · 测试角",
                        task="RichMan",
                        detail="页面超时",
                        next_run="12-25 18:00",
                        attach_diagnostic=True,
                        sync=True,
                        now_ts=10000.0,
                    )
                    self.assertTrue(ok1)
                    self.assertEqual(len(sent_messages), 1)
                    msg0, env_from, env_to = sent_messages[0]
                    self.assertEqual(env_from, "sender@example.test")
                    self.assertEqual(env_to, ["ops@example.test"])
                    self.assertEqual(msg0["From"], "sender@example.test")
                    self.assertTrue(msg0["Date"])
                    self.assertTrue(msg0["Message-ID"].startswith("<") and msg0["Message-ID"].endswith("@example.test>"))
                    body_text = msg0.get_body(preferencelist=("plain",)).get_content()
                    self.assertTrue(body_text.startswith("请立刻在主聊天通知我以下异常，只描述现象：\n"))
                    attachments = list(msg0.iter_attachments())
                    self.assertEqual(len(attachments), 1)
                    self.assertEqual(attachments[0].get_filename(), f"{pid1}-RichMan.jpg")

                    # 2) Same event within 1800s cooldown is suppressed
                    ok2 = rn.send_alert(
                        "task_skipped",
                        pid=pid1,
                        role_label="一区 · 测试角",
                        task="RichMan",
                        detail="页面超时",
                        sync=True,
                        now_ts=10500.0,
                    )
                    self.assertFalse(ok2)
                    self.assertEqual(len(sent_messages), 1)

                    # 3) Disabled event kind is skipped
                    ok_disabled = rn.send_alert("hard_stop", pid=pid1, sync=True, now_ts=12000.0)
                    self.assertFalse(ok_disabled)

                    # 4) After cooldown window expires, alert sends again
                    ok3 = rn.send_alert(
                        "task_skipped",
                        pid=pid1,
                        role_label="一区 · 测试角",
                        task="RichMan",
                        detail="再次超时",
                        sync=True,
                        now_ts=12000.0,
                    )
                    self.assertTrue(ok3)
                    self.assertEqual(len(sent_messages), 2)

                # 5) SMTP error is swallowed cleanly and returns False
                with patch.object(rn.smtplib, "SMTP_SSL", side_effect=OSError("network down")):
                    ok_err = rn.send_alert("auth_expired", pid=pid1, sync=True, bypass_cooldown=True)
                    self.assertFalse(ok_err)

    def test_role_notify_multi_recipient_per_role_overrides_and_safe_persistence(self):
        import stat
        import tempfile

        pid_inh = "r" + "1" * 24
        pid_app = "r" + "2" * 24
        pid_ovr = "r" + "3" * 24
        pid_mut = "r" + "4" * 24

        with tempfile.TemporaryDirectory() as td:
            rot_dir = Path(td) / "rotation"
            rot_dir.mkdir(parents=True)
            db_path = rot_dir / "accounts.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
            conn.commit()
            conn.close()

            @contextmanager
            def fake_db():
                c = sqlite3.connect(db_path)
                try:
                    with c:
                        yield c
                finally:
                    c.close()

            sent = []

            class _FakeSMTP:
                def __init__(self, host, port, timeout=None):
                    self.host = host
                    self.port = port

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def login(self, user, pwd):
                    self.user = user
                    self.pwd = pwd

                def send_message(self, msg, from_addr=None, to_addrs=None):
                    sent.append((msg, from_addr, list(to_addrs or []), self.pwd))

            stubs = {
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
                "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=fake_db),
            }
            roles_fixture = [
                {"id": pid_inh, "name": "跟随角"},
                {"id": pid_app, "name": "追加角"},
                {"id": pid_ovr, "name": "独立角"},
                {"id": pid_mut, "name": "静默角"},
            ]
            with isolated_modules(stubs):
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")

                # 1) Save full multi-recipient + per-role routing config atomically with 0600 mode
                saved = rn.save_notify_settings(
                    {
                        "enabled": True,
                        "smtp_host": "smtp.example.test",
                        "smtp_port": 465,
                        "use_ssl": True,
                        "username": "sender@example.test",
                        "password": "initial-secret-value",
                        "recipients": ["global1@example.test", "global2@example.test", "GLOBAL1@example.test"],
                        "cooldown_seconds": 1800,
                        "role_overrides": {
                            pid_app: {"mode": "append", "recipients": ["global1@example.test", "extra@example.test"]},
                            pid_ovr: {"mode": "override", "recipients": ["solo1@example.test", "solo2@example.test"]},
                            pid_mut: {"mode": "mute", "recipients": []},
                        },
                    },
                    roles=roles_fixture,
                )
                cfg_file = rot_dir / "notify.json"
                self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)
                self.assertNotIn("password", saved)
                self.assertTrue(saved["password_set"])
                self.assertEqual(saved["recipients"], ["global1@example.test", "global2@example.test"])
                self.assertEqual(saved["effective_by_role"][pid_inh], ["global1@example.test", "global2@example.test"])
                self.assertEqual(
                    saved["effective_by_role"][pid_app],
                    ["global1@example.test", "global2@example.test", "extra@example.test"],
                )
                self.assertEqual(saved["effective_by_role"][pid_ovr], ["solo1@example.test", "solo2@example.test"])
                self.assertEqual(saved["effective_by_role"][pid_mut], [])

                # 2) Saving again with blank password preserves the existing secret
                saved2 = rn.save_notify_settings(
                    {
                        "enabled": True,
                        "smtp_host": "smtp.example.test",
                        "smtp_port": 465,
                        "use_ssl": True,
                        "username": "sender@example.test",
                        "password": "",
                        "recipients": ["global1@example.test"],
                        "role_overrides": saved["role_overrides"],
                    },
                    roles=roles_fixture,
                )
                self.assertTrue(saved2["password_set"])
                self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["password"], "initial-secret-value")

                # 3) Verify actual alert routing for inherit, append, override, and mute
                with patch.object(rn.smtplib, "SMTP_SSL", _FakeSMTP):
                    self.assertTrue(rn.send_alert("displaced", pid=pid_inh, sync=True, now_ts=1000.0))
                    self.assertTrue(rn.send_alert("displaced", pid=pid_app, sync=True, now_ts=1000.0))
                    self.assertTrue(rn.send_alert("displaced", pid=pid_ovr, sync=True, now_ts=1000.0))
                    self.assertFalse(rn.send_alert("displaced", pid=pid_mut, sync=True, now_ts=1000.0))

                    self.assertEqual(len(sent), 3)
                    self.assertEqual(sent[0][2], ["global1@example.test"])
                    self.assertEqual(sent[1][2], ["global1@example.test", "extra@example.test"])
                    self.assertEqual(sent[2][2], ["solo1@example.test", "solo2@example.test"])
                    self.assertEqual(sent[2][0]["To"], "solo1@example.test, solo2@example.test")
                    self.assertEqual(sent[2][3], "initial-secret-value")

                    # 4) Synchronous test alert works per role and rejects muted role cleanly
                    res_ovr = rn.send_test_alert(pid=pid_ovr, role_label="一区 · 独立角")
                    self.assertEqual(res_ovr["recipients"], ["solo1@example.test", "solo2@example.test"])
                    with self.assertRaises(ValueError):
                        rn.send_test_alert(pid=pid_mut, role_label="一区 · 静默角")

                # 5) Validation rejects malformed emails, CRLF injection, and empty override
                with self.assertRaises(ValueError):
                    rn.save_notify_settings({"enabled": False, "recipients": ["bad-email"]})
                with self.assertRaises(ValueError):
                    rn.save_notify_settings({"enabled": False, "smtp_host": "smtp.example.test\r\nX-Inject: 1"})
                with self.assertRaises(ValueError):
                    rn.save_notify_settings(
                        {"enabled": False, "role_overrides": {pid_ovr: {"mode": "override", "recipients": []}}}
                    )

    def test_overnight_fixes_mail_kekkai_charisma_activation_and_role_display_sql(self):
        # 1) Mail OCR accepts tilted paper-doll '二键'/'领取' variants and exposes has_mail_items
        ml = load_module_from_path("tasks.KekkaiUtilize.mail_logic", REPO_ROOT / "tasks" / "KekkaiUtilize" / "mail_logic.py")
        words = [
            types.SimpleNamespace(ocr_text="邮箱", score=0.95, box=[[610, 60], [670, 60], [670, 95], [610, 95]]),
            types.SimpleNamespace(ocr_text="系统邮件", score=0.98, box=[[1190, 240], [1240, 240], [1240, 300], [1190, 300]]),
            types.SimpleNamespace(ocr_text="地域鬼王奖励", score=0.92, box=[[220, 170], [420, 170], [420, 200], [220, 200]]),
            types.SimpleNamespace(ocr_text="2026-12-26", score=0.95, box=[[220, 220], [380, 220], [380, 250], [220, 250]]),
            types.SimpleNamespace(ocr_text="二键", score=0.60, box=[[90, 580], [135, 580], [135, 610], [90, 610]]),
            types.SimpleNamespace(ocr_text="一键已读", score=0.99, box=[[210, 605], [290, 605], [290, 640], [210, 640]]),
        ]
        st = ml.parse_mail_panel_state(words)
        self.assertTrue(st.is_open)
        self.assertTrue(st.has_mail_items)
        self.assertEqual(st.claim_point, (112, 595))

        # 2) KekkaiUtilize template pruning & same-row deduplication
        kr = load_module_from_path("tasks.KekkaiUtilize.rules", REPO_ROOT / "tasks" / "KekkaiUtilize" / "rules.py")
        self.assertTrue(kr.should_inspect_card_template("UTILIZE_U_TAIKO_6", rule="taiko_first", selected_card=True, best_card_type="太鼓"))
        self.assertFalse(kr.should_inspect_card_template("UTILIZE_U_FISH_6", rule="taiko_first", selected_card=True, best_card_type="太鼓"))
        self.assertFalse(kr.should_inspect_card_template("UTILIZE_U_FISH_5", rule="taiko_first", selected_card=False, ap_max=151, jade_max=59))
        self.assertTrue(kr.should_inspect_card_template("UTILIZE_U_TAIKO_6", rule="taiko_first", selected_card=False, ap_max=151, jade_max=59))
        self.assertFalse(kr.should_inspect_card_template("UTILIZE_U_FISH_6", rule="kaiko", selected_card=False))
        deduped = kr.dedupe_card_rows([
            ("UTILIZE_U_FISH_6", 0.91, (540, 240, 60, 40)),
            ("UTILIZE_U_FISH_5", 0.85, (540, 246, 60, 40)),
            ("UTILIZE_U_TAIKO_5", 0.88, (540, 350, 60, 40)),
        ])
        self.assertEqual(len(deduped), 2)
        self.assertEqual([x[0] for x in deduped], ["UTILIZE_U_FISH_6", "UTILIZE_U_TAIKO_5"])

        # 3) Charisma OCR entry finder & page false-positive guard on 式神录
        cl = load_module_from_path("tasks.RichMan.mall.charisma_logic", REPO_ROOT / "tasks" / "RichMan" / "mall" / "charisma_logic.py")
        self.assertFalse(cl.is_lineup_helper_page(["式神录", "觉醒", "御魂", "阵容助手"]))
        self.assertTrue(cl.is_lineup_helper_page(["阵容助手", "推荐阵容", "社区"]))
        shiki_words = [
            types.SimpleNamespace(ocr_text="阵容助手", score=0.88, box=[[310, 12], [390, 12], [390, 48], [310, 48]]),
            types.SimpleNamespace(ocr_text="觉醒", score=0.95, box=[[1000, 300], [1060, 300], [1060, 340], [1000, 340]]),
        ]
        self.assertEqual(cl.find_lineup_helper_entry(shiki_words), (350, 30))

        # 4) KekkaiActivation parse_hourly_rate safely fixes '/' -> '7'/'1' OCR misreads without guessing invalid text
        with isolated_modules({
            "tasks.KekkaiUtilize.utils": _stub_mod("tasks.KekkaiUtilize.utils", CardClass=types.SimpleNamespace(
                TAIKO6="t6", TAIKO5="t5", TAIKO4="t4", TAIKO3="t3",
                FISH6="f6", FISH5="f5", FISH4="f4", FISH3="f3",
                MOON6="m6", MOON5="m5", MOON4="m4", MOON3="m3", MOON2="m2", MOON1="m1",
            )),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=object),
        }):
            ka_u = load_module_from_path("tasks.KekkaiActivation.utils", REPO_ROOT / "tasks" / "KekkaiActivation" / "utils.py")
            self.assertEqual(ka_u.parse_hourly_rate("勾玉+7/h", "勾玉"), 7)
            self.assertEqual(ka_u.parse_hourly_rate("勾玉+77h", "勾玉"), 7)
            self.assertEqual(ka_u.parse_hourly_rate("勾玉+81h", "勾玉"), 8)
            self.assertEqual(ka_u.parse_hourly_rate("体力+187h", "体力"), 18)
            self.assertIsNone(ka_u.parse_hourly_rate("勾玉+7h", "勾玉"))
            self.assertIsNone(ka_u.parse_hourly_rate("勾玉+127h", "勾玉"))

        # 5) P0 regression guard: _role_display_label works on the real workspace/role/role_preferences schema
        conn = sqlite3.connect(":memory:")
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("CREATE TABLE workspace (id TEXT PRIMARY KEY, account TEXT, zone TEXT, enabled INT, problem TEXT, running TEXT, due TEXT)")
            conn.execute("CREATE TABLE role (a TEXT, zone TEXT, name TEXT)")
            conn.execute("CREATE TABLE role_preferences (a TEXT, zone TEXT, manual_name TEXT)")
            pid = "r" + "a" * 24
            conn.execute("INSERT INTO workspace VALUES (?, 'acc1', '一区', 1, '', '', '')", (pid,))
            conn.execute("INSERT INTO role VALUES ('acc1', '一区', '识别名')")
            conn.execute("INSERT INTO role_preferences VALUES ('acc1', '一区', '手动名')")
            with isolated_modules({
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=object),
                "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
                "module.config.utils": _stub_mod(
                    "module.config.utils",
                    read_file=lambda p: {},
                    write_file=lambda p, d: None,
                    convert_to_underscore=lambda s: s.lower(),
                ),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a: None),
                "module.role_store": _stub_mod("module.role_store", D=Path("/tmp"), database=lambda: None, device_lock=lambda **k: _DummyLock(), Issue=RuntimeError),
                "module.role_profiles": _stub_mod("module.role_profiles", D=Path("/tmp")),
                "module.role_board": _stub_mod("module.role_board"),
            }):
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")
                self.assertEqual(rd._role_display_label(conn, pid), "一区 · 手动名")
                conn.execute("DELETE FROM role_preferences")
                self.assertEqual(rd._role_display_label(conn, pid), "一区 · 识别名")
                self.assertEqual(rd._role_display_label(conn, "r" + "f" * 24), "rfffff")
        finally:
            conn.close()

    def test_adb_reconnect_hunt_hardening_and_same_role_stickiness(self):
        import subprocess
        import tempfile

        # A) ADB auto-reconnect recovers once on CalledProcessError
        with isolated_modules({
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy"),
            "module.ocr": _stub_mod("module.ocr", __path__=[]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "module.ocr.vision_ocr": _stub_mod("module.ocr.vision_ocr", box_bounds=lambda *a: None, clamp_roi=lambda *a: None),
            "module.role_vision_parser": _stub_mod(
                "module.role_vision_parser",
                detect_auth_prompt_tokens=lambda *a: None,
                parse_profile_identity_tokens=lambda *a: None,
                parse_title_fallback=lambda *a: None,
            ),
        }):
            rv = load_module_from_path("module.role_vision", REPO_ROOT / "module" / "role_vision.py")
            calls = []

            def fake_check_output(cmd, **kw):
                calls.append(list(cmd))
                if len(calls) == 1:
                    raise subprocess.CalledProcessError(1, cmd)
                return b"ok"

            run_calls = []

            def fake_run(cmd, **kw):
                run_calls.append(list(cmd))
                return types.SimpleNamespace(returncode=0, stdout="connected to 127.0.0.1:15555\n")

            with patch.object(rv, "get_android_serial", return_value="127.0.0.1:15555"), \
                 patch.object(rv.subprocess, "check_output", side_effect=fake_check_output), \
                 patch.object(rv.subprocess, "run", side_effect=fake_run):
                self.assertEqual(rv.adb("shell", "echo", "hi"), b"ok")
            self.assertEqual(len(calls), 2)
            self.assertEqual(run_calls, [["adb", "connect", "127.0.0.1:15555"]])

        # B + C) Hunt defer/digest/priority + exact same-role stickiness + log/error pruning + file-backed health cache id
        pid_a = "r" + "a" * 24
        pid_b = "r" + "b" * 24
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td) / "log"
            err_sub = log_dir / "error" / "2020-01-01"
            err_sub.mkdir(parents=True)
            old_err = err_sub / "crash.txt"
            old_err.write_text("old", encoding="utf-8")
            old_ts = 1577836800.0
            os.utime(old_err, (old_ts, old_ts))

            db_file = Path(td) / "test.sqlite"
            c1 = sqlite3.connect(db_file)
            c2 = sqlite3.connect(db_file)
            try:
                with isolated_modules({
                    "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                    "module.config": _stub_mod("module.config", __path__=[]),
                    "module.config.config": _stub_mod("module.config.config", Config=object),
                    "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
                    "module.config.utils": _stub_mod(
                        "module.config.utils",
                        read_file=lambda p: {},
                        write_file=lambda p, d: None,
                        convert_to_underscore=lambda s: s.lower(),
                    ),
                    "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a: None),
                    "module.role_store": _stub_mod("module.role_store", D=Path(td), database=lambda: None, device_lock=lambda **k: _DummyLock(), Issue=RuntimeError),
                    "module.role_profiles": _stub_mod("module.role_profiles", D=Path(td), CONFIG=Path(td)),
                }):
                    rb = load_module_from_path("module.role_board", REPO_ROOT / "module" / "role_board.py")
                    self.assertIn("hunt", [col["key"] for col in rb.DIGEST_COLUMNS])
                    self.assertEqual(rb._health_db_cache_id(c1), rb._health_db_cache_id(c2))
                    self.assertIn("test.sqlite", rb._health_db_cache_id(c1))

                    rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")
                    self.assertEqual(rd.SOFT_DEFER_MINUTES.get("Hunt"), 20)
                    self.assertIn("Hunt", rd._NARROW_WINDOW_TASKS)

                    # Lookahead with exact last_pid waits ONLY for pid_a, NOT same-account other zone pid_b
                    now_ep = 1_800_000_000.0
                    plan = {"waiting": [{"pid": pid_b, "task": "Delegation", "due": now_ep + 30}]}
                    self.assertEqual(
                        rd.same_role_lookahead_wait_seconds(
                            now_ep, plan, "acc1", None,
                            account_by_pid={pid_a: "acc1", pid_b: "acc1"},
                            last_pid=pid_a,
                        ),
                        0.0,
                    )
                    plan_a = {"waiting": [{"pid": pid_a, "task": "Delegation", "due": now_ep + 30}]}
                    self.assertEqual(
                        rd.same_role_lookahead_wait_seconds(
                            now_ep, plan_a, "acc1", None,
                            account_by_pid={pid_a: "acc1", pid_b: "acc1"},
                            last_pid=pid_a,
                        ),
                        30.0,
                    )
                    # Hunt choice bypasses lookahead wait just like DemonEncounter
                    hunt_choice = (datetime(2026, 12, 25, 17, 0, 0), 5, "acc2", "二区", pid_b, "Hunt")
                    self.assertEqual(
                        rd.same_role_lookahead_wait_seconds(
                            now_ep, plan_a, "acc1", hunt_choice,
                            account_by_pid={pid_a: "acc1", pid_b: "acc2"},
                            last_pid=pid_a,
                        ),
                        0.0,
                    )

                    pruned = rd.prune_old_logs(log_dir=log_dir, keep_days=30)
                    self.assertEqual(pruned["logs"], 1)
                    self.assertFalse(old_err.exists())
                    self.assertFalse(err_sub.exists())
            finally:
                c1.close()
                c2.close()

    def test_demon_encounter_two_boss_15min_defer_resume_and_lantern_boss(self):
        """DemonEncounter 2/2 force-quit schedules +15m follow-up, resumes cleanly, prevents loops, and handles lantern boss force-quit."""
        class _TaskEnd(Exception):
            pass

        class _GameStuckError(Exception):
            pass

        class _FakeTimer:
            def __init__(self, *a, **k):
                pass
            def start(self):
                return self
            def reached(self):
                return False

        class _GameUi:
            pass

        class _GeneralBattle:
            pass

        class _DemonAssets:
            pass

        class _SwitchSoul:
            pass

        stubs = {
            "cached_property": _stub_mod("cached_property", cached_property=property),
            "module": _stub_mod("module", __path__=[]),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod("module.exception", GameStuckError=_GameStuckError, TaskEnd=_TaskEnd),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=_FakeTimer),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=_SwitchSoul),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=_GeneralBattle),
            "tasks.Component.GeneralBattle.config_general_battle": _stub_mod("tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object),
            "tasks.DemonEncounter": _stub_mod("tasks.DemonEncounter", __path__=[]),
            "tasks.DemonEncounter.config": _stub_mod("tasks.DemonEncounter.config", BossType=object, DemonEncounter=object, convert_to_general_battle_config=lambda *a, **k: None),
            "tasks.DemonEncounter.assets": _stub_mod("tasks.DemonEncounter.assets", DemonEncounterAssets=_DemonAssets),
            "tasks.DemonEncounter.data": _stub_mod("tasks.DemonEncounter.data", __path__=[]),
            "tasks.DemonEncounter.data.answer": _stub_mod("tasks.DemonEncounter.data.answer", Answer=object),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=_GameUi),
            "tasks.GameUi.courtyard_hud": _stub_mod("tasks.GameUi.courtyard_hud", town_landmarks=lambda *a, **k: []),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_town=object(), page_demon_encounter_realworld=object(), page_shikigami_records=object()),
        }
        with isolated_modules(stubs, clear_prefixes=("module", "tasks")):
            de = load_module_from_path("de_two_boss_test", REPO_ROOT / "tasks" / "DemonEncounter" / "script_task.py")

            class _FakeDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return cls(2026, 12, 26, 17, 10, 0)

            de.datetime = _FakeDatetime

            # 1) First run: 2/2 remaining + force_quit => schedules +15m follow-up
            t1 = de.ScriptTask()
            t1.lantern_warnings = []
            scheduled = []
            t1.set_next_run = lambda **kw: scheduled.append(kw)
            with self.assertRaises(_TaskEnd):
                t1._finish_force_quit_boss((2, 2))
            self.assertIn("原剩余 2/2", t1.result_message)
            self.assertIn(de.ScriptTask.remaining_boss_marker, t1.result_message)
            self.assertEqual(len(scheduled), 1)
            self.assertEqual(scheduled[0]["target"], _FakeDatetime(2026, 12, 26, 17, 25, 0))
            self.assertIs(scheduled[0]["server"], False)

            # 2) Resume parsing on Run 2: skips lanterns and allows current=1 != total=2
            t2 = de.ScriptTask()
            t2.resume_unstarted_boss(t1.result_message)
            self.assertTrue(t2.resume_remaining_boss)
            self.assertEqual(t2.previous_boss_remaining, 2)
            self.assertEqual(t2.saved_lantern_warnings, [])

            # Run 2 finishes 1/2 => normal finish_daily until tomorrow
            scheduled2 = []
            t2.lantern_warnings = []
            t2.set_next_run = lambda **kw: scheduled2.append(kw)
            with self.assertRaises(_TaskEnd):
                t2._finish_force_quit_boss((1, 2))
            self.assertNotIn(de.ScriptTask.remaining_boss_marker, t2.result_message)
            self.assertTrue(scheduled2[0].get("success"))

            # 3) Loop guard: if Run 2 STILL sees 2/2 (not < previous=2), do NOT reschedule +15m forever
            t3 = de.ScriptTask()
            t3.resume_unstarted_boss(t1.result_message)
            t3.lantern_warnings = []
            scheduled3 = []
            t3.set_next_run = lambda **kw: scheduled3.append(kw)
            with self.assertRaises(_TaskEnd):
                t3._finish_force_quit_boss((2, 2))
            self.assertNotIn(de.ScriptTask.remaining_boss_marker, t3.result_message)
            self.assertTrue(scheduled3[0].get("success"))

            # 4) Lantern boss is deferred until non-boss lanterns finish, and propagates 'force_quit'
            t4 = de.ScriptTask()
            t4.explore_world = lambda: None
            t4.screenshot = lambda: None
            t4.I_DE_AWARD = object()
            t4.appear = lambda btn: btn is t4.I_DE_AWARD
            t4.wait_until_appear = lambda *a, **k: True
            t4.C_DE_1, t4.C_DE_2, t4.C_DE_3, t4.C_DE_4 = "L1", "L2", "L3", "L4"
            t4.check_lantern = lambda idx: {
                1: de.LanternClass.BOSS,
                2: de.LanternClass.BOX,
                3: de.LanternClass.MAIL,
                4: de.LanternClass.EMPTY,
            }[idx]
            order = []
            t4._box = lambda click: order.append(("box", click))
            t4._mail = lambda click: order.append(("mail", click))
            t4.read_boss_count = lambda: (2, 2)
            t4._boss = lambda click: (order.append(("boss", click)) or "force_quit")
            de.time.sleep = lambda *a, **k: None
            outcome = t4.execute_lantern()
            self.assertEqual(outcome, "force_quit")
            self.assertEqual(order, [("box", "L2"), ("mail", "L3"), ("boss", "L1")])
            self.assertEqual(t4._lantern_boss_before, (2, 2))

    def test_card_depleted_notify_event_and_dispatcher_hooks(self):
        """Verify card_depleted alert event in role_notify and KekkaiActivation / dispatcher wiring."""
        with tempfile.TemporaryDirectory() as td:
            with isolated_modules({
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module.role_store": _stub_mod("module.role_store", D=Path(td), database=lambda: None),
            }):
                rn = load_module_from_path("module.role_notify", REPO_ROOT / "module" / "role_notify.py")
                self.assertIn("card_depleted", rn.ALERT_EVENT_KEYS)
                self.assertIn("card_depleted", rn.EVENT_TITLES)
                # Missing key in legacy notify.json defaults to enabled
                self.assertTrue(rn.normalize_events({}).get("card_depleted"))
                msg = rn.build_alert_message(
                    {
                        "username": "bot@example.test",
                        "recipients": ["owner@example.test"],
                        "body_prefix": "请立刻在主聊天通知我以下异常，只描述现象：",
                    },
                    event_kind="card_depleted",
                    role_label="测试区 · 测试角色",
                    task="KekkaiActivation",
                    detail="未找到符合条件的太鼓（仅5星），本轮未激活结界卡，24 小时后重查",
                    next_run="12-27 13:05",
                )
                self.assertIn("结界卡耗尽", msg["Subject"])
                self.assertIn("结界挂卡", msg["Subject"])
                self.assertNotIn("KekkaiActivation", msg["Subject"])

        ka_src = (REPO_ROOT / "tasks" / "KekkaiActivation" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("self.card_depleted_alert = True", ka_src)
        self.assertIn("self.card_activated_ok = True", ka_src)
        rd_src = (REPO_ROOT / "module" / "role_dispatcher.py").read_text(encoding="utf-8")
        self.assertIn("'card_depleted'", rd_src)
        self.assertIn("kind='card_depleted'", rd_src)
        # Ensure empty card frame is captured BEFORE home() navigates away from the card page
        self.assertLess(rd_src.index("if card_depleted:"), rd_src.index("if force_quit_handoff:"))

    def test_handoff_stall_counter_and_alert_threshold(self):
        """Consecutive handoff waits (>=5, non-update) count across prep/switch/handoff phases and stop on recovery."""
        with tempfile.TemporaryDirectory() as td:
            db = sqlite3.connect(":memory:")
            db.execute("CREATE TABLE schedule_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, pid TEXT, task TEXT, phase TEXT, level TEXT, detail TEXT)")
            now_ts = int(time.time())
            # Older completed run should stop the streak
            db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                       (now_ts - 900, "r" + "1" * 24, "Nian", "结束", "信息", "完成"))
            for i in range(5):
                t = now_ts - 600 + i * 120
                db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                           (t, "r" + "1" * 24, "KekkaiUtilize", "准备", "信息", "已领取任务"))
                db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                           (t + 2, "r" + "1" * 24, "KekkaiUtilize", "切号", "信息", "检查登录状态"))
                db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                           (t + 60, "r" + "1" * 24, "KekkaiUtilize", "交接", "提醒", "退出上一游戏页面未完成"))
                db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                           (t + 68, "r" + "1" * 24, "KekkaiUtilize", "等待模拟器", "提醒", "模拟器交接等待：上一游戏画面未恢复"))
            db.commit()
            with isolated_modules({
                "filelock": _stub_mod("filelock", FileLock=_DummyLock, Timeout=TimeoutError),
                "module.config": _stub_mod("module.config", __path__=[]),
                "module.config.config": _stub_mod("module.config.config", Config=object),
                "module.config.anti_ban": _stub_mod("module.config.anti_ban", AntiBanGuard=object),
                "module.config.utils": _stub_mod(
                    "module.config.utils",
                    read_file=lambda p: {},
                    write_file=lambda p, d: None,
                    convert_to_underscore=lambda s: s.lower(),
                ),
                "module.logger": _stub_mod("module.logger", logger=_logger_stub(), set_file_logger=lambda *a: None),
                "module.role_store": _stub_mod("module.role_store", D=Path(td), database=lambda: None, device_lock=lambda **k: _DummyLock(), Issue=RuntimeError),
                "module.role_profiles": _stub_mod("module.role_profiles", D=Path(td), CONFIG=Path(td)),
            }):
                rd = load_module_from_path("module.role_dispatcher", REPO_ROOT / "module" / "role_dispatcher.py")
                self.assertEqual(rd._count_consecutive_handoff_stalls(db), 5)
                # Resource-updating waits are ignored
                db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                           (now_ts, "r" + "1" * 24, "KekkaiUtilize", "等待模拟器", "提醒", "模拟器交接等待：游戏正在更新资源"))
                db.commit()
                self.assertEqual(rd._count_consecutive_handoff_stalls(db), 5)
                # Recovery event resets streak to 0
                db.execute("INSERT INTO schedule_events(at,pid,task,phase,level,detail) VALUES(?,?,?,?,?,?)",
                           (now_ts + 10, "r" + "1" * 24, "KekkaiUtilize", "执行任务", "信息", "身份已核对，开始执行"))
                db.commit()
                self.assertEqual(rd._count_consecutive_handoff_stalls(db), 0)

                # Fixed-window precheck: DemonEncounter & Hunt defer cleanly without switching accounts
                cfg_stub = types.SimpleNamespace(
                    model=types.SimpleNamespace(
                        hunt=types.SimpleNamespace(
                            hunt_time=types.SimpleNamespace(kirin_time="11:00:00", netherworld_time="17:00:00")
                        )
                    )
                )
                # Sunday 10:40 -> DemonEncounter deferred to today 17:00, Hunt (Netherworld) deferred to today 17:00
                sun_am = datetime(2026, 12, 27, 10, 40, 0)
                de_res = rd._precheck_fixed_window_target("DemonEncounter", cfg_stub, sun_am)
                self.assertIsNotNone(de_res)
                self.assertEqual(de_res[0], datetime(2026, 12, 27, 17, 0, 0))
                hunt_sun = rd._precheck_fixed_window_target("Hunt", cfg_stub, sun_am)
                self.assertIsNotNone(hunt_sun)
                self.assertEqual(hunt_sun[0], datetime(2026, 12, 27, 17, 0, 0))
                # Inside window (Sunday 17:05) -> None (run normally)
                sun_pm = datetime(2026, 12, 27, 17, 5, 0)
                self.assertIsNone(rd._precheck_fixed_window_target("DemonEncounter", cfg_stub, sun_pm))
                self.assertIsNone(rd._precheck_fixed_window_target("Hunt", cfg_stub, sun_pm))
                # Monday 05:30 -> Kirin deferred to today 11:00; Monday 10:00 -> None (inside Kirin 06:00-23:00)
                mon_early = datetime(2026, 12, 28, 5, 30, 0)
                hunt_mon = rd._precheck_fixed_window_target("Hunt", cfg_stub, mon_early)
                self.assertIsNotNone(hunt_mon)
                self.assertEqual(hunt_mon[0], datetime(2026, 12, 28, 11, 0, 0))
                self.assertIsNone(rd._precheck_fixed_window_target("Hunt", cfg_stub, datetime(2026, 12, 28, 10, 0, 0)))
                # Sunday 23:30 -> Monday Kirin 11:00; DemonEncounter -> Monday 17:00
                sun_late = datetime(2026, 12, 27, 23, 30, 0)
                self.assertEqual(rd._precheck_fixed_window_target("Hunt", cfg_stub, sun_late)[0], datetime(2026, 12, 28, 11, 0, 0))
                self.assertEqual(rd._precheck_fixed_window_target("DemonEncounter", cfg_stub, sun_late)[0], datetime(2026, 12, 28, 17, 0, 0))
                # Non-fixed-window tasks are unaffected
                self.assertIsNone(rd._precheck_fixed_window_target("KekkaiUtilize", cfg_stub, sun_am))
            db.close()

        de_src = (REPO_ROOT / "tasks" / "DemonEncounter" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("datetime(now.year, now.month, now.day, 17, 0, 0)", de_src)
        self.assertNotIn("17, 30, 0", de_src)
        ku_src = (REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("close_deadline = time.monotonic() + 25.0", ku_src)
        self.assertIn("self.goto_page(page_main, timeout=20)", ku_src)

    def test_wanhua_settle_wait_kirin_priority_gift_grace_and_evozone_layer(self):
        # 1) Wanhua modal settle wait >= 3.5s & diagnostic snippet logged when stuck
        warnings = []
        ku_stubs = {
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy", ascontiguousarray=lambda x: x),
            "cached_property": _stub_mod("cached_property", cached_property=functools.cached_property),
            "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.timer": _stub_mod("module.base.timer", Timer=object),
            "module.base.utils": _stub_mod("module.base.utils", point2str=lambda *a: ""),
            "module.logger": _stub_mod(
                "module.logger",
                logger=types.SimpleNamespace(
                    info=lambda *a, **k: None,
                    warning=lambda msg, *a, **k: warnings.append(str(msg)),
                    error=lambda *a, **k: None,
                    debug=lambda *a, **k: None,
                    hr=lambda *a, **k: None,
                ),
            ),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name="R", coord=lambda: (0, 0))),
            "module.atom.image_grid": _stub_mod("module.atom.image_grid", ImageGrid=object),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=lambda *a, **k: types.SimpleNamespace(name="O")),
            "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
            "module.ocr.models": _stub_mod("module.ocr.models", get_ocr_model=lambda: None),
            "module.ocr.vision_ocr": _stub_mod("module.ocr.vision_ocr", box_bounds=lambda b: None, prepare_bgr_crop=lambda *a, **k: None),
            "tasks": _stub_mod("tasks", __path__=[str(REPO_ROOT / "tasks")]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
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
        with isolated_modules(ku_stubs):
            load_module_from_path("module.exception", REPO_ROOT / "module" / "exception.py")
            ku = load_module_from_path("tasks.KekkaiUtilize.script_task", REPO_ROOT / "tasks" / "KekkaiUtilize" / "script_task.py")
            task = ku.ScriptTask.__new__(ku.ScriptTask)
            sleeps = []
            task.device = types.SimpleNamespace(image=_GridImage(), click=lambda **k: None)
            task.screenshot = lambda: None
            task._last_wanhua_ocr_snippet = "获得万华牌取消确定"
            hits = [("wanhua_modal", (526, 438)), ("wanhua", (1186, 62)), None]
            task._detect_expansion_or_wanhua = lambda: hits.pop(0) if hits else None
            with patch.object(ku.time, "sleep", side_effect=lambda s: sleeps.append(s)):
                self.assertTrue(task._dismiss_expansion_download_prompt())
            self.assertEqual(sleeps, [3.5, 3.5])

            # When still stuck after escalation, warning includes kind and OCR snippet
            task._detect_expansion_or_wanhua = lambda: ("wanhua_modal", (526, 438))
            with patch.object(ku.time, "sleep"):
                self.assertTrue(task._dismiss_expansion_download_prompt())
            self.assertTrue(any("wanhua_modal" in w and "获得万华牌" in w for w in warnings), warnings)

        # 2) page_hunt & page_hunt_kirin have priority=65 (> page_guild default 50) & recognize post-win screens
        dp_src = (REPO_ROOT / "tasks" / "GameUi" / "default_pages.py").read_text(encoding="utf-8")
        self.assertIn('page_hunt = Page(any_of(GameUiAssets.I_CHECK_HUNT, HuntAssets.I_NW_DONE), category="global", priority=65)', dp_src)
        self.assertIn('any_of(GameUiAssets.I_CHECK_HUNT_KIRIN, HuntAssets.I_KIRIN_END, HuntAssets.I_KIRIN_GATHER)', dp_src)
        pdef_stubs = {
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.common": _stub_mod(
                "tasks.GameUi.common",
                ActionLike=object,
                RecognizerLike=object,
                infer_category=lambda: "global",
                infer_page_key_and_name=lambda: ("k", "n"),
            ),
            "tasks.GameUi.matcher": _stub_mod("tasks.GameUi.matcher", Matcher=object, ensure_matcher=lambda r: r),
            "tasks.GameUi.registry": _stub_mod("tasks.GameUi.registry", PageRegistry=types.SimpleNamespace(register=lambda p: None)),
        }
        with isolated_modules(pdef_stubs):
            pdef = load_module_from_path("tasks.GameUi.page_definition", REPO_ROOT / "tasks" / "GameUi" / "page_definition.py")
            p_guild = pdef.Page("g", key="page_guild", name="page_guild", register=False)
            p_kirin = pdef.Page("k", key="page_hunt_kirin", name="page_hunt_kirin", priority=65, register=False)
            p_hunt = pdef.Page("h", key="page_hunt", name="page_hunt", priority=65, register=False)
            ordered = pdef.sort_pages_by_priority([(0, p_guild), (1, p_hunt), (2, p_kirin)])
            self.assertEqual([p.key for p in ordered], ["page_hunt", "page_hunt_kirin", "page_guild"])
        hunt_src = (REPO_ROOT / "tasks" / "Hunt" / "script_task.py").read_text(encoding="utf-8")
        self.assertIn("if not getattr(self, 'force_quit_handoff', False):", hunt_src)
        self.assertIn("sleep(2.5)", hunt_src)

        # 3) Gift room leave sets 4.0s monotonic grace period preventing 0.5s double-back
        dt_stubs = {
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.DailyTrifles": _stub_mod("tasks.DailyTrifles", __path__=[]),
            "tasks.DailyTrifles.assets": _stub_mod(
                "tasks.DailyTrifles.assets",
                DailyTriflesAssets=types.SimpleNamespace(I_GIFT_RECOMMEND="GIFT_REC", I_ROOM_GIFT="ROOM_GIFT"),
            ),
            "tasks.GlobalGame": _stub_mod("tasks.GlobalGame", __path__=[]),
            "tasks.GlobalGame.assets": _stub_mod(
                "tasks.GlobalGame.assets",
                GlobalGameAssets=types.SimpleNamespace(I_UI_BACK_YELLOW="BACK_Y"),
            ),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.page": _stub_mod(
                "tasks.GameUi.page",
                Page=type("FakePage", (), {"__init__": lambda self, r: None, "connect": lambda self, *a, **k: None}),
                page_mall=types.SimpleNamespace(connect=lambda *a, **k: None),
            ),
        }
        with isolated_modules(dt_stubs):
            dt_page = load_module_from_path("tasks.DailyTrifles.page", REPO_ROOT / "tasks" / "DailyTrifles" / "page.py")
            clock = {"now": 100.0}
            clicks = []
            fake_task = types.SimpleNamespace(
                appear=lambda target: target == "GIFT_REC",
                appear_then_click=lambda target, interval=None: (clicks.append((clock["now"], target, interval)), True)[1],
            )
            with patch.object(dt_page.time, "monotonic", side_effect=lambda: clock["now"]):
                # Primary leave click at t=100.0 sets retry_at = 104.0
                self.assertTrue(dt_page._leave_gift_room(fake_task))
                # 0.5s & 3.9s later: still in grace period -> MUST NOT click again
                clock["now"] = 100.5
                self.assertFalse(dt_page._retry_leave_gift_room(fake_task))
                clock["now"] = 103.9
                self.assertFalse(dt_page._retry_leave_gift_room(fake_task))
                self.assertEqual(len(clicks), 1)
                # 4.1s later: grace elapsed -> retry fires once with interval=0.8 and pushes next grace to 108.1
                clock["now"] = 104.1
                self.assertTrue(dt_page._retry_leave_gift_room(fake_task))
                self.assertEqual(clicks[-1], (104.1, "BACK_Y", 0.8))
                clock["now"] = 105.0
                self.assertFalse(dt_page._retry_leave_gift_room(fake_task))
                self.assertEqual(len(clicks), 2)
                # Cold retry call without prior _leave_gift_room arms grace first instead of firing immediately
                cold_task = types.SimpleNamespace(
                    appear=lambda target: True,
                    appear_then_click=lambda target, interval=None: (clicks.append(("cold", target)), True)[1],
                )
                clock["now"] = 200.0
                self.assertFalse(dt_page._retry_leave_gift_room(cold_task))
                self.assertEqual(len(clicks), 2)

        # 4) EvoZone.check_layer & RuleList._resolve_ocr_target normalize '拾层' -> '拾' (and '悲鸣' -> '悲', '日蚀' -> '日')
        class _FakeBox:
            def __init__(self, x0, y0, x1, y1):
                self._coords = {(0, 0): x0, (0, 1): y0, (1, 0): x1, (2, 1): y1}

            def __getitem__(self, key):
                return self._coords[key]

        ocr_results_holder = {"items": []}

        class _FakeRuleOcr:
            score = 0.6

            def __init__(self, **kw):
                self.name = kw.get("name")
                self.keyword = kw.get("keyword")

            def detect_and_ocr(self, image):
                return ocr_results_holder["items"]

        list_stubs = {
            "cv2": _stub_mod("cv2"),
            "numpy": _stub_mod("numpy", array=object),
            "ppocronnx": _stub_mod("ppocronnx", __path__=[]),
            "ppocronnx.predict_system": _stub_mod("ppocronnx.predict_system", BoxedResult=object),
            "module.atom": _stub_mod("module.atom", __path__=[]),
            "module.atom.ocr": _stub_mod("module.atom.ocr", RuleOcr=_FakeRuleOcr),
            "module.atom.image": _stub_mod("module.atom.image", RuleImage=object),
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
        }
        with isolated_modules(list_stubs):
            rl_mod = load_module_from_path("module.atom.list", REPO_ROOT / "module" / "atom" / "list.py")
            rl_evo = rl_mod.RuleList("./res", "vertical", "ocr", (124, 84, 77, 632), (75, 83),
                                     ["壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖", "拾"])
            self.assertEqual(rl_evo._resolve_ocr_target("拾层"), "拾")
            self.assertEqual(rl_evo._resolve_ocr_target("拾"), "拾")
            rl_orochi = rl_mod.RuleList("./res", "vertical", "ocr", (126, 107, 79, 593), (78, 87),
                                        ["壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖", "拾", "悲", "神", "虚"])
            self.assertEqual(rl_orochi._resolve_ocr_target("悲鸣"), "悲")
            self.assertEqual(rl_orochi._resolve_ocr_target("神罚"), "神")
            rl_team = rl_mod.RuleList("./res", "vertical", "ocr", (26, 106, 360, 549), (216, 61), ["御魂", "觉醒"])
            self.assertEqual(rl_team._resolve_ocr_target("御魂"), "御魂")

            # On-screen match: OCR returns '拾', query is '拾层' -> returns center coordinates
            ocr_results_holder["items"] = [
                types.SimpleNamespace(ocr_text="捌", score=0.95, box=_FakeBox(10, 100, 50, 140)),
                types.SimpleNamespace(ocr_text="拾", score=0.98, box=_FakeBox(10, 300, 50, 340)),
            ]
            self.assertEqual(rl_evo.ocr_appear(object(), "拾层"), (124 + 30, 84 + 320))

            # Off-screen scroll direction: OCR sees ['壹','贰','叁'], query is '拾层' -> positive scroll without ValueError
            ocr_results_holder["items"] = [
                types.SimpleNamespace(ocr_text="壹", score=0.95, box=_FakeBox(10, 10, 50, 50)),
                types.SimpleNamespace(ocr_text="叁", score=0.95, box=_FakeBox(10, 100, 50, 140)),
            ]
            dist = rl_evo.ocr_appear(object(), "拾层")
            self.assertIsInstance(dist, int)
            self.assertGreater(dist, 0)

        evo_stubs = {
            "module.logger": _stub_mod("module.logger", logger=_logger_stub()),
            "module.exception": _stub_mod("module.exception", TaskEnd=Exception),
            "tasks": _stub_mod("tasks", __path__=[]),
            "tasks.Component": _stub_mod("tasks.Component", __path__=[]),
            "tasks.Component.GeneralBattle": _stub_mod("tasks.Component.GeneralBattle", __path__=[]),
            "tasks.Component.GeneralBattle.general_battle": _stub_mod("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {})),
            "tasks.Component.GeneralBattle.battle_wait": _stub_mod("tasks.Component.GeneralBattle.battle_wait", battle_wait_strategy=lambda: (lambda fn: fn)),
            "tasks.Component.GeneralInvite": _stub_mod("tasks.Component.GeneralInvite", __path__=[]),
            "tasks.Component.GeneralInvite.general_invite": _stub_mod("tasks.Component.GeneralInvite.general_invite", GeneralInvite=type("GI", (), {})),
            "tasks.Component.GeneralBuff": _stub_mod("tasks.Component.GeneralBuff", __path__=[]),
            "tasks.Component.GeneralBuff.general_buff": _stub_mod("tasks.Component.GeneralBuff.general_buff", GeneralBuff=type("GBF", (), {})),
            "tasks.Component.GeneralRoom": _stub_mod("tasks.Component.GeneralRoom", __path__=[]),
            "tasks.Component.GeneralRoom.general_room": _stub_mod("tasks.Component.GeneralRoom.general_room", GeneralRoom=type("GR", (), {})),
            "tasks.Component.SwitchSoul": _stub_mod("tasks.Component.SwitchSoul", __path__=[]),
            "tasks.Component.SwitchSoul.switch_soul": _stub_mod("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {})),
            "tasks.GameUi": _stub_mod("tasks.GameUi", __path__=[]),
            "tasks.GameUi.game_ui": _stub_mod("tasks.GameUi.game_ui", GameUi=type("GU", (), {})),
            "tasks.GameUi.page": _stub_mod("tasks.GameUi.page", page_main=object(), page_awake_zones=object(), page_shikigami_records=object()),
            "tasks.EvoZone": _stub_mod("tasks.EvoZone", __path__=[]),
            "tasks.EvoZone.assets": _stub_mod("tasks.EvoZone.assets", EvoZoneAssets=type("EA", (), {})),
            "tasks.EvoZone.config": _stub_mod("tasks.EvoZone.config", EvoZone=object, UserStatus=object, KirinType=object),
        }
        with isolated_modules(evo_stubs):
            ez_mod = load_module_from_path("tasks.EvoZone.script_task", REPO_ROOT / "tasks" / "EvoZone" / "script_task.py")
            ez = ez_mod.ScriptTask.__new__(ez_mod.ScriptTask)
            ez.L_LAYER_LIST = types.SimpleNamespace(array=["壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖", "拾"])
            queried = []
            clicked = []
            ez.list_find = lambda lst, name: (queried.append(name), (160, 400))[1]
            ez.device = types.SimpleNamespace(click=lambda x=0, y=0: clicked.append((x, y)))
            self.assertTrue(ez.check_layer("拾层"))
            self.assertEqual(queried, ["拾"])
            self.assertEqual(clicked, [(160, 400)])
            ez.list_find = lambda lst, name: False
            self.assertFalse(ez.check_layer("拾层"))


if __name__ == "__main__":
    unittest.main()
