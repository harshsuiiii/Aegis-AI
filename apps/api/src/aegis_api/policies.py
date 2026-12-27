"""Only a project's owner can replace its mandatory checks."""

from uuid import UUID

from aegis_core.db import Policy
from aegis_guardrails.config import Policy as Configuration
from aegis_guardrails.config import parse
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .dependencies import DB, Owned, ReadProject

router = APIRouter(prefix="/api/v1/policies")


class Publication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    yaml: str = Field(min_length=1, max_length=8192)


class Versions(BaseModel):
    items: list[Configuration]
    next_cursor: int | None


async def active(db: AsyncSession, project_id: UUID) -> Configuration | None:
    row = await db.scalar(
        select(Policy)
        .where(Policy.project_id == project_id)
        .order_by(Policy.version.desc())
        .limit(1)
    )
    return Configuration.model_validate(row.config) if row else None


@router.post("", status_code=201)
async def publish(
    body: Publication, project_id: UUID, projects: Owned, db: DB
) -> Configuration:
    await projects.get(project_id, lock=True)
    try:
        config = parse(body.yaml)
    except ValueError as exc:
        raise HTTPException(422) from exc
    current = await active(db, project_id)
    if config.version != (current.version + 1 if current else 1):
        raise HTTPException(409)
    db.add(
        Policy(
            project_id=project_id,
            version=config.version,
            config=config.model_dump(mode="json"),
        )
    )
    await db.flush()
    return config


@router.get("")
async def history(
    project_id: ReadProject,
    db: DB,
    cursor: int | None = Query(None, gt=0, le=2147483647),
    limit: int = Query(25, ge=1, le=100),
) -> Versions:
    query = select(Policy).where(Policy.project_id == project_id)
    if cursor is not None:
        query = query.where(Policy.version < cursor)
    rows = list(
        await db.scalars(query.order_by(Policy.version.desc()).limit(limit + 1))
    )
    return Versions(
        items=[Configuration.model_validate(row.config) for row in rows[:limit]],
        next_cursor=rows[limit - 1].version if len(rows) > limit else None,
    )
