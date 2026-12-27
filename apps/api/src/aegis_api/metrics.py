"""Read cumulative local metrics from committed rows across processes."""

from aegis_experiments.jobs import ACTIVE
from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def render(db: AsyncSession) -> bytes:
    registry = CollectorRegistry()
    states = Gauge("aegis_jobs", "Current jobs by state", ["state"], registry=registry)
    for state in (*ACTIVE, "completed", "failed", "cancelled"):
        states.labels(state).set(0)
    for state, count in await db.execute(
        text("SELECT state,count(*) FROM jobs GROUP BY state")
    ):
        states.labels(state).set(count)
    totals = (
        await db.execute(
            text("""
        SELECT count(*) FILTER (WHERE state IN ('pending','queued')) AS depth,
            coalesce(sum(processed),0) AS cases,
            count(*) FILTER (WHERE state='failed') AS failed,
            count(finished_at) AS ended,
            coalesce(sum(extract(epoch FROM finished_at-created_at)),0) AS elapsed,
            coalesce(sum(greatest(attempts-1,0)),0) AS retries
        FROM jobs
    """)
        )
    ).one()
    Gauge(
        "aegis_queue_depth", "Logical runs awaiting execution", registry=registry
    ).set(totals.depth)
    usage = (
        await db.execute(
            text("""
        SELECT count(*) AS requests,count(error_code) AS errors,
            coalesce(sum(input_tokens),0) AS inputs,coalesce(sum(output_tokens),0) AS outputs,
            coalesce(sum(cost_usd),0) AS spend,count(*)-count(cost_usd) AS unpriced,
            coalesce(sum(duration_ms),0) AS elapsed
        FROM traces WHERE kind='generation'
    """)
        )
    ).one()
    for name, help_text, value in (
        ("cases", "Queued cases committed", totals.cases),
        ("job_failures", "Jobs that exhausted retries", totals.failed),
        ("job_retries", "Repeat dispatch attempts", totals.retries),
        ("jobs_ended", "Terminal jobs including cancellations", totals.ended),
        (
            "job_seconds",
            "Total terminal job latency including queue time",
            totals.elapsed,
        ),
        ("requests", "Generation requests", usage.requests),
        ("errors", "Generation errors", usage.errors),
        ("request_seconds", "Total generation latency", usage.elapsed / 1000),
        ("input_tokens", "Reported input tokens", usage.inputs),
        ("output_tokens", "Reported output tokens", usage.outputs),
        ("cost_usd", "Reported provider spend", usage.spend),
        ("unpriced", "Generation requests without cost", usage.unpriced),
    ):
        Counter("aegis_" + name, help_text, registry=registry).inc(float(value))
    return generate_latest(registry)
