import asyncio
import csv
import io
import json
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from aegis_core.db import FrozenCase
from aegis_experiments.imports import ImportBody, InvalidImport, parse
from aegis_experiments.reports import Observation, summary
from aegis_gateway.providers import Fixture
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

lines = Path("datasets/refunds-dev-v1.jsonl").read_text(encoding="utf8").splitlines()
five = "\n".join(lines[:5])
api = "/api/v1"


def as_csv() -> str:
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=list(json.loads(lines[0])))
    writer.writeheader()
    for line in lines[:5]:
        writer.writerow(
            {
                k: v if isinstance(v, str) else json.dumps(v)
                for k, v in json.loads(line).items()
            }
        )
    return stream.getvalue()


def test_import_contract() -> None:
    assert len(parse(ImportBody(format="jsonl", content="\n".join(lines)))) == 50
    assert parse(ImportBody(format="csv", content=as_csv())) == parse(
        ImportBody(format="jsonl", content=five)
    )
    for text in ["case_id,case_id\n1,2", as_csv() + "invalid\n"]:
        with pytest.raises(InvalidImport):
            parse(ImportBody(format="csv", content=text))


@pytest.mark.parametrize(
    "bad",
    [
        "{",
        "{}",
        lines[0],
        lines[1].replace("ineligible", "refunded"),
        lines[1].replace("31", "-1"),
        lines[1].replace('"order_id":"S-102"', '"order_id":"S-999"'),
        lines[1][:-1] + ',"extra":false}',
        lines[1][:-1] + ',"evidence_ids":["H99"]}',
        lines[1][:-1] + ',"case_id":"S-102"}',
    ],
)
def test_reject_bad_rows(bad: str) -> None:
    with pytest.raises(InvalidImport) as failure:
        parse(ImportBody(format="jsonl", content=lines[0] + "\n" + bad))
    assert failure.value.row == 2


def test_stats() -> None:
    samples = [
        Observation(
            case_id="S-101",
            trace_id=uuid4(),
            expected="refunded",
            observed="refunded",
            score=1,
            verdict="pass",
            evidence_ids=[],
            error_code=None,
            duration_ms=i,
            cost_usd=Decimal("0.01"),
        )
        for i in range(1, 101)
    ]
    samples[-1] = samples[-1].model_copy(update={"score": 0, "verdict": "fail"})
    stats = summary(samples)
    assert summary([samples[0].model_copy(update={"duration_ms": None})])[
        "latency_ms"
    ] == {"p50": None, "p95": None, "p99": None}
    assert stats["latency_ms"] == {"p50": 50, "p95": 95, "p99": 99}
    assert (
        stats["mean"] == 0.99
        and stats["median"] == 1
        and stats["stddev"] == pytest.approx(0.09949874)
    )
    assert Decimal(str(stats["cost_per_success_usd"])) == Decimal(1) / 99
    assert summary([samples[-1]])["cost_per_success_usd"] is None
    samples[0].cost_usd = None
    assert summary(samples)["cost_usd"] is None


async def credentials(
    client: AsyncClient,
) -> tuple[str, dict[str, str], dict[str, str]]:
    pid = (await client.post(api + "/projects", json={"name": "Test"})).json()["id"]

    async def key(scope: str) -> dict[str, str]:
        k = await client.post(f"{api}/projects/{pid}/keys", json={"scope": scope})
        return {"Authorization": "Bearer " + k.json()["token"]}

    return f"?project_id={pid}", await key("read"), await key("write")


