#!/usr/bin/env python3
"""生成 web-control 使用的 scrypt 认证凭据文件（deploy/secrets/web-auth.json）。

用法：
    python3 deploy/init-auth.py --username admin
"""
import argparse
import getpass
import hashlib
import json
import os
import secrets
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate scrypt credentials for web-control.")
    parser.add_argument("--username", default="admin", help="Web workbench login username (default: admin)")
    parser.add_argument("--password", default=None, help="Password (omit to prompt securely)")
    parser.add_argument(
        "--output",
        default=str(Path(__file__).resolve().parent / "secrets" / "web-auth.json"),
        help="Output JSON path (default: deploy/secrets/web-auth.json)",
    )
    args = parser.parse_args()

    password = args.password
    if password is None:
        password = getpass.getpass(f"Set password for '{args.username}': ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise SystemExit("Error: passwords do not match.")
    if len(password) < 8:
        raise SystemExit("Error: please use a password with at least 8 characters.")

    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    payload = {
        "username": args.username,
        "salt": salt.hex(),
        "password_hash": digest.hex(),
        "session_key": secrets.token_hex(32),
    }

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(out, 0o600)
    print(f"Wrote credentials to {out} (mode 0600)")


if __name__ == "__main__":
    main()
