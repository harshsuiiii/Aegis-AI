"""Smoke-test the isolated Compose project from the seed container."""

import json
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx
from aegisai import Aegis


def require(ok: bool, step: str) -> None:
    if not ok:
        raise RuntimeError(step)


def main() -> None:
    config = json.loads(Path("/private/dashboard.json").read_text())
    first, second = config["projects"]
    pid = first["id"]
    query = f"?project_id={pid}"
    base = "http://api:8000"
    with httpx.Client(
        base_url=base + "/api/v1/", timeout=30, trust_env=False
    ) as client:

        def auth(token: str) -> dict[str, str]:
            return {"Authorization": "Bearer " + token}

        owner = auth(config["owner"])
        read = auth(first["read"])
        write = auth(first["write"])
        models = "models" + query
        for headers in ({}, auth(second["read"]), write):
            require(
                client.get(models, headers=headers).status_code == 401,
                "scope isolation",
            )
        require(
            client.get(models, headers=read).json()["models"]
            == ["fixture-candidate-v1", "fixture-v1", "handbook-v1"],
            "provider allowlist",
        )
        req = client.post(
            "generate" + query,
            headers=write,
            json={"model": "external", "prompt": "S-101"},
        )
        require(req.status_code == 422, "unknown model")
        keys = f"projects/{pid}/keys"
        temporary = (
            client.post(keys, headers=owner, json={"scope": "read"})
            .raise_for_status()
            .json()
        )
        token = auth(temporary["token"])
        require(client.get(models, headers=token).status_code == 200, "issued key")
        client.delete(keys + "/" + temporary["id"], headers=owner).raise_for_status()
        require(client.get(models, headers=token).status_code == 401, "revocation")
        print(
            "Authentication, scope, isolation, revocation and fixture allowlist passed"
        )
        with Aegis(base, first["write"], pid, read_key=first["read"]) as sdk:
            generated = sdk.generate("fixture-v1", "Check order S-104")
            require(generated.decision == "escalate", "approval policy")
            trace = client.get(
                f"traces/{generated.trace_id}" + query, headers=read
            ).raise_for_status()
            require(
                "Check order" not in trace.text and "[REDACTED]" in trace.text,
                "masking",
            )
            content = "\n".join(
                Path("datasets/refunds-dev-v1.jsonl").read_text().splitlines()[:5]
            )
            pair = sdk.evaluate(content)
            comparison = sdk.compare(pair.baseline, pair.candidate)
            require(
                comparison.complete
                and comparison.paired_count == 5
                and comparison.regressions == ["S-104"]
                and comparison.delta == -0.2,
                "comparison",
            )

        def get(path: str) -> dict[str, object]:
            return dict(
                client.get(path + query, headers=read).raise_for_status().json()
            )

        baseline = get(f"runs/{pair.baseline}")
        candidate = get(f"runs/{pair.candidate}")
        for run, passes in ((baseline, 5), (candidate, 4)):
            summary = run["summary"]
            require(
                isinstance(summary, dict) and summary["passes"] == passes, "pass count"
            )
        print(
            "SDK, policy and masking passed. Baseline 5/5, candidate 4/5, S-104 regressed"
        )
        body = {
            "model": "fixture-v1",
            "version_id": baseline["version_id"],
            "prompt_id": baseline["prompt_id"],
        }
        queued = client.post(
            f"experiments/{baseline['experiment_id']}/runs" + query + "&queued=true",
            headers={**write, "Idempotency-Key": str(uuid4())},
            json=body,
        )
        require(queued.status_code == 202, "queue submission")
        rid = queued.json()["id"]
        end = monotonic() + 90
        while monotonic() < end:
            job = get(f"jobs/{rid}")
            require(job["state"] not in ("cancelled", "failed"), "worker failure")
            if job["state"] == "completed":
                break
            sleep(0.25)
        else:
            raise TimeoutError("Worker unavailable")
        results = get(f"runs/{rid}/results")["items"]
        require(
            isinstance(results, list)
            and sorted((r["case_id"], r["verdict"]) for r in results)
            == [(f"S-{i}", "pass") for i in range(101, 106)],
            "queued results",
        )
        print("Worker completed five distinct cases with five passes")


if __name__ == "__main__":
    main()
