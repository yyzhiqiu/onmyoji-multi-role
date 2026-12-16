"""Unit tests for role_routes.py workbench endpoints (/tasks_summary and /i18n)."""

import asyncio
import importlib.util
import json
import os
import re
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROLE_ROUTES_PATH = os.path.join(ROOT, "module", "server", "role_routes.py")

_STUB_KEYS = (
    "fastapi",
    "fastapi.responses",
    "pydantic",
    "module",
    "module.role_profiles",
    "module.role_store",
    "module.config",
    "module.config.config",
    "module.config.utils",
    "module.server",
    "module.server.script_router",
    "module.server.role_logs",
    "module.server.home_router",
)


class _DummyRouter:
    def __init__(self, *a, **kw):
        pass

    def _dec(self, *a, **kw):
        return lambda fn: fn

    get = post = put = delete = websocket = _dec

    def add_api_route(self, *a, **kw):
        pass

    def include_router(self, *a, **kw):
        pass


def _convert_to_underscore(name):
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


class _FakeConfig:
    def __init__(self, pid):
        self.pid = pid
        self.gui_menu_list = {
            "Overview": [],
            "Script": ["Script", "GlobalGame"],
            "Daily Task": ["Delegation", "AreaBoss"],
            "Guild": ["KekkaiUtilize"],
        }
        self.model = types.SimpleNamespace(
            script=types.SimpleNamespace(),
            global_game=types.SimpleNamespace(),
            delegation=types.SimpleNamespace(
                scheduler=types.SimpleNamespace(
                    enable=True,
                    next_run=datetime(2026, 12, 1, 16, 21, 25),
                    priority=5,
                )
            ),
            area_boss=types.SimpleNamespace(
                scheduler=types.SimpleNamespace(
                    enable=False,
                    next_run=datetime(2026, 12, 2, 9, 30, 0),
                    priority=3,
                )
            ),
            kekkai_utilize=types.SimpleNamespace(
                scheduler=types.SimpleNamespace(
                    enable=True,
                    next_run="2026-12-01 19:09:31",
                    priority=2,
                )
            ),
        )


def _load_role_routes():
    saved = {k: sys.modules.get(k) for k in _STUB_KEYS}

    def put(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m

    put("fastapi", APIRouter=_DummyRouter, Body=lambda **kw: None, Depends=lambda fn: fn,
        HTTPException=Exception, WebSocket=object, WebSocketDisconnect=Exception)
    put("fastapi.responses", FileResponse=object, PlainTextResponse=object)
    put("pydantic", BaseModel=object, StrictStr=str)
    put("module", __path__=[])
    put("module.role_profiles", PATTERN=re.compile(r"^r[0-9a-f]{24}$"))
    put("module.role_store")
    put("module.config", __path__=[])
    put("module.config.config", Config=_FakeConfig)
    put("module.config.utils", convert_to_underscore=_convert_to_underscore)
    put("module.server", __path__=[])
    put("module.server.script_router", script_test=lambda: None, script_menu=lambda: None)
    put("module.server.role_logs", readable=lambda x: x, local_stamp=lambda x: str(x))

    async def fake_additional():
        return {"zh-CN": {"kaiko": "寄养规则补充", "Delegation": "式神委派(覆盖)"}}

    put("module.server.home_router",
        home_menu=lambda: None,
        home_test=lambda: None,
        chinese_translate=lambda: None,
        additional_translate=fake_additional)

    spec = importlib.util.spec_from_file_location("test_role_routes_mod", ROLE_ROUTES_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, saved


class TestRoleRoutesWorkbench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod, cls._saved_modules = _load_role_routes()

    @classmethod
    def tearDownClass(cls):
        for k, orig in cls._saved_modules.items():
            if orig is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = orig

    def test_tasks_summary_excludes_overview_and_extracts_schedulers(self):
        out = self.mod.tasks_summary("r000000000000000000000001")
        self.assertRegex(out["server_now"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertNotIn("Overview", out["menu"])
        self.assertEqual(list(out["menu"].keys()), ["Script", "Daily Task", "Guild"])

        tasks = out["tasks"]
        self.assertEqual(tasks["Script"], {"has_scheduler": False, "enable": None, "next_run": "", "priority": None})
        self.assertEqual(tasks["GlobalGame"], {"has_scheduler": False, "enable": None, "next_run": "", "priority": None})
        self.assertEqual(tasks["Delegation"], {
            "has_scheduler": True,
            "enable": True,
            "next_run": "2026-12-01 16:21:25",
            "priority": 5,
        })
        self.assertEqual(tasks["AreaBoss"], {
            "has_scheduler": True,
            "enable": False,
            "next_run": "2026-12-02 09:30:00",
            "priority": 3,
        })
        self.assertEqual(tasks["KekkaiUtilize"], {
            "has_scheduler": True,
            "enable": True,
            "next_run": "2026-12-01 19:09:31",
            "priority": 2,
        })

    def test_i18n_merges_base_json_and_additional_translate(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "zh-CN.json"
            p.write_text(json.dumps({
                "Delegation": "式神委派",
                "scheduler": "调度器",
                "bad_non_str": 123,
            }, ensure_ascii=False), encoding="utf-8")
            orig_path = self.mod._I18N_PATH
            orig_cache = self.mod._I18N_CACHE
            try:
                self.mod._I18N_PATH = p
                self.mod._I18N_CACHE = (None, {})
                res = asyncio.run(self.mod.role_i18n("r000000000000000000000001"))
            finally:
                self.mod._I18N_PATH = orig_path
                self.mod._I18N_CACHE = orig_cache

        self.assertEqual(res["scheduler"], "调度器")
        self.assertEqual(res["kaiko"], "寄养规则补充")
        self.assertEqual(res["Delegation"], "式神委派(覆盖)")
        self.assertNotIn("bad_non_str", res)


if __name__ == "__main__":
    unittest.main()
