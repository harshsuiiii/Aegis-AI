from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from aegis_core.db import Review, Span, Trace
from aegis_core.retention import prune
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_experiments import api, credentials


async def test_retention_is_scoped_and_preserves_reviews(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    a, _, write = await credentials(client)
    b, _, other = await credentials(client)
    project = UUID(a.split("=")[1])
    ids = []
    for query, key in ((a, write), (a, write), (a, write), (b, other)):
        result = await client.post(
            api + "/generate" + query,
            headers=key,
            json={"model": "fixture-v1", "prompt": "S-101"},
        )
        ids.append(UUID(result.raise_for_status().json()["trace_id"]))
    expired, reviewed, fresh, foreign = ids
    async with sessions.begin() as db:
        for trace in await db.scalars(
            select(Trace).where(Trace.id.in_([expired, reviewed, foreign]))
        ):
            trace.created_at = datetime.now(UTC) - timedelta(days=31)
        db.add(
            Review(
                project_id=project,
                trace_id=reviewed,
                reviewer="tester",
                label="agree",
                rationale="Reviewed",
            )
        )
    async with sessions.begin() as db:
        with pytest.raises(ValueError):
            await prune(db, project, 0, apply=True)
        assert await prune(db, project, 30) == 1
        assert await db.get(Trace, expired)
        assert await db.scalar(select(Span.id).where(Span.trace_id == expired))
        assert await prune(db, project, 30, apply=True) == 1
        assert await prune(db, project, 30, apply=True) == 0
    async with sessions() as db:
        assert not await db.get(Trace, expired)
        assert not await db.scalar(select(Span.id).where(Span.trace_id == expired))
        assert set(await db.scalars(select(Trace.id).where(Trace.id.in_(ids)))) == {
            reviewed,
            fresh,
            foreign,
        }
