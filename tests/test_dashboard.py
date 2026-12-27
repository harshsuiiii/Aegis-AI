from uuid import UUID

from aegis_core.db import Review
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_experiments import api, credentials, five
from test_guardrails import sample


async def test_replay_and_blind_reviews(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    q, read, write = await credentials(client)
    other, foreign, foreign_write = await credentials(client)

    async def create(path: str, body: dict[str, object]) -> str:
        res = await client.post(
            api + path + q, headers=write | {"Idempotency-Key": "dashboard"}, json=body
        )
        assert res.status_code == 201
        return str(res.json()["id"])

    ds = await create("/datasets", {"name": "Review"})
    v = await create(f"/datasets/{ds}/versions", {"format": "jsonl", "content": five})
    exp = await create("/experiments", {"name": "Review"})
    prompt = await create(f"/experiments/{exp}/prompts", {})
    run = await create(
        f"/experiments/{exp}/runs",
        {"model": "fixture-candidate-v1", "version_id": v, "prompt_id": prompt},
    )
    url = api + "/reviews"
    queue = (await client.get(url + q + "&reviewer=amber", headers=read)).json()
    assert len(queue["items"]) == 5
    assert (await client.get(url + other + "&reviewer=amber", headers=foreign)).json()[
        "items"
    ] == []
    case = next(item for item in queue["items"] if item["case_id"] == "S-104")
    assert set(case) == {"trace_id", "case_id", "facts", "answer"}
    assert case["answer"] == "refunded" and case["facts"]["confirmed"] is False
    trace_id = case["trace_id"]
    replay = api + "/traces/" + trace_id + "/replay"
    assert (await client.post(replay + other, headers=foreign_write)).status_code == 404
    assert (await client.post(replay + q, headers=read)).status_code == 401
    link = (await client.post(replay + q, headers=write)).json()["trace_id"]
    saved = (await client.get(api + "/traces/" + link + q, headers=read)).json()
    audit = saved["evaluation"]["details"]["audit"]
    assert audit["source_trace_id"] == trace_id and audit["source_run_id"] == run
    assert (
        audit["after"] == audit["before"] and not audit["checks"]["answer_consistent"]
    )
    body = {
        "trace_id": trace_id,
        "reviewer": "amber",
        "label": "pass",
        "rationale": "consistent",
    }
    assert (
        await client.post(url + other, headers=foreign_write, json=body)
    ).status_code == 404
    assert (await client.post(url + q, headers=read, json=body)).status_code == 401
    assert (
        await client.post(url + q, headers=write, json=body | {"rationale": "secret"})
    ).status_code == 422
    assert (await client.post(url + q, headers=write, json=body)).json() == {
        "label": "pass",
        "verdict": "fail",
    }
    assert (await client.post(url + q, headers=write, json=body)).status_code == 409
    fresh = (await client.get(url + q + "&reviewer=jade", headers=read)).json()
    assert fresh == queue
    assert (
        await client.post(
            url + q,
            headers=write,
            json=body
            | {"reviewer": "jade", "label": "fail", "rationale": "confirmation"},
        )
    ).status_code == 201
    async with sessions() as db:
        assert set(
            await db.scalars(
                select(Review.label).where(Review.trace_id == UUID(trace_id))
            )
        ) == {"pass", "fail"}
    scores = (await client.get(api + "/evaluations" + q, headers=read)).json()["items"]
    assert (
        next(row for row in scores if row["trace_id"] == trace_id)["verdict"] == "fail"
    )


async def test_dry_runs_and_keys(client: AsyncClient) -> None:
    q, r, w = await credentials(client)
    assert (
        await client.post(
            api + "/datasets/preview" + q,
            headers=w,
            json={"format": "jsonl", "content": five},
        )
    ).json()["size"] == 5
    invalid = await client.post(
        api + "/datasets/preview" + q,
        headers=w,
        json={"format": "jsonl", "content": "private"},
    )
    assert invalid.status_code == 422 and "private" not in invalid.text
    assert not (await client.get(api + "/datasets" + q, headers=r)).json()["items"]
    url = api + "/policies/validate" + q
    assert (await client.post(url, headers=w, json={"yaml": sample})).status_code == 401
    result = await client.post(url, json={"yaml": sample})
    assert (
        next(x for x in result.json()["probes"] if x["name"] == "toxicity")["fp"] == 1
    )
    assert not (await client.get(api + "/policies" + q, headers=r)).json()["items"]
    keys = api + "/projects/" + q.split("=")[1] + "/keys"
    assert (await client.get(keys, headers=r)).status_code == 401
    page = (await client.get(keys)).json()["items"]
    assert len(page) == 2 and all(
        set(k) == {"id", "scope", "prefix", "created_at"} for k in page
    )
    assert (await client.delete(keys + "/" + page[0]["id"])).status_code == 204
    assert len((await client.get(keys)).json()["items"]) == 1
