"""Small SSH/SFTP helper driven by app/key.ini.

Usage:
    python scripts/remote.py exec "uname -a"
    python scripts/remote.py put local/file remote/path
    python scripts/remote.py get remote/path local/file
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
KEY_FILE = ROOT / "app" / "key.ini"


def load_creds() -> tuple[str, str, int, str]:
    raw = KEY_FILE.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"ssh\b[^\n]*?([\w.-]+)@([\w.-]+)", raw)
    if not m:
        raise SystemExit("could not find 'ssh user@host' in app/key.ini")
    user, host = m.group(1), m.group(2)
    port = 22
    line = next((ln for ln in raw.splitlines() if "ssh" in ln and "@" in ln), "")
    pm = re.search(r"(?:-p\s*|port\s*[=:]\s*)(\d+)", line, re.I)
    if pm:
        port = int(pm.group(1))
    pw = ""
    km = re.search(r"(?:密码|password|passwd|pwd)\s*[:：=]\s*(\S+)", raw, re.I)
    if km:
        pw = km.group(1)
    return user, host, port, pw


def connect() -> paramiko.SSHClient:
    user, host, port, pw = load_creds()
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        host,
        port=port,
        username=user,
        password=pw if pw else None,
        look_for_keys=False,
        allow_agent=False,
        timeout=25,
        banner_timeout=25,
        auth_timeout=25,
    )
    return client


def run(client: paramiko.SSHClient, command: str, timeout: float | None = 300) -> int:
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if out:
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    return code


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_exec = sub.add_parser("exec")
    p_exec.add_argument("command")
    p_exec.add_argument("--timeout", type=float, default=300)
    p_put = sub.add_parser("put")
    p_put.add_argument("local")
    p_put.add_argument("remote")
    p_get = sub.add_parser("get")
    p_get.add_argument("remote")
    p_get.add_argument("local")
    args = ap.parse_args()

    client = connect()
    try:
        if args.cmd == "exec":
            sys.exit(run(client, args.command, args.timeout))
        sftp = client.open_sftp()
        if args.cmd == "put":
            sftp.put(args.local, args.remote)
            print(f"uploaded {args.local} -> {args.remote}")
        elif args.cmd == "get":
            sftp.get(args.remote, args.local)
            print(f"downloaded {args.remote} -> {args.local}")
    finally:
        client.close()


if __name__ == "__main__":
    main()
