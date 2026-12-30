from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated
from uuid import UUID

from aegis_core.projects import Projects, Scope, Unauthorized, authenticate, authorize
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from .sessions import current, project_permission


class Name(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)


async def session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions.begin() as db:
        yield db


DB = Annotated[AsyncSession, Depends(session, scope="function")]


def bearer(
    auth: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
) -> str:
    if not auth:
        raise Unauthorized
    return auth.credentials


Token = Annotated[str, Depends(bearer)]


async def owner(db: DB, token: Token) -> Projects:
    if token.startswith("ses_"):
        account = await current(db, token)
        if account.role != "admin":
            raise HTTPException(403)
        return Projects(db, account.owner_id)
    return Projects(db, await authenticate(db, token))


def require_key(scope: Scope) -> Callable[[AsyncSession, str, UUID], Awaitable[UUID]]:
    async def check(db: DB, token: Token, project_id: UUID) -> UUID:
        if token.startswith("ses_"):
            await project_permission(db, token, project_id, write=scope == "write")
            return project_id
        return await authorize(db, project_id, token, scope)

    return check


Owned = Annotated[Projects, Depends(owner)]


def project_access(scope: Scope) -> Callable[[Request, str, UUID], Awaitable[UUID]]:

    async def resolve(request: Request, token: Token, project_id: UUID) -> UUID:
        # Release the auth connection before any provider wait.
        async with request.app.state.sessions.begin() as db:
            if token.startswith("ses_"):
                request.state.account_id = await project_permission(
                    db,
                    token,
                    project_id,
                    write=scope == "write" or request.method != "GET",
                )
            else:
                await authorize(db, project_id, token, scope)
        return project_id

    return resolve


ReadProject = Annotated[UUID, Depends(project_access("read"))]
WriteProject = Annotated[UUID, Depends(project_access("write"))]
