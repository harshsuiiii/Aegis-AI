import csv
import io
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from aegis_evaluators.analysis import (
    agreement,
    compare_labels,
    import_labels,
    paired_bootstrap,
    verbosity,
)
from aegis_evaluators.contracts import (
    DIMENSIONS,
    Batch,
    EvaluationConfiguration,
    EvaluationReport,
    EvaluationTestCase,
    Rubric,
)
from aegis_evaluators.demo import WINDOW
from aegis_evaluators.engine import EvaluationRunner
from aegis_evaluators.graders import standard_registry
from aegis_evaluators.rag import (
    HANDBOOK,
    LABELS,
    extractive_answer,
    mrr,
    retrieval_scores,
    retrieve,
)
from aegis_gateway.providers import Ollama, Route
from pydantic import ValidationError

GOOD = extractive_answer(WINDOW)
BAD = HANDBOOK["H02"].opposite + " [H02]."


def item(answer: str = GOOD, key: str = "R-1") -> EvaluationTestCase:
    return EvaluationTestCase(
        case_id=key,
        input={"provider": "hidden-label"},
        question=WINDOW,
        observed={"answer": answer},
        expected={"answer": GOOD},
    )


async def evaluate(
    cases: list[EvaluationTestCase],
    metric: str = "judge",
    rubric: Rubric | None = None,
    route: Route | None = None,
) -> EvaluationReport:
    cfg = EvaluationConfiguration(metric=metric, k=1, rubric=rubric or Rubric())
    return await EvaluationRunner(standard_registry(judge_route=route)).run(
        Batch(cases=cases, config=cfg)
    )


def test_handbook() -> None:
    for question, expected in LABELS.items():
        assert set(retrieve(question, len(expected))) == set(expected)
    assert retrieve("unknown") == []
    assert retrieval_scores(["H01", "H01", "H02"], ["H02", "H03"], 3) == {
        "precision_at_k": 1 / 3,
        "recall_at_k": 0.5,
        "mrr": 0.5,
    }
    assert mrr([["H02"], ["H01", "H02"], []], [["H02"]] * 3, 2) == 0.5


async def test_missing_document_vs_wrong_answer() -> None:
    missing = item("I don't know.", "Missing").model_copy(
        update={"retrieved_ids": ["H01"]}
    )
    cases = [missing, item(BAD, "Wrong"), item()]
    for metric in ("precision_at_k", "recall_at_k", "mrr"):
        report = await evaluate(cases, metric)
        assert [r.score for r in report.results] == [
            0,
            1,
            1,
        ] and report.mean_score == pytest.approx(2 / 3)
    cites = await evaluate(cases, "citation")
    assert [r.score for r in cites.results] == [None, 1, 1]
    faith = await evaluate(cases, "faithfulness")
    assert [r.score for r in faith.results] == [None, 0, 1]
    assert faith.results[0].error_code == "abstention"
    assert faith.results[1].audit["claim_labels"] == ["contradicted"]
    assert faith.results[2].audit["claim_labels"] == ["supported"]
    assert faith.coverage == pytest.approx(2 / 3)


async def test_claims_and_missing_labels() -> None:
    rows = [
        item(GOOD + " " + BAD + " Unknown [H02]."),
        item("", "Empty"),
        item("Wrong [H99]", "Invalid"),
    ]
    report = await evaluate(rows, "faithfulness")
    assert report.results[0].score == pytest.approx(1 / 3)
    assert report.results[0].audit["claim_labels"] == [
        "supported",
        "contradicted",
        "unsupported",
    ]
    assert report.results[1].error_code == "empty_claims"
    assert (await evaluate(rows, "citation")).results[2].score == 0
    missing = item().model_copy(update={"relevant_ids": []})
    assert (await evaluate([missing], "mrr")).results[0].error_code == "missing_labels"


@pytest.mark.parametrize("mode", ["reference", "reference_free"])
async def test_local_dimensions(mode: str) -> None:
    rubric = Rubric.model_validate({"mode": mode})
    result = await evaluate([item(), item(BAD, "Wrong")], rubric=rubric)
    assert result.results[0].score == 1 and result.results[1].verdict == "fail"
    audit = json.loads(result.model_dump_json())["results"][0]["audit"]
    marks = audit["orders"][0]["grades"][0]
    assert set(marks) == set(DIMENSIONS)
    assert all(
        m["raw"] == 2
        and m["normalised"] == 1
        and m["citation"] == "H02"
        and m["rationale"]
        for m in marks.values()
    )
    without = item().model_copy(update={"expected": None})
    assert (await evaluate([without], rubric=rubric)).unavailable == int(
        mode == "reference"
    )


async def test_pairwise_blind_swap() -> None:
    rubric = Rubric(mode="pairwise", dimensions=["correctness", "faithfulness"])
    cases = [
        item(x, strkey).model_copy(update={"alternative": y})
        for x, y, strkey in [(GOOD, BAD, "A"), (BAD, GOOD, "B"), (GOOD, GOOD, "C")]
    ]
    report = await evaluate(cases, rubric=rubric)
    assert [r.score for r in report.results] == [1, 0, 0.5]
    assert all(r.audit["order_sensitive"] is False for r in report.results)
    assert (
        json.loads(next(csv.DictReader(io.StringIO(report.to_csv())))["audit"])[
            "direct_winner"
        ]
        == "first"
    )
    with pytest.raises(ValidationError):
        Rubric(dimensions=["correctness", "correctness"])


def output(*grades: int, citation: str = "H02") -> str:
    return json.dumps(
        {
            "grades": [
                {
                    "correctness": {
                        "raw": g,
                        "citation": citation,
                        "rationale": "sensitive synthetic text",
                    }
                }
                for g in grades
            ]
        }
    )


