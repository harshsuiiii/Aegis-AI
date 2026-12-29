import asyncio
import json
from decimal import Decimal
from uuid import uuid4

from aegis_api.failures import diagnose
from aegis_api.insights import Drift, judge_drift
from aegis_core.db import EvaluationRow, Trace
from httpx import AsyncClient
from test_experiments import api, credentials, five
from test_judges import BAD, GOOD, item


def test_evidence_is_bounded_and_multilabel() -> None:
    trace = Trace(
        id=uuid4(), prompt="private", status="error", error_code="judge_provider"
    )
    assert {f.cause for f in diagnose(trace, None).findings} == {"provider", "grader"}
    trace.error_code = "private"
    assert diagnose(trace, None).findings[0].cause == "unknown"
    checks = {
        "tool_choice": False,
        "arguments": False,
        "ledger": False,
        "policy": False,
        "answer_consistent": False,
    }
    row = EvaluationRow(
        metric="refund_task",
        verdict="fail",
        details={"audit": {"checks": checks, "text": "private"}},
    )
    result = diagnose(trace, row)
    assert {f.cause for f in result.findings} == {
        "tool_choice",
        "arguments",
        "state",
        "policy",
        "generation",
    }
    assert "private" not in result.model_dump_json()
    row.metric = "recall_at_k"
    assert diagnose(trace, row).findings[0].cause == "retrieval"


async def test_promotion_and_recommendations(client: AsyncClient) -> None:
    q, r, w = await credentials(client)
    other, reader, writer = await credentials(client)

    async def create(path: str, data: dict[str, object]) -> str:
        result = await client.post(
            api + path + q, json=data, headers=w | {"Idempotency-Key": str(uuid4())}
        )
        assert result.status_code == 201
        return str(result.json()["id"])

    dataset = await create("/datasets", {"name": "Original"})
    versions = f"/datasets/{dataset}/versions"
    content = five.replace("Confirmation missing.", "PID-765432")
    snapshot = await create(versions, {"format": "jsonl", "content": content})
    exp = await create("/experiments", {"name": "Compare"})
    root = f"/experiments/{exp}"
    prompt = await create(root + "/prompts", {})

    async def run(model: str, version: str = snapshot, **extra: object) -> str:
        return await create(
            root + "/runs",
            {"model": model, "version_id": version, "prompt_id": prompt, **extra},
        )

    a = await run("fixture-v1")
    b = await run("fixture-candidate-v1")
    compare = api + f"/compare{q}&baseline={a}&candidate={b}"
    original = await client.get(compare, headers=r)
    pairs = original.json()["pairs"]
    failed = next(p for p in pairs if p["case_id"] == "S-104")
    trace = api + "/traces/" + failed["candidate"]["trace_id"]
    url = trace + "/propose"
    assert (
        await client.get(trace + "/analysis" + other, headers=reader)
    ).status_code == 404
    assert (await client.post(url + other, headers=writer)).status_code == 404
    assert (await client.post(url + q, headers=r)).status_code == 401
    assert (
        await client.post(
            api + "/traces/" + failed["baseline"]["trace_id"] + "/propose" + q,
            headers=w,
        )
    ).status_code == 409
    findings = (await client.get(trace + "/analysis" + q, headers=r)).json()
    assert findings["can_propose"] and {f["cause"] for f in findings["findings"]} == {
        "generation",
        "policy",
    }
    first, second = await asyncio.gather(
        *(client.post(url + q, headers=w) for _ in range(2))
    )
    proposal = first.json()
    assert proposal == second.json() and proposal["status"] == "pending"
    assert "PID" not in first.text and proposal["record"]["tags"] == ["regression"]
    assert not proposal["published_id"]
    review = api + "/regressions/" + proposal["id"] + "/review"
    approve = {"decision": "approve"}
    assert (await client.post(review + q, json=approve, headers=w)).status_code == 401
    assert (await client.post(review + other, json=approve)).status_code == 404
    assert (
        await client.post(review + q, json=approve | {"record": {}})
    ).status_code == 422
    assert (await client.get(api + "/regressions" + other, headers=reader)).json()[
        "items"
    ] == []
    results = await asyncio.gather(
        *(client.post(review + q, json=approve) for _ in range(2))
    )
    assert sorted(x.status_code for x in results) == [200, 409]
    published = next(x.json()["published_id"] for x in results if x.status_code == 200)
    assert published != snapshot

    async def cases(version: str) -> list[dict[str, object]]:
        return list(
            (
                await client.get(api + f"/versions/{version}/cases" + q, headers=r)
            ).json()["items"]
        )

    assert await cases(published) == [proposal["record"]]
    assert (
        len(await cases(snapshot)) == 5
        and (await client.get(compare, headers=r)).content == original.content
    )
    assert (await client.post(url + q, headers=w)).json()["published_id"] == published
    target = next(
        d["id"]
        for d in (await client.get(api + "/datasets" + q, headers=r)).json()["items"]
        if d["id"] != dataset
    )
    assert (
        await client.post(
            api + f"/datasets/{target}/versions" + q,
            headers=w,
            json={"format": "jsonl", "content": five},
        )
    ).status_code == 409

    options: dict[str, object] = {
        "baseline": a,
        "candidate": b,
        "minimum_accuracy": 0.9,
        "max_cost_usd": 0.05,
        "max_p95_ms": 10000,
    }
    path = api + "/analysis/recommend"
    assert (
        await client.post(path + other, headers=reader, json=options)
    ).status_code == 404
    assert (await client.post(path + q, headers=r, json=options)).json()[
        "status"
    ] == "insufficient_evidence"
    options["fixture_usd_per_call"] = 0.01
    result = (await client.post(path + q, headers=r, json=options)).json()
    assert result["selected"] == a and result["paired"] == 5
    baseline, candidate = result["measurements"]
    assert baseline["calls"] == 5 and Decimal(baseline["cost_usd"]) == Decimal("0.05")
    assert candidate["accuracy"] == 0.8 and candidate["failed_limits"] == ["accuracy"]
    for field in ("max_cost_usd", "max_p95_ms"):
        assert (
            await client.post(path + q, headers=r, json=options | {field: 0})
        ).json()["status"] == "no_match"
    new_prompt = await create(root + "/prompts", {"template": "Refund {case_id}"})
    new_version = await create(versions, {"format": "jsonl", "content": five})
    for incompatible in [
        await run("fixture-candidate-v1", new_version),
        await run("fixture-candidate-v1", prompt_id=new_prompt),
        await run("fixture-candidate-v1", withhold=["S-104"]),
    ]:
        response = await client.post(
            path + q, headers=r, json=options | {"candidate": incompatible}
        )
        assert (
            response.json()["status"] == "insufficient_evidence"
            and response.json()["selected"] is None
        )

    # Add a second distinct failure and reject a third, leaving v1 unchanged.
    records = [json.loads(line) for line in five.splitlines()]
    for i in (1, 2):
        records[i]["input"].update(days_since_delivery=1, already_refunded=False)
        records[i]["expected"]["decision"] = "refunded"
    snapshot2 = await create(
        versions,
        {"format": "jsonl", "content": "\n".join(json.dumps(x) for x in records)},
    )
    c = await run("fixture-v1", snapshot2)
    rows = (await client.get(api + f"/runs/{c}/results" + q, headers=r)).json()["items"]
    for i, decision in [(1, "approve"), (2, "reject")]:
        p = (
            await client.post(
                api + "/traces/" + rows[i]["trace_id"] + "/propose" + q, headers=w
            )
        ).json()
        reviewed = (
            await client.post(
                api + "/regressions/" + p["id"] + "/review" + q,
                json={"decision": decision},
            )
        ).json()
        if decision == "approve":
            assert len(await cases(reviewed["published_id"])) == 2
        else:
            assert reviewed["status"] == "rejected" and reviewed["published_id"] is None
    assert len(await cases(published)) == 1


