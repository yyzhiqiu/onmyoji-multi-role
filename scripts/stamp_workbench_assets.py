#!/usr/bin/env python3
"""Update cache-busting ``?v=<tag>`` query parameters in ``workbench/index.html``.

Only stamps stylesheet, classic script, and top-level ``main.js`` entry URLs;
leaves sub-module ``modulepreload`` URLs untouched so their specifiers stay
identical to relative ES ``import`` statements inside ``workbench/js/``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys

_STAMPED_PATTERN = re.compile(
    r'(\b(?:href|src)="\./(?:css/[a-z0-9_.-]+\.css|js/theme-boot\.js|js/main\.js))(?:\?v=[^"]*)?(")',
    re.IGNORECASE,
)


def default_version_tag(repo_root: Path) -> str:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short=8", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if sha:
            return sha
    except Exception:
        pass
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M")


def stamp_html(html: str, version: str) -> tuple[str, int]:
    tag = re.sub(r"[^A-Za-z0-9_.-]+", "", version.strip())
    if not tag:
        raise ValueError("Version tag must not be empty")
    return _STAMPED_PATTERN.subn(rf"\1?v={tag}\2", html)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stamp ?v=<tag> on Workbench static entry assets.")
    parser.add_argument(
        "--version",
        "-v",
        default="",
        help="Version tag (defaults to short git HEAD SHA or UTC timestamp).",
    )
    parser.add_argument(
        "--file",
        default="",
        help="Target HTML file (defaults to <repo>/workbench/index.html).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[1]
    target = Path(args.file) if args.file else (repo_root / "workbench" / "index.html")
    version = args.version.strip() or default_version_tag(repo_root)

    before = target.read_text(encoding="utf-8")
    after, count = stamp_html(before, version)
    if count == 0:
        print(f"No matching asset URLs found in {target}", file=sys.stderr)
        return 1
    if after != before:
        target.write_text(after, encoding="utf-8")
    print(f"Stamped {count} asset references in {target} with ?v={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
