import json
from collections import Counter
from pathlib import Path

import pytest

from benchmarks import quality
from benchmarks.__main__ import run
from benchmarks.aggregate import compare, detector, judge, speed
from benchmarks.quality import predict
from benchmarks.verify import verify


async def test_offline_export_and_independent_audit(tmp_path: Path) -> None:
    out = tmp_path / "audit"
    await run(out, False)
    assert verify(out) == 728
    with pytest.raises(FileExistsError):
        await run(out, False)
    rows = [
        json.loads(line) for line in (out / "models.jsonl").read_text().splitlines()
    ]
    sizes = Counter(r["fold"] for r in rows if r["system"] == "bayes")
    assert len(sizes) == 50
    assert all(r["training"] == 50 - sizes[r["fold"]] for r in rows)
    raw = "".join(p.read_text() for p in out.glob("*.jsonl"))
    assert all(
        s not in raw for s in ("PID-", "Bearer ", "prompt", 'answer":', "order_id")
    )
    path = out / "summary.json"
    original = path.read_text()
    summary = json.loads(original)
    assert summary["performance"] == {}
    assert summary["fixtures"]["systems"]["fixture-v1"]["excluded"] == 45
    summary["agents"]["systems"]["candidate"]["pass_all_2"] = 1
    path.write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="pass_all_2"):
        verify(out)
    path.write_text(original)
    with (out / "models.jsonl").open("a") as file:
        file.write("{}\n")
    with pytest.raises(ValueError, match="sha256"):
        verify(out)


def test_ties_and_unseen_categories() -> None:
    samples = [(("b",), "second"), (("a",), "first")]
    assert set(predict(samples, ("c",)).values()) == {"first"}
    assert predict(samples, ("b",))["bayes"] == "second"


def test_failures_count_towards_cost_and_time() -> None:
    attempts = [
        {
            "system": "base",
            "case": "one",
            "checks": {"success": i == 0, "cost_usd": 1.0},
        }
        for i in range(3)
    ]
    summary = compare(attempts, "base", True)["systems"]["base"]
    assert summary["cost_per_success_usd"] == 3
    assert summary["pass_at_2"] == pytest.approx(2 / 3)
    assert summary["pass_all_2"] == 0
    runs = [
        {
            "state": state,
            "cases": [{"verdict": "pass"}],
            "total_ms": 500,
            "submit_ms": 1,
        }
        for state in ("failed", "completed")
    ]
    assert speed(runs)["cases_per_second"] == 1


def test_unavailable_labels_and_detector_failure() -> None:
    assert (
        judge([{"case": "one", "rep": 1, "short": 2, "long": 2, "synthetic": None}])[
            "synthetic"
        ]
        is None
    )
    stats = detector(
        [
            {
                "rep": 1,
                "label": True,
                "on": True,
                "off": False,
                "on_ms": 3,
                "off_ms": 1,
                "error": "timeout",
            }
        ]
    )
    assert stats["on"]["coverage"] == 0
    assert stats["on"]["recall"] is None
    assert stats["off"]["precision"] is None
    assert stats["added_p95_ms"] == 2


async def test_duplicates_stay_in_one_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = quality.DATA.read_text().splitlines()[:2]
    sample = tmp_path / "duplicate.jsonl"
    sample.write_text("\n".join([first, second, first.replace("S-101", "S-150")]))
    monkeypatch.setattr(quality, "DATA", sample)
    rows, _ = await quality.decisions()
    assert [r["training"] for r in rows if r["system"] == "nearest"] == [1, 2, 1]


def test_published_queue_evidence() -> None:
    assert verify(Path("benchmarks/results/2026-12-29")) == 740
