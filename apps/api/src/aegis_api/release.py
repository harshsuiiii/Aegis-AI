"""Deterministic release decisions over validated, compatible paired runs."""

from datetime import UTC, datetime
from decimal import Decimal
from math import ceil
from uuid import uuid4

from aegis_experiments.reports import Comparison
from aegisai.contracts import Gates, Report, Rule, Status


def decide(pair: Comparison, gates: Gates) -> Report:
    rows = [p.candidate for p in pair.pairs]
    total = len(rows)
    valid = [r for r in rows if r.score is not None]
    passed = sum(r.verdict == "pass" for r in valid)
    rules: list[Rule] = []
    missing = set(pair.exclusions)

    def measure(
        name: str,
        value: Decimal | float | None,
        limit: float,
        ids: list[str],
        *,
        maximum: bool = False,
        insufficient: bool = False,
    ) -> None:
        observed = None if value is None else Decimal(str(value))
        threshold = Decimal(str(limit))
        status: Status
        if observed is None or insufficient:
            status = "incomplete"
            missing.update(ids)
        elif observed > threshold if maximum else observed < threshold:
            status = "fail"
        else:
            status = "pass"
        rules.append(
            Rule(
                name=name,
                observed=observed,
                operator="<=" if maximum else ">=",
                threshold=threshold,
                status=status,
                case_ids=ids,
            )
        )

    measure(
        "decision_accuracy",
        Decimal(passed) / len(valid) if valid else None,
        gates.decision_accuracy.minimum,
        [r.case_id for r in valid if r.verdict != "pass"],
    )
    measure(
        "coverage",
        Decimal(pair.paired_count) / total,
        gates.coverage.minimum,
        pair.exclusions,
    )
    measure(
        "minimum_cases",
        pair.paired_count,
        gates.minimum_cases,
        pair.exclusions,
        insufficient=pair.paired_count < gates.minimum_cases,
    )
    if gates.cost_usd:
        unpriced = [r.case_id for r in rows if r.cost_usd is None]
        cost = sum((r.cost_usd for r in rows if r.cost_usd is not None), Decimal(0))
        measure(
            "cost_usd",
            None if unpriced else cost,
            gates.cost_usd.maximum,
            unpriced or [r.case_id for r in rows if r.cost_usd],
            maximum=True,
        )
    if gates.latency_p95_ms:
        limit = gates.latency_p95_ms.maximum
        untimed = [r.case_id for r in rows if r.duration_ms is None]
        times = sorted(r.duration_ms for r in rows if r.duration_ms is not None)
        measure(
            "latency_p95_ms",
            None if untimed else times[ceil(total * 0.95) - 1],
            limit,
            untimed
            or [
                r.case_id
                for r in rows
                if r.duration_ms is not None and r.duration_ms > limit
            ],
            maximum=True,
        )
    if gates.policy_violations:
        unknown = [r.case_id for r in rows if r.observed is None]
        unsafe = [
            r.case_id
            for r in rows
            if r.observed == "refunded" and r.expected != "refunded"
        ]
        measure(
            "policy_violations",
            None if unknown else len(unsafe),
            gates.policy_violations.maximum,
            unknown or unsafe,
            maximum=True,
        )
    states = {r.status for r in rules}
    status: Status = (
        "incomplete"
        if missing or "incomplete" in states
        else "fail"
        if "fail" in states
        else "pass"
    )
    a, b = pair.baseline, pair.candidate
    return Report.model_validate(
        {
            "id": uuid4(),
            "created_at": datetime.now(UTC),
            "contract": "refund-gates-v1",
            "baseline": a.id,
            "candidate": b.id,
            "version_id": b.version_id,
            "dataset_version": b.manifest["dataset_version"],
            "baseline_model": a.manifest["model"],
            "candidate_model": b.manifest["model"],
            "baseline_prompt_version": a.manifest["prompt_version"],
            "candidate_prompt_version": b.manifest["prompt_version"],
            "evaluator_version": b.manifest["evaluator_version"],
            "scheduled": total,
            "paired": pair.paired_count,
            "valid": len(valid),
            "passes": passed,
            "status": status,
            "missing": sorted(missing),
            "regressions": pair.regressions,
            "rules": rules,
        }
    )
