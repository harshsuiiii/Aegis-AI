import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from aegis_core.db import Job, Outbox, Run, Trace
from aegis_experiments import jobs
from aegis_experiments.service import Experiments
from httpx import AsyncClient
from sqlalchemy import select
from test_experiments import api, credentials, lines


async def launch(
    client: AsyncClient, count: int = 12
) -> tuple[str, dict[str, str], dict[str, str], UUID]:
    query, read, write = await credentials(client)

    async def create(path: str, body: dict[str, object]) -> str:
        response = await client.post(api + path + query, headers=write, json=body)
        assert response.status_code == 201
        return str(response.json()["id"])

    ds = await create("/datasets", {"name": "Queue"})
    version = await create(
        f"/datasets/{ds}/versions",
        {"format": "jsonl", "content": "\n".join(lines[:count])},
    )
    exp = await create("/experiments", {"name": "Jobs"})
    prompt = await create(f"/experiments/{exp}/prompts", {})
    path = f"{api}/experiments/{exp}/runs{query}"
    body = {"version_id": version, "prompt_id": prompt, "model": "fixture-v1"}
    headers = write | {"Idempotency-Key": "first"}
    if count <= 10:
        path += "&queued=true"
    result = await client.post(path, json=body, headers=headers)
    assert result.status_code == 202 and result.json()["status"] == "pending"
    uid = UUID(result.json()["id"])
    assert result.headers["Location"] == f"{api}/jobs/{uid}{query}"
    assert (await client.post(path, json=body, headers=headers)).json() == result.json()
    assert (
        await client.post(path, json=body | {"withhold": ["S-101"]}, headers=headers)
    ).status_code == 409
    return query, read, write, uid


async def expire(sessions: jobs.Sessions, uid: UUID) -> None:
    async with sessions.begin() as db:
        job = await db.get(Job, uid)
        assert job
        job.lease_until = datetime.now(UTC) - timedelta(seconds=1)


async def test_duplicate_completion(
    client: AsyncClient, sessions: jobs.Sessions
) -> None:
    q, r, w, uid = await launch(client, 5)
    sent: list[str] = []
    async with sessions() as db:
        assert await db.get(Outbox, uid)
    assert await jobs.dispatch(sessions, sent.append)
    assert sent == [str(uid)]
    assert not await jobs.dispatch(sessions, sent.append)
    path = f"{api}/jobs/{uid}"
    assert (await client.get(path + q, headers=r)).json()["state"] == "queued"
    await asyncio.gather(jobs.consume(sessions, uid), jobs.consume(sessions, uid))
    await jobs.consume(sessions, uid)
    result = (await client.get(path + q, headers=r)).json()
    assert (
        result["state"] == "completed"
        and result["processed"] == 5
        and result["attempts"] == 1
    )
    assert (await client.post(path + "/cancel" + q, headers=w)).json() == result
    saved = (await client.get(f"{api}/runs/{uid}" + q, headers=r)).json()
    assert saved["summary"]["passes"] == 5 and saved["status"] == "complete"
    rows = (await client.get(f"{api}/runs/{uid}/results" + q, headers=r)).json()[
        "items"
    ]
    assert len(rows) == len({row["trace_id"] for row in rows}) == 5
    metrics = await client.get("/metrics")
    assert metrics.status_code == 200 and "aegis_cases_total" in metrics.text
    assert str(uid) not in metrics.text and q.split("=")[1] not in metrics.text


async def test_lease_fencing(client: AsyncClient, sessions: jobs.Sessions) -> None:
    q, r, _, uid = await launch(client)
    sent: list[str] = []
    assert await jobs.dispatch(sessions, sent.append)
    first = await jobs.claim(sessions, uid)
    assert first and await jobs.advance(sessions, uid, first)
    await expire(sessions, uid)
    assert await jobs.dispatch(sessions, sent.append)
    second = await jobs.claim(sessions, uid)
    assert second and second != first
    assert not await jobs.advance(sessions, uid, first)
    while await jobs.advance(sessions, uid, second):
        pass
    status = (await client.get(f"{api}/jobs/{uid}" + q, headers=r)).json()
    assert (
        status["processed"] == 12
        and status["attempts"] == 2
        and status["state"] == "completed"
    )
    saved = (await client.get(f"{api}/runs/{uid}" + q, headers=r)).json()
    assert saved["summary"]["scheduled"] == 12 and saved["summary"]["unavailable"] == 7


