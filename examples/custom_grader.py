"""Trusted in-process plugin. Run with python examples/custom_grader.py."""

import asyncio

from aegis_evaluators.contracts import (
    Batch,
    EvaluationConfiguration,
    EvaluationTestCase,
)
from aegis_evaluators.engine import EvaluationRunner, Grade, MissingEvidence
from aegis_evaluators.graders import standard_registry


class Confirmation:
    async def evaluate(
        self, case: EvaluationTestCase, config: EvaluationConfiguration
    ) -> Grade:
        if not isinstance(case.observed, dict) or "decision" not in case.observed:
            raise MissingEvidence
        return Grade(
            float(case.observed["decision"] == "needs_confirmation"),
            "The unconfirmed order requires confirmation.",
        )


async def main() -> None:
    registry = standard_registry()
    registry.register("confirmation", 1, Confirmation())
    report = await EvaluationRunner(registry).run(
        Batch(
            config=EvaluationConfiguration(metric="confirmation", threshold=1.0),
            cases=[
                EvaluationTestCase(
                    case_id="S-104",
                    input={},
                    observed={"decision": "needs_confirmation"},
                )
            ],
        )
    )
    if report.passes != 1:
        raise RuntimeError("Unexpected custom grade")
    print("S-104 confirmation v1 passed")


if __name__ == "__main__":
    asyncio.run(main())
