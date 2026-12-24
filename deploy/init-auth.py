#!/usr/bin/env python3
"""生成 web-control 使用的 scrypt 认证凭据与内部引擎共享令牌。

用法：
    python3 deploy/init-auth.py --username admin
    printf '%s\n' "$PASSWORD" | python3 deploy/init-auth.py --username admin --password-stdin
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

DEFAULT_SCRYPT_N = 65536
DEFAULT_SCRYPT_R = 8
DEFAULT_SCRYPT_P = 1
DEFAULT_WEB_CONTROL_UID = 10001


def compute_scrypt_maxmem(n: int, r: int, p: int) -> int:
    required = 128 * max(1, int(r)) * max(1, int(n)) + 16 * 1024 * 1024
    return min(max(32 * 1024 * 1024, required), 512 * 1024 * 1024)


def atomic_write_secret(path: Path, content: str, *, mode: int = 0o600) -> None:
    """Atomically write a secret file with 0o600 permissions from creation (zero TOCTOU window)."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp_path = path.parent / f'.{path.name}.{secrets.token_hex(8)}.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(tmp_path), flags, mode)
    try:
        if hasattr(os, 'fchmod'):
            os.fchmod(fd, mode)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def build_auth_payload(
    username: str,
    password: str,
    *,
    scrypt_n: int = DEFAULT_SCRYPT_N,
    scrypt_r: int = DEFAULT_SCRYPT_R,
    scrypt_p: int = DEFAULT_SCRYPT_P,
) -> dict:
    if len(password) < 8:
        raise ValueError('Password must be at least 8 characters long.')
    salt = secrets.token_bytes(16)
    maxmem = compute_scrypt_maxmem(scrypt_n, scrypt_r, scrypt_p)
    digest = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=scrypt_n,
        r=scrypt_r,
        p=scrypt_p,
        maxmem=maxmem,
        dklen=32,
    )
    return {
        'username': username,
        'salt': salt.hex(),
        'password_hash': digest.hex(),
        'scrypt_n': int(scrypt_n),
        'scrypt_r': int(scrypt_r),
        'scrypt_p': int(scrypt_p),
        'session_key': secrets.token_hex(32),
    }


def _apply_ownership(path: Path, uid: int | None, gid: int | None) -> None:
    if uid is None and gid is None:
        return
    target_uid = -1 if uid is None else int(uid)
    target_gid = -1 if gid is None else int(gid)
    try:
        os.chown(path, target_uid, target_gid)
    except PermissionError:
        disp_uid = DEFAULT_WEB_CONTROL_UID if uid is None else uid
        disp_gid = disp_uid if gid is None else gid
        print(
            f'Note: insufficient privilege to chown {path}. Run as root: '
            f'sudo chown {disp_uid}:{disp_gid} {path}',
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description='Generate scrypt credentials for web-control.')
    parser.add_argument('--username', default='admin', help='Web workbench login username (default: admin)')
    parser.add_argument(
        '--password-stdin',
        action='store_true',
        help='Read password securely from stdin (first line, trailing newline stripped)',
    )
    parser.add_argument(
        '--password',
        default=None,
        help='[DEPRECATED] Password on CLI (exposes secret in process list/history; prefer --password-stdin)',
    )
    parser.add_argument(
        '--output',
        default=str(Path(__file__).resolve().parent / 'secrets' / 'web-auth.json'),
        help='Output JSON path (default: deploy/secrets/web-auth.json)',
    )
    parser.add_argument(
        '--engine-token-output',
        default=None,
        help='Optional output path for ENGINE_INTERNAL_TOKEN (default: <output-dir>/engine-internal-token)',
    )
    parser.add_argument(
        '--no-engine-token',
        action='store_true',
        help='Skip generating the engine-internal-token file',
    )
    parser.add_argument('--scrypt-n', type=int, default=DEFAULT_SCRYPT_N, help=f'scrypt N (default: {DEFAULT_SCRYPT_N})')
    parser.add_argument('--scrypt-r', type=int, default=DEFAULT_SCRYPT_R, help=f'scrypt r (default: {DEFAULT_SCRYPT_R})')
    parser.add_argument('--scrypt-p', type=int, default=DEFAULT_SCRYPT_P, help=f'scrypt p (default: {DEFAULT_SCRYPT_P})')
    parser.add_argument(
        '--uid',
        type=int,
        default=None,
        help=f'Optional owner UID for web-auth.json (web-control container runs as UID {DEFAULT_WEB_CONTROL_UID})',
    )
    parser.add_argument(
        '--gid',
        type=int,
        default=None,
        help=f'Optional owner GID for web-auth.json (web-control container runs as GID {DEFAULT_WEB_CONTROL_UID})',
    )
    args = parser.parse_args(argv)

    if args.password is not None and args.password_stdin:
        raise SystemExit('Error: cannot specify both --password and --password-stdin.')

    if args.password_stdin:
        password = sys.stdin.readline().rstrip('\r\n')
    elif args.password is not None:
        print(
            'Warning: --password is deprecated because CLI arguments are visible in process lists '
            'and shell history. Use --password-stdin or interactive prompt instead.',
            file=sys.stderr,
        )
        password = args.password
    else:
        password = getpass.getpass(f"Set password for '{args.username}': ")
        confirm = getpass.getpass('Confirm password: ')
        if password != confirm:
            raise SystemExit('Error: passwords do not match.')

    try:
        payload = build_auth_payload(
            args.username,
            password,
            scrypt_n=args.scrypt_n,
            scrypt_r=args.scrypt_r,
            scrypt_p=args.scrypt_p,
        )
    except ValueError as exc:
        raise SystemExit(f'Error: {exc}')

    out = Path(args.output)
    atomic_write_secret(out, json.dumps(payload, indent=2) + '\n', mode=0o600)
    _apply_ownership(out, args.uid, args.gid)
    print(f'Wrote credentials to {out} (mode 0600, scrypt n={args.scrypt_n} r={args.scrypt_r} p={args.scrypt_p})')
    if args.uid is None and args.gid is None:
        print(
            f'Tip: web-control runs as UID {DEFAULT_WEB_CONTROL_UID}; if Docker cannot read {out}, run:\n'
            f'  sudo chown {DEFAULT_WEB_CONTROL_UID}:{DEFAULT_WEB_CONTROL_UID} {out}'
        )

    if not args.no_engine_token:
        token_out = Path(args.engine_token_output) if args.engine_token_output else (out.parent / 'engine-internal-token')
        engine_token = secrets.token_hex(32)
        atomic_write_secret(token_out, engine_token + '\n', mode=0o600)
        print(f'Wrote ENGINE_INTERNAL_TOKEN to {token_out} (mode 0600)')
        print(
            'Add to deploy/.env to enable zero-trust Caddy -> engine authentication:\n'
            f'  ENGINE_INTERNAL_TOKEN=$(cat {token_out})'
        )


if __name__ == '__main__':
    main()
