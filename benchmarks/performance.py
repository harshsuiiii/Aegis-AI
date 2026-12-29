"""Alternating paired measurements on one client, with an unreported warm-up."""

import asyncio
import os
from time import perf_counter_ns

import httpx
from aegis_guardrails.demo import probes
from aegis_guardrails.engine import Event, check

from .quality import DATA, Row


def elapsed(start: int) -> float:
    return (perf_counter_ns() - start) / 1e6


async def policies() -> list[Row]:
    rows = []
    for rule, examples in probes():
        for i, (text, prompt, label) in enumerate(examples, 1):
            for rep in range(11):
                row: Row = {
                    "case": f"{rule.name}-{i}",
                    "rule": rule.name,
                    "label": label,
                    "rep": rep,
                }
                for mode in ("off", "on") if rep % 2 else ("on", "off"):
                    events: list[Event] = []
                    rules = [rule] if mode == "on" else []
                    started = perf_counter_ns()
                    if rule.name in ("pii_detection", "toxicity", "topic"):
                        await check(rules, "input", text, prompt, 1, events)
                    else:
                        await check(rules, "output", text, prompt, 1, events)
                    row[mode + "_ms"] = elapsed(started)
                    row[mode] = any(e.action != "allow" for e in events)
                    if events and events[0].evidence in ("timeout", "unavailable"):
                        row["error"] = events[0].evidence
                if rep:
                    rows.append(row)
    return rows


async def workload(client: httpx.AsyncClient, owner: str) -> list[Row]:
    async def call(
        method: str, path: str, key: str, body: Row | None = None, nonce: str = ""
    ) -> Row:
        headers = {"Authorization": "Bearer " + key}
        if nonce:
            headers["Idempotency-Key"] = nonce
        response = await client.request(method, path, json=body, headers=headers)
        response.raise_for_status()
        return dict(response.json()) if response.content else {}

    pid = (await call("POST", "projects", owner, {"name": "Local benchmark"}))["id"]
    try:
        keys = f"projects/{pid}/keys"
        read = (await call("POST", keys, owner, {"scope": "read"}))["token"]
        write = (await call("POST", keys, owner, {"scope": "write"}))["token"]
        query = f"?project_id={pid}"
        dataset = await call(
            "POST", "datasets" + query, write, {"name": "Five mapped cases"}
        )
        lines = DATA.read_text(encoding="utf8").splitlines()[:5]
        version = await call(
            "POST",
            f"datasets/{dataset['id']}/versions" + query,
            write,
            {"format": "jsonl", "content": "\n".join(lines)},
        )
        exp = await call("POST", "experiments" + query, write, {"name": "Local timing"})
        path = f"experiments/{exp['id']}"
        prompt = await call("POST", path + "/prompts" + query, write, {})
        body = {
            "version_id": version["id"],
            "prompt_id": prompt["id"],
            "model": "fixture-v1",
        }
        rows = []
        for rep in range(7):
            for queued in (False, True) if rep % 2 else (True, False):
                mode = "queued" if queued else "inline"
                start = perf_counter_ns()
                run = await call(
                    "POST",
                    path + "/runs" + query + "&queued=" + str(queued).lower(),
                    write,
                    body,
                    f"bench-{mode}-{rep}",
                )
                submit = elapsed(start)
                rid = run["id"]
                state = run["status"]
                attempts = 1
                if queued:
                    async with asyncio.timeout(120):
                        while True:
                            job = await call("GET", f"jobs/{rid}" + query, read)
                            state, attempts = job["state"], job["attempts"]
                            if state in ("completed", "failed", "cancelled"):
                                break
                            await asyncio.sleep(0.02)
                total = elapsed(start)
                result = await call(
                    "GET", f"runs/{rid}/results" + query + "&limit=100", read
                )
                cases = [
                    {
                        "case": r["case_id"],
                        "verdict": r["verdict"],
                        "cost_usd": r["cost_usd"],
                    }
                    for r in result["items"]
                ]
                manifest = run["manifest"]
                settings = {
                    k: manifest[k]
                    for k in (
                        "prompt_digest",
                        "fixture_digest",
                        "model",
                        "attempts",
                        "timeout_seconds",
                        "metric",
                        "evaluator_version",
                        "input_usd_per_million",
                        "output_usd_per_million",
                    )
                }
                if rep:
                    rows.append(
                        {
                            "system": mode,
                            "rep": rep,
                            "state": state,
                            "submit_ms": submit,
                            "total_ms": total,
                            "executions": attempts,
                            "cases": cases,
                            "settings": settings,
                        }
                    )
                elif state not in ("completed", "complete") or len(cases) != 5:
                    raise ValueError("Warm-up failed")
        return rows
    finally:
        await call("DELETE", f"projects/{pid}", owner)


async def queue() -> list[Row]:
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:18081/api/v1/", timeout=120, trust_env=False
    ) as client:
        return await workload(client, os.environ["AEGIS_OWNER"])
