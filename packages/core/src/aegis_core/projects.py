from datetime import UTC, datetime
from hashlib import sha256
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Owner, Project, ProjectKey

Scope = Literal["read", "write"]


class Missing(Exception):
    """No visible resource."""


class Unauthorized(Exception):
    """Invalid or revoked credential."""


def verifier(token: str) -> str:
    return sha256(token.encode()).hexdigest()


async def provision(db: AsyncSession) -> str:
    token = "own_" + token_urlsafe(32)
    db.add(Owner(verifier=verifier(token)))
    await db.flush()
    return token


async def authenticate(db: AsyncSession, token: str) -> UUID:
    owner = await db.scalar(select(Owner.id).where(Owner.verifier == verifier(token)))
    if owner is None:
        raise Unauthorized
    return owner


async def authorize(
    db: AsyncSession, project_id: UUID, token: str, scope: Scope
) -> UUID:
    key = await db.scalar(
        select(ProjectKey.id)
        .join(Project)
        .where(
            ProjectKey.project_id == project_id,
            ProjectKey.verifier == verifier(token),
            ProjectKey.revoked_at.is_(None),
            Project.archived_at.is_(None),
            ProjectKey.scope == scope,
        )
    )
    if key is None:
        raise Unauthorized
    return key


class Projects:
    def __init__(self, db: AsyncSession, owner_id: UUID):
        self.db = db
        self.owner_id = owner_id
        self.visible = select(Project).where(
            Project.owner_id == owner_id, Project.archived_at.is_(None)
        )

    async def create(self, name: str) -> Project:
        project = Project(owner_id=self.owner_id, name=name)
        self.db.add(project)
        await self.db.flush()
        return project

    async def page(
        self, cursor: UUID | None, limit: int
    ) -> tuple[list[Project], UUID | None]:
        query = self.visible
        if cursor:
            query = query.where(Project.id > cursor)
        rows = list(await self.db.scalars(query.order_by(Project.id).limit(limit + 1)))
        return rows[:limit], rows[limit - 1].id if len(rows) > limit else None

    async def get(self, project_id: UUID, *, lock: bool = False) -> Project:
        query = self.visible.where(Project.id == project_id)
        project = await self.db.scalar(query.with_for_update() if lock else query)
        if project is None:
            raise Missing
        return project

    async def rename(self, project_id: UUID, name: str) -> Project:
        project = await self.get(project_id, lock=True)
        project.name = name
        await self.db.flush()
        return project

    async def archive(self, project_id: UUID) -> None:
        project = await self.get(project_id, lock=True)
        project.archived_at = datetime.now(UTC)
        await self.db.execute(
            update(ProjectKey)
            .where(ProjectKey.project_id == project_id, ProjectKey.revoked_at.is_(None))
            .values(revoked_at=project.archived_at)
        )

    async def issue(self, project_id: UUID, scope: Scope) -> tuple[ProjectKey, str]:
        await self.get(project_id, lock=True)
        token = "prj_" + token_urlsafe(32)
        key = ProjectKey(
            project_id=project_id,
            scope=scope,
            prefix=token[:12],
            verifier=verifier(token),
        )
        self.db.add(key)
        await self.db.flush()
        return key, token

    async def revoke(self, project_id: UUID, key_id: UUID) -> None:
        await self.get(project_id, lock=True)
        revoked = await self.db.scalar(
            update(ProjectKey)
            .where(
                ProjectKey.project_id == project_id,
                ProjectKey.id == key_id,
                ProjectKey.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
            .returning(ProjectKey.id)
        )
        if revoked is None:
            raise Missing
