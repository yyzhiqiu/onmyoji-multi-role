"""Shared test isolation helpers for pure-Python unittest suites.

Ensures tests can safely stub heavy optional dependencies (cv2, numpy,
pydantic, fastapi, filelock, etc.) without leaking mutated entries into
``sys.modules`` across test files or test cases.
"""
from __future__ import annotations

from contextlib import contextmanager
import importlib.util
from pathlib import Path
import sys
from typing import Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]


def repo_path(*parts: str) -> Path:
    return REPO_ROOT.joinpath(*parts)


@contextmanager
def isolated_modules(
    stubs: Mapping[str, object] | None = None,
    *,
    clear_prefixes: Iterable[str] = ("module", "tasks"),
    extra_sys_path: Iterable[str | Path] = (),
):
    """Snapshot and diff-restore ``sys.modules`` and ``sys.path``.

    Unlike ``sys.modules.clear()``, diff-restoring preserves interpreter and
    test-runner internals while evicting every module imported or stubbed
    during the block.
    """
    saved_modules = dict(sys.modules)
    saved_path = list(sys.path)
    prefixes = tuple(clear_prefixes)

    try:
        for p in extra_sys_path:
            ps = str(p)
            if ps not in sys.path:
                sys.path.insert(0, ps)
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))

        for name in list(sys.modules):
            if any(name == pref or name.startswith(pref + ".") for pref in prefixes):
                sys.modules.pop(name, None)

        if stubs:
            for name, mod in stubs.items():
                sys.modules[name] = mod

        yield
    finally:
        for name in list(sys.modules):
            if name not in saved_modules:
                sys.modules.pop(name, None)
        for name, mod in saved_modules.items():
            if sys.modules.get(name) is not mod:
                sys.modules[name] = mod
        sys.path[:] = saved_path


def load_module_from_path(module_name: str, file_path: Path):
    """Load a Python module directly from ``file_path`` under ``module_name``."""
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load spec for {module_name} from {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod
