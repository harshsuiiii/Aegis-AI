"""Postgres is authoritative. A Celery message is only a wake-up by UUID."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from aegis_core.db import Job, Outbox, Project, PromptVersion, Run, Snapshot
from aegis_gateway.providers import BASELINE, CANDIDATE, Fixture, Options, Route
from opentelemetry.trace import StatusCode
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .catalog import Catalog, Start
from .service import Experiments, list_ids
from .telemetry import tracer

Sessions = async_sessionmaker[AsyncSession]
ACTIVE = ("pending", "queued", "running")
LEASE = timedelta(seconds=60)
MAX_ATTEMPTS = 3
CHUNK = 5


class Progress(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    state: str
    total: int
    processed: int
    attempts: int
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


async def stop(
    db: AsyncSession, job: Job, state: str, error: str | None = None
) -> None:
    job.state = state
    job.error_code = error
    job.token = None
    job.lease_until = None
    job.finished_at = datetime.now(UTC)
    run = await Catalog(db, job.project_id).get(Run, job.id)
    if state != "completed":
        run.status = state
        run.finished_at = job.finished_at


async def cancel(db: AsyncSession, project_id: UUID, job_id: UUID) -> Progress:
    job = await Catalog(db, project_id).get(Job, job_id, lock=True)
    if job.state in ACTIVE:
        await stop(db, job, "cancelled")
    return Progress.model_validate(job)


async def accessible(db: AsyncSession, job: Job) -> bool:
    active = await db.scalar(
        select(Project.id)
        .where(Project.id == job.project_id, Project.archived_at.is_(None))
        .with_for_update(read=True)
    )
    if not active:
        await stop(db, job, "cancelled", "archived")
    return bool(active)


async def dispatch(sessions: Sessions, publish: Callable[[str], None]) -> bool:
    """Republish lost deliveries or expired leases. Skip rows held by other dispatchers."""
    async with sessions.begin() as db:
        row = (
            await db.execute(
                select(Job, Outbox)
                .join(Outbox, Outbox.id == Job.id)
                .where(
                    Job.state.in_(ACTIVE),
                    or_(Job.lease_until.is_(None), Job.lease_until <= func.now()),
                )
                .order_by(Job.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).first()
        if row is None:
            return False
        job, entry = row
        if not await accessible(db, job):
            return True
        if job.attempts >= MAX_ATTEMPTS:
            await stop(db, job, "failed", "lease_expired")
            return True
        job.token = None
        job.attempts += 1
        with tracer.start_as_current_span(
            "outbox.publish", attributes={"run_id": str(job.id)}, record_exception=False
        ) as span:
            try:
                await asyncio.to_thread(publish, str(job.id))
            except Exception:  # noqa: BLE001 - broker errors may contain connection details
                span.set_status(StatusCode.ERROR)
                entry.failures += 1
                await retry(db, job, "broker_error")
                return True
        entry.dispatched_at = datetime.now(UTC)
        job.lease_until = entry.dispatched_at + LEASE
        job.state = "queued"
        job.error_code = None
        (await Catalog(db, job.project_id).get(Run, job.id)).status = "queued"
        return True


async def retry(db: AsyncSession, job: Job, reason: str) -> None:
    if job.attempts >= MAX_ATTEMPTS:
        await stop(db, job, "failed", reason)
        return
    job.state = "pending"
    job.error_code = reason
    job.lease_until = datetime.now(UTC) + timedelta(seconds=2**job.attempts)
    job.token = None
    (await Catalog(db, job.project_id).get(Run, job.id)).status = "pending"


async def claim(sessions: Sessions, job_id: UUID) -> UUID | None:
    async with sessions.begin() as db:
        job = await db.get(Job, job_id, with_for_update=True)
        now = datetime.now(UTC)
        if (
            not job
            or job.state != "queued"
            or not job.lease_until
            or job.lease_until <= now
            or not await accessible(db, job)
        ):
            return None
        job.token = uuid4()
        job.started_at = job.started_at or now
        job.lease_until = now + LEASE
        job.state = "running"
        (await Catalog(db, job.project_id).get(Run, job.id)).status = "running"
        return job.token


async def advance(sessions: Sessions, job_id: UUID, token: UUID) -> bool:
    """Commit results, cursor and lease renewal together. Only the current claimant may write."""
    async with sessions.begin() as db:
        job = await db.get(Job, job_id, with_for_update=True)
        if (
            not job
            or job.state != "running"
            or job.token != token
            or not job.lease_until
            or job.lease_until <= datetime.now(UTC)
            or not await accessible(db, job)
        ):
            return False
        service = Experiments(db, job.project_id)
        saved = await service.get(Run, job.id)
        manifest = saved.manifest
        body = Start.model_validate(
            {
                k: manifest[k]
                for k in ("version_id", "prompt_id", "model", "filters", "withhold")
            }
        )
        snapshot = await service.get(Snapshot, saved.version_id)
        prompt = await service.get(PromptVersion, saved.prompt_id)
        records = await service.records(snapshot, body.filters)
        if (
            [r.case_id for r in records] != list_ids(saved)
            or len(records) != job.total
            or snapshot.digest != manifest["snapshot_digest"]
        ):
            raise ValueError("Invalid manifest")
        chunk = records[job.processed : job.processed + CHUNK]
        route = Route(Fixture(BASELINE if body.model == "fixture-v1" else CANDIDATE))
        options = Options.model_validate(
            {"attempts": manifest["attempts"], "timeout": manifest["timeout_seconds"]}
        )
        with tracer.start_as_current_span("job.chunk", record_exception=False):
            async with asyncio.timeout(30):
                await service.score(saved, body, route, options, chunk, prompt)
        job.processed += len(chunk)
        if job.processed == job.total:
            await service.finish(saved)
            await stop(db, job, "completed")
            return False
        job.lease_until = datetime.now(UTC) + LEASE
        return True


async def consume(sessions: Sessions, job_id: UUID) -> None:
    token = await claim(sessions, job_id)
    if token is None:
        return
    try:
        with tracer.start_as_current_span(
            "job.execute", attributes={"run_id": str(job_id)}, record_exception=False
        ):
            while await advance(sessions, job_id, token):
                await asyncio.sleep(0)
    except Exception:  # noqa: BLE001 - persist only a safe category
        async with sessions.begin() as db:
            job = await db.get(Job, job_id, with_for_update=True)
            if job and job.token == token:
                await retry(db, job, "execution_error")
