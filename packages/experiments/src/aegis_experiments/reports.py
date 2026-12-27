import csv
import io
import json
from datetime import datetime
from decimal import Decimal
from math import ceil
from statistics import mean, median, pstdev
from typing import Literal
from uuid import UUID

from aegis_evaluators.analysis import paired_bootstrap
from aegis_evaluators.contracts import safe_cell
from pydantic import BaseModel, ConfigDict, JsonValue

from .imports import Decision


class Conflict(Exception):
    """The request is incompatible with a previous run."""


class Observation(BaseModel):
    case_id: str
    expected: Decision
    observed: Decision | None
    trace_id: UUID
    score: float | None
    verdict: Literal["pass", "fail", "error", "unavailable"]
    evidence_ids: list[str]
    error_code: str | None
    duration_ms: float | None
    cost_usd: Decimal | None


class SavedRun(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    experiment_id: UUID
    version_id: UUID
    prompt_id: UUID
    status: str
    created_at: datetime
    finished_at: datetime | None
    manifest: dict[str, JsonValue]
    summary: dict[str, JsonValue]


def summary(rows: list[Observation]) -> dict[str, object]:
    scores = [r.score for r in rows if r.score is not None]
    times = sorted(r.duration_ms for r in rows if r.duration_ms is not None)
    costs = [r.cost_usd for r in rows if r.cost_usd is not None]
    total = len(rows)
    spent = sum(costs, Decimal(0)) if len(costs) == total else None
    passed = sum(r.verdict == "pass" for r in rows)
    return {
        "scheduled": total,
        "valid": len(scores),
        "passes": passed,
        "failures": sum(r.verdict == "fail" for r in rows),
        "errors": sum(r.verdict == "error" for r in rows),
        "unavailable": sum(r.verdict == "unavailable" for r in rows),
        "coverage": len(scores) / total,
        "accuracy": passed / len(scores) if scores else None,
        "scheduled_pass_rate": passed / total,
        "mean": mean(scores) if scores else None,
        "median": median(scores) if scores else None,
        "stddev": pstdev(scores) if scores else None,
        "timed": len(times),
        "latency_ms": {
            f"p{p}": times[ceil(p * len(times) / 100) - 1] if times else None
            for p in (50, 95, 99)
        },
        "unpriced": total - len(costs),
        "cost_usd": str(spent) if spent is not None else None,
        "cost_per_success_usd": str(spent / passed)
        if spent is not None and passed
        else None,
    }


class Pair(BaseModel):
    case_id: str
    baseline: Observation
    candidate: Observation
    change: Literal["excluded", "regression", "improvement", "unchanged"]
    delta: float | None


class Comparison(BaseModel):
    baseline: SavedRun
    candidate: SavedRun
    pairs: list[Pair]
    paired_count: int
    complete: bool
    exclusions: list[str]
    regressions: list[str]
    improvements: list[str]
    interval: dict[str, JsonValue] | None
    delta: float | None

    def changes_csv(self) -> str:
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        columns = (
            "observed",
            "score",
            "verdict",
            "trace_id",
            "error_code",
            "duration_ms",
            "cost_usd",
            "evidence_ids",
        )
        writer.writerow(
            [
                "case_id",
                "expected",
                "change",
                "baseline_id",
                "candidate_id",
                *[f"{side}_{k}" for side in ("baseline", "candidate") for k in columns],
            ]
        )
        for pair in self.pairs:
            if pair.change == "unchanged":
                continue
            writer.writerow(
                [
                    pair.case_id,
                    pair.baseline.expected,
                    pair.change,
                    self.baseline.id,
                    self.candidate.id,
                    *[
                        json.dumps(row.evidence_ids)
                        if k == "evidence_ids"
                        else safe_cell(getattr(row, k))
                        for row in (pair.baseline, pair.candidate)
                        for k in columns
                    ],
                ]
            )
        return stream.getvalue()


def compare(
    a: SavedRun, b: SavedRun, left: list[Observation], right: list[Observation]
) -> Comparison:
    if (
        a.id == b.id
        or a.version_id != b.version_id
        or a.experiment_id != b.experiment_id
        or any(
            a.manifest[k] != b.manifest[k]
            for k in (
                "metric",
                "evaluator_version",
                "threshold",
                "snapshot_digest",
                "repetitions",
            )
        )
    ):
        raise Conflict
    before = {r.case_id: r for r in left}
    after = {r.case_id: r for r in right}
    if (
        before.keys() != after.keys()
        or sorted(before) != a.manifest["case_ids"]
        or sorted(after) != b.manifest["case_ids"]
        or not before
        or len(before) != len(left)
        or len(after) != len(right)
    ):
        raise Conflict
    pairs = []
    x: dict[str, list[float]] = {}
    y: dict[str, list[float]] = {}
    for key, u in sorted(before.items()):
        v = after[key]
        if u.expected != v.expected:
            raise Conflict
        pair = Pair(case_id=key, baseline=u, candidate=v, change="excluded", delta=None)
        if u.score is not None and v.score is not None:
            x[key] = [u.score]
            y[key] = [v.score]
            pair.delta = v.score - u.score
            pair.change = (
                "unchanged"
                if u.verdict == v.verdict
                else ("regression" if u.verdict == "pass" else "improvement")
            )
        pairs.append(pair)
    excluded = [p.case_id for p in pairs if p.change == "excluded"]
    return Comparison(
        baseline=a,
        candidate=b,
        pairs=pairs,
        paired_count=len(x),
        complete=not excluded,
        exclusions=excluded,
        regressions=[p.case_id for p in pairs if p.change == "regression"],
        improvements=[p.case_id for p in pairs if p.change == "improvement"],
        interval=paired_bootstrap(x, y) if x else None,
        delta=mean(p.delta for p in pairs if p.delta is not None) if x else None,
    )
