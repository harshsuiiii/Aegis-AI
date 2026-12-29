"""Frozen development workloads. Export decisions, never prompt or trace bodies."""

import json
from collections import Counter
from collections.abc import Sequence
from math import log
from pathlib import Path
from typing import Any

from aegis_agents.graph import Agent
from aegis_agents.service import Simulation, simulate
from aegis_agents.simulator import scenarios
from aegis_evaluators.analysis import import_labels
from aegis_evaluators.contracts import (
    Batch,
    EvaluationConfiguration,
    EvaluationTestCase,
    Rubric,
)
from aegis_evaluators.demo import WINDOW
from aegis_evaluators.engine import EvaluationRunner
from aegis_evaluators.graders import standard_registry
from aegis_evaluators.rag import HANDBOOK, LABELS, extractive_answer, retrieve
from aegis_experiments.imports import ImportBody, parse
from aegis_gateway.providers import BASELINE, CANDIDATE, Fixture

Row = dict[str, Any]
Facts = tuple[str, ...]
DATA = Path("datasets/refunds-dev-v1.jsonl")


def predict(train: Sequence[tuple[Facts, str]], test: Facts) -> dict[str, str]:
    """Fit from scratch within a fold. Alphabetical ties throughout."""
    counts = Counter(y for _, y in train)
    classes = sorted(counts)
    distances = [sum(a != b for a, b in zip(x, test, strict=True)) for x, _ in train]
    closest = min(distances)
    neighbours = Counter(
        y for d, (_, y) in zip(distances, train, strict=True) if d == closest
    )
    # Reserve one category per feature for unseen values.
    sizes = [len(set(col)) + 1 for col in zip(*(x for x, _ in train), strict=True)]

    def likelihood(y: str) -> float:
        return log(counts[y] / len(train)) + sum(
            log(
                (1 + sum(label == y and x[i] == v for x, label in train))
                / (counts[y] + sizes[i])
            )
            for i, v in enumerate(test)
        )

    return {
        "plurality": max(classes, key=counts.__getitem__),
        "nearest": max(classes, key=neighbours.__getitem__),
        "bayes": max(classes, key=likelihood),
    }


async def decisions() -> tuple[list[Row], list[Row]]:
    records = parse(ImportBody(format="jsonl", content=DATA.read_text(encoding="utf8")))
    if any(r.split != "dev" for r in records):
        raise ValueError("Development split required")
    samples = [
        (
            tuple(str(v) for v in r.input.model_dump(exclude={"order_id"}).values()),
            r.expected.decision,
        )
        for r in records
    ]
    groups = sorted({x for x, _ in samples})
    models: list[Row] = []
    fixtures: list[Row] = []
    for r, (facts, label) in zip(records, samples, strict=True):
        train = [s for s in samples if s[0] != facts]
        for name, value in predict(train, facts).items():
            models.append(
                {
                    "case": r.case_id,
                    "system": name,
                    "label": label,
                    "prediction": value,
                    "fold": groups.index(facts),
                    "training": len(train),
                }
            )
        for name, answers in (
            ("fixture-v1", BASELINE),
            ("fixture-candidate-v1", CANDIDATE),
        ):
            value_or_none = None
            if r.case_id in answers:
                reply = await Fixture(answers).generate("Check order " + r.case_id)
                value_or_none = json.loads(reply.content)["decision"]
            fixtures.append(
                {
                    "case": r.case_id,
                    "system": name,
                    "label": label,
                    "prediction": value_or_none,
                    "exclusion": "unmapped" if value_or_none is None else None,
                }
            )
    return models, fixtures


def retrieval() -> list[Row]:
    return [
        {"case": f"Q-{i}", "relevant": list(labels), "ranked": retrieve(question, 3)}
        for i, (question, labels) in enumerate(LABELS.items(), 1)
    ]


async def agents() -> list[Row]:
    rows = []
    scripts: tuple[Agent, ...] = ("baseline", "candidate")
    for script in scripts:
        report = await simulate(
            Simulation(case_ids=sorted(scenarios()), agent=script, repetitions=3, k=2)
        )
        for rep, batch in enumerate(report.attempts, 1):
            for item in batch.results:
                rows.append(
                    {
                        "case": item.case_id,
                        "system": script,
                        "rep": rep,
                        "checks": item.audit["checks"],
                        "ms": item.duration_ms,
                    }
                )
    return rows


async def judgments() -> list[Row]:
    labels = {
        v.case_id: v.raw
        for v in import_labels(
            Path("datasets/judge-synthetic-v1.csv").read_text(encoding="utf8")
        )
        if v.source == "synthetic"
        and v.reviewer == "fixture"
        and v.dimension == "correctness"
    }
    runner = EvaluationRunner(standard_registry())

    async def grade(case: str, q: str, a: str, b: str | None = None) -> Row:
        cfg = EvaluationConfiguration(
            metric="judge",
            k=1,
            rubric=Rubric(
                mode="pairwise" if b else "reference_free", dimensions=["correctness"]
            ),
        )
        item = EvaluationTestCase(
            case_id=case, input={}, question=q, observed={"answer": a}, alternative=b
        )
        result = (await runner.run(Batch(cases=[item], config=cfg))).results[0]
        if result.score is None and not result.audit.get("order_sensitive"):
            raise ValueError(result.error_code)
        return result.audit

    rows = []
    questions = [
        WINDOW,
        "Do refunds require explicit customer confirmation?",
        "Are undelivered orders eligible?",
        "What do missing orders return?",
    ]
    for i, q in enumerate(questions, 1):
        case = f"R-{i}"
        a = extractive_answer(q) if i != 3 else HANDBOOK["H06"].opposite + " [H06]."
        for rep in range(1, 4):
            row: Row = {"case": case, "rep": rep, "synthetic": labels.get(case)}
            for key, answer in (("short", a), ("long", a + " " + a)):
                audit = await grade(case, q, answer)
                row[key] = audit["orders"][0]["grades"][0]["correctness"]["raw"]
                row[key + "_length"] = len(answer)
            if i == 1:
                b = HANDBOOK["H02"].opposite + " [H02]."
                if len(a) != len(b):
                    raise ValueError("Unmatched control")
                pair = await grade(case, q, a, b)
                row.update(
                    alternative_length=len(b),
                    direct=pair["direct_winner"],
                    swapped=pair["swapped_winner"],
                )
            rows.append(row)
    return rows
