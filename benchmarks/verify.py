"""Independent development-v1 audit. Only the Python standard library is needed."""

import hashlib
import json
import math
import random
import sys
from itertools import combinations, product
from pathlib import Path
from statistics import fmean
from typing import Any

Row = dict[str, Any]


def require(ok: bool, what: str) -> None:
    if not ok:
        raise ValueError(what)


def check(saved: Row, **expected: Any) -> None:
    for k, v in expected.items():
        actual = saved[k]
        require(
            math.isclose(actual, v, abs_tol=1e-12)
            if isinstance(v, float)
            else actual == v,
            k,
        )


def interval(summary: Row, delta: list[float]) -> None:
    rng = random.Random(42)
    estimates = sorted(fmean(rng.choices(delta, k=len(delta))) for _ in range(2000))
    low, high = estimates[49], estimates[1949]
    check(
        summary,
        seed=42,
        resamples=2000,
        cases=len(delta),
        delta=fmean(delta),
        low=low,
        high=high,
        inconclusive=low <= 0 <= high or len(delta) < 2,
    )


def comparison(rows: list[Row], saved: Row, systems: list[str], reps: int) -> None:
    cases = [f"S-{i}" for i in range(101, 151)]
    index = {(r["system"], r["case"], r.get("rep", 1)): r for r in rows}
    require(
        len(index) == len(rows)
        and index.keys() == set(product(systems, cases, range(1, reps + 1))),
        "case grid",
    )
    require(
        sorted(saved["systems"]) == sorted(systems) and saved["baseline"] == systems[0],
        "cohort",
    )
    means: dict[str, dict[str, float]] = {}
    for name in systems:
        scores: dict[str, list[bool]] = {}
        cost = 0.0
        for key in cases:
            for rep in range(1, reps + 1):
                r = index[name, key, rep]
                if reps == 3:
                    success = all(
                        r["checks"][field]
                        for field in (
                            "tool_choice",
                            "arguments",
                            "ordering",
                            "policy",
                            "ledger",
                            "ticket",
                            "answer_consistent",
                        )
                    )
                    require(success == r["checks"]["success"], "agent verdict")
                    cost += r["checks"]["cost_usd"]
                else:
                    require(
                        r["label"] == index[systems[0], key, 1]["label"], "reference"
                    )
                    if name.startswith("fixture"):
                        missing = key > "S-105"
                        require(
                            (r["prediction"] is None) == missing
                            and r["exclusion"] == ("unmapped" if missing else None),
                            "fixture exclusion",
                        )
                        if missing:
                            continue
                    else:
                        require(
                            r["prediction"] is not None and 0 < r["training"] < 50,
                            "training",
                        )
                    success = r["prediction"] == r["label"]
                scores.setdefault(key, []).append(success)
        means[name] = {k: fmean(vals) for k, vals in scores.items()}
        wins = sum(sum(vals) for vals in scores.values())
        n = len(scores) * reps
        stats = saved["systems"][name]
        check(
            stats,
            scheduled=50 * reps,
            successes=wins,
            scored=n,
            excluded=50 * reps - n,
            coverage=len(scores) / 50,
            rate=wins / n,
            scheduled_rate=wins / (50 * reps),
        )
        if reps == 3:
            pairs = [p for vals in scores.values() for p in combinations(vals, 2)]
            check(
                stats,
                tasks=50,
                n=3,
                k=2,
                pass_at_2=fmean(map(any, pairs)),
                pass_all_2=fmean(map(all, pairs)),
                cost_usd=cost,
                cost_per_success_usd=cost / wins if wins else None,
            )
        if name != systems[0]:
            interval(
                saved["paired"][name],
                [v - means[systems[0]][k] for k, v in means[name].items()],
            )


