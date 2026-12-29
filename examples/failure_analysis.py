"""Exercise local diagnostics. Leave approval to the project owner."""

import json
from pathlib import Path
from typing import Any

import httpx
from aegis_evaluators.demo import WINDOW
from aegis_evaluators.rag import HANDBOOK, extractive_answer

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    config = (ROOT / "apps/dashboard/.env.local").read_text(encoding="utf8").strip()
    project = json.loads(config.removeprefix("AEGIS_DASHBOARD='").removesuffix("'"))[
        "projects"
    ][0]

    def report(name: str) -> dict[str, Any]:
        return dict(
            json.loads(
                (ROOT / f"reports/release/{name}/report.json").read_text(
                    encoding="utf8"
                )
            )
        )

    failure = report("fail")
    with httpx.Client(
        base_url="http://127.0.0.1:18081/api/v1/", trust_env=False, timeout=30
    ) as client:

        def call(
            path: str, body: dict[str, object] | None = None, *, write: bool = False
        ) -> dict[str, Any]:
            response = client.request(
                "GET" if body is None else "POST",
                path,
                params={"project_id": project["id"]},
                headers={
                    "Authorization": "Bearer " + project["write" if write else "read"]
                },
                json=body,
            )
            response.raise_for_status()
            return dict(response.json())

        limits = {
            "baseline": failure["baseline"],
            "candidate": failure["candidate"],
            "minimum_accuracy": 0.9,
            "max_cost_usd": 0.05,
            "max_p95_ms": 500,
            "fixture_usd_per_call": 0.01,
        }
        print("Scenario", call("analysis/recommend", limits))
        print(
            "Different experiments",
            call(
                "analysis/recommend",
                limits | {"candidate": report("pass")["candidate"]},
            )["status"],
        )
        rows = call("runs/" + failure["candidate"] + "/results")["items"]
        trace = "traces/" + next(r["trace_id"] for r in rows if r["case_id"] == "S-104")
        print("Diagnosis", call(trace + "/analysis"))
        print("Review", call(trace + "/propose", {}, write=True))
        question = {"input": {}, "question": WINDOW}
        cases = [
            {**question, "case_id": name, "observed": {"answer": answer}}
            for name, answer in (
                ("Right", extractive_answer(WINDOW)),
                ("Wrong", HANDBOOK["H02"].opposite + " [H02]."),
            )
        ]
        body: dict[str, object] = {
            "config": {
                "metric": "judge",
                "k": 1,
                "rubric": {"dimensions": ["faithfulness"]},
            },
            "cases": cases,
        }
        batches = [call("evaluations", body, write=True)["batch_id"] for _ in range(2)]
        print(
            "Agreement",
            call(
                "analysis/drift",
                {
                    "before": batches[0],
                    "after": batches[1],
                    "source": "synthetic",
                    "reviewer": "amber",
                    "dimension": "faithfulness",
                    "labels": {"Right": 2, "Wrong": 0},
                },
            ),
        )
        print(
            "Probes",
            call(
                "analysis/guardrails",
                {
                    "before": {"toxicity": 0.85, "groundedness": 0.8},
                    "after": {"toxicity": 0.7, "groundedness": 0.8},
                },
            ),
        )


if __name__ == "__main__":
    main()
