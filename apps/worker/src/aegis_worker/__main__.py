"""Run one bounded local Celery worker and an outbox relay."""

import asyncio
import logging
import os
from pathlib import Path
from threading import Event, Thread
from uuid import UUID

from aegis_core.db import Settings
from aegis_experiments.jobs import consume, dispatch
from celery import Celery  # type: ignore[import-untyped]
from celery.signals import heartbeat_sent  # type: ignore[import-untyped]
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

logger = logging.getLogger(__name__)
settings = Settings()
app = Celery("aegis", broker=settings.redis_url.get_secret_value())
app.conf.update(
    task_default_queue="aegis.runs.v1",
    accept_content=["json"],
    task_serializer="json",
    task_ignore_result=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={
        "socket_timeout": 3,
        "socket_connect_timeout": 3,
        "visibility_timeout": 120,
    },
    task_publish_retry=False,
    worker_enable_remote_control=False,
)


async def execute(job_id: UUID) -> None:
    engine = settings.engine()
    try:
        await consume(async_sessionmaker(engine), job_id)
    finally:
        await engine.dispose()


def perform(job_id: str) -> None:
    try:
        asyncio.run(execute(UUID(job_id)))
    except (SQLAlchemyError, OSError, TimeoutError, ValueError):
        logger.error("Job unavailable. Reconciliation will check expired leases.")


task = app.task(name="aegis.run.v1")(perform)


def publish(job_id: str) -> None:
    task.apply_async(args=[job_id], retry=False)


async def relay(done: Event) -> None:
    engine = settings.engine()
    sessions = async_sessionmaker(engine)
    try:
        while not done.is_set():
            try:
                if await dispatch(sessions, publish):
                    continue
            except (SQLAlchemyError, OSError, TimeoutError):
                logger.error("Outbox unavailable")
            await asyncio.sleep(0.5)
    finally:
        await engine.dispose()


def heartbeat(**kwargs: object) -> None:
    Path("/tmp/aegis-heartbeat").touch()


def main() -> None:
    if os.getenv("AEGIS_PACKAGED") == "1":
        heartbeat_sent.connect(heartbeat)
    done = Event()
    thread = Thread(target=lambda: asyncio.run(relay(done)), daemon=True)
    thread.start()
    try:
        app.worker_main(
            [
                "worker",
                "--pool=threads",
                "--concurrency=2",
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
            ]
        )
    finally:
        done.set()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
