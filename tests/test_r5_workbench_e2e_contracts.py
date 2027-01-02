"""Pure-Python contract checks for R5 Workbench E2E mock server, CSP, Caddy @oasroute, CI, and R6 sanitization."""
from __future__ import annotations

import ipaddress
import json
import re
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from tests._helpers import isolated_modules, load_module_from_path, repo_path


def _extract_oasroute_regex() -> re.Pattern[str]:
    caddy = repo_path("deploy", "Caddyfile.example").read_text(encoding="utf-8")
    m = re.search(r"@oasroute\s+path_regexp\s+allowedoas\s+(\S+)", caddy)
    if not m:
        raise AssertionError("Could not find @oasroute path_regexp in deploy/Caddyfile.example")
    return re.compile(m.group(1))


class TestWorkbenchE2EContracts(unittest.TestCase):
    def test_workbench_index_zero_inline_csp_unique_ids_and_relative_assets(self):
        wb_dir = repo_path("workbench")
        html_path = wb_dir / "index.html"
        html = html_path.read_text(encoding="utf-8")

        inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        self.assertEqual(inline_scripts, [], "workbench/index.html must not contain inline <script>")

        inline_styles = re.findall(r"<style\b[^>]*>", html, flags=re.I)
        self.assertEqual(inline_styles, [], "workbench/index.html must not contain inline <style>")

        inline_handlers = re.findall(r"\bon[a-z]+\s*=", html, flags=re.I)
        self.assertEqual(inline_handlers, [], "workbench/index.html must not contain inline event handlers")

        ids = re.findall(r'\bid="([^"]+)"', html)
        dups = sorted({x for x in ids if ids.count(x) > 1})
        self.assertEqual(dups, [], f"Duplicate DOM IDs in workbench/index.html: {dups}")

        for ref in re.findall(r'(?:src|href)="(\./[^"]+)"', html):
            clean_ref = ref.split("?", 1)[0].split("#", 1)[0]
            asset = (wb_dir / clean_ref[2:]).resolve()
            self.assertTrue(asset.is_file(), f"Missing relative workbench asset referenced by index.html: {ref}")

    def test_mock_server_endpoints_match_oasroute_and_r1_contracts(self):
        pattern = _extract_oasroute_regex()
        with isolated_modules():
            mock_mod = load_module_from_path(
                "tests.e2e.mock_server",
                repo_path("tests", "e2e", "mock_server.py"),
            )
            state = mock_mod.MockState()
            server = ThreadingHTTPServer(("127.0.0.1", 0), mock_mod.make_handler(state))
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                pid = mock_mod.PID_A

                def get(path: str):
                    with urllib.request.urlopen(base + path, timeout=5) as resp:
                        return resp.status, dict(resp.headers), resp.read()

                # 1. Static workbench HTML + CSP header
                st, hdrs, body = get("/workbench/")
                self.assertEqual(st, 200)
                self.assertIn("default-src 'self'", hdrs.get("Content-Security-Policy", ""))
                self.assertIn("任务调度", body.decode("utf-8"))

                # 2. All @oasroute GET API routes served cleanly
                api_routes = [
                    "/role-catalog",
                    "/role-catalog/board",
                    "/role-catalog/recycle",
                    "/role-catalog/dokan-report",
                    "/role-catalog/daily-digest",
                    "/role-catalog/notify",
                    f"/rp/{pid}/info",
                    f"/rp/{pid}/tasks_summary",
                    f"/rp/{pid}/i18n",
                    f"/rp/{pid}/diagnostic/Dokan_R1_Target",
                    f"/rp/{pid}/reauth/status",
                    f"/rp/{pid}/reauth/qr",
                    f"/rp/{pid}/oas1/recent-log",
                    f"/rp/{pid}/oas1/KekkaiUtilize/args",
                ]
                for route in api_routes:
                    self.assertIsNotNone(pattern.fullmatch(route), f"@oasroute must allow {route}")
                    code, _, _ = get(route)
                    self.assertEqual(code, 200, f"Expected HTTP 200 for {route}")

                # 3. Validate R1 dokan-report & daily-digest contracts + dokan-shot URL
                _, _, dr_raw = get("/role-catalog/dokan-report")
                dr = json.loads(dr_raw.decode("utf-8"))
                self.assertIn("dates", dr)
                self.assertIn("by_day", dr)
                self.assertIn("summary", dr)
                self.assertGreaterEqual(len(dr["by_day"]), 1)
                first_round = dr["by_day"][0]["roles"][0]["rounds"][0]
                self.assertIn("force_close_status", first_round)
                self.assertIn("timeline", first_round)
                archive_shot = next(
                    (s["archive_file"] for s in first_round["timeline"] if s.get("mode") == "archive"),
                    "",
                )
                self.assertTrue(archive_shot, "Expected at least one archive shot in mock dokan-report")
                shot_route = f"/role-catalog/dokan-shot/{archive_shot}"
                self.assertIsNotNone(pattern.fullmatch(shot_route), f"@oasroute must allow {shot_route}")
                code, hdrs, shot_bytes = get(shot_route)
                self.assertEqual(code, 200)
                self.assertGreater(len(shot_bytes), 10)

                _, _, dd_raw = get("/role-catalog/daily-digest")
                dd = json.loads(dd_raw.decode("utf-8"))
                self.assertEqual(len(dd["roles"]), 4)
                for r in dd["roles"]:
                    self.assertIn("utilize", r)
                    self.assertIn("activation", r)
                    self.assertIn("dokan_today", r)
                self.assertIn("force_close_hit_rate_today", dd["totals"])

                # 4. Fault-injection toggles: empty_dokan, missing_shot, api_500, auth_expired
                get("/mock/fault?set=empty_dokan")
                _, _, empty_dr_raw = get("/role-catalog/dokan-report")
                self.assertEqual(json.loads(empty_dr_raw.decode("utf-8"))["by_day"], [])

                get("/mock/fault?set=missing_shot")
                with self.assertRaises(urllib.error.HTTPError) as ctx404:
                    get(f"/rp/{pid}/diagnostic/Dokan_R1_Target")
                self.assertEqual(ctx404.exception.code, 404)
                ctx404.exception.close()

                get("/mock/fault?set=api_500")
                with self.assertRaises(urllib.error.HTTPError) as ctx500:
                    get("/role-catalog/board")
                self.assertEqual(ctx500.exception.code, 500)
                ctx500.exception.close()

                get("/mock/fault?set=auth_expired")
                with self.assertRaises(urllib.error.HTTPError) as ctx401:
                    get("/role-catalog")
                self.assertEqual(ctx401.exception.code, 401)
                ctx401.exception.close()

                get("/mock/fault?set=reset")
            finally:
                server.shutdown()
                server.server_close()

    def test_e2e_fixtures_comply_with_r6_sanitization(self):
        e2e_dir = repo_path("tests", "e2e")
        for fpath in sorted(e2e_dir.iterdir()):
            if not fpath.is_file() or fpath.suffix not in (".py", ".mjs"):
                continue
            txt = fpath.read_text(encoding="utf-8")

            # Emails must only use @example.com / @example.org placeholders
            for email in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", txt):
                self.assertTrue(
                    email.endswith("@example.com") or email.endswith("@example.org"),
                    f"Non-placeholder email in {fpath.name}: {email}",
                )

            # IPv4 addresses must only be loopback/RFC1918/documentation ranges
            for ip_str in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", txt):
                try:
                    ip = ipaddress.ip_address(ip_str)
                except ValueError:
                    continue
                self.assertTrue(
                    ip.is_loopback or ip.is_private or ip_str.startswith(("192.0.2.", "198.51.100.", "203.0.113.")),
                    f"Non-loopback/non-private IPv4 literal in {fpath.name}: {ip_str}",
                )

            self.assertNotIn("PRIVATE KEY", txt)

    def test_ci_workflow_registers_all_r1_to_r5_pure_python_suites(self):
        ci_text = repo_path(".github", "workflows", "ci.yml").read_text(encoding="utf-8")
        for test_file in (
            "tests/test_r1_dokan_digest_and_email.py",
            "tests/test_r2_log_analyzer_and_perf.py",
            "tests/test_r3_kekkai_and_tasks.py",
            "tests/test_r5_workbench_e2e_contracts.py",
        ):
            self.assertIn(test_file, ci_text, f"{test_file} must be registered in .github/workflows/ci.yml")


if __name__ == "__main__":
    unittest.main()
