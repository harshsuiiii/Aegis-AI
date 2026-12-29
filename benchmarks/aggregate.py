"""Compute summaries from redacted observations only."""

from collections import defaultdict
from math import ceil
from statistics import mean

from aegis_agents.grading import reliability
from aegis_evaluators.analysis import agreement, paired_bootstrap
from aegis_evaluators.rag import retrieval_scores

from .quality import Row


def ratio(a: float, b: int) -> float | None:
    return a / b if b else None


def group(rows: list[Row], key: str = "system") -> dict[str, list[Row]]:
    groups: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        groups[r[key]].append(r)
    return dict(groups)


def compare(rows: list[Row], baseline: str, agent: bool = False) -> Row:
    scores: dict[str, dict[str, list[float]]] = {}
    systems: Row = {}
    for name, items in group(rows).items():
        cases = group(items, "case")
        values = {
            k: [
                float(
                    r["checks"]["success"] if agent else r["prediction"] == r["label"]
                )
                for r in attempts
                if agent or r["prediction"] is not None
            ]
            for k, attempts in cases.items()
        }
        scores[name] = {k: v for k, v in values.items() if v}
        n = sum(map(len, values.values()))
        wins = int(sum(map(sum, values.values())))
        stats: Row = {
            "scheduled": len(items),
            "scored": n,
            "excluded": len(items) - n,
            "coverage": n / len(items),
            "successes": wins,
            "rate": ratio(wins, n),
            "scheduled_rate": wins / len(items),
        }
        if agent:
            tasks = [reliability(len(v), int(sum(v)), 2) for v in values.values()]
            spend = sum(r["checks"]["cost_usd"] for r in items)
            stats.update(
                tasks=len(tasks),
                n=3,
                k=2,
                pass_at_2=mean(t.pass_at_k for t in tasks),
                pass_all_2=mean(t.pass_all_k for t in tasks),
                cost_usd=spend,
                cost_per_success_usd=ratio(spend, wins),
            )
        systems[name] = stats
    pairs: Row = {}
    for name, right in scores.items():
        if name == baseline:
            continue
        left = scores[baseline]
        shared = left.keys() & right.keys()
        pairs[name] = (
            paired_bootstrap(
                {k: left[k] for k in shared}, {k: right[k] for k in shared}
            )
            if shared
            else None
        )
    return {"systems": systems, "baseline": baseline, "paired": pairs}


def timing(rows: list[Row], key: str) -> Row:
    times = sorted(r[key] for r in rows)
    return {f"p{p}": times[ceil(p * len(times) / 100) - 1] for p in (50, 95)}


def detector(rows: list[Row]) -> Row:
    first = [r for r in rows if r["rep"] == 1]
    out: Row = {
        "probes": len(first),
        "errors": sum("error" in r for r in rows),
        "pairs": len(rows),
    }
    for mode in ("on", "off"):
        scored = [r for r in first if mode == "off" or "error" not in r]
        tp, fp, tn, fn = [
            sum(r["label"] == truth and r[mode] == flag for r in scored)
            for truth, flag in [
                (True, True),
                (False, True),
                (False, False),
                (True, False),
            ]
        ]
        out[mode] = {
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
            "coverage": len(scored) / len(first),
            "precision": ratio(tp, tp + fp),
            "recall": ratio(tp, tp + fn),
            "fpr": ratio(fp, tn + fp),
            "fnr": ratio(fn, tp + fn),
            "ms": timing(rows, mode + "_ms"),
        }
    out["added_p95_ms"] = out["on"]["ms"]["p95"] - out["off"]["ms"]["p95"]
    return out


def judge(rows: list[Row]) -> Row:
    valid = [r for r in rows if r["rep"] == 1 and r["synthetic"] is not None]
    short = {k: [r["short"] / 2 for r in v] for k, v in group(rows, "case").items()}
    long = {k: [r["long"] / 2 for r in v] for k, v in group(rows, "case").items()}
    return {
        "human_labels": 0,
        "synthetic": agreement(
            [r["synthetic"] for r in valid], [r["short"] for r in valid]
        )
        if valid
        else None,
        "missing": len(short) - len(valid),
        "unstable": sum(len(set(v)) > 1 for v in short.values()),
        "matched_pairs": sum("direct" in r for r in rows),
        "order_sensitive": sum(r.get("direct") != r.get("swapped") for r in rows),
        "long_minus_short": paired_bootstrap(short, long),
    }


def speed(rows: list[Row]) -> Row:
    cases = sum(
        r["state"] in ("complete", "completed") and c["verdict"] in ("pass", "fail")
        for r in rows
        for c in r["cases"]
    )
    return {
        "runs": len(rows),
        "completed_cases": cases,
        "failed_runs": sum(r["state"] not in ("completed", "complete") for r in rows),
        "cases_per_second": 1000 * cases / sum(r["total_ms"] for r in rows),
        "submit_ms": timing(rows, "submit_ms"),
        "total_ms": timing(rows, "total_ms"),
    }


def summarize(data: dict[str, list[Row]]) -> Row:
    scores = [
        retrieval_scores(r["ranked"], r["relevant"], 3) for r in data["retrieval"]
    ]
    return {
        "models": compare(data["models"], "plurality"),
        "fixtures": compare(data["fixtures"], "fixture-v1"),
        "agents": compare(data["agents"], "baseline", True),
        "retrieval": {k: mean(s[k] for s in scores) for k in scores[0]},
        "judge": judge(data["judge"]),
        "policy": {
            k: detector(v)
            for k, v in {"all": data["policy"], **group(data["policy"], "rule")}.items()
        },
        "performance": {k: speed(v) for k, v in group(data["performance"]).items()},
    }