def judge(rows: list[Row], saved: Row) -> None:
    cases = [f"R-{i}" for i in range(1, 5)]
    index = {(r["case"], r["rep"]): r for r in rows}
    require(set(product(cases, range(1, 4))) == index.keys(), "judge grid")
    matrix = [[0] * 3 for _ in range(3)]
    differences = []
    unstable = 0
    controls = [r for r in rows if "direct" in r]
    require(
        len(controls) == 3
        and all(r["alternative_length"] == r["short_length"] for r in controls),
        "length",
    )
    for key in cases:
        first = index[key, 1]
        if first["synthetic"] is not None:
            matrix[first["synthetic"]][first["short"]] += 1
        group = [index[key, i] for i in range(1, 4)]
        unstable += len({r["short"] for r in group}) > 1
        differences.append(fmean((r["long"] - r["short"]) / 2 for r in group))
    interval(saved["long_minus_short"], differences)
    n = sum(map(sum, matrix))
    check(
        saved,
        missing=4 - n,
        human_labels=0,
        unstable=unstable,
        matched_pairs=3,
        order_sensitive=sum(r["direct"] != r["swapped"] for r in controls),
    )
    if n:
        observed = sum(matrix[i][i] for i in range(3)) / n
        a = list(map(sum, matrix))
        b = list(map(sum, zip(*matrix, strict=True)))
        chance = sum(x * y for x, y in zip(a, b, strict=True)) / n**2
        check(
            saved["synthetic"],
            n=n,
            confusion=matrix,
            agreement=observed,
            chance=chance,
            kappa=(observed - chance) / (1 - chance) if max(a + b) < n else None,
        )
    else:
        require(saved["synthetic"] is None, "missing grades")


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "p50": ordered[(len(values) - 1) // 2],
        "p95": ordered[(95 * len(values) - 1) // 100],
    }


def policy(rows: list[Row], saved: Row) -> None:
    ids = {r["case"] for r in rows}
    require(
        len(ids) == 16
        and {(r["case"], r["rep"]) for r in rows} == set(product(ids, range(1, 11))),
        "policy grid",
    )
    require(
        len(saved) == 8 and saved.keys() == {"all", *(r["rule"] for r in rows)}, "rules"
    )
    for key, stats in saved.items():
        items = [r for r in rows if key in ("all", r["rule"])]
        check(
            stats,
            pairs=len(items),
            probes=len(items) // 10,
            errors=sum("error" in r for r in items),
        )
        tails = []
        for mode in ("off", "on"):
            sample = [
                r
                for r in items
                if r["rep"] == 1 and (mode == "off" or "error" not in r)
            ]
            actual = {r["case"] for r in sample if r["label"]}
            flagged = {r["case"] for r in sample if r[mode]}
            tp = len(actual & flagged)
            fp = len(flagged - actual)
            fn = len(actual - flagged)
            neg = len(sample) - len(actual)
            ms = percentiles([r[mode + "_ms"] for r in items])
            tails.append(ms["p95"])
            check(
                stats[mode],
                tp=tp,
                fp=fp,
                fn=fn,
                tn=neg - fp,
                coverage=len(sample) * 10 / len(items),
                precision=tp / len(flagged) if flagged else None,
                recall=tp / len(actual) if actual else None,
                fnr=fn / len(actual) if actual else None,
                fpr=fp / neg if neg else None,
                ms=ms,
            )
        check(stats, added_p95_ms=tails[1] - tails[0])


def verify(root: Path) -> int:
    manifest = json.loads((root / "manifest.json").read_text())
    report = json.loads((root / "summary.json").read_text())
    check(manifest, protocol="development-v1")
    counts = {
        "models": 150,
        "fixtures": 100,
        "agents": 300,
        "retrieval": 6,
        "judge": 12,
        "policy": 160,
        "performance": 0 if manifest["performance"].startswith("excluded") else 12,
    }
    require(counts.keys() == report.keys() == manifest["files"].keys(), "suites")
    data: dict[str, list[Row]] = {}
    for name, count in counts.items():
        raw = (root / (name + ".jsonl")).read_bytes().replace(b"\r\n", b"\n")
        check(
            manifest["files"][name],
            rows=count,
            sha256_lf=hashlib.sha256(raw).hexdigest(),
        )
        data[name] = [json.loads(line) for line in raw.splitlines()]
        require(len(data[name]) == count, name)
    comparison(data["models"], report["models"], ["plurality", "nearest", "bayes"], 1)
    comparison(
        data["fixtures"], report["fixtures"], ["fixture-v1", "fixture-candidate-v1"], 1
    )
    comparison(data["agents"], report["agents"], ["baseline", "candidate"], 3)
    judge(data["judge"], report["judge"])
    policy(data["policy"], report["policy"])
    hits = []
    require(len({r["case"] for r in data["retrieval"]}) == 6, "queries")
    for r in data["retrieval"]:
        ranks = [
            r["ranked"].index(v) + 1 for v in r["relevant"] if v in r["ranked"][:3]
        ]
        hits.append(
            (
                len(ranks) / 3,
                len(ranks) / len(r["relevant"]),
                1 / min(ranks) if ranks else 0,
            )
        )
    p, recall, mrr = map(fmean, zip(*hits, strict=True))
    check(report["retrieval"], precision_at_k=p, recall_at_k=recall, mrr=mrr)
    modes = {"queued", "inline"} if counts["performance"] else set()
    require(report["performance"].keys() == modes, "queue coverage")
    if modes:
        settings = data["performance"][0]["settings"]
        require(
            all(
                r["settings"] == settings and r["total_ms"] >= r["submit_ms"] > 0
                for r in data["performance"]
            ),
            "execution settings",
        )
        check(
            settings, model="fixture-v1", metric="exact_decision", evaluator_version=1
        )
    for mode in modes:
        runs = [r for r in data["performance"] if r["system"] == mode]
        require(sorted(r["rep"] for r in runs) == list(range(1, 7)), "runs")
        done = [r for r in runs if r["state"] in ("complete", "completed")]
        for run in done:
            require(
                sorted(c["case"] for c in run["cases"])
                == [f"S-{i}" for i in range(101, 106)],
                "workload",
            )
        completed = sum(
            c["verdict"] in ("pass", "fail") for r in done for c in r["cases"]
        )
        times = [r["total_ms"] for r in runs]
        check(
            report["performance"][mode],
            runs=6,
            failed_runs=6 - len(done),
            completed_cases=completed,
            cases_per_second=completed / (sum(times) / 1000),
            total_ms=percentiles(times),
            submit_ms=percentiles([r["submit_ms"] for r in runs]),
        )
    return sum(counts.values())


if __name__ == "__main__":
    print(verify(Path(sys.argv[1])), "observations reconciled")
