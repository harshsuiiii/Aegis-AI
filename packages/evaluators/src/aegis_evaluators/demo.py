"""Run from the workspace root. All annotations are synthetic."""

import asyncio
import json
from pathlib import Path

from .analysis import compare_labels, import_labels, verbosity
from .contracts import Batch, EvaluationConfiguration, EvaluationTestCase, Rubric
from .engine import EvaluationRunner
from .graders import standard_registry
from .rag import HANDBOOK, extractive_answer

WINDOW = "What is the refund window after delivery?"


async def main() -> None:
    runner = EvaluationRunner(standard_registry())
    cases = [
        EvaluationTestCase(
            case_id="Missing",
            input={},
            question=WINDOW,
            retrieved_ids=["H01"],
            observed={"answer": "I don't know."},
        ),
        EvaluationTestCase(
            case_id="Wrong",
            input={},
            question=WINDOW,
            observed={"answer": HANDBOOK["H02"].opposite + " [H02]."},
        ),
        EvaluationTestCase(
            case_id="Control",
            input={},
            question=WINDOW,
            observed={"answer": extractive_answer(WINDOW)},
        ),
    ]
    for metric in ("recall_at_k", "citation", "faithfulness"):
        report = await runner.run(
            Batch(cases=cases, config=EvaluationConfiguration(metric=metric, k=1))
        )
        print(
            metric,
            [
                (r.case_id, r.score, r.error_code or r.audit.get("claim_labels"))
                for r in report.results
            ],
        )

    questions = [
        WINDOW,
        "Do refunds require explicit customer confirmation?",
        "Are undelivered orders eligible?",
        "What do missing orders return?",
    ]
    short = []
    long = []
    lengths = {}
    for i, q in enumerate(questions, 1):
        answer = (
            extractive_answer(q) if i != 3 else HANDBOOK["H06"].opposite + " [H06]."
        )
        item = EvaluationTestCase(
            case_id=f"R-{i}", input={}, question=q, observed={"answer": answer}
        )
        expanded = answer + " " + answer
        short.append(item)
        long.append(item.model_copy(update={"observed": {"answer": expanded}}))
        lengths[item.case_id] = (len(answer), len(expanded))
    cfg = EvaluationConfiguration(
        metric="judge", k=1, rubric=Rubric(dimensions=["correctness"])
    )
    original = await runner.run(Batch(cases=short, config=cfg))
    expanded_report = await runner.run(Batch(cases=long, config=cfg))
    labels = import_labels(
        Path("datasets/judge-synthetic-v1.csv").read_text(encoding="utf8")
    )
    print("Synthetic software checks only")
    print(json.dumps(compare_labels(labels, original, "correctness", "fixture")))
    print(json.dumps(verbosity(original, expanded_report, lengths)))


if __name__ == "__main__":
    asyncio.run(main())
