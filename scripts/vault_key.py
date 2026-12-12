"""The vault's master key: create it, rotate it, check it. Never prints a key.

Usage:
    python -m scripts.vault_key --new       # write VAULT_MASTER_KEY into .env (once)
    python -m scripts.vault_key --status    # which master key wraps how many user keys
    python -m scripts.vault_key --rotate    # a new master key; re-wraps every user key

Keep one offline copy of VAULT_MASTER_KEY (a password manager or paper). Without it the
vault cannot be read, and nobody can recover it. After --rotate, replace that copy and
restart the API and the worker.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg

from app.vault.crypto import MasterKey, new_master_key_text
from app.vault.service import Vault

PROJECT_DIR = Path(__file__).resolve().parent.parent
KEY = "VAULT_MASTER_KEY"
OLD = "VAULT_MASTER_KEY_OLD"


def read_value(text: str, key: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(f"{key}="):
            return stripped.split("=", 1)[1].strip()
    return ""


def set_value(text: str, key: str, value: str | None) -> str:
    """``text`` with ``key`` set to ``value`` (added if missing); None removes the line."""
    lines = text.splitlines()
    out: list[str] = []
    done = False
    for line in lines:
        if line.strip().startswith(f"{key}="):
            if value is not None and not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(line)
    if value is not None and not done:
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n"


def new_key(path: Path) -> int:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if read_value(text, KEY):
        print(f"{path}: {KEY} is already set; nothing changed. Use --rotate for a new one.")
        return 1
    key = new_master_key_text()
    path.write_text(set_value(text, KEY, key), encoding="utf-8", newline="\n")
    print(
        f"{path}: {KEY} written (ID {MasterKey.from_text(key).id.hex()}).\n"
        f"Now copy the {KEY} line from .env to one safe offline place. Without it the "
        "vault cannot be read. Then restart the API and the worker."
    )
    return 0


async def _connect(text: str) -> asyncpg.Connection:
    dsn = read_value(text, "DATABASE_URL")
    if not dsn:
        raise SystemExit("DATABASE_URL is not set in .env")
    return await asyncpg.connect(dsn, timeout=10)


async def status(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    current = read_value(text, KEY)
    if not current:
        print(f"{KEY} is not set. Run: python -m scripts.vault_key --new")
        return 1
    vault = Vault(
        MasterKey.from_text(current),
        MasterKey.from_text(read_value(text, OLD)) if read_value(text, OLD) else None,
    )
    print(f"Current master key ID: {vault.master.id.hex()}")
    if vault.old:
        print(f"Old master key ID (rotation not finished): {vault.old.id.hex()}")
    conn = await _connect(text)
    try:
        from app.db.repos import vault as repo

        counts = await repo.master_ids(conn)
        unknown = await vault.unknown_master_ids(conn)
    finally:
        await conn.close()
    for master_id, n in sorted(counts.items()):
        print(f"  {master_id.hex()}: {n} user key(s)")
    if unknown:
        print(
            "Some user keys are wrapped by a master key that is not set: their secrets "
            "cannot be read until that key is back in .env."
        )
        return 1
    return 0


async def rotate(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    current = read_value(text, KEY)
    if not current:
        print(f"{KEY} is not set; nothing to rotate.")
        return 1
    if not read_value(text, OLD):
        # Step 1: the current key becomes the old one, a new key the current one.
        text = set_value(set_value(text, OLD, current), KEY, new_master_key_text())
        path.write_text(text, encoding="utf-8", newline="\n")
    vault = Vault(
        MasterKey.from_text(read_value(text, KEY)), MasterKey.from_text(read_value(text, OLD))
    )
    conn = await _connect(text)
    try:
        async with conn.transaction():
            moved = await vault.rotate(conn)
    finally:
        await conn.close()
    # Step 2: every user key is under the new master key; the old one is no longer needed.
    path.write_text(set_value(text, OLD, None), encoding="utf-8", newline="\n")
    print(
        f"Re-wrapped {moved} user key(s) under the new master key (ID {vault.master.id.hex()}).\n"
        f"Replace your offline copy with the new {KEY} line from .env, then restart the "
        "API and the worker."
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Create, rotate or check the vault's master key.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--new", action="store_true")
    group.add_argument("--status", action="store_true")
    group.add_argument("--rotate", action="store_true")
    parser.add_argument("--file", type=Path, default=PROJECT_DIR / ".env")
    args = parser.parse_args()
    if args.new:
        sys.exit(new_key(args.file))
    sys.exit(asyncio.run(status(args.file) if args.status else rotate(args.file)))


if __name__ == "__main__":
    main()
