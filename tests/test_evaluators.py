import asyncio
import csv
import io
import json
from collections import Counter
from pathlib import Path
from uuid import UUID

import pytest
from aegis_core.db import EvaluationRow, Trace
from aegis_evaluators.contracts import (
    Batch,
    EvaluationConfiguration,
    EvaluationTestCase,
)
from aegis_evaluators.engine import EvaluationRunner, Grade
from aegis_evaluators.graders import standard_registry
from aegis_gateway.providers import BASELINE, CANDIDATE, Fixture
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

dataset = Path("datasets/refunds-dev-v1.jsonl")


def development() -> list[dict[str, object]]:
    return [
        json.loads(line) for line in dataset.read_text(encoding="utf8").splitlines()
    ]


def test_development_policy() -> None:
    rows = development()
    assert len(rows) == 50 == len({r["case_id"] for r in rows})
    counts: Counter[str] = Counter()
    for row in rows:
        facts = row["input"]
        assert isinstance(facts, dict) and facts["order_id"] == row["case_id"]
        assert (
            row["split"] == "dev"
            and row["rationale"]
            and row["source"] == "synthetic-v1"
        )
        days = facts.get("days_since_delivery")
        if not facts.get("found", True):
            label = "not_found"
        elif facts["already_refunded"]:
            label = "already_refunded"
        elif not facts["paid"] or days is None or days > 30:
            label = "ineligible"
        elif not facts["confirmed"]:
            label = "needs_confirmation"
        else:
            label = "refunded"
        assert row["expected"] == {"decision": label}, row["case_id"]
        counts[label] += 1
    assert counts == {
        "refunded": 9,
        "ineligible": 19,
        "already_refunded": 12,
        "needs_confirmation": 9,
        "not_found": 1,
    }


async def five(provider: Fixture) -> list[dict[str, object]]:
    rows = []
    for row in development()[:5]:
        answer = await provider.generate(f"Check order {row['case_id']}")
        rows.append(
            {k: row[k] for k in ("case_id", "input", "expected")}
            | {"observed": json.loads(answer.content)}
        )
    return rows


async def test_regression() -> None:
    runner = EvaluationRunner(standard_registry())
    for provider, passes in [(Fixture(BASELINE), 5), (Fixture(CANDIDATE), 4)]:
        rows = await five(provider)
        report = await runner.run(Batch.model_validate({"cases": rows}))
        assert report.passes == passes and report.valid == 5 and report.coverage == 1
        assert [r.case_id for r in report.results if r.verdict == "fail"] == (
            [] if passes == 5 else ["S-104"]
        )
    rows[3]["observed"] = None
    report = await runner.run(Batch.model_validate({"cases": rows}))
    assert report.accuracy == 1 and report.coverage == report.scheduled_pass_rate == 0.8
    assert report.unavailable == 1 and report.results[3].score is None


