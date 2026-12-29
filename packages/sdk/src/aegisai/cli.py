import argparse
import os
import sys
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import ValidationError

from .client import Aegis, AegisError
from .contracts import Check
from .render import render

DEFAULT = """quality_gates:
  decision_accuracy:
    minimum: 1.0
  coverage:
    minimum: 1.0
  minimum_cases: 5
  policy_violations:
    maximum: 0
"""


def config(args: argparse.Namespace) -> Check:
    text = args.config.read_text(encoding="utf8")
    if len(text) > 8192:
        raise ValueError
    # Reject aliases and duplicate keys before safe_load can overwrite a gate.
    for token in yaml.scan(text):
        if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)):
            raise TypeError

    def validate(node: yaml.Node | None) -> None:
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key, value in node.value:
                if key.tag != "tag:yaml.org,2002:str" or key.value in seen:
                    raise ValueError
                seen.add(key.value)
                validate(value)
        elif not isinstance(node, yaml.ScalarNode):
            raise TypeError

    validate(yaml.compose(text, Loader=yaml.SafeLoader))
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise TypeError
    if args.baseline or args.candidate:
        if not args.baseline or not args.candidate:
            raise ValueError
        data.update(baseline=args.baseline, candidate=args.candidate)
    return Check.model_validate(data)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="aegis")
    commands = cli.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    ev = commands.add_parser("eval")
    ev.add_argument("--dataset", required=True, type=Path)
    ev.add_argument(
        "--model",
        choices=["fixture-v1", "fixture-candidate-v1"],
        default="fixture-candidate-v1",
    )
    ev.add_argument("--withhold", action="append", default=[])
    compare = commands.add_parser("compare")
    check = commands.add_parser("check")
    report = commands.add_parser("report")
    report.add_argument("--id", type=UUID, required=True)
    for p in (init, check):
        p.add_argument("--config", type=Path, default=Path("aegis.yaml"))
    for p in (compare, check):
        p.add_argument("--baseline", type=UUID, required=p is compare)
        p.add_argument("--candidate", type=UUID, required=p is compare)
    for p in (check, report):
        p.add_argument(
            "--format", choices=["markdown", "json", "html"], default="markdown"
        )
        p.add_argument("--output", type=Path)
    return cli


def execute(args: argparse.Namespace) -> int:
    if args.command == "init":
        with args.config.open("x", encoding="utf8") as file:
            file.write(DEFAULT)
        return 0
    gates = config(args) if args.command == "check" else None
    with Aegis(
        os.environ["AEGIS_URL"],
        os.environ["AEGIS_API_KEY"],
        read_key=os.getenv("AEGIS_READ_KEY"),
    ) as client:
        if args.command == "eval":
            result = client.evaluate(
                args.dataset.read_text(encoding="utf8"),
                format="csv" if args.dataset.suffix.lower() == ".csv" else "jsonl",
                candidate=args.model,
                withhold=tuple(args.withhold),
            )
            print(result.model_dump_json())
            return 0
        if args.command == "compare":
            print(client.compare(args.baseline, args.candidate).model_dump_json())
            return 0
        report = client.check(gates) if gates else client.report(args.id)
        text = render(report, args.format)
        if args.output:
            args.output.write_text(text + "\n", encoding="utf8")
        else:
            print(text)
        if gates and (summary := os.getenv("GITHUB_STEP_SUMMARY")):
            with Path(summary).open("a", encoding="utf8") as file:
                file.write(render(report, "markdown") + "\n\n")
        return {"pass": 0, "fail": 1, "incomplete": 2}[report.status] if gates else 0


def main() -> int:
    args = parser().parse_args()
    try:
        return execute(args)
    except AegisError as error:
        print(error, file=sys.stderr)
    except ValidationError as exc:
        print(
            "Invalid gate configuration:",
            ", ".join(str(e["type"]) for e in exc.errors()),
            file=sys.stderr,
        )
    except FileExistsError:
        print("Configuration already exists.", file=sys.stderr)
    except (
        TypeError,
        ValueError,
        KeyError,
        OSError,
        yaml.YAMLError,
        RecursionError,
        OverflowError,
    ):
        print(
            "Check configuration, paths and AEGIS environment variables.",
            file=sys.stderr,
        )
    return 2
