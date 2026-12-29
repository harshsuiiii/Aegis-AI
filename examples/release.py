"""Run only against a private, locally seeded dashboard and synthetic fixtures."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from aegisai import Aegis, AegisError

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--scenario", choices=["pass", "fail", "incomplete"], default="fail"
    )
    args = parser.parse_args()
    raw = (ROOT / "apps/dashboard/.env.local").read_text(encoding="utf8").strip()
    project = json.loads(raw.removeprefix("AEGIS_DASHBOARD='").removesuffix("'"))[
        "projects"
    ][0]
    env = dict(
        os.environ,
        AEGIS_URL="http://127.0.0.1:18081",
        AEGIS_PROJECT_ID=project["id"],
        AEGIS_API_KEY=project["write"],
        AEGIS_READ_KEY=project["read"],
        PYTHONUTF8="1",
    )
    with Aegis(
        base_url=env["AEGIS_URL"],
        api_key=env["AEGIS_API_KEY"],
        project_id=env["AEGIS_PROJECT_ID"],
    ) as client:
        response = client.generate(model="fixture-v1", prompt="Check order S-104")
        print(response.trace_id, response.decision, response.request_id)
    out = ROOT / "reports" / "release" / args.scenario
    out.mkdir(parents=True, exist_ok=True)
    cli = Path(sys.executable).with_name("aegis.exe" if os.name == "nt" else "aegis")

    def run(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(cli), *argv],
            check=False,
            env=env,
            cwd=out,
            stdout=subprocess.PIPE,
            encoding="utf8",
        )

    def success(*argv: str) -> str:
        result = run(*argv)
        result.check_returncode()
        return result.stdout

    if not (out / "aegis.yaml").exists():
        success("init")
    lines = (
        (ROOT / "datasets/refunds-dev-v1.jsonl").read_text(encoding="utf8").splitlines()
    )
    (out / "sample.jsonl").write_text("\n".join(lines[:5]), encoding="utf8")
    model = "fixture-candidate-v1" if args.scenario == "fail" else "fixture-v1"
    extra = ["--withhold", "S-104"] if args.scenario == "incomplete" else []
    pair = json.loads(
        success("eval", "--dataset", "sample.jsonl", "--model", model, *extra)
    )
    ids = ["--baseline", pair["baseline"], "--candidate", pair["candidate"]]
    print(" ".join(ids))
    print(success("compare", *ids))
    result = run("check", "--config", "aegis.yaml", *ids, "--format", "json")
    if not result.stdout:
        return 2
    report = json.loads(result.stdout)
    (out / "report.json").write_text(result.stdout, encoding="utf8")
    for kind, suffix in [("markdown", "md"), ("html", "html")]:
        success(
            "report",
            "--id",
            report["id"],
            "--format",
            kind,
            "--output",
            "report." + suffix,
        )
    print(report["id"], report["status"], "exit", result.returncode)
    return result.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AegisError, OSError, ValueError, KeyError, subprocess.CalledProcessError):
        print(
            "Release example failed. Check the API, dashboard setup and SDK installation.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
