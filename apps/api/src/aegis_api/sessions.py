"""Opaque session credentials are accepted only as bearer tokens by the API."""

from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID

from aegis_core.db import Account, LoginSession, Project
from aegis_core.projects import Unauthorized, verifier
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

ABSOLUTE = timedelta(hours=8)
IDLE = timedelta(minutes=30)


async def issue(db: AsyncSession, account: Account) -> str:
    token = "ses_" + token_urlsafe(32)
    now = datetime.now(UTC)
    db.add(
        LoginSession(
            account_id=account.id,
            verifier=verifier(token),
            expires_at=now + ABSOLUTE,
            idle_until=now + IDLE,
        )
    )
    await db.flush()
    return token


async def current(db: AsyncSession, token: str) -> Account:
    if not token.startswith("ses_"):
        raise Unauthorized
    now = datetime.now(UTC)
    account_id = await db.scalar(
        update(LoginSession)
        .where(
            LoginSession.verifier == verifier(token),
            LoginSession.expires_at > now,
            LoginSession.idle_until > now,
        )
        .values(idle_until=now + IDLE)
        .returning(LoginSession.account_id)
    )
    if account_id is None:
        raise Unauthorized
    account = await db.get(Account, account_id)
    if not account or account.disabled:
        raise Unauthorized
    return account


async def project_permission(
    db: AsyncSession, token: str, project_id: UUID, *, write: bool
) -> UUID:
    account = await current(db, token)
    if account.role not in (
        ("admin", "editor") if write else ("admin", "editor", "viewer")
    ):
        raise HTTPException(403)
    visible = await db.scalar(
        select(Project.id).where(
            Project.id == project_id,
            Project.owner_id == account.owner_id,
            Project.archived_at.is_(None),
        )
    )
    if not visible:
        raise Unauthorized
    return account.id
