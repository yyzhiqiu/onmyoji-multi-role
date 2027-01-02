"""Regression tests for R2 challenger-discovered privacy & cache invalidation bugs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from tests._helpers import REPO_ROOT, isolated_modules, load_module_from_path


class _DummyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _stub_logger():
    return types.SimpleNamespace(
        logger=types.SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            warn=lambda *a, **k: None,
            error=lambda *a, **k: None,
            critical=lambda *a, **k: None,
            exception=lambda *a, **k: None,
            debug=lambda *a, **k: None,
        ),
        set_file_logger=lambda *a, **k: None,
    )


class TestR2PrivacyAndCacheRegressions(unittest.TestCase):
    def test_log_analyzer_sanitizes_compressed_ipv6_addresses(self):
        with isolated_modules():
            rla = load_module_from_path(
                "module.role_log_analyzer",
                REPO_ROOT / "module" / "role_log_analyzer.py",
            )
            sample = "conn from 2001:db8::1 via fe80::1 and loopback ::1 failed"
            out = rla.sanitize_text(sample)
            for literal in ("2001:db8::1", "fe80::1", "::1"):
                self.assertNotIn(literal, out, f"Compressed IPv6 leaked in sanitized output: {out!r}")

    def test_log_analyzer_sanitizes_authorization_bearer_and_json_secrets(self):
        with isolated_modules():
            rla = load_module_from_path(
                "module.role_log_analyzer",
                REPO_ROOT / "module" / "role_log_analyzer.py",
            )
            jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload123.sig456"
            out_bearer = rla.sanitize_text(f"header Authorization: Bearer {jwt} rejected")
            self.assertNotIn(jwt, out_bearer, f"Bearer JWT leaked after Authorization header: {out_bearer!r}")

            out_json = rla.sanitize_text('payload {"token": "my_secret_tok_999", "password": "pw_secret_value"}')
            self.assertNotIn("my_secret_tok_999", out_json, f"JSON token leaked: {out_json!r}")
            self.assertNotIn("pw_secret_value", out_json, f"JSON password leaked: {out_json!r}")

    def test_role_board_snapshot_cache_invalidates_when_size_changes_same_mtime(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            rot_dir = cfg_dir / "rotation"
            rot_dir.mkdir()
            pid = "r" + "a" * 24
            cfg_path = cfg_dir / f"{pid}.json"

            initial = {
                "area_boss": {"scheduler": {"enable": False, "next_run": "2027-01-02 19:00:00"}},
            }
            updated = {
                "area_boss": {"scheduler": {"enable": True, "next_run": "2027-01-02 19:00:00"}},
                "hunt": {"scheduler": {"enable": True, "next_run": "2027-01-02 20:00:00"}},
            }
            cfg_path.write_text(json.dumps(initial), encoding="utf-8")
            st_before = cfg_path.stat()

            stubs = {
                "filelock": types.SimpleNamespace(FileLock=_DummyLock, Timeout=TimeoutError),
                "module.logger": _stub_logger(),
                "module.config.utils": types.SimpleNamespace(
                    read_file=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
                    write_file=lambda p, d: None,
                ),
                "module.server.i18n": types.SimpleNamespace(
                    I18n=types.SimpleNamespace(load_zh_cn=lambda: {})
                ),
            }
            with patch.dict(os.environ, {"OAS_ROTATION_DIR": str(rot_dir)}), isolated_modules(stubs):
                from module import role_board, role_profiles

                role_profiles.CONFIG = cfg_dir
                role_board._ROLE_CONFIG_SNAPSHOT_CACHE.clear()
                role_board._NEXT_RUN_CACHE.clear()
                role_board._TASK_FLAGS_CACHE.clear()
                role_board._MATRIX_ROLE_CACHE.clear()

                snap1 = role_board._read_role_config_snapshot(pid)
                self.assertFalse(snap1["flags"]["AreaBoss"])

                # Simulate coarse mtime filesystem / fast same-tick write with changed file size
                cfg_path.write_text(json.dumps(updated), encoding="utf-8")
                os.utime(cfg_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))

                flags2 = role_board._read_task_flags(pid)
                runs2 = role_board._read_enabled_task_runs(pid)
                matrix2 = role_board._read_role_matrix_tasks(pid)
                self.assertTrue(flags2["AreaBoss"], "Stale _TASK_FLAGS_CACHE served despite file size change")
                self.assertTrue(flags2["Hunt"], "Stale _TASK_FLAGS_CACHE missed Hunt enable")
                self.assertEqual(len(runs2), 2, "Stale _NEXT_RUN_CACHE served despite file size change")
                self.assertTrue(matrix2["Hunt"]["enable"], "Stale _MATRIX_ROLE_CACHE served despite file size change")


if __name__ == "__main__":
    unittest.main()
