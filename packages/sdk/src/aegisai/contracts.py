"""Wire schemas shared by the HTTP client and release endpoint."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Minimum(Strict):
    minimum: float = Field(ge=0, le=1)


class Maximum(Strict):
    maximum: float = Field(ge=0)


class Count(Strict):
    maximum: int = Field(ge=0)


class Gates(Strict):
    decision_accuracy: Minimum
    coverage: Minimum
    minimum_cases: int = Field(gt=0)
    cost_usd: Maximum | None = None
    latency_p95_ms: Maximum | None = None
    policy_violations: Count | None = None

    @field_validator("cost_usd", "latency_p95_ms", "policy_violations", mode="before")
    @classmethod
    def require_limit(cls, value: object) -> object:
        if value is None:
            raise ValueError("Omit unused limits")
        return value


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline: UUID
    candidate: UUID
    quality_gates: Gates


Status = Literal["pass", "fail", "incomplete"]


class Rule(BaseModel):
    name: str
    operator: Literal[">=", "<="]
    threshold: Decimal
    observed: Decimal | None
    status: Status
    case_ids: list[str]


class Report(BaseModel):
    id: UUID
    created_at: datetime
    contract: Literal["refund-gates-v1"]
    baseline: UUID
    candidate: UUID
    version_id: UUID
    dataset_version: int
    baseline_model: str
    candidate_model: str
    baseline_prompt_version: int
    candidate_prompt_version: int
    evaluator_version: int
    scheduled: int
    paired: int
    valid: int
    passes: int
    status: Status
    missing: list[str]
    regressions: list[str]
    rules: list[Rule]


class Response(BaseModel):
    request_id: str


class Usage(BaseModel):
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None


class Generated(Response):
    trace_id: UUID
    decision: Literal["allow", "redact", "block", "escalate", "fallback"]
    content: str | None
    usage: Usage


class Resource(Response):
    id: UUID


class SavedReport(Report, Response):
    pass


class Evaluation(Response):
    baseline: UUID
    candidate: UUID


class Comparison(Response):
    paired_count: int
    complete: bool
    exclusions: list[str]
    regressions: list[str]
    improvements: list[str]
    delta: float | None
