"""Run from the repository root. No network unless --queue is explicit."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from .aggregate import summarize
from .performance import policies, queue
from .quality import Row, agents, decisions, judgments, retrieval


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def provenance() -> Row:
    files = sorted(
        p
        for pattern in (
            "pyproject.toml",
            "uv.lock",
            "benchmarks/*.py",
            "apps/*/src/**/*.py",
            "packages/*/src/**/*.py",
            "packages/*/src/**/*.jsonl",
            "datasets/refunds-dev-v1.jsonl",
            "datasets/judge-synthetic-v1.csv",
        )
        for p in Path(".").glob(pattern)
    )
    hashes = {p.as_posix(): digest(p) for p in files}

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True).strip()

    return {
        "protocol": "development-v1",
        "utc": datetime.now(UTC).isoformat(),
        "git_base": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain")),
        "source_sha256_lf": hashlib.sha256(
            json.dumps(hashes, sort_keys=True).encode()
        ).hexdigest(),
        "inputs_sha256_lf": {k: v for k, v in hashes.items() if not k.endswith(".py")},
        "host": [
            platform.system(),
            platform.release(),
            platform.machine(),
            platform.processor(),
            os.cpu_count(),
            platform.python_version(),
        ],
        "region": "local",
        "client_concurrency": 1,
        "timeouts": "1000 ms per detector, no retries. In-process quality suites have no timeout or retries. Queue provider limits in performance rows.",
        "local_date": datetime.now().astimezone().date().isoformat(),
        "split": "synthetic development only, leave identical facts out together",
        "models": "one prediction per case, categorical plurality, nearest Hamming vote, naive Bayes alpha=1, alphabetical ties",
        "fixtures": "Check order {case_id}, mapped only, one attempt, unpriced",
        "agents": "refunds-v1 reset x3 k=2, simulated tool USD, no provider",
        "judge": "synthetic fixture correctness raw 0..2, k=1, three repetitions, swapped equal length control",
        "retrieval": "handbook lexical k=3, once",
        "policy": "one warm-up per side then ten alternating pairs per probe, defaults, toxicity .85 groundedness .80",
        "uncertainty": "paired case means, seed 42, 2000 draws, 95% nearest rank percentile",
        "gaps": ["no live LLM", "no independent human labels", "no held-out split"],
    }


def save(out: Path, data: dict[str, list[Row]], manifest: Row) -> None:
    summary = summarize(data)
    out.mkdir(parents=True, exist_ok=False)
    manifest["files"] = {}
    for name, rows in data.items():
        path = out / (name + ".jsonl")
        path.write_text(
            "".join(
                json.dumps(r, sort_keys=True, allow_nan=False) + "\n" for r in rows
            ),
            encoding="utf8",
            newline="\n",
        )
        manifest["files"][name] = {"rows": len(rows), "sha256_lf": digest(path)}
    for name, doc in (("summary", summary), ("manifest", manifest)):
        (out / (name + ".json")).write_text(
            json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf8",
            newline="\n",
        )


async def run(out: Path, with_queue: bool) -> None:
    if out.exists():
        raise FileExistsError(out)
    manifest = provenance()
    manifest["performance"] = (
        "five mapped cases, one worker with two threads, 1 warm-up then 6 alternating pairs, 20 ms polling, 120 s client timeout, unpriced"
        if with_queue
        else "excluded: --queue omitted"
    )
    performance = await queue() if with_queue else []
    policy = await policies()
    models, fixtures = await decisions()
    data = {
        "models": models,
        "fixtures": fixtures,
        "retrieval": retrieval(),
        "judge": await judgments(),
        "agents": await agents(),
        "policy": policy,
        "performance": performance,
    }
    save(out, data, manifest)
    print("Saved", sum(map(len, data.values())), "observations in", out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--queue",
        action="store_true",
        help="Create and archive an isolated project on localhost:18081 using AEGIS_OWNER",
    )
    args = parser.parse_args()
    asyncio.run(run(args.out, args.queue))
