"""Helpers for reading the modular workbench assets in Python contract tests."""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def workbench_root() -> Path:
    primary = REPO_ROOT / "workbench"
    if (primary / "index.html").is_file():
        return primary
    return REPO_ROOT / "ops-workbench"


def workbench_files(root: Path | None = None) -> list[Path]:
    base = root or workbench_root()
    files: list[Path] = []
    index_html = base / "index.html"
    if index_html.is_file():
        files.append(index_html)
    css_dir = base / "css"
    if css_dir.is_dir():
        files.extend(sorted(css_dir.rglob("*.css")))
    js_dir = base / "js"
    if js_dir.is_dir():
        files.extend(sorted(js_dir.rglob("*.js")))
    return files


def read_workbench_html(root: Path | None = None) -> str:
    base = root or workbench_root()
    return (base / "index.html").read_text(encoding="utf-8")


def read_workbench_bundle(root: Path | None = None) -> str:
    """Return concatenated text of workbench/index.html + css/**/*.css + js/**/*.js."""
    parts = [p.read_text(encoding="utf-8") for p in workbench_files(root)]
    return "\n".join(parts)
