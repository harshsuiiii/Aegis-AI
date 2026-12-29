"""Manual, project-scoped cleanup of old standalone generation metadata."""

import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .db import EvaluationRow, Regression, Review, Settings, Span, Trace


async def prune(
    db: AsyncSession, project: UUID, days: int, *, apply: bool = False
) -> int:
    if not 1 <= days <= 3650:
        raise ValueError("Retention must be 1 to 3650 days")
    eligible = (
        select(Trace.id)
        .where(
            Trace.project_id == project,
            Trace.kind == "generation",
            Trace.run_id.is_(None),
            Trace.created_at < datetime.now(UTC) - timedelta(days=days),
            ~exists().where(EvaluationRow.trace_id == Trace.id),
            ~exists().where(Review.trace_id == Trace.id),
            ~exists().where(Regression.trace_id == Trace.id),
        )
        .order_by(Trace.created_at, Trace.id)
        .limit(500)
    )
    ids = list(
        await db.scalars(
            eligible.with_for_update(skip_locked=True) if apply else eligible
        )
    )
    if apply and ids:
        await db.execute(
            delete(Span).where(Span.project_id == project, Span.trace_id.in_(ids))
        )
        await db.execute(
            delete(Trace).where(Trace.project_id == project, Trace.id.in_(ids))
        )
    return len(ids)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=UUID)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    engine = Settings().engine()
    try:
        async with async_sessionmaker(engine).begin() as db:
            count = await prune(db, args.project, args.days, apply=args.apply)
        print("Removed" if args.apply else "Eligible", count, "traces in this batch")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
