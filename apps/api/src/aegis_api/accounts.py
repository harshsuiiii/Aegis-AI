"""Operator-managed accounts. Only the owner credential can enrol a workspace."""

import argparse
import asyncio
import json
import os
import re
import sys
from getpass import getpass
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID

from aegis_core.db import Account, LoginSession, Settings
from aegis_core.projects import authenticate
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

ROLES = ("admin", "editor", "viewer")
USERNAME = r"[a-z0-9][a-z0-9_.-]{2,63}"
HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
DUMMY = HASHER.hash(token_urlsafe(32))


def verify_password(encoded: str, password: str) -> bool:
    try:
        return HASHER.verify(encoded, password)
    except VerificationError:
        return False


def validate_password(username: str, password: str) -> None:
    if (
        not 15 <= len(password) <= 256
        or len(set(password)) < 5
        or username in password.lower()
    ):
        raise ValueError(
            "Use 15–256 characters, avoid repetitive text and omit the username."
        )


async def manage(
    db: AsyncSession,
    owner_id: UUID,
    action: str,
    username: str,
    role: str | None = None,
    password: str | None = None,
) -> None:
    username = username.strip().lower()
    if not re.fullmatch(USERNAME, username):
        raise ValueError(
            "Use 3–64 letters, digits, dots, underscores or hyphens, starting with a letter or digit."
        )
    if action in ("create", "role") and role not in ROLES:
        raise ValueError("Supply --role admin, editor or viewer")
    encoded = ""
    if action in ("create", "reset"):
        validate_password(username, password or "")
        encoded = await asyncio.to_thread(HASHER.hash, password or "")
    account = await db.scalar(
        select(Account).where(Account.username == username).with_for_update()
    )
    if action == "create":
        if account:
            raise ValueError("Username unavailable")
        db.add(
            Account(
                owner_id=owner_id, username=username, password_hash=encoded, role=role
            )
        )
        await db.flush()
        return
    if not account or account.owner_id != owner_id:
        raise ValueError("Account unavailable in this workspace")
    if action == "reset":
        account.password_hash = encoded
        account.disabled = False
    elif action == "disable":
        account.disabled = True
    elif action == "role" and role:
        account.role = role
    elif action != "revoke":
        raise ValueError("Unknown account operation")
    await db.execute(delete(LoginSession).where(LoginSession.account_id == account.id))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("create", "role", "disable", "reset", "revoke")
    )
    parser.add_argument("username")
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument(
        "--seeded",
        action="store_true",
        help="Use the local seed owner's private configuration",
    )
    args = parser.parse_args()
    owner = os.getenv("AEGIS_OWNER")
    if args.seeded:
        if os.getenv("AEGIS_PACKAGED") == "1":
            config = Path("/private/dashboard.json").read_text(encoding="utf8")
        else:
            config = (
                Path(".cache/seed.env")
                .read_text(encoding="utf8")
                .strip()
                .removeprefix("AEGIS_DASHBOARD='")
                .removesuffix("'")
            )
        owner = json.loads(config)["owner"]
    if not owner:
        parser.error("Set AEGIS_OWNER privately or use --seeded")
    password = None
    if args.action in ("create", "reset"):
        if not sys.stdin.isatty():
            parser.error("Use an interactive terminal for password entry")
        password = getpass("New password: ")
        if password != getpass("Confirm password: "):
            parser.error("Passwords differ")
    engine = Settings().engine()
    try:
        async with async_sessionmaker(engine).begin() as db:
            await manage(
                db,
                await authenticate(db, owner),
                args.action,
                args.username,
                args.role,
                password,
            )
        print("Account operation completed.")
    except ValueError as exc:
        parser.error(str(exc))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
