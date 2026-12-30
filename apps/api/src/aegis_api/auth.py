"""Session lifecycle for the browser gateway. Never return owner or project keys."""

import asyncio
from datetime import UTC, datetime

from aegis_core.db import Account, LoginSession, Project
from aegis_core.projects import Unauthorized, verifier
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete, or_, select

from .accounts import DUMMY, HASHER, USERNAME, verify_password
from .dependencies import DB, Token
from .sessions import ABSOLUTE, current, issue

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(pattern="^" + USERNAME + "$")
    password: SecretStr = Field(min_length=1, max_length=256)


async def throttle(request: Request, username: str) -> None:
    # Bound both targeted failures and the total work spent verifying passwords.
    cache = request.app.state.login_cache
    for key, limit, seconds in (("global", 120, 60), (verifier(username), 8, 300)):
        async with cache.pipeline(transaction=True) as pipe:
            name = "aegis:login:" + key
            pipe.incr(name)
            pipe.expire(name, seconds, nx=True)
            count, _ = await pipe.execute()
        if count > limit:
            raise HTTPException(429)


@router.post("/login")
async def login(body: Credentials, request: Request, db: DB) -> dict[str, str | int]:
    await throttle(request, body.username)
    async with request.app.state.login_slots:
        account = await db.scalar(
            select(Account).where(Account.username == body.username).with_for_update()
        )
        encoded = account.password_hash if account else DUMMY
        password = body.password.get_secret_value()
        valid = await asyncio.to_thread(verify_password, encoded, password)
        if not valid or not account or account.disabled:
            raise Unauthorized
        if HASHER.check_needs_rehash(encoded):
            account.password_hash = await asyncio.to_thread(HASHER.hash, password)
    now = datetime.now(UTC)
    await db.execute(
        delete(LoginSession).where(
            or_(LoginSession.expires_at <= now, LoginSession.idle_until <= now)
        )
    )
    await request.app.state.login_cache.delete("aegis:login:" + verifier(body.username))
    return {
        "token": await issue(db, account),
        "expires_in": int(ABSOLUTE.total_seconds()),
    }


@router.get("/session")
async def identity(db: DB, token: Token) -> dict[str, str]:
    account = await current(db, token)
    return {"username": account.username, "role": account.role}


@router.get("/projects")
async def projects(db: DB, token: Token) -> list[dict[str, str]]:
    account = await current(db, token)
    rows = await db.scalars(
        select(Project)
        .where(Project.owner_id == account.owner_id, Project.archived_at.is_(None))
        .order_by(Project.created_at, Project.id)
    )
    return [{"id": str(p.id), "name": p.name} for p in rows]


@router.post("/logout", status_code=204)
async def logout(db: DB, token: Token) -> None:
    await db.execute(
        delete(LoginSession).where(LoginSession.verifier == verifier(token))
    )
