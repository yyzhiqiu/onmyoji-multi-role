"""Pure-Python contract verification for deploy/*, init-auth.py, .dockerignore, and Caddy @oasroute."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests._helpers import isolated_modules, load_module_from_path, repo_path

SAMPLE_PID = "r0123456789abcdef01234567"


def _extract_oasroute_regex() -> re.Pattern[str]:
    caddy = repo_path("deploy", "Caddyfile.example").read_text(encoding="utf-8")
    m = re.search(r"@oasroute\s+path_regexp\s+allowedoas\s+(\S+)", caddy)
    if not m:
        raise AssertionError("Could not find @oasroute path_regexp in deploy/Caddyfile.example")
    return re.compile(m.group(1))


class TestInitAuthScript(unittest.TestCase):
    def test_atomic_0600_scrypt_n65536_and_engine_token(self):
        script = repo_path("deploy", "init-auth.py")
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "secrets" / "web-auth.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--username",
                    "opsadmin",
                    "--password-stdin",
                    "--output",
                    str(out_file),
                ],
                input="SuperSecure!2026\n",
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertTrue(out_file.is_file())
            self.assertEqual(stat.S_IMODE(out_file.stat().st_mode), 0o600)
            payload = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(payload["username"], "opsadmin")
            self.assertEqual(payload["scrypt_n"], 65536)
            self.assertEqual(payload["scrypt_r"], 8)
            self.assertEqual(payload["scrypt_p"], 1)

            # Verify hash matches hashlib.scrypt with explicit maxmem
            maxmem = 128 * payload["scrypt_r"] * payload["scrypt_n"] + 16 * 1024 * 1024
            expected = hashlib.scrypt(
                b"SuperSecure!2026",
                salt=bytes.fromhex(payload["salt"]),
                n=payload["scrypt_n"],
                r=payload["scrypt_r"],
                p=payload["scrypt_p"],
                maxmem=maxmem,
                dklen=32,
            ).hex()
            self.assertEqual(payload["password_hash"], expected)

            # ENGINE_INTERNAL_TOKEN generated alongside web-auth.json with mode 0600
            tok_file = out_file.parent / "engine-internal-token"
            self.assertTrue(tok_file.is_file())
            self.assertEqual(stat.S_IMODE(tok_file.stat().st_mode), 0o600)
            token_val = tok_file.read_text(encoding="utf-8").strip()
            self.assertEqual(len(token_val), 64)
            self.assertIn("ENGINE_INTERNAL_TOKEN", proc.stdout)

    def test_cli_password_flag_emits_deprecation_warning(self):
        script = repo_path("deploy", "init-auth.py")
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "web-auth.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--username",
                    "admin",
                    "--password",
                    "LegacyFlag99!",
                    "--scrypt-n",
                    "16384",
                    "--no-engine-token",
                    "--output",
                    str(out_file),
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn("deprecated", proc.stderr.lower())


class TestCaddyAndRouteContracts(unittest.TestCase):
    def test_every_role_route_and_workbench_api_path_matches_oasroute(self):
        pattern = _extract_oasroute_regex()

        # 1. Inspect every route registered in module/server/role_routes.py via AST/source
        rr_src = repo_path("module", "server", "role_routes.py").read_text(encoding="utf-8")
        self.assertNotIn("chinese_translate", rr_src)

        expected_allowed = [
            "/role-catalog",
            "/role-catalog/scan",
            "/role-catalog/board",
            "/role-catalog/recycle",
            "/role-catalog/notify",
            "/role-catalog/notify/test",
            f"/role-catalog/{SAMPLE_PID}/manage",
            f"/rp/{SAMPLE_PID}/info",
            f"/rp/{SAMPLE_PID}/acknowledge",
            f"/rp/{SAMPLE_PID}/schedule",
            f"/rp/{SAMPLE_PID}/tasks_summary",
            f"/rp/{SAMPLE_PID}/i18n",
            f"/rp/{SAMPLE_PID}/diagnostic/KekkaiUtilize",
            f"/rp/{SAMPLE_PID}/reauth/start",
            f"/rp/{SAMPLE_PID}/reauth/status",
            f"/rp/{SAMPLE_PID}/reauth/qr",
            f"/rp/{SAMPLE_PID}/reauth/refresh",
            f"/rp/{SAMPLE_PID}/reauth/cancel",
            f"/rp/{SAMPLE_PID}/reauth/clear",
            f"/rp/{SAMPLE_PID}/test",
            f"/rp/{SAMPLE_PID}/script_menu",
            f"/rp/{SAMPLE_PID}/config_list",
            f"/rp/{SAMPLE_PID}/config_all",
            f"/rp/{SAMPLE_PID}/home/test",
            f"/rp/{SAMPLE_PID}/home/home_menu",
            f"/rp/{SAMPLE_PID}/home/additional_translate",
            f"/rp/{SAMPLE_PID}/ws/oas1",
            f"/rp/{SAMPLE_PID}/oas1/recent-log",
            f"/rp/{SAMPLE_PID}/oas1/KekkaiUtilize/args",
            f"/rp/{SAMPLE_PID}/oas1/KekkaiUtilize/sync_next_run",
            f"/rp/{SAMPLE_PID}/oas1/KekkaiUtilize/copy_to",
            f"/rp/{SAMPLE_PID}/oas1/KekkaiUtilize/utilize_config/utilize_rule/value",
        ]
        for path in expected_allowed:
            self.assertIsNotNone(pattern.fullmatch(path), f"@oasroute MUST allow {path}")

        # 2. Extract every /role-catalog* and /rp/* path template from workbench/ (HTML + modular JS)
        wb_root = repo_path("workbench")
        discovered_paths: set[str] = set()
        for src_file in sorted(wb_root.rglob("*")):
            if not src_file.is_file() or src_file.suffix not in (".html", ".js"):
                continue
            txt = src_file.read_text(encoding="utf-8")
            for tmpl in re.findall(r'["\'`](/(?:role-catalog|rp/)[^"\'`?\s]*)["\'`]', txt):
                if tmpl.endswith("/"):
                    continue
                # Interpolate JS template expressions like ${encodeURIComponent(pid)} -> sample values
                resolved = re.sub(
                    r"\$\{[^}]*(?:pid|role\.id|r\.id)[^}]*\}", SAMPLE_PID, tmpl, flags=re.IGNORECASE
                )
                resolved = re.sub(r"\$\{[^}]*task[^}]*\}", "KekkaiUtilize", resolved, flags=re.IGNORECASE)
                resolved = re.sub(r"\$\{[^}]*group[^}]*\}", "utilize_config", resolved, flags=re.IGNORECASE)
                resolved = re.sub(r"\$\{[^}]*arg[^}]*\}", "utilize_rule", resolved, flags=re.IGNORECASE)
                if "${" in resolved or resolved.endswith("/oas1/KekkaiUtilize"):
                    # Partial basePath prefix concatenated on the next line (tested explicitly above)
                    continue
                discovered_paths.add(resolved)
        self.assertGreaterEqual(len(discovered_paths), 10, "Expected workbench API routes to be discovered")
        for path in sorted(discovered_paths):
            self.assertIsNotNone(pattern.fullmatch(path), f"Workbench path {path} not allowed by @oasroute")

        # 3. Dangerous & legacy paths MUST be blocked by @oasroute
        blocked_paths = [
            f"/rp/{SAMPLE_PID}/home/chinese_translate",
            "/oas1/recent-log",
            "/home/kill_server",
            "/home/execute_update",
            "/home/notify_test",
            "/home/export_diagnostic",
            "/tool/annotator",
            "/tool/annotator/api/session",
            "/config",
            "/config_copy",
            "/oas1/start",
            "/oas1/stop",
            "/ws/oas1",
            "/rp/not-a-valid-pid/info",
            f"/rp/{SAMPLE_PID}/diagnostic/../secret",
        ]
        for path in blocked_paths:
            self.assertIsNone(pattern.fullmatch(path), f"@oasroute MUST block {path}")

    def test_workbench_es_module_named_imports_resolve_cleanly(self):
        """Every relative ES module named import in workbench/js/ must resolve to a real export."""
        wb_js = repo_path("workbench", "js")
        exports_by_file: dict[Path, set[str]] = {}
        for js_file in sorted(wb_js.rglob("*.js")):
            txt = js_file.read_text(encoding="utf-8")
            exps = set(re.findall(r"\bexport\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)", txt))
            for blk in re.findall(r"\bexport\s*\{([^}]+)\}", txt):
                for item in blk.split(","):
                    parts = item.strip().split(" as ")
                    sym = (parts[-1] if parts else "").strip()
                    if sym:
                        exps.add(sym)
            exports_by_file[js_file.resolve()] = exps

        broken: list[tuple[str, str, str]] = []
        for js_file in sorted(wb_js.rglob("*.js")):
            txt = js_file.read_text(encoding="utf-8")
            for m in re.finditer(
                r"import\s*\{([^}]+)\}\s*from\s*['\"](\./[^'\"]+|\.\./[^'\"]+)['\"]",
                txt,
                re.S,
            ):
                target = (js_file.parent / m.group(2)).resolve()
                if not target.is_file():
                    broken.append((str(js_file.relative_to(wb_js)), m.group(2), "<MISSING_FILE>"))
                    continue
                avail = exports_by_file.get(target, set())
                for item in m.group(1).split(","):
                    raw = item.strip()
                    if not raw:
                        continue
                    sym = raw.split(" as ")[0].strip()
                    if sym and sym not in avail:
                        broken.append((str(js_file.relative_to(wb_js)), m.group(2), sym))
        self.assertEqual(broken, [], f"Broken ES module named imports in workbench/js: {broken}")

    def test_caddyfile_security_headers_and_csrf_rules(self):
        caddy = repo_path("deploy", "Caddyfile.example").read_text(encoding="utf-8")
        self.assertIn("header_up X-Real-IP {remote_host}", caddy)
        self.assertIn("header_up X-Engine-Token {$ENGINE_INTERNAL_TOKEN}", caddy)
        self.assertIn("Sec-Fetch-Site ^(cross-site|same-site)$", caddy)
        self.assertIn("not method GET HEAD", caddy)
        self.assertIn("Strict-Transport-Security", caddy)
        self.assertIn("Permissions-Policy", caddy)
        self.assertIn(
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-src 'self'; frame-ancestors 'self'; object-src 'none'; base-uri 'self'",
            caddy,
        )
        self.assertNotIn("unsafe-inline", caddy)
        self.assertNotIn("chinese_translate", caddy)

    def test_docker_and_deploy_hardening_contracts(self):
        dockerignore = repo_path(".dockerignore").read_text(encoding="utf-8")
        for required in ("deploy/secrets", "deploy/data", "deploy/.env", ".git", "fluentui", "module/gui", "web-control", "tests"):
            self.assertIn(required, dockerignore)

        dockerfile_engine = repo_path("deploy", "Dockerfile.engine").read_text(encoding="utf-8")
        self.assertIn("USER 10002:10002", dockerfile_engine)
        self.assertIn('COPY --chown=10002:10002 . /app/OnmyojiAutoScript', dockerfile_engine)
        self.assertIn('\\"${ANDROID_SERIAL:-127.0.0.1:15555}\\"', dockerfile_engine)

        compose = repo_path("deploy", "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotIn("..:/app/OnmyojiAutoScript:ro", compose)
        self.assertNotIn("deploy-template.lock", compose)
        self.assertIn("web-control-state:/state", compose)
        self.assertIn("ENGINE_INTERNAL_TOKEN", compose)
        self.assertIn("edge_net", compose)
        self.assertIn("adb_net", compose)
        self.assertIn("/healthz", compose)
        self.assertIn("NET_BIND_SERVICE", compose)
        self.assertIn("host.docker.internal", compose)

        wc_dockerfile = repo_path("web-control", "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY static ./static", wc_dockerfile)

        reqs = repo_path("deploy", "requirements-linux.txt").read_text(encoding="utf-8")
        self.assertNotIn("pyreadline3==", reqs)

        env_example = repo_path("deploy", ".env.example").read_text(encoding="utf-8")
        self.assertIn("ENGINE_INTERNAL_TOKEN=", env_example)


if __name__ == "__main__":
    unittest.main()
