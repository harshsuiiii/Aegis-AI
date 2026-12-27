"""Execute independent attempts and aggregate per task, never across pooled draws."""

from statistics import mean
from time import perf_counter_ns
from typing import Self
from uuid import uuid4

from aegis_evaluators.contracts import Contract, EvaluationReport, EvaluationResult
from aegis_experiments.imports import CaseID
from pydantic import Field, model_validator

from .grading import Checks, Reliability, grade, reliability
from .graph import Agent, play
from .simulator import CLOCK, Scenario, Simulator, scenarios


class Simulation(Contract):
    case_ids: list[CaseID] = Field(min_length=1, max_length=50)
    agent: Agent = "baseline"
    repetitions: int = Field(default=1, ge=1, le=10)
    k: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        if len(set(self.case_ids)) != len(self.case_ids) or self.k > self.repetitions:
            raise ValueError("Invalid case selection or k")
        return self


class Report(Contract):
    agent: Agent
    n: int
    k: int
    attempts: list[EvaluationReport]
    tasks: dict[str, Reliability]
    pass_at_k: float
    pass_all_k: float
    success_rate: float
    cost_usd: float
    cost_per_success_usd: float | None


async def evaluate(case: Scenario, agent: Agent, repetition: int) -> EvaluationResult:
    started = perf_counter_ns()
    code = case.facts.order_id
    world = Simulator(case.facts, case.paid_paise, case.ambiguous)
    before = world.snapshot()
    answer = await play(world, code, agent)
    after = world.snapshot()
    checks = grade(case, world.events, after, answer)
    return EvaluationResult(
        metric="refund_task",
        evaluator_version=1,
        config_id=f"refunds-v1-{agent}",
        case_id=code,
        trace_id=uuid4(),
        score=float(checks.success),
        threshold=1.0,
        verdict="pass" if checks.success else "fail",
        explanation="All required checks passed."
        if checks.success
        else "See failed checks in audit.",
        evidence_ids=[],
        duration_ms=round((perf_counter_ns() - started) / 1_000_000),
        audit={
            "scenario_version": "refunds-v1",
            "clock": CLOCK.isoformat(),
            "agent": agent,
            "repetition": repetition,
            "before": before.model_dump(mode="json"),
            "after": after.model_dump(mode="json"),
            "expected": case.expected.model_dump(mode="json"),
            "expected_answer": case.answer,
            "answer": answer,
            "checks": checks.model_dump(mode="json"),
            "events": [
                e.model_dump(mode="json", exclude_none=True) for e in world.events
            ],
        },
    )


async def simulate(body: Simulation) -> Report:
    data = scenarios()
    if not set(body.case_ids) <= data.keys():
        raise ValueError("Unknown scenario")
    batches = []
    wins = dict.fromkeys(body.case_ids, 0)
    for repetition in range(1, body.repetitions + 1):
        rows = [
            await evaluate(data[code], body.agent, repetition) for code in body.case_ids
        ]
        for row in rows:
            wins[row.case_id] += int(row.verdict == "pass")
        batches.append(EvaluationReport.build(uuid4(), rows))
    tasks = {
        code: reliability(body.repetitions, count, body.k)
        for code, count in wins.items()
    }
    successes = sum(wins.values())
    # Include every attempted task in spend, including failed tasks.
    spend = sum(
        Checks.model_validate(row.audit["checks"]).cost_usd
        for batch in batches
        for row in batch.results
    )
    return Report(
        agent=body.agent,
        n=body.repetitions,
        k=body.k,
        attempts=batches,
        tasks=tasks,
        pass_at_k=mean(t.pass_at_k for t in tasks.values()),
        pass_all_k=mean(t.pass_all_k for t in tasks.values()),
        success_rate=successes / (body.repetitions * len(tasks)),
        cost_usd=spend,
        cost_per_success_usd=spend / successes if successes else None,
    )