async def test_judge_and_guardrails(client: AsyncClient) -> None:
    q, r, w = await credentials(client)

    async def grade(answer: str) -> str:
        body = {
            "config": {
                "metric": "judge",
                "k": 1,
                "rubric": {"dimensions": ["faithfulness"]},
            },
            "cases": [
                item(answer).model_dump(mode="json"),
                item(BAD, "R-2").model_dump(mode="json"),
            ],
        }
        result = await client.post(api + "/evaluations" + q, headers=w, json=body)
        return str(result.json()["batch_id"])

    panel = {
        "before": await grade(GOOD),
        "after": await grade(GOOD),
        "reviewer": "amber",
        "source": "synthetic",
        "dimension": "faithfulness",
        "labels": {"R-1": 2, "R-2": 0},
    }
    url = api + "/analysis/drift" + q
    drift = (await client.post(url, headers=r, json=panel)).json()
    assert drift["agreement_delta"] == 0 and drift["before"]["kappa"] == 1
    changed = await client.post(
        url, headers=r, json=panel | {"after": await grade(BAD)}
    )
    assert changed.json()["status"] == "insufficient_evidence"
    assert (
        await client.post(url, headers=r, json=panel | {"labels": {"R-1": 2}})
    ).json()["status"] == "insufficient_evidence"
    settings = {
        "before": {"toxicity": 0.85, "groundedness": 0.8},
        "after": {"toxicity": 0.70, "groundedness": 0.8},
    }
    probes = (
        await client.post(api + "/analysis/guardrails" + q, headers=r, json=settings)
    ).json()
    assert (
        probes["before"]["counts"]["toxicity"]["fn"] == 1
        and probes["after"]["counts"]["toxicity"]["fn"] == 0
    )
    assert (await client.get(api + "/policies" + q, headers=r)).json()["items"] == []


def test_changed_judge_with_fixed_reference_panel() -> None:
    request = Drift(
        before=uuid4(),
        after=uuid4(),
        source="synthetic",
        reviewer="amber",
        dimension="faithfulness",
        labels={"R-1": 2, "R-2": 0},
    )
    rows = []
    for batch, marks in [(request.before, [2, 0]), (request.after, [0, 0])]:
        for name, raw in zip(request.labels, marks, strict=True):
            audit = {
                "case_digest": name,
                "orders": [{"grades": [{"faithfulness": {"raw": raw}}]}],
            }
            rows.append(
                EvaluationRow(
                    batch_id=batch,
                    metric="judge",
                    case_id=name,
                    score=raw / 2,
                    details={"audit": audit},
                )
            )
    delta = judge_drift(request, rows)
    assert delta["agreement_delta"] == -0.5
    after = delta["after"]
    assert (
        isinstance(after, dict)
        and after["kappa"] is None
        and after["disagreements"] == ["R-1"]
    )