@pytest.mark.parametrize("state", ["pending", "queued", "running"])
async def test_cancel(client: AsyncClient, sessions: jobs.Sessions, state: str) -> None:
    q, r, w, uid = await launch(client)
    other, foreign, foreign_write = await credentials(client)
    path = f"{api}/jobs/{uid}"
    assert (await client.get(path + q, headers=w)).status_code == 401
    assert (await client.get(path + other, headers=foreign)).status_code == 404
    assert (await client.post(path + "/cancel" + q, headers=r)).status_code == 401
    assert (
        await client.post(path + "/cancel" + other, headers=foreign_write)
    ).status_code == 404
    if state != "pending":
        await jobs.dispatch(sessions, lambda _: None)
    token = None
    if state == "running":
        token = await jobs.claim(sessions, uid)
        assert token and await jobs.advance(sessions, uid, token)
    result = (await client.post(path + "/cancel" + q, headers=w)).json()
    assert result["state"] == "cancelled" and result["processed"] == (5 if token else 0)
    if token:
        assert not await jobs.advance(sessions, uid, token)
    await jobs.consume(sessions, uid)
    assert (await client.post(path + "/cancel" + q, headers=w)).json() == result
    assert not await jobs.dispatch(sessions, lambda _: None)
    async with sessions() as db:
        assert (
            len(list(await db.scalars(select(Trace).where(Trace.run_id == uid))))
            == result["processed"]
        )


@pytest.mark.parametrize("failure", ["broker", "worker", "lost"])
async def test_retry_limit(
    client: AsyncClient,
    sessions: jobs.Sessions,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    q, r, _, uid = await launch(client)

    def publish(job_id: str) -> None:
        if failure == "broker":
            raise OSError("sensitive")

    async def broken(*args: object) -> None:
        raise RuntimeError("sensitive")

    monkeypatch.setattr(Experiments, "score", broken)
    for _ in range(3):
        assert await jobs.dispatch(sessions, publish)
        if failure == "worker":
            await jobs.consume(sessions, uid)
        await expire(sessions, uid)
    if failure == "lost":
        assert await jobs.dispatch(sessions, publish)
    assert not await jobs.dispatch(sessions, publish)
    result = await client.get(f"{api}/jobs/{uid}" + q, headers=r)
    assert "sensitive" not in result.text
    assert result.json()["state"] == "failed" and result.json()["attempts"] == 3
    assert result.json()["processed"] == 0


async def test_archive_before_dispatch(
    client: AsyncClient, sessions: jobs.Sessions
) -> None:
    query, read, _, uid = await launch(client)
    pid = query.split("=")[1]
    assert (await client.delete(f"{api}/projects/{pid}")).status_code == 204
    sent: list[str] = []
    assert await jobs.dispatch(sessions, sent.append)
    assert not sent
    async with sessions() as db:
        job = await db.get(Job, uid)
        assert job and job.state == "cancelled" and job.attempts == 0
    assert (
        await client.get(f"{api}/jobs/{uid}" + query, headers=read)
    ).status_code == 401


async def test_chunk_rollback(
    client: AsyncClient,
    sessions: jobs.Sessions,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    q, r, _, uid = await launch(client)
    sent: list[str] = []
    await jobs.dispatch(sessions, sent.append)
    original = Experiments.finish

    async def interrupt(self: Experiments, saved: Run) -> None:
        await original(self, saved)
        raise RuntimeError("sensitive fault text")

    with monkeypatch.context() as patch:
        patch.setattr(Experiments, "finish", interrupt)
        await jobs.consume(sessions, uid)
    async with sessions() as db:
        job = await db.get(Job, uid)
        assert job and job.state == "pending" and job.processed == 10
        assert (
            len(list(await db.scalars(select(Trace).where(Trace.run_id == uid)))) == 10
        )
    await expire(sessions, uid)
    await jobs.dispatch(sessions, sent.append)
    await jobs.consume(sessions, uid)
    job_response = (await client.get(f"{api}/jobs/{uid}" + q, headers=r)).json()
    assert job_response["state"] == "completed" and job_response["processed"] == 12
    assert "job.chunk" in caplog.text and "sensitive fault text" not in caplog.text