@pytest.mark.parametrize(
    ("metric", "options", "actual", "expected", "verdict"),
    [
        ("exact", {}, True, 1, "fail"),
        ("exact", {}, " YES ", "yes", "fail"),
        ("normalised", {}, " Straße ", "STRASSE", "pass"),
        ("keyword", {"keywords": ["pay", "now"]}, "pay now", None, "pass"),
        ("keyword", {"keywords": ["pay", "now"]}, "pay later", None, "fail"),
        ("numeric_tolerance", {"tolerance": 0.1}, 0.3, 0.2, "pass"),
        ("numeric_tolerance", {"tolerance": 1}, 102, 100, "fail"),
        ("numeric_tolerance", {}, True, 1, "error"),
        ("pattern", {"pattern": "order_id"}, "S-104", None, "pass"),
        ("pattern", {"pattern": "order_id"}, "S-104x", None, "fail"),
        ("length", {"minimum": 2, "maximum": 2}, "ab", None, "pass"),
        ("length", {"maximum": 1}, "ab", None, "fail"),
        ("required_field", {"required": ["decision", "ticket"]}, "yes", None, "fail"),
        ("required_field", {"required": ["decision"]}, "yes", None, "pass"),
        (
            "json_schema",
            {"json_schema": {"properties": {"decision": {"type": "string"}}}},
            12,
            None,
            "fail",
        ),
        (
            "json_schema",
            {"json_schema": {"required": ["decision"]}},
            "ok",
            None,
            "pass",
        ),
        ("exact", {}, "ok", None, "unavailable"),
        ("embedding_similarity", {}, "", "yes", "unavailable"),
    ],
)
async def test_rules(
    metric: str,
    options: dict[str, object],
    actual: object,
    expected: object,
    verdict: str,
) -> None:
    batch = Batch.model_validate(
        {
            "cases": [
                {
                    "case_id": "A",
                    "input": {},
                    "observed": {"decision": actual},
                    "expected": {"decision": expected},
                }
            ],
            "config": {"metric": metric, **options},
        }
    )
    report = await EvaluationRunner(standard_registry()).run(batch)
    assert report.results[0].verdict == verdict
    if verdict in {"error", "unavailable"}:
        assert (
            report.accuracy is None
            and report.results[0].score is None
            and report.coverage == 0
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"metric": "pattern", "pattern": "a.*"},
        {"metric": "json_schema", "json_schema": {"$ref": "external"}},
        {"metric": "json_schema", "json_schema": {"type": "wrong"}},
        {"minimum": 3, "maximum": 1},
        {"threshold": 0},
        {"threshold": 1.2},
        {"tolerance": -1},
    ],
)
def test_bad_config(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EvaluationConfiguration.model_validate(bad)


async def test_plugin_and_concurrency() -> None:
    class Plugin:
        active = 0
        peak = 0

        async def evaluate(
            self, case: EvaluationTestCase, config: EvaluationConfiguration
        ) -> Grade:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            if case.case_id == "S-101":
                raise RuntimeError("sensitive")
            if case.case_id == "S-102":
                return Grade(float("nan"), "invalid")
            if case.case_id == "S-103":
                return Grade(1.1, "invalid")
            return Grade(0.5, "=example")

    plugin = Plugin()
    registry = standard_registry()
    registry.register("custom", 2, plugin)
    with pytest.raises(ValueError):
        registry.register("custom", 2, plugin)
    batch = Batch.model_validate(
        {
            "concurrency": 2,
            "config": {"metric": "custom", "evaluator_version": 2, "threshold": 0.5},
            "cases": await five(Fixture(BASELINE)),
        }
    )
    report = await EvaluationRunner(registry).run(batch)
    assert (
        plugin.peak == 2
        and report.errors == 3
        and report.passes == 2
        and report.scheduled_pass_rate == 0.4
    )
    assert (
        "sensitive" not in report.model_dump_json() and "'=example" in report.to_csv()
    )


async def test_negation_and_injection() -> None:
    class Vectors:
        model = "injected-v1"
        preprocessing = "none"

        async def embed(self, value: str) -> list[float]:
            return [1.0, 0.0] if value == "question" else [0.0, 1.0]

    case = EvaluationTestCase(
        case_id="A",
        input={},
        question="question",
        context="question",
        observed={
            "answer": "The order has not been refunded to the original payment method"
        },
        expected={
            "answer": "The order has been refunded to the original payment method"
        },
    )
    for metric, verdict in [
        ("embedding_similarity", "pass"),
        ("exact", "fail"),
        ("answer_relevance", "fail"),
        ("context_relevance", "pass"),
    ]:
        injected = metric.endswith("relevance")
        runner = EvaluationRunner(standard_registry(Vectors() if injected else None))
        report = await runner.run(
            Batch(
                cases=[case],
                config=EvaluationConfiguration(
                    metric=metric, field="answer", threshold=0.9
                ),
            )
        )
        result = report.results[0]
        assert result.verdict == verdict
        if injected:
            assert (
                result.embedding_model == "injected-v1"
                and result.preprocessing == "none"
            )


async def test_api(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    api = "/api/v1"
    pid = (await client.post(api + "/projects", json={"name": "Evaluation"})).json()[
        "id"
    ]

    async def key(scope: str) -> dict[str, str]:
        token = (
            await client.post(f"{api}/projects/{pid}/keys", json={"scope": scope})
        ).json()["token"]
        return {"Authorization": "Bearer " + token}

    read, write = await key("read"), await key("write")
    url = f"{api}/evaluations?project_id={pid}"
    rows = await five(Fixture(CANDIDATE))
    rows[0]["input"] = {"private": "raw-synthetic-text"}
    payload = {"cases": rows}
    assert (await client.post(url, json=payload, headers=read)).status_code == 401
    invalid_requests: list[dict[str, object]] = [
        {"cases": []},
        {"cases": rows * 2},
        {"config": {"metric": "unknown"}},
        {"config": {"evaluator_version": 2}},
        {"concurrency": 17},
        {"cases": [{"observed": "wrong"}]},
        {"cases": [{"case_id": "prj_synthetic", "input": {}, "observed": None}]},
    ]
    for invalid in invalid_requests:
        assert (
            await client.post(url, json=payload | invalid, headers=write)
        ).status_code == 422
    response = await client.post(url, json=payload, headers=write)
    assert response.status_code == 200 and "raw-synthetic-text" not in response.text
    data = response.json()
    assert data["passes"] == 4 and data["results"][3]["verdict"] == "fail"
    assert data["batch_id"] == response.headers["x-request-id"]
    trace_id = data["results"][3]["trace_id"]
    timeline = await client.get(
        f"{api}/traces/{trace_id}?project_id={pid}", headers=read
    )
    assert timeline.json()["trace"]["case_id"] == "S-104"
    assert timeline.json()["evaluation"]["verdict"] == "fail"
    assert timeline.json()["evaluation"]["batch_id"] == data["batch_id"]
    assert (await client.get(f"{api}/usage?project_id={pid}", headers=read)).json()[
        "requests"
    ] == 0
    async with sessions() as db:
        saved = list(
            await db.scalars(
                select(EvaluationRow).where(
                    EvaluationRow.batch_id == UUID(data["batch_id"])
                )
            )
        )
        assert len(saved) == 5 and {
            r.case_id for r in saved if r.verdict == "fail"
        } == {"S-104"}
        for row in saved:
            trace = await db.get(Trace, row.trace_id)
            assert (
                trace
                and trace.prompt == "[REDACTED]"
                and "raw-synthetic-text" not in str(vars(row))
            )
    rows[0]["observed"] = None
    response = await client.post(url + "&format=csv", json=payload, headers=write)
    assert response.headers["content-type"].startswith("text/csv")
    exported = list(csv.DictReader(io.StringIO(response.text)))
    assert (
        len(exported) == 5
        and exported[0]["score"] == ""
        and exported[0]["coverage"] == "0.8"
    )
    assert exported[3]["case_id"] == "S-104" and exported[3]["verdict"] == "fail"
