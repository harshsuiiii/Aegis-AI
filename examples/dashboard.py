"""Seed two local projects through authenticated HTTP. Never print credentials."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx
from aegis_core.db import Settings
from aegis_core.projects import provision
from sqlalchemy.ext.asyncio import async_sessionmaker

ROOT = Path(__file__).resolve().parents[1]
PACKAGED = os.getenv("AEGIS_PACKAGED") == "1"
ENV = (
    Path("/private/dashboard.json") if PACKAGED else ROOT / "apps/dashboard/.env.local"
)


async def seed() -> None:
    if ENV.exists():
        if PACKAGED:
            print("Reusing existing private dashboard configuration.")
            return
        raise SystemExit(
            "Dashboard configuration already exists. Reuse it or move it privately before reseeding."
        )
    engine = Settings().engine()
    try:
        async with async_sessionmaker(engine).begin() as db:
            owner = await provision(db)
    finally:
        await engine.dispose()
    projects = []
    async with httpx.AsyncClient(
        base_url="http://api:8000/api/v1/"
        if PACKAGED
        else "http://127.0.0.1:18081/api/v1/",
        trust_env=False,
        timeout=60,
    ) as client:

        async def post(
            path: str, data: dict[str, object], token: str = owner, key: str = ""
        ) -> dict[str, Any]:
            headers = {"Authorization": "Bearer " + token}
            if key:
                headers["Idempotency-Key"] = key
            result = await client.post(path, json=data, headers=headers)
            result.raise_for_status()
            return dict(result.json())

        for name in ("Refund assistant", "Empty sandbox"):
            pid = (await post("projects", {"name": name}))["id"]
            config = {"id": pid}
            for scope in ("read", "write"):
                issued = await post(f"projects/{pid}/keys", {"scope": scope})
                config[scope] = issued["token"]
                config[scope + "Id"] = issued["id"]
            projects.append(config)
        pid = projects[0]["id"]
        key = projects[0]["write"]
        query = f"?project_id={pid}"
        ds = await post("datasets" + query, {"name": "Refund decisions"}, key)
        content = "\n".join(
            (ROOT / "datasets/refunds-dev-v1.jsonl").read_text().splitlines()[:5]
        )
        version = await post(
            f"datasets/{ds['id']}/versions" + query,
            {"format": "jsonl", "content": content},
            key,
        )
        exp = await post("experiments" + query, {"name": "Refund eligibility"}, key)
        path = f"experiments/{exp['id']}"
        prompt = await post(path + "/prompts" + query, {}, key)
        for model in ("fixture-v1", "fixture-candidate-v1"):
            await post(
                path + "/runs" + query,
                {
                    "model": model,
                    "prompt_id": prompt["id"],
                    "version_id": version["id"],
                },
                key,
                model,
            )
        await post(
            "policies" + query,
            {"yaml": (ROOT / "examples/refund-policy.yaml").read_text()},
            owner,
        )
        await post(
            "generate" + query,
            {"model": "fixture-v1", "prompt": "PID-765432 S-101"},
            key,
        )
        await post(
            "simulations" + query,
            {"agent": "candidate", "case_ids": ["S-104", "S-101"]},
            key,
        )
    if PACKAGED:
        temporary = ENV.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"owner": owner, "projects": projects}), encoding="utf8"
        )
        temporary.chmod(0o600)
        temporary.replace(ENV)
        print("Seeded two projects in the private Compose volume.")
        return
    with ENV.open("x", encoding="utf8") as f:
        f.write(
            "AEGIS_DASHBOARD='"
            + json.dumps({"owner": owner, "projects": projects})
            + "'\n"
        )
    print(
        "Created two synthetic projects. Private dashboard configuration saved in apps/dashboard/.env.local."
    )


if __name__ == "__main__":
    asyncio.run(seed())
