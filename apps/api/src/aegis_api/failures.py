"""Explain recorded failures using allowlisted observations only."""

from typing import Literal
from uuid import UUID

from aegis_core.db import EvaluationRow, Trace
from pydantic import BaseModel

Cause = Literal[
    "retrieval",
    "generation",
    "tool_choice",
    "arguments",
    "policy",
    "state",
    "provider",
    "grader",
    "unknown",
]


class Finding(BaseModel):
    cause: Cause
    evidence: list[str]


class Diagnosis(BaseModel):
    contract: Literal["failure-v1"] = "failure-v1"
    trace_id: UUID
    findings: list[Finding]
    can_propose: bool = False


def diagnose(trace: Trace, row: EvaluationRow | None) -> Diagnosis:
    signals: dict[Cause, list[str]] = {}

    def add(cause: Cause, evidence: str) -> None:
        signals.setdefault(cause, []).append(evidence)

    for code in {trace.error_code, row.error_code if row else None}:
        if code in (
            "transient",
            "rejected",
            "timeout",
            "invalid_response",
            "judge_provider",
            "provider_failure",
        ):
            add("provider", str(code))
        if code in ("policy_timeout", "policy_unavailable"):
            add("policy", str(code))
        if code in (
            "grader_error",
            "judge_schema",
            "judge_unconfigured",
            "order_disagreement",
            "judge_provider",
        ):
            add("grader", str(code))
        if code == "invalid_decision":
            add("generation", "Malformed refund decision")
    if trace.policy_decision in ("block", "escalate", "fallback"):
        add("policy", f"Gateway decision = {trace.policy_decision}")
    if row and row.verdict == "fail":
        audit = row.details.get("audit", {})
        if not isinstance(audit, dict):
            audit = {}
        if row.metric == "refund_task":
            mapping: dict[str, Cause] = {
                "tool_choice": "tool_choice",
                "arguments": "arguments",
                "ordering": "policy",
                "policy": "policy",
                "final_state": "state",
                "ledger": "state",
                "ticket": "state",
                "answer_consistent": "generation",
            }
            for name, cause in mapping.items():
                if audit.get("checks", {}).get(name) is False:
                    add(cause, f"checks.{name} = false")
        elif row.metric in (
            "precision_at_k",
            "recall_at_k",
            "mrr",
            "context_relevance",
        ):
            add("retrieval", f"{row.metric} = {row.score} below {row.threshold}")
        elif row.metric in ("citation", "faithfulness", "answer_relevance"):
            add("generation", f"{row.metric} = {row.score} below {row.threshold}")
        elif row.metric == "exact_decision" and trace.run_id:
            add("generation", "Observed decision differs from frozen reference")
            if (
                row.details.get("observed") == "refunded"
                and row.details.get("expected") != "refunded"
            ):
                add("policy", "Refund claim conflicts with eligibility or confirmation")
        elif (
            row.metric == "judge"
            and audit.get("settings", {}).get("mode") != "pairwise"
        ):
            add("generation", f"Answer rubric score {row.score} below {row.threshold}")
    if not signals and (
        (row and row.verdict != "pass") or trace.status == "error" or trace.error_code
    ):
        add("unknown", "No specific failure signal in recorded evidence")
    return Diagnosis(
        trace_id=trace.id,
        findings=[
            Finding(cause=k, evidence=sorted(v)) for k, v in sorted(signals.items())
        ],
    )
