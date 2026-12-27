"""A policy is data. Only registered names may select executable checks."""

from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Literal[
    "pii_detection",
    "toxicity",
    "topic",
    "schema_validation",
    "groundedness",
    "business_rules",
    "approval",
]
Action = Literal["allow", "redact", "block", "escalate", "regenerate", "fallback"]
Stage = Literal["input", "output"]


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    name: Name
    action: Literal["redact", "block", "escalate", "regenerate", "fallback"]
    threshold: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    timeout_ms: int = Field(default=1000, ge=1, le=5000)

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        scored = self.name in ("toxicity", "groundedness")
        if scored != (self.threshold is not None):
            raise ValueError("Only scored rules require a threshold")
        if (self.action == "redact") != (self.name == "pii_detection"):
            raise ValueError("PII requires redaction")
        if self.name == "approval" and self.action != "escalate":
            raise ValueError("Approval requires escalation")
        return self


MASK = Rule(name="pii_detection", action="redact")


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: int = Field(strict=True, ge=1, le=2147483647)
    input: tuple[Rule, ...]
    output: tuple[Rule, ...]

    @model_validator(mode="after")
    def validate_stages(self) -> Self:
        if not self.input and not self.output:
            raise ValueError("Empty policy")
        for rules in (self.input, self.output):
            names = [r.name for r in rules]
            if len(set(names)) != len(names) or "pii_detection" in names[1:]:
                raise ValueError("Duplicate or misplaced rule")
        if any(
            r.name not in ("toxicity", "topic", "pii_detection")
            or r.action == "regenerate"
            for r in self.input
        ):
            raise ValueError("Invalid input rule")
        return self


def pipeline(policy: Policy | None, stage: Stage, extra: list[Name]) -> list[Rule]:
    rules: list[Rule] = []
    if policy:
        rules.extend(policy.input if stage == "input" else policy.output)
    if not rules or rules[0].name != "pii_detection":
        rules.insert(0, MASK)
    for name in extra:
        if any(rule.name == name for rule in rules):
            continue
        if stage == "input" and name not in ("toxicity", "topic"):
            continue
        threshold = {"toxicity": 0.85, "groundedness": 0.8}.get(name)
        rules.append(
            Rule(
                name=name,
                action="escalate" if name == "approval" else "block",
                threshold=threshold,
            )
        )
    return rules


def parse(source: str) -> Policy:
    if len(source) > 8192:
        raise ValueError("Oversize policy")
    try:
        # Reject indirection, custom tags and duplicate keys before construction.
        depth = 0
        for event in yaml.parse(source, Loader=yaml.SafeLoader):
            if getattr(event, "anchor", None) or getattr(event, "tag", None):
                raise ValueError("YAML references and tags disabled")
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
                if depth > 4:
                    raise ValueError("Nested configuration")
            if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1

        def check(node: yaml.Node) -> None:
            if isinstance(node, yaml.MappingNode):
                names: set[str] = set()
                for key, value in node.value:
                    if (
                        not isinstance(key, yaml.ScalarNode)
                        or key.value in names
                        or key.value == "<<"
                    ):
                        raise ValueError("Invalid mapping")
                    names.add(key.value)
                    check(value)
            elif isinstance(node, yaml.SequenceNode):
                for child in node.value:
                    check(child)

        root = yaml.compose(source, Loader=yaml.SafeLoader)
        if root is None:
            raise ValueError("Missing policy")
        check(root)
        return Policy.model_validate(yaml.safe_load(source))
    except (yaml.YAMLError, OverflowError, TypeError) as exc:
        raise ValueError("Invalid policy") from exc