async def stubbed(
    responses: list[str], pair: bool = False
) -> tuple[EvaluationReport, list[str]]:
    prompts = []

    async def stub(request: httpx.Request) -> httpx.Response:
        prompts.append(json.loads(request.content)["prompt"])
        return httpx.Response(
            200,
            json={
                "done": True,
                "response": responses[len(prompts) - 1],
                "prompt_eval_count": 10,
                "eval_count": 5,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(stub)) as client:
        route = Route(Ollama(client, "stub-v1"), Decimal(1), Decimal(2))
        rubric = Rubric(
            model="ollama-local",
            mode="pairwise" if pair else "reference_free",
            dimensions=["correctness"],
        )
        case = item().model_copy(
            update={"alternative": BAD, "expected": {"answer": "private-reference"}}
        )
        return await evaluate([case], rubric=rubric, route=route), prompts


@pytest.mark.parametrize(
    "invalid",
    [
        "invalid JSON",
        output(3),
        output(1, citation="H99"),
        '{"grades":[{}]}',
        output(2, 2),
    ],
)
async def test_malformed_retry(invalid: str) -> None:
    report, prompts = await stubbed([invalid, output(1)])
    row = report.results[0]
    assert len(prompts) == 2 and row.score == 0.5 and row.audit["cost_usd"] == "0.00004"
    assert "sensitive synthetic text" not in report.model_dump_json()
    assert all(
        "hidden-label" not in p and "private-reference" not in p for p in prompts
    )


async def test_schema_exhaustion_and_abstention() -> None:
    report, prompts = await stubbed(["bad", "bad"])
    assert (
        report.errors == 1
        and report.results[0].error_code == "judge_schema"
        and report.results[0].score is None
    )
    assert report.results[0].audit["cost_usd"] == "0.00004" and len(prompts) == 2
    report, prompts = await stubbed(['{"grades":[]}'])
    assert report.unavailable == 1 and len(prompts) == 1


async def test_order_bias() -> None:
    report, prompts = await stubbed([output(2, 0), output(2, 0)], True)
    assert (
        report.unavailable == 1 and report.results[0].error_code == "order_disagreement"
    )
    first, second = [json.loads(p.splitlines()[-1])["answers"] for p in prompts]
    assert first == second[::-1] == [GOOD, BAD]


async def test_agreement_and_verbosity() -> None:
    # Three out of four agree. Expected agreement is (2*3 + 2*1)/16.
    result = agreement([0, 0, 2, 2], [0, 2, 2, 2])
    assert (
        result["agreement"] == 0.75
        and result["chance"] == 0.5
        and result["kappa"] == 0.5
    )
    assert agreement([2, 2], [2, 2])["kappa"] is None
    content = Path("datasets/judge-synthetic-v1.csv").read_text(encoding="utf8")
    labels = import_labels(content)
    with pytest.raises(ValueError):
        import_labels(content + content.splitlines()[1] + "\n")
    assert import_labels(content.replace("synthetic", "human"))[0].source == "human"
    report = await evaluate([item(), item(BAD, "R-2")])
    comparison = compare_labels(labels, report, "correctness", "fixture")
    assert comparison["source"] == "synthetic" and comparison["disagreements"] == [
        "R-2"
    ]
    assert comparison["unpaired"] == ["R-3", "R-4"]
    larger = await evaluate([item(GOOD + " " + GOOD), item(BAD + " " + BAD, "R-2")])
    summary = verbosity(
        report,
        larger,
        {"R-1": (len(GOOD), 2 * len(GOOD) + 1), "R-2": (len(BAD), 2 * len(BAD) + 1)},
        resamples=100,
    )
    assert summary["ties"] == 2 and summary["inconclusive"] is True


def test_bootstrap() -> None:
    a = {"A": [1.0, 1.0, 1.0], "B": [0.0]}
    b = {"B": [1.0], "A": [1.0, 1.0, 1.0]}
    result = paired_bootstrap(a, b, seed=12, resamples=100)
    assert result == paired_bootstrap(a, b, seed=12, resamples=100)
    assert result["delta"] == 0.5 and result["low"] == 0 and result["high"] == 1
    with pytest.raises(ValueError):
        paired_bootstrap(a, {"A": [0.0]})


async def test_api_judge(client: httpx.AsyncClient) -> None:
    pid = (await client.post("/api/v1/projects", json={"name": "RAG"})).json()["id"]

    async def key(scope: str) -> dict[str, str]:
        key = await client.post(f"/api/v1/projects/{pid}/keys", json={"scope": scope})
        return {"Authorization": "Bearer " + key.json()["token"]}

    url = f"/api/v1/evaluations?project_id={pid}"
    generated = await client.post(
        f"/api/v1/generate?project_id={pid}",
        headers=await key("write"),
        json={"model": "handbook-v1", "prompt": WINDOW},
    )
    assert generated.json()["content"] == GOOD
    payload = {"cases": [item(BAD).model_dump()], "config": {"metric": "judge", "k": 1}}
    response = await client.post(url, json=payload, headers=await key("write"))
    assert response.status_code == 200
    row = response.json()["results"][0]
    detail = await client.get(
        f"/api/v1/traces/{row['trace_id']}?project_id={pid}", headers=await key("read")
    )
    assert detail.json()["evaluation"]["details"]["audit"] == row["audit"]
    assert (
        row["audit"]["cost_usd"] == "0"
        and BAD not in detail.text
        and row["verdict"] == "fail"
    )