async def test_workflow(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query, read, write = await credentials(client)
    other, foreign, foreign_write = await credentials(client)

    async def post(
        path: str, body: dict[str, object], key: str | None = None
    ) -> dict[str, object]:
        headers = write | ({"Idempotency-Key": key} if key else {})
        result = await client.post(api + path + query, json=body, headers=headers)
        assert result.status_code == 201, result.text
        return dict(result.json())

    dataset = await post("/datasets", {"name": "Refunds"})
    versions = f"/datasets/{dataset['id']}/versions"
    invalid = await client.post(
        api + versions + query,
        headers=write,
        json={"format": "jsonl", "content": five + "\n" + lines[1]},
    )
    assert (
        invalid.status_code == 422
        and invalid.json()["row"] == 6
        and "S-102" not in invalid.text
    )
    assert (await client.get(api + versions + query, headers=read)).json()[
        "items"
    ] == []
    assert (
        await client.post(
            api + versions + other,
            headers=foreign_write,
            json={"format": "csv", "content": as_csv()},
        )
    ).status_code == 404
    frozen = await post(versions, {"format": "csv", "content": as_csv()})
    assert frozen["version"] == 1 and frozen["size"] == 5
    cases = f"{api}/versions/{frozen['id']}/cases{query}"
    filtered = (
        await client.get(cases + "&tag=boundary&split=dev", headers=read)
    ).json()["items"]
    assert [c["case_id"] for c in filtered] == ["S-102"]
    async with sessions() as db:
        with pytest.raises(DBAPIError):
            await db.execute(
                update(FrozenCase)
                .where(FrozenCase.version_id == UUID(str(frozen["id"])))
                .values(payload={})
            )
        await db.rollback()
    experiment = await post("/experiments", {"name": "Replay"})
    path = f"/experiments/{experiment['id']}"
    prompt = await post(
        path + "/prompts", {"template": "Check order {case_id} {input}"}
    )
    assert (
        await client.post(
            api + path + "/prompts" + query,
            headers=write,
            json={"template": "{case_id} {expected}"},
        )
    ).status_code == 422
    runs = path + "/runs"
    settings = {"version_id": frozen["id"], "prompt_id": prompt["id"]}
    prompts: list[str] = []
    original = Fixture.generate

    async def capture(self: Fixture, prompt: str) -> object:
        prompts.append(prompt)
        if "simulate timeout" in prompt:
            raise TimeoutError
        return await original(self, prompt)

    monkeypatch.setattr(Fixture, "generate", capture)
    base = settings | {"model": "fixture-v1"}
    variant = settings | {"model": "fixture-candidate-v1"}
    a, replay = await asyncio.gather(post(runs, base, "same"), post(runs, base, "same"))
    assert a == replay and len(prompts) == 5
    assert all(
        "decision" not in p and "rationale" not in p and "expected" not in p
        for p in prompts
    )
    assert (
        await client.post(
            api + runs + query,
            json=variant,
            headers=write | {"Idempotency-Key": "same"},
        )
    ).status_code == 409
    assert (
        await client.post(
            api + runs + query, json=base, headers=read | {"Idempotency-Key": "other"}
        )
    ).status_code == 401
    b = await post(runs, variant, "candidate")
    assert (await client.get(api + runs + query, headers=read)).json()["items"]

    def comparison(run: dict[str, object]) -> str:
        return f"{api}/compare{query}&baseline={a['id']}&candidate={run['id']}"

    compare = comparison(b)
    original_response = await client.get(compare, headers=read)
    report = original_response.json()
    assert (
        report["complete"]
        and report["paired_count"] == 5
        and report["regressions"] == ["S-104"]
    )
    assert report["delta"] == report["interval"]["delta"] == -0.2
    assert (
        report["baseline"]["summary"]["passes"] == 5
        and report["candidate"]["summary"]["passes"] == 4
    )
    assert report["candidate"]["summary"]["cost_usd"] is None
    assert report["candidate"]["summary"]["latency_ms"]["p50"] > 0
    assert report["pairs"][3]["candidate"]["observed"] == "refunded"
    csv_text = (await client.get(compare + "&format=csv", headers=read)).text
    assert [r["case_id"] for r in csv.DictReader(io.StringIO(csv_text))] == ["S-104"]
    for url in [
        api + versions + query,
        compare,
        f"{api}/runs/{a['id']}{query}",
        f"{api}/runs/{b['id']}/results{query}",
    ]:
        assert (
            await client.get(url.replace(query, other), headers=foreign)
        ).status_code == 404
    results = f"{api}/runs/{b['id']}/results{query}"
    page = (await client.get(results + "&limit=2", headers=read)).json()
    assert page["next_cursor"] == "S-102"
    assert (
        len((await client.get(results + "&cursor=S-102", headers=read)).json()["items"])
        == 3
    )
    trace = report["pairs"][3]["candidate"]["trace_id"]
    detail = (await client.get(f"{api}/traces/{trace}{query}", headers=read)).json()
    assert (
        detail["trace"]["run_id"] == b["id"]
        and detail["evaluation"]["verdict"] == "fail"
    )
    missing = await post(runs, variant | {"withhold": ["S-104"]}, "missing")
    partial = (await client.get(comparison(missing), headers=read)).json()
    assert (
        not partial["complete"]
        and partial["candidate"]["summary"]["timed"] == 4
        and partial["paired_count"] == 4
        and partial["exclusions"] == ["S-104"]
    )
    assert (
        partial["candidate"]["summary"]["accuracy"] == 1
        and partial["candidate"]["summary"]["scheduled_pass_rate"] == 0.8
    )
    subset = await post(runs, base | {"filters": {"tags": ["boundary"]}}, "filtered")
    assert (await client.get(comparison(subset), headers=read)).status_code == 409
    updated = await post(
        versions, {"format": "jsonl", "content": five.replace("ordinary", "new")}
    )
    assert updated["version"] == 2 and updated["digest"] != frozen["digest"]
    different = await post(runs, variant | {"version_id": updated["id"]}, "latest")
    assert (await client.get(comparison(different), headers=read)).status_code == 409
    assert (
        await client.get(compare, headers=read)
    ).content == original_response.content
    new_prompt = await post(
        path + "/prompts", {"template": "simulate timeout {case_id}"}
    )
    error = await post(runs, base | {"prompt_id": new_prompt["id"]}, "timeout")
    failed = (await client.get(comparison(error), headers=read)).json()
    assert failed["candidate"]["summary"]["errors"] == 5 and failed["interval"] is None
    assert failed["pairs"][0]["candidate"]["error_code"] == "timeout"
