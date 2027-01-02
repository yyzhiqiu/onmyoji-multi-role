"""Pure-Python tests for daily resource snapshot parsing, storage, trends & routes."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import tempfile
import types
import unittest

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path

PID_A = "r000000000000000000000001"
PID_B = "r000000000000000000000002"


def _stub_mod(name: str, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _create_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);")
    conn.commit()
    conn.close()


def _db_factory(db_path: Path):
    @contextmanager
    def _db():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    return _db


def _load_resources_module(rot_dir: Path, db_path: Path):
    stubs = {
        "module": _stub_mod("module", __path__=[str(REPO_ROOT / "module")]),
        "module.ocr": _stub_mod("module.ocr", __path__=[str(REPO_ROOT / "module" / "ocr")]),
        "module.ocr.vision_ocr": load_module_from_path("module.ocr.vision_ocr", REPO_ROOT / "module" / "ocr" / "vision_ocr.py"),
        "module.role_clock": load_module_from_path("module.role_clock", REPO_ROOT / "module" / "role_clock.py"),
        "module.role_store": _stub_mod("module.role_store", D=rot_dir, database=_db_factory(db_path)),
    }
    return stubs


class TestResourceParsingAndTrends(unittest.TestCase):
    def test_parse_resource_amount_variants(self):
        with tempfile.TemporaryDirectory() as td:
            rot = Path(td)
            db_path = rot / "accounts.sqlite"
            _create_db(db_path)
            with isolated_modules(_load_resources_module(rot, db_path)):
                rr = load_module_from_path("module.role_resources", REPO_ROOT / "module" / "role_resources.py")
                self.assertEqual(rr.parse_resource_amount("20367"), 20367)
                self.assertEqual(rr.parse_resource_amount("10251+"), 10251)
                self.assertEqual(rr.parse_resource_amount("5213万"), 52_130_000)
                self.assertEqual(rr.parse_resource_amount("5213万+"), 52_130_000)
                self.assertEqual(rr.parse_resource_amount("1.25亿"), 125_000_000)
                self.assertEqual(rr.parse_resource_amount("2.0万"), 20_000)
                self.assertEqual(rr.parse_resource_amount("1,234"), 1234)
                self.assertEqual(rr.parse_resource_amount("2036O"), 20360)
                self.assertIsNone(rr.parse_resource_amount("神秘的符咒"))
                self.assertIsNone(rr.parse_resource_amount(""))

    def test_parse_bag_header_top_bar_popups_and_amulet_panel(self):
        with tempfile.TemporaryDirectory() as td:
            rot = Path(td)
            db_path = rot / "accounts.sqlite"
            _create_db(db_path)
            with isolated_modules(_load_resources_module(rot, db_path)):
                rr = load_module_from_path("module.role_resources", REPO_ROOT / "module" / "role_resources.py")

                self.assertTrue(rr.is_bag_page([{"text": "纳物库", "cx": 165, "cy": 38}]))
                # Sidebar crisp-font fallback when stylized calligraphy '纳物库' is missed by OCR
                self.assertTrue(rr.is_bag_page([
                    {"text": "最近", "cx": 220, "cy": 210},
                    {"text": "限时", "cx": 220, "cy": 270},
                    {"text": "资源", "cx": 220, "cy": 390},
                ]))
                self.assertFalse(rr.is_bag_page([{"text": "商店", "cx": 165, "cy": 38}]))
                self.assertEqual(rr.find_bag_entry_point([{"text": "纳物库", "cx": 290, "cy": 670}]), (290, 650))

                # Top bar with world-chat marquee noise right below y=88
                bar = rr.parse_top_bar_currencies([
                    {"text": "5213万", "cx": 640, "cy": 34, "left": 600, "right": 680},
                    {"text": "2.0万", "cx": 820, "cy": 34, "left": 790, "right": 850},
                    {"text": "10251", "cx": 980, "cy": 34, "left": 945, "right": 1015},
                    {"text": "12", "cx": 1150, "cy": 34, "left": 1135, "right": 1165},
                    {"text": "999999", "cx": 720, "cy": 96, "left": 690, "right": 750},
                ])
                self.assertEqual(bar["gold"]["value"], 52_130_000)
                self.assertEqual(bar["ap"]["value"], 20_000)
                self.assertEqual(bar["jade"]["value"], 10251)
                self.assertEqual(bar["sjade"]["value"], 12)

                # AP popup (exact integer)
                ap_val = rr.parse_owned_popup([
                    {"text": "体力", "cx": 560, "cy": 146, "left": 530, "top": 136, "bottom": 156},
                    {"text": "已拥有:20367", "cx": 590, "cy": 178, "left": 530, "top": 168, "bottom": 188},
                    {"text": "进入关卡等需要消耗体力", "cx": 620, "cy": 250, "left": 530, "top": 240, "bottom": 260},
                ], "ap")
                self.assertEqual(ap_val, 20367)
                # Must reject when asking for jade on an AP popup
                self.assertIsNone(rr.parse_owned_popup([
                    {"text": "体力", "cx": 560, "cy": 146, "left": 530, "top": 136, "bottom": 156},
                    {"text": "已拥有:20367", "cx": 590, "cy": 178, "left": 530, "top": 168, "bottom": 188},
                ], "jade"))

                # Jade popup with split label + value boxes
                jade_val = rr.parse_owned_popup([
                    {"text": "勾玉", "cx": 725, "cy": 146, "left": 700, "top": 136, "bottom": 156},
                    {"text": "已拥有:", "cx": 730, "cy": 178, "left": 700, "top": 168, "bottom": 188},
                    {"text": "10251", "cx": 790, "cy": 179, "left": 765, "top": 169, "bottom": 189},
                ], "jade")
                self.assertEqual(jade_val, 10251)

                # Right-panel 神秘的符咒 (蓝票)
                bt_val = rr.parse_amulet_panel([
                    {"text": "神秘的符咒", "cx": 880, "cy": 140, "left": 820, "top": 128, "bottom": 152},
                    {"text": "持有: 43", "cx": 860, "cy": 172, "left": 820, "top": 162, "bottom": 182},
                ])
                self.assertEqual(bt_val, 43)

                # Must NOT match 现世符咒
                self.assertIsNone(rr.parse_amulet_panel([
                    {"text": "现世符咒", "cx": 880, "cy": 140, "left": 820, "top": 128, "bottom": 152},
                    {"text": "持有: 6", "cx": 860, "cy": 172, "left": 820, "top": 162, "bottom": 182},
                ]))

    def test_sqlite_storage_retry_cap_and_carry_forward_aggregate(self):
        with tempfile.TemporaryDirectory() as td:
            rot = Path(td)
            db_path = rot / "accounts.sqlite"
            _create_db(db_path)
            now_dt = datetime(2027, 1, 2, 10, 0, 0, tzinfo=timezone.utc)
            roles = [
                {"id": PID_A, "name": "role_A", "zone": "一区"},
                {"id": PID_B, "name": "role_B", "zone": "二区"},
            ]
            with isolated_modules(_load_resources_module(rot, db_path)):
                rr = load_module_from_path("module.role_resources", REPO_ROOT / "module" / "role_resources.py")

                # Daily attempt cap (2)
                self.assertTrue(rr.can_attempt_capture_today(PID_A, date_str="2027-01-02"))
                self.assertEqual(rr.record_capture_attempt(PID_A, date_str="2027-01-02"), 1)
                self.assertTrue(rr.can_attempt_capture_today(PID_A, date_str="2027-01-02"))
                self.assertEqual(rr.record_capture_attempt(PID_A, date_str="2027-01-02"), 2)
                self.assertFalse(rr.can_attempt_capture_today(PID_A, date_str="2027-01-02"))

                # Save Day 1 for both roles, Day 2 only for PID_A (partial day)
                rr.save_resource_snapshot(PID_A, jade=10000, ap=20000, blue_tickets=40, gold=50_000_000, date_str="2027-01-01")
                rr.save_resource_snapshot(PID_B, jade=5000, ap=12000, blue_tickets=20, gold=30_000_000, date_str="2027-01-01")
                rr.save_resource_snapshot(PID_A, jade=10251, ap=20367, blue_tickets=43, gold=52_130_000, date_str="2027-01-02")

                self.assertTrue(rr.has_captured_today(PID_A, date_str="2027-01-02"))
                self.assertFalse(rr.has_captured_today(PID_B, date_str="2027-01-02"))

                trends = rr.build_resource_trends(days=7, roles=roles, now_dt=now_dt)
                self.assertEqual(trends["dates"], ["2027-01-01", "2027-01-02"])

                # Individual role series only shows captured days
                self.assertEqual(len(trends["by_role"][PID_A]["series"]), 2)
                self.assertEqual(trends["by_role"][PID_A]["delta_1d"]["jade"], 251)
                self.assertEqual(trends["by_role"][PID_A]["delta_1d"]["blue_tickets"], 3)
                self.assertEqual(len(trends["by_role"][PID_B]["series"]), 1)

                # Aggregate carries forward PID_B on 2027-01-02 so total does NOT cliff-drop!
                agg = trends["aggregate"]
                self.assertEqual(len(agg["series"]), 2)
                self.assertEqual(agg["series"][0]["jade"], 15000)
                self.assertEqual(agg["series"][1]["jade"], 15251)
                self.assertEqual(agg["series"][1]["role_count"], 2)
                self.assertEqual(agg["series"][1]["captured_roles"], 1)
                self.assertEqual(agg["delta_1d"]["jade"], 251)

                latest = rr.latest_resources_by_pid([PID_A, PID_B], target_date="2027-01-02")
                self.assertEqual(latest[PID_A]["jade"], 10251)
                self.assertTrue(latest[PID_A]["is_today"])
                self.assertEqual(latest[PID_A]["delta_1d"]["ap"], 367)
                self.assertEqual(latest[PID_B]["jade"], 5000)
                self.assertFalse(latest[PID_B]["is_today"])

    def test_caddyfile_allowlists_resource_trends(self):
        caddy = (REPO_ROOT / "deploy" / "Caddyfile.example").read_text(encoding="utf-8")
        m = re.search(r"@oasroute\s+path_regexp\s+\S+\s+(\S+)", caddy)
        self.assertIsNotNone(m)
        pat = re.compile(m.group(1))
        self.assertIsNotNone(pat.match("/role-catalog/resource-trends"))


if __name__ == "__main__":
    unittest.main()
