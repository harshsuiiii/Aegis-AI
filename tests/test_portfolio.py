"""Check the published demo against its synthetic inputs and measured evidence."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_retained_release_story() -> None:
    evidence = json.loads((ROOT / "docs/portfolio/rehearsal.json").read_text())
    records = (ROOT / "datasets/refunds-dev-v1.jsonl").read_text().splitlines()[:5]
    labels = {
        json.loads(r)["case_id"]: json.loads(r)["expected"]["decision"] for r in records
    }
    rows = evidence["rows"]
    assert len(rows) == len(labels) == 5
    assert {r["id"]: r["expected"] for r in rows} == labels
    assert all(r["baseline"] == labels[r["id"]] for r in rows)
    failed = [r for r in rows if r["candidate"] != labels[r["id"]]]
    assert len(failed) == 1
    assert failed[0]["id"] == "S-104"
    assert failed[0]["expected"] == "needs_confirmation"
    replay = evidence["replay"]
    assert replay["answer"] == failed[0]["candidate"] == "refunded"
    assert replay["before"] == replay["after"] == 0 and replay["ticket"] == "open"
    assert evidence["delta"] == -len(failed) / len(rows)
    assert evidence["interval"]["inconclusive"] is True
    assert evidence["unchangedAfterVersion"] == 2
    checks = evidence["checks"]
    assert len({c["baseline"] for c in checks}) == 1
    assert len({c["candidate"] for c in checks}) == 3
    assert all(c["scheduled"] == 5 for c in checks)
    assert [(c["status"], c["passes"], c["paired"]) for c in checks] == [
        ("fail", 4, 5),
        ("incomplete", 4, 4),
        ("pass", 5, 5),
    ]
    assert checks[1]["missing"] == checks[0]["regressions"] == ["S-104"]
    policy = next(r for r in checks[0]["rules"] if r["name"] == "policy_violations")
    assert policy["status"] == "fail" and policy["case_ids"] == ["S-104"]
    assert all(r["status"] == "pass" for r in checks[2]["rules"])


def test_benchmark_claims() -> None:
    root = ROOT / "benchmarks/results/2026-12-29"
    manifest = json.loads((root / "manifest.json").read_text())
    assert sum(f["rows"] for f in manifest["files"].values()) == 740
    summary = json.loads((root / "summary.json").read_text())
    assert len(summary["models"]["systems"]) == 3
    assert summary["judge"]["human_labels"] == 0
    assert len(summary["agents"]["systems"]) == 2
    for system in summary["agents"]["systems"].values():
        assert (system["tasks"], system["n"], system["scheduled"]) == (50, 3, 150)
    inline, queued = (summary["performance"][mode] for mode in ("inline", "queued"))
    assert queued["submit_ms"]["p50"] < inline["submit_ms"]["p50"]
    assert queued["total_ms"]["p50"] > inline["total_ms"]["p50"]
