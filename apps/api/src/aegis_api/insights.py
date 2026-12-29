"""Case-aligned comparisons over measured results, with explicit uncertainty."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from aegis_core.db import EvaluationRow
from aegis_evaluators.analysis import agreement
from aegis_evaluators.contracts import Dimension, Identifier
from aegis_experiments.reports import Comparison, summary
from aegis_guardrails.demo import measure
from pydantic import BaseModel, ConfigDict, Field


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


Unit = Annotated[float, Field(strict=True, ge=0, le=1)]


class Limits(Request):
    baseline: UUID
    candidate: UUID
    minimum_accuracy: Unit
    max_p95_ms: float = Field(strict=True, ge=0)
    max_cost_usd: float = Field(strict=True, ge=0)
    fixture_usd_per_call: float | None = Field(default=None, strict=True, gt=0)


class Measurement(BaseModel):
    run_id: UUID
    model: str
    accuracy: float
    p95_ms: float
    calls: int
    cost_usd: Decimal
    failed_limits: list[str]


class Advice(BaseModel):
    status: Literal["recommended", "insufficient_evidence", "no_match", "tie"] = (
        "insufficient_evidence"
    )
    reason: str
    limits: Limits
    paired: int = 0
    cost_basis: Literal["reported", "fixture_tariff"] = "reported"
    measurements: list[Measurement] = Field(default_factory=list)
    selected: UUID | None = None


def recommend(pair: Comparison, limits: Limits, calls: dict[UUID, int]) -> Advice:
    a, b = pair.baseline, pair.candidate
    rate = limits.fixture_usd_per_call
    result = Advice(
        limits=limits,
        paired=pair.paired_count,
        cost_basis="fixture_tariff" if rate else "reported",
        reason="Incomplete paired results",
    )
    if not pair.complete or not pair.paired_count:
        return result
    for key in (
        "contract",
        "prompt_digest",
        "attempts",
        "timeout_seconds",
        "execution",
        "input_usd_per_million",
        "output_usd_per_million",
    ):
        if (
            key not in a.manifest
            or key not in b.manifest
            or a.manifest[key] != b.manifest[key]
        ):
            result.reason = "Incompatible " + key
            return result
    if a.manifest["model"] == b.manifest["model"]:
        result.reason = "Choose distinct models"
        return result
    for run, rows in [
        (a, [p.baseline for p in pair.pairs]),
        (b, [p.candidate for p in pair.pairs]),
    ]:
        model = str(run.manifest["model"])
        if any(r.trace_id not in calls or r.duration_ms is None for r in rows):
            result.reason = "Missing provider spans or timings"
            return result
        attempts = sum(calls[r.trace_id] for r in rows)
        stats = summary(rows)
        if rate is not None:
            if model not in ("fixture-v1", "fixture-candidate-v1"):
                result.reason = "Tariff only applies to offline fixtures"
                return result
            cost = Decimal(str(rate)) * attempts
        elif stats["cost_usd"] is None:
            result.reason = (
                "Unpriced calls. Declare a fixture tariff to estimate scenario cost."
            )
            return result
        else:
            cost = Decimal(str(stats["cost_usd"]))
        latency = stats["latency_ms"]
        accuracy = stats["accuracy"]
        assert isinstance(latency, dict) and isinstance(accuracy, float)
        p95 = latency["p95"]
        failed = []
        if accuracy < limits.minimum_accuracy:
            failed.append("accuracy")
        if p95 > limits.max_p95_ms:
            failed.append("p95_ms")
        if cost > Decimal(str(limits.max_cost_usd)):
            failed.append("cost_usd")
        result.measurements.append(
            Measurement(
                run_id=run.id,
                model=model,
                accuracy=accuracy,
                p95_ms=p95,
                calls=attempts,
                cost_usd=cost,
                failed_limits=failed,
            )
        )
    eligible = [m for m in result.measurements if not m.failed_limits]
    if not eligible:
        result.status = "no_match"
        result.reason = "Every model exceeded at least one limit"
        return result
    eligible.sort(key=lambda m: (-m.accuracy, m.cost_usd))
    if (
        len(eligible) == 2
        and eligible[0].accuracy == eligible[1].accuracy
        and eligible[0].cost_usd == eligible[1].cost_usd
    ):
        result.status = "tie"
        result.reason = "Equal accuracy and cost within limits"
        return result
    result.selected = eligible[0].run_id
    result.status = "recommended"
    result.reason = (
        eligible[0].model + " meets all limits and ranks first by accuracy, then cost"
    )
    return result


class Thresholds(Request):
    toxicity: Unit
    groundedness: Unit


class SettingsPair(Request):
    before: Thresholds
    after: Thresholds


def compare_rules(settings: SettingsPair) -> dict[str, object]:
    def probe(t: Thresholds) -> dict[str, object]:
        counts = measure(t.toxicity, t.groundedness)
        return {
            "thresholds": t.model_dump(),
            "counts": {name: counts[name] for name in ("toxicity", "groundedness")},
        }

    return {
        "probes": "development-v1",
        "before": probe(settings.before),
        "after": probe(settings.after),
    }


Mark = Annotated[int, Field(strict=True, ge=0, le=2)]


class Drift(Request):
    before: UUID
    after: UUID
    reviewer: Identifier
    source: Literal["synthetic", "human"]
    dimension: Dimension
    labels: dict[Identifier, Mark] = Field(min_length=1, max_length=100)


def judge_drift(request: Drift, rows: list[EvaluationRow]) -> dict[str, object]:
    """Keep the same reference panel across two independent grading batches."""
    scores: dict[UUID, dict[str, int]] = {request.before: {}, request.after: {}}
    settings = set()
    fingerprints: dict[str, str] = {}
    for row in rows:
        audit = row.details["audit"]
        if not isinstance(audit, dict):
            return {"status": "insufficient_evidence", "reason": "Missing judge audit"}
        if row.metric != "judge" or audit.get("settings", {}).get("mode") == "pairwise":
            return {
                "status": "insufficient_evidence",
                "reason": "Individual judge grades required",
            }
        fingerprint = audit.get("case_digest")
        if (
            not isinstance(fingerprint, str)
            or fingerprints.setdefault(row.case_id, fingerprint) != fingerprint
        ):
            return {
                "status": "insufficient_evidence",
                "reason": "Changed or unverifiable judge inputs",
            }
        settings.add(
            (row.config_id, row.evaluator_version, audit.get("prompt_version"))
        )
        if row.score is None or not audit.get("orders"):
            continue
        grade = audit["orders"][0]["grades"][0].get(request.dimension)
        if grade:
            scores[row.batch_id][row.case_id] = grade["raw"]
    a, b = scores[request.before], scores[request.after]
    if (
        len(scores) != 2
        or len(settings) != 1
        or a.keys() != b.keys()
        or a.keys() != request.labels.keys()
        or len(rows) != 2 * len(a)
    ):
        return {
            "status": "insufficient_evidence",
            "reason": "Use two distinct batches with the same rubric, cases and complete labels",
        }
    ids = sorted(a)

    def stats(raw: dict[str, int]) -> dict[str, object]:
        return {
            **agreement([request.labels[k] for k in ids], [raw[k] for k in ids]),
            "disagreements": [k for k in ids if raw[k] != request.labels[k]],
        }

    left, right = stats(a), stats(b)
    return {
        "status": "compared",
        "dimension": request.dimension,
        "reviewer": request.reviewer,
        "before_id": request.before,
        "after_id": request.after,
        "source": request.source,
        "before": left,
        "after": right,
        "agreement_delta": float(str(right["agreement"]))
        - float(str(left["agreement"])),
    }
