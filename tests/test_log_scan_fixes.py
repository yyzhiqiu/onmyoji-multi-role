"""Regression tests for Dec-11 log scan fixes (pure Python, no cv2/numpy required):
1. KekkaiActivation 5-star 16~18h preview acceptance & 4-star exp (+1600/h) rejection.
2. Expansion-pack download + Wanhua card popup dismissal (LoginNotices & KekkaiUtilize).
3. Delegation strict title matching (猫老大 must not fuzzy-match 与猫谈判) & countdown symbol tolerance.
"""

import functools
import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = ROOT if os.path.isdir(os.path.join(ROOT, "src")) else ROOT


class _Box:
    def __init__(self, cx: float, cy: float):
        self._cx = float(cx)
        self._cy = float(cy)

    def mean(self, axis=0):
        return (self._cx, self._cy)


class _Word:
    def __init__(self, text: str, cx: float, cy: float, score: float = 0.96):
        self.ocr_text = text
        self.score = score
        self.box = _Box(cx, cy)


class _FakeImg:
    shape = (720, 1280, 3)
    size = 720 * 1280 * 3

    def __getitem__(self, key):
        return self

    def copy(self):
        return self


def _load_module(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _stub_cv2_numpy():
    if "cv2" not in sys.modules:
        sys.modules["cv2"] = types.SimpleNamespace(
            IMREAD_COLOR=1,
            TM_SQDIFF_NORMED=1,
            TM_CCOEFF_NORMED=5,
            inRange=lambda *a, **k: _FakeImg(),
            countNonZero=lambda *a, **k: 0,
            matchTemplate=lambda *a, **k: types.SimpleNamespace(min=lambda: 1.0),
            imread=lambda *a, **k: None,
        )
    if "numpy" not in sys.modules:
        sys.modules["numpy"] = types.SimpleNamespace(
            ascontiguousarray=lambda x: x,
            uint8=int,
        )
    if "cached_property" not in sys.modules:
        sys.modules["cached_property"] = types.SimpleNamespace(
            cached_property=functools.cached_property
        )


class TestExpansionDownloadNotice(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")):
                sys.modules.pop(k, None)
        _stub_cv2_numpy()
        sys.modules["module"] = types.ModuleType("module")
        sys.modules["module.logger"] = types.SimpleNamespace(
            logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
        )
        sys.modules["module.ocr"] = types.ModuleType("module.ocr")
        self.words = []
        sys.modules["module.ocr.models"] = types.SimpleNamespace(
            get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=lambda im: list(self.words))
        )
        self.ln_mod = _load_module("module.login_notices", os.path.join(SRC, "module", "login_notices.py"))
        self.ln_mod._notice = lambda im: None

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_login_notices_cancels_expansion_download(self):
        self.words = [
            _Word("扩展包下载", 640, 215),
            _Word("下载123MB资源后可体验「万华卡集」完整效果，支持后台下载，是否下载？", 640, 340),
            _Word("取消", 485, 468),
            _Word("下载", 795, 468),
        ]
        notices = self.ln_mod.LoginNotices()
        taps = []
        handled = notices.handle(_FakeImg(), lambda x, y: taps.append((x, y)))
        self.assertTrue(handled)
        self.assertEqual(taps, [(485, 468)])

    def test_login_notices_confirms_sdk_network_error(self):
        self.words = [
            _Word("访问网络出错，请稍候再试！", 640, 332),
            _Word("确认", 640, 424),
        ]
        notices = self.ln_mod.LoginNotices()
        taps = []
        handled = notices.handle(_FakeImg(), lambda x, y: taps.append((x, y)))
        self.assertTrue(handled)
        self.assertEqual(taps, [(640, 424)])

    def test_login_notices_dismisses_courtyard_buff_panel_via_ocr(self):
        self.words = [
            _Word("觉醒副本掉落额外的觉醒材料", 580, 155),
            _Word("八岐大蛇掉落额外的御魂材料", 580, 225),
            _Word("战斗胜利获得的经验增加100%", 580, 295),
            _Word("祈愿获得额外20%勋章", 580, 445),
        ]
        notices = self.ln_mod.LoginNotices()
        taps = []
        handled = notices.handle(_FakeImg(), lambda x, y: taps.append((x, y)))
        self.assertTrue(handled)
        self.assertEqual(taps, [(140, 260)])

    def test_general_buff_close_buff_clicks_outside_and_never_toggles_icon(self):
        # Load GeneralBuff with minimal stubs and verify idempotent outside tap + 2 clean frames
        stub_mod = lambda name, **attrs: sys.modules.__setitem__(
            name, type(sys.modules["module"])(name)
        ) or [setattr(sys.modules[name], k, v) for k, v in attrs.items()]
        for pkg in ("tasks", "tasks.Component", "tasks.Component.GeneralBuff"):
            stub_mod(pkg, __path__=[])
        stub_mod("module.atom", __path__=[])
        stub_mod("module.atom.ocr", RuleOcr=object)
        stub_mod("module.atom.image", RuleImage=object)
        stub_mod("tasks.base_task", BaseTask=type("BaseTask", (), {}))
        stub_mod(
            "tasks.Component.GeneralBuff.assets",
            GeneralBuffAssets=type("GBA", (), {"I_CLOUD": "CLOUD", "I_BUFF_1": "BUFF_TOGGLE"}),
        )
        gb_mod = _load_module(
            "tasks.Component.GeneralBuff.general_buff",
            os.path.join(SRC, "tasks", "Component", "GeneralBuff", "general_buff.py"),
        )
        gb = object.__new__(gb_mod.GeneralBuff)
        gb.I_CLOUD = "CLOUD"
        gb.I_BUFF_1 = "BUFF_TOGGLE"
        cloud_states = iter([True, False, False])
        taps = []
        gb.device = types.SimpleNamespace(click=lambda **kw: taps.append((kw.get("x"), kw.get("y"))))
        gb.screenshot = lambda: None
        gb.appear = lambda target: next(cloud_states, False) if target == "CLOUD" else False
        gb.appear_then_click = lambda *a, **k: self.fail("close_buff must not toggle I_BUFF_1")
        orig_sleep = gb_mod.time.sleep
        gb_mod.time.sleep = lambda *a: None
        try:
            gb.close_buff()
        finally:
            gb_mod.time.sleep = orig_sleep
        self.assertEqual(taps, [(140, 260)])


class TestDailyCheckinExpansionPopup(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")):
                sys.modules.pop(k, None)
        _stub_cv2_numpy()

        def stub(name, **attrs):
            m = types.ModuleType(name)
            for k, v in attrs.items():
                setattr(m, k, v)
            sys.modules[name] = m

        stub("module", __path__=[])
        stub("module.base", __path__=[])
        stub("module.base.timer", Timer=object)
        stub("module.base.utils", point2str=lambda *a: str(a))
        stub("module.atom", __path__=[])
        stub("module.atom.image", RuleImage=lambda *a, **k: types.SimpleNamespace(name=k.get("name", "img")))
        stub("module.atom.image_grid", ImageGrid=object)
        stub("module.atom.click", RuleClick=lambda *a, **k: object())
        stub(
            "module.logger",
            logger=types.SimpleNamespace(
                info=lambda *a, **k: None,
                warning=lambda *a, **k: None,
                error=lambda *a, **k: None,
                hr=lambda *a, **k: None,
            ),
        )
        stub(
            "module.exception",
            TaskEnd=Exception,
            GameStuckError=Exception,
            GameTooManyClickError=Exception,
            GamePageUnknownError=Exception,
            FosterPreflightUnclear=Exception,
        )
        stub("module.ocr")
        self.frames = []
        self.idx = 0

        def fake_ocr(im):
            if self.idx < len(self.frames):
                out = self.frames[self.idx]
                self.idx += 1
                return out
            return []

        stub("module.ocr.models", get_ocr_model=lambda: types.SimpleNamespace(detect_and_ocr=fake_ocr))
        stub("tasks", __path__=[])
        stub("tasks.GameUi", __path__=[])
        stub("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {}))
        stub("tasks.GameUi.default_pages", friend_foster_list=object())
        stub(
            "tasks.GameUi.page",
            page_main=object(),
            page_guild=object(),
            page_own_growth=object(),
            page_own_realm=object(),
            page_friend_realm=object(),
            page_friend_growth=object(),
        )
        stub("tasks.Component", __path__=[])
        stub("tasks.Component.ReplaceShikigami", __path__=[])
        stub("tasks.Component.ReplaceShikigami.replace_shikigami", ReplaceShikigami=type("RS", (), {}))
        stub("tasks.Utils", __path__=[])
        stub("tasks.Utils.config_enum", ShikigamiClass=types.SimpleNamespace(N="N"))
        stub("tasks.KekkaiUtilize", __path__=[])
        stub("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=type("Assets", (), {}))
        stub("tasks.KekkaiUtilize.config", UtilizeRule=object, SelectFriendList=types.SimpleNamespace(SAME_SERVER="S"))
        stub("tasks.KekkaiUtilize.utils", CardClass=object, target_to_card_class=lambda *a, **k: None)

        self.ku_mod = _load_module(
            "tasks.KekkaiUtilize.script_task",
            os.path.join(SRC, "tasks", "KekkaiUtilize", "script_task.py"),
        )
        self._orig_sleep = self.ku_mod.time.sleep
        self.ku_mod.time.sleep = lambda *_: None

    def tearDown(self):
        self.ku_mod.time.sleep = self._orig_sleep
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_dismisses_expansion_then_wanhua_screen(self):
        task = self.ku_mod.ScriptTask.__new__(self.ku_mod.ScriptTask)
        clicks = []
        task.device = types.SimpleNamespace(
            image=_FakeImg(),
            click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
        )
        task.screenshot = lambda: None
        self.frames = [
            [
                _Word("扩展包下载", 640, 215),
                _Word("下载123MB资源后可体验「万华卡集」完整效果，支持后台下载，是否下载？", 640, 340),
                _Word("取消", 485, 468),
                _Word("下载", 795, 468),
            ],
            [
                _Word("获得万华牌", 640, 62),
                _Word("本次开启万华牌数量：1", 560, 122),
                _Word("前往查看", 740, 122),
            ],
            [],
        ]
        dismissed = task._dismiss_expansion_download_prompt()
        self.assertTrue(dismissed)
        self.assertEqual(
            clicks,
            [
                (485, 468, "取消扩展包下载"),
                (1186, 62, "关闭获得万华牌"),
            ],
        )

    def test_wanhua_escalates_taps_and_cancels_triggered_expansion(self):
        task = self.ku_mod.ScriptTask.__new__(self.ku_mod.ScriptTask)
        clicks = []
        task.device = types.SimpleNamespace(
            image=_FakeImg(),
            click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
        )
        task.screenshot = lambda: None
        wanhua_frame = [
            _Word("获得万华牌", 640, 62),
            _Word("本次开启万华牌数量：1", 560, 122),
            _Word("前往查看", 740, 122),
        ]
        expansion_frame = [
            _Word("扩展包下载", 640, 215),
            _Word("下载123MB资源后可体验「万华卡集」完整效果，支持后台下载，是否下载？", 640, 340),
            _Word("取消", 485, 468),
            _Word("下载", 795, 468),
        ]
        self.frames = [
            wanhua_frame,    # tap X -> still there
            wanhua_frame,    # tap blank area -> still there
            wanhua_frame,    # tap center card -> triggers expansion modal
            expansion_frame, # cancel expansion modal
            [],              # closed
        ]
        self.idx = 0
        dismissed = task._dismiss_expansion_download_prompt()
        self.assertTrue(dismissed)
        self.assertEqual(
            clicks,
            [
                (1186, 62, "关闭获得万华牌"),
                (80, 360, "关闭获得万华牌（点空白处）"),
                (640, 360, "关闭获得万华牌（点卡牌）"),
                (485, 468, "取消扩展包下载"),
            ],
        )

    def test_wanhua_overlay_modal_cancels_before_closing_and_registers_unknown_closer(self):
        task = self.ku_mod.ScriptTask.__new__(self.ku_mod.ScriptTask)
        clicks = []
        task.device = types.SimpleNamespace(
            image=_FakeImg(),
            click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
        )
        task.screenshot = lambda: None
        task.navigator = types.SimpleNamespace(local_unknown_closers=[])
        task._register_unknown_closers()
        self.assertEqual(len(task.navigator.local_unknown_closers), 1)

        modal_over_wanhua = [
            _Word("获得万华牌", 640, 62),
            _Word("本次开启万华牌数量：1", 560, 122),
            _Word("取消", 495, 456),
            _Word("确定", 785, 456),
        ]
        plain_wanhua = [
            _Word("获得万华牌", 640, 62),
            _Word("自动开启随机万华牌", 260, 675),
        ]
        self.frames = [
            modal_over_wanhua,
            plain_wanhua,
            [],
        ]
        self.idx = 0
        self.assertTrue(task._dismiss_expansion_download_prompt())
        self.assertEqual(
            clicks,
            [
                (495, 456, "取消万华牌弹窗"),
                (1186, 62, "关闭获得万华牌"),
            ],
        )

        # Navigator unknown closer must also intercept modal and click cancel
        clicks.clear()
        self.frames = [modal_over_wanhua]
        self.idx = 0
        self.assertTrue(task.navigator.local_unknown_closers[0]())
        self.assertEqual(clicks, [(495, 456, "取消万华牌弹窗")])

        # Regression (2026-12-14 08:57): even if I_UI_CANCEL template falsely matches Wanhua card artwork,
        # _detect_expansion_or_wanhua must NOT treat plain Wanhua screen as wanhua_modal when OCR sees no 取消/否.
        task.I_UI_CANCEL = types.SimpleNamespace(coord=lambda: (520, 435))
        task.appear = lambda rule: True
        self.frames = [plain_wanhua]
        self.idx = 0
        self.assertEqual(task._detect_expansion_or_wanhua(), ("wanhua", (1186, 62)))

    def test_daily_checkin_cache_and_completed_row_recognition(self):
        import contextlib
        import sqlite3
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "accounts.sqlite")
            conn_init = sqlite3.connect(db_path)
            conn_init.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
            conn_init.commit()
            conn_init.close()

            @contextlib.contextmanager
            def fake_db():
                c = sqlite3.connect(db_path)
                try:
                    with c:
                        yield c
                finally:
                    c.close()

            rs = types.ModuleType("module.role_store")
            rs.database = fake_db
            sys.modules["module.role_store"] = rs

            warnings = []
            self.ku_mod.logger.warning = lambda msg, *a, **k: warnings.append(str(msg))

            pid = "r" + "c" * 24
            task = self.ku_mod.ScriptTask.__new__(self.ku_mod.ScriptTask)
            clicks = []
            task.config = types.SimpleNamespace(config_name=pid)
            task.device = types.SimpleNamespace(
                image=_FakeImg(),
                click=lambda x=0, y=0, control_name=None: clicks.append((x, y, control_name)),
            )
            task.screenshot = lambda: None
            task.goto_page = lambda *_: None
            task._has_checkin_templates = lambda: True
            task._open_affairs_panel = lambda: True
            task._wait_appear = lambda target, timeout=10: True
            task._dismiss_affairs_guide = lambda: None
            task._click_onekey_complete = lambda: False
            task._match_complete_button = lambda row_y: None
            task._close_affairs = lambda: None
            task.appear = lambda target: True
            self.ku_mod.DC_SIGN_ROW.coord = lambda: (560, 545)

            # Frame shows 已完成 stamp on 每日一签 row -> should mark done with zero warnings
            self.frames = [[_Word("已完成", 1033, 545)]]
            self.idx = 0
            self.assertIsNone(task._daily_checkin())
            self.assertEqual(warnings, [])
            self.assertTrue(task._is_daily_checkin_done_today())

            # Second run on the same day skips immediately without clicking anything
            clicks.clear()
            self.assertIsNone(task._daily_checkin())
            self.assertEqual(clicks, [])


class TestRoleStoreVerifiedPreservesName(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")):
                sys.modules.pop(k, None)
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        sys.modules["module"] = types.ModuleType("module")
        sys.modules["module.role_vision"] = types.SimpleNamespace(
            D=types.SimpleNamespace(),
            Issue=type("Issue", (Exception,), {}),
            RotationError=type("RotationError", (Exception,), {}),
            key=lambda x: x,
            masked=lambda x: x,
        )
        self.rs_mod = _load_module("module.role_store", os.path.join(SRC, "module", "role_store.py"))
        import pathlib
        self.rs_mod.D = pathlib.Path(self._tmp.name)
        self.rs_mod.DB = self.rs_mod.D / "roles.db"

    def tearDown(self):
        self._tmp.cleanup()
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_verified_preserves_name_after_uid_bound(self):
        with self.rs_mod.database() as db:
            db.execute(
                "INSERT INTO role(a, zone, name, uid, present) VALUES(?, ?, ?, NULL, 1)",
                ("acc1", "雅乐之邦", "初扫名"),
            )
        # First verification (uid was NULL) binds uid and sets verified name
        self.rs_mod.verified("acc1", "雅乐之邦", "角色丙", "100010001")
        with self.rs_mod.database() as db:
            row = db.execute("SELECT name, uid FROM role WHERE a='acc1' AND zone='雅乐之邦'").fetchone()
            self.assertEqual((row["name"], row["uid"]), ("角色丙", "100010001"))

        # Subsequent verification with same uid but OCR misread must NOT overwrite name
        self.rs_mod.verified("acc1", "雅乐之邦", "角色内", "100010001")
        with self.rs_mod.database() as db:
            row = db.execute("SELECT name, uid FROM role WHERE a='acc1' AND zone='雅乐之邦'").fetchone()
            self.assertEqual((row["name"], row["uid"]), ("角色丙", "100010001"))

        # Different uid still raises Issue
        with self.assertRaises(self.rs_mod.Issue):
            self.rs_mod.verified("acc1", "雅乐之邦", "角色丙", "999999999")

    def test_active_scan_msg_ttl_filters_stale_messages(self):
        # Legacy scan row without scan_at is suppressed
        with self.rs_mod.database() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES('scan', '识别未完成，历史残留')")
        self.assertEqual(self.rs_mod.active_scan_msg(), "")

        # Fresh status_msg is visible, then expires after TTL
        self.rs_mod.status_msg("已从游戏读取 5 个账号、5 个已有角色")
        now_ts = int(self.rs_mod.time.time())
        self.assertEqual(self.rs_mod.active_scan_msg(now=now_ts + 120), "已从游戏读取 5 个账号、5 个已有角色")
        self.assertEqual(self.rs_mod.active_scan_msg(now=now_ts + 601), "")

        # Active "正在..." message survives 12m (>600s) but expires after 15m (900s)
        self.rs_mod.status_msg("正在读取游戏的已保存账号")
        now_ts2 = int(self.rs_mod.time.time())
        self.assertEqual(self.rs_mod.active_scan_msg(now=now_ts2 + 720), "正在读取游戏的已保存账号")
        self.assertEqual(self.rs_mod.active_scan_msg(now=now_ts2 + 901), "")


class TestDelegationStrictMatching(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")):
                sys.modules.pop(k, None)
        _stub_cv2_numpy()

        def stub(name, **attrs):
            m = types.ModuleType(name)
            for k, v in attrs.items():
                setattr(m, k, v)
            sys.modules[name] = m

        stub("module", __path__=[])
        stub("module.base", __path__=[])
        stub("module.base.timer", Timer=type("T", (), {"__init__": lambda s, *a: None, "start": lambda s: s, "reached": lambda s: False}))
        stub(
            "module.logger",
            logger=types.SimpleNamespace(
                info=lambda *a, **k: None,
                warning=lambda *a, **k: None,
                error=lambda *a, **k: None,
                hr=lambda *a, **k: None,
            ),
        )
        stub("module.exception", TaskEnd=Exception, GameStuckError=Exception, GameTooManyClickError=Exception)
        stub("tasks", __path__=[])
        stub("tasks.GameUi", __path__=[])
        stub("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {}))
        stub("tasks.GameUi.page", page_main=object(), page_delegation=object())
        stub("tasks.Delegation", __path__=[])
        stub("tasks.Delegation.config", DelegationConfig=object)
        stub("tasks.Delegation.assets", DelegationAssets=type("DA", (), {}))
        stub(
            "tasks.Delegation.reward_screen",
            result_buttons=lambda *a: [],
            dialogue_text=lambda *a, **k: None,
            raw_dialogue_ocr=lambda *a: "",
        )
        self.del_mod = _load_module(
            "tasks.Delegation.script_task",
            os.path.join(SRC, "tasks", "Delegation", "script_task.py"),
        )

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_cat_boss_does_not_match_negotiate_with_cat(self):
        task = self.del_mod.ScriptTask.__new__(self.del_mod.ScriptTask)
        task.device = types.SimpleNamespace(image=object(), swipe_adb=lambda *a, **k: None)
        task.screenshot = lambda: None
        task.O_D_NAME = types.SimpleNamespace(
            keyword="",
            roi=[766, 127, 509, 529],
            detect_and_ocr=lambda im, logDisplay=False: [
                _Word("与猫谈判", 380, 30),
                _Word("奇怪的痕迹", 380, 160),
                _Word("转运", 380, 290),
            ],
        )
        # Must NOT match 与猫谈判 when searching for 猫老大
        self.assertIsNone(task._find_list_title_word("猫老大"))
        self.assertFalse(task.enter_delegation("猫老大"))
        # Strict match works for 奇怪的痕迹
        self.assertIsNotNone(task._find_list_title_word("痕迹"))

    def test_active_countdown_accepts_trailing_play_arrow(self):
        task = self.del_mod.ScriptTask.__new__(self.del_mod.ScriptTask)
        task.device = types.SimpleNamespace(image=object())
        task.O_D_NAME = types.SimpleNamespace(
            detect_and_ocr=lambda im, logDisplay=False: [
                _Word("10时58分▶", 180, 30),
                _Word("猫老大", 380, 30),
            ]
        )
        self.assertEqual(task.active_countdown("猫老大"), "10时58分")


class TestRoleVisionDuplicateZoneAndHuntAreaBoss(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.copy()
        for k in list(sys.modules):
            if k.startswith(("module", "tasks")):
                sys.modules.pop(k, None)
        _stub_cv2_numpy()

    def tearDown(self):
        for k in list(sys.modules):
            if k not in self._saved:
                sys.modules.pop(k, None)
        sys.modules.update(self._saved)

    def test_duplicate_zone_disambiguates_by_target_name_and_still_stops_if_ambiguous(self):
        m = types.ModuleType("module")
        m.__path__ = []
        sys.modules["module"] = m
        sys.modules["module.ocr"] = types.ModuleType("module.ocr")
        sys.modules["module.ocr.models"] = types.SimpleNamespace(get_ocr_model=lambda: None)
        sys.modules["module.logger"] = types.SimpleNamespace(
            logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
        )
        rv = _load_module("module.role_vision", os.path.join(SRC, "module", "role_vision.py"))
        rv.kind = lambda im: "roles"
        # Exact OCR boxes observed on 2026-12-14 10:34:50 last-role-list.png
        rv.boxes = lambda im, rect: [
            ("雅乐之邦", 571, 159, 521, 0.999),
            ("雅乐之邦", 905, 159, 856, 0.998),
            ("44分钟前", 562, 192, 521, 0.945),
            ("40天前", 886, 193, 854, 0.995),
            ("角色丙", 586, 233, 556, 0.998),
            ("角色己", 921, 233, 871, 0.970),
            ("渡世之风", 571, 282, 521, 0.985),
            ("11天前", 551, 317, 520, 0.993),
            ("60", 541, 357, 531, 0.969),
            ("角色丙", 586, 357, 556, 0.997),
        ]

        # Selecting 雅乐之邦 with target_names=('角色丙',) uniquely picks left card (571, 159)
        picked = rv.roles(_FakeImg(), require_name=False, target="雅乐之邦", target_names=("角色丙",))
        self.assertEqual(picked["雅乐之邦"]["name"], "角色丙")
        self.assertEqual(picked["雅乐之邦"]["point"], (571, 159))

        # Selecting unrelated zone 渡世之风 is not blocked by duplicate 雅乐之邦 cards
        picked_other = rv.roles(_FakeImg(), require_name=False, target="渡世之风", target_names=("角色丙",))
        self.assertEqual(picked_other["渡世之风"]["point"], (571, 282))

        # Account scan with known_names_by_zone disambiguates cleanly
        scanned = rv.roles(_FakeImg(), require_name=True, known_names_by_zone={"雅乐之邦": ("角色丙",)})
        self.assertEqual(scanned["雅乐之邦"]["point"], (571, 159))

        # Without target_names (or unmatched name), duplicate zone still raises hard-stop RotationError
        with self.assertRaises(rv.RotationError):
            rv.roles(_FakeImg(), require_name=False, target="雅乐之邦")
        with self.assertRaises(rv.RotationError):
            rv.roles(_FakeImg(), require_name=False, target="雅乐之邦", target_names=("不存在角色",))

    def test_hunt_prepare_button_brightness_guard(self):
        def stub(name, **attrs):
            m = types.ModuleType(name)
            for k, v in attrs.items():
                setattr(m, k, v)
            sys.modules[name] = m

        stub("module", __path__=[])
        stub("module.base", __path__=[])
        stub("module.base.timer", Timer=object)
        stub("module.logger", logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, hr=lambda *a, **k: None))
        stub("module.exception", TaskEnd=Exception)
        stub("tasks", __path__=[])
        stub("tasks.GameUi", __path__=[])
        stub("tasks.GameUi.game_ui", GameUi=type("GameUi", (), {}))
        stub("tasks.GameUi.page", page_main=object(), page_hunt=object(), page_hunt_kirin=object(), page_shikigami_records=object())
        stub("tasks.Component", __path__=[])
        stub("tasks.Component.GeneralBattle", __path__=[])
        stub("tasks.Component.GeneralBattle.general_battle", GeneralBattle=type("GB", (), {}))
        stub("tasks.Component.GeneralBattle.config_general_battle", GeneralBattleConfig=object)
        stub("tasks.Component.GeneralInvite", __path__=[])
        stub("tasks.Component.GeneralInvite.general_invite", GeneralInvite=type("GI", (), {}))
        stub("tasks.Component.SwitchSoul", __path__=[])
        stub("tasks.Component.SwitchSoul.switch_soul", SwitchSoul=type("SS", (), {}))
        stub("tasks.Hunt", __path__=[])
        stub("tasks.Hunt.assets", HuntAssets=type("HA", (), {}))

        hunt_mod = _load_module("tasks.Hunt.script_task", os.path.join(SRC, "tasks", "Hunt", "script_task.py"))
        task = hunt_mod.ScriptTask.__new__(hunt_mod.ScriptTask)
        task.I_PREPARE_HIGHLIGHT = types.SimpleNamespace(roi_front=[1127, 536, 100, 100])

        class _Crop:
            def __init__(self, m):
                self.size = 100
                self._m = m

            def mean(self):
                return self._m

            def __getitem__(self, key):
                return self

        task.device = types.SimpleNamespace(image=_Crop(39.6))
        self.assertFalse(task._prepare_button_is_bright())
        task.device = types.SimpleNamespace(image=_Crop(186.3))
        self.assertTrue(task._prepare_button_is_bright())


if __name__ == "__main__":
    unittest.main()
