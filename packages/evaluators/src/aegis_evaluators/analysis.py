"""Offline, case-paired comparisons. No model calls or automatic label creation."""

import csv
import io
import math
from collections import Counter
from random import Random
from statistics import mean
from typing import Literal

from pydantic import Field, JsonValue

from .contracts import Contract, Dimension, EvaluationReport, Identifier


class Label(Contract):
    case_id: Identifier
    dimension: Dimension
    reviewer: Identifier
    source: Literal["human", "synthetic"]
    raw: int = Field(ge=0, le=2)
    rationale: str = Field(min_length=1, max_length=500, pattern=r"\S")


def import_labels(content: str) -> list[Label]:
    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames or sorted(reader.fieldnames) != sorted(Label.model_fields):
        raise ValueError("Invalid annotation header")
    labels = []
    seen = set()
    for n, row in enumerate(reader, 2):
        if row["raw"] not in ("0", "1", "2"):
            raise ValueError(f"Invalid grade at line {n}")
        label = Label.model_validate({**row, "raw": int(row["raw"])})
        key = (label.case_id, label.dimension, label.reviewer)
        if key in seen:
            raise ValueError(f"Duplicate annotation at line {n}")
        seen.add(key)
        labels.append(label)
    if not labels:
        raise ValueError("No annotations")
    return labels


def agreement(left: list[int], right: list[int]) -> dict[str, JsonValue]:
    if (
        len(left) != len(right)
        or not left
        or any(type(x) is not int or x not in range(3) for x in left + right)
    ):
        raise ValueError("Expected aligned ordinal scores")
    n = len(left)
    a, b = Counter(left), Counter(right)
    pairs = Counter(zip(left, right, strict=True))
    observed = sum(pairs[i, i] for i in range(3)) / n
    chance = sum(a[i] * b[i] for i in range(3)) / (n * n)
    return {
        "n": n,
        "agreement": observed,
        "chance": chance,
        "confusion": [[pairs[i, j] for j in range(3)] for i in range(3)],
        "kappa": (observed - chance) / (1 - chance)
        if len(a) > 1 and len(b) > 1
        else None,
    }


def compare_labels(
    labels: list[Label], report: EvaluationReport, dimension: Dimension, reviewer: str
) -> dict[str, JsonValue]:
    chosen = [
        label
        for label in labels
        if label.dimension == dimension and label.reviewer == reviewer
    ]
    if len({label.source for label in chosen}) != 1:
        raise ValueError("Choose one annotation source")
    manual = {label.case_id: label.raw for label in chosen}
    auto: dict[str, int] = {}
    for row in report.results:
        if row.score is None or row.metric != "judge":
            continue
        audit = row.audit
        settings = audit.get("settings")
        if not isinstance(settings, dict) or settings.get("mode") == "pairwise":
            raise ValueError("Use individual answer grades")
        orders = audit.get("orders")
        if isinstance(orders, list) and orders and isinstance(orders[0], dict):
            groups = orders[0].get("grades")
            if isinstance(groups, list) and groups and isinstance(groups[0], dict):
                mark = groups[0].get(dimension)
                if isinstance(mark, dict) and type(mark.get("raw")) is int:
                    raw = mark["raw"]
                    assert isinstance(raw, int)
                    auto[row.case_id] = raw
    common = sorted(manual.keys() & auto.keys())
    result = agreement([manual[i] for i in common], [auto[i] for i in common])
    result.update(
        {
            "source": chosen[0].source,
            "dimension": dimension,
            "reviewer": reviewer,
            "disagreements": [i for i in common if manual[i] != auto[i]],
            "unpaired": [
                *sorted(
                    ({r.case_id for r in report.results} | manual.keys()) - set(common)
                )
            ],
        }
    )
    return result


def paired_bootstrap(
    baseline: dict[str, list[float]],
    candidate: dict[str, list[float]],
    *,
    seed: int = 42,
    resamples: int = 2000,
) -> dict[str, JsonValue]:
    """Resample case-level paired means, preserving every within-case repetition."""
    if baseline.keys() != candidate.keys() or not baseline or resamples < 2:
        raise ValueError("Aligned nonempty cases required")
    deltas = []
    for key in sorted(baseline):
        a, b = baseline[key], candidate[key]
        if not a or len(a) != len(b) or not all(math.isfinite(x) for x in a + b):
            raise ValueError("Invalid paired repetitions")
        deltas.append(mean(b) - mean(a))
    rng = Random(seed)
    samples = sorted(mean(rng.choices(deltas, k=len(deltas))) for _ in range(resamples))
    low = samples[math.ceil(0.025 * resamples) - 1]
    high = samples[math.ceil(0.975 * resamples) - 1]
    return {
        "method": "paired case percentile 95% nearest rank",
        "seed": seed,
        "resamples": resamples,
        "cases": len(deltas),
        "delta": mean(deltas),
        "low": low,
        "high": high,
        "inconclusive": low <= 0 <= high or len(deltas) < 2,
    }


def verbosity(
    short: EvaluationReport,
    long: EvaluationReport,
    lengths: dict[str, tuple[int, int]],
    *,
    seed: int = 42,
    resamples: int = 2000,
) -> dict[str, JsonValue]:
    """Compare pre-matched content variants graded independently with the same configuration."""
    first = {r.case_id: r for r in short.results}
    second = {r.case_id: r for r in long.results}
    if first.keys() != second.keys() or first.keys() != lengths.keys():
        raise ValueError("Unmatched cases")
    a: dict[str, list[float]] = {}
    b: dict[str, list[float]] = {}
    for key, (short_len, long_len) in lengths.items():
        x, y = first[key], second[key]
        if x.config_id != y.config_id or short_len < 1 or long_len <= short_len:
            raise ValueError("Incompatible configuration or lengths")
        if x.score is not None and y.score is not None:
            a[key] = [x.score]
            b[key] = [y.score]
    result = paired_bootstrap(a, b, seed=seed, resamples=resamples)
    result.update(
        {
            "excluded": [*sorted(first.keys() - a.keys())],
            "longer_wins": sum(b[k] > a[k] for k in a),
            "shorter_wins": sum(a[k] > b[k] for k in a),
            "ties": sum(a[k] == b[k] for k in a),
        }
    )
    return result
