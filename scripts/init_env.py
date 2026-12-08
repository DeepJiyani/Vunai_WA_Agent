"""Add the local database and admin settings to .env if they are missing.

Usage:
    python -m scripts.init_env            # uses .env in the project folder
    python -m scripts.init_env --file PATH

Existing lines are never changed. New secrets are random and are not printed;
read them from .env when you need them.
"""

import argparse
import secrets
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DB_USER = "wa_agent"
DB_HOST = "127.0.0.1"


def _existing_keys(text: str) -> set[str]:
    keys = set()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            keys.add(stripped.split("=", 1)[0].strip())
    return keys


def _read_value(text: str, key: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(f"{key}="):
            return stripped.split("=", 1)[1].strip()
    return None


def missing_lines(text: str) -> list[str]:
    """The lines to append so that every local setting is present."""
    keys = _existing_keys(text)
    password = _read_value(text, "POSTGRES_PASSWORD") or secrets.token_urlsafe(24)
    port = _read_value(text, "POSTGRES_PORT") or "5432"

    wanted = {
        "POSTGRES_PASSWORD": password,
        "DATABASE_URL": f"postgresql://{DB_USER}:{password}@{DB_HOST}:{port}/wa_agent",
        "TEST_DATABASE_URL": f"postgresql://{DB_USER}:{password}@{DB_HOST}:{port}/wa_agent_test",
        "ADMIN_API_KEY": secrets.token_urlsafe(32),
        "DATA_HASH_KEY": secrets.token_urlsafe(32),
    }
    return [f"{key}={value}" for key, value in wanted.items() if key not in keys]


def main() -> None:
    parser = argparse.ArgumentParser(description="Add missing local settings to .env.")
    parser.add_argument("--file", type=Path, default=PROJECT_DIR / ".env")
    args = parser.parse_args()

    path: Path = args.file
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = missing_lines(text)
    if not lines:
        print(f"{path}: nothing to add.")
        return

    block = "\n# Local database and admin access (added by scripts/init_env.py)\n"
    block += "\n".join(lines) + "\n"
    if text and not text.endswith("\n"):
        block = "\n" + block
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(block)
    added = ", ".join(line.split("=", 1)[0] for line in lines)
    print(f"{path}: added {added}.")


if __name__ == "__main__":
    main()
