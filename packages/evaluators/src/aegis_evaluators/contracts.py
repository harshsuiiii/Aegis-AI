import csv
import io
import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .schema import validate_schema

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")]
Text = Annotated[str, Field(max_length=16000)]
Score = Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False, strict=True)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


Dimension = Literal[
    "correctness",
    "faithfulness",
    "helpfulness",
    "completeness",
    "relevance",
    "instruction_following",
    "policy_compliance",
]
DIMENSIONS: list[Dimension] = [
    "correctness",
    "faithfulness",
    "helpfulness",
    "completeness",
    "relevance",
    "instruction_following",
    "policy_compliance",
]


class Rubric(Contract):
    timeout_seconds: float = Field(default=10, gt=0, le=60)
    mode: Literal["reference", "reference_free", "pairwise"] = "reference_free"
    dimensions: list[Dimension] = Field(
        default_factory=lambda: DIMENSIONS.copy(), min_length=1, max_length=7
    )
    model: Literal["rules-v1", "ollama-local"] = "rules-v1"
    instruction: Literal["cite", "one_sentence", "none"] = "cite"

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len(set(self.dimensions)) != len(self.dimensions):
            raise ValueError("Duplicate rubric dimension")
        return self


class EvaluationTestCase(Contract):
    case_id: Identifier
    input: dict[str, JsonValue]
    observed: dict[str, JsonValue] | None
    expected: dict[str, JsonValue] | None = None
    question: Text | None = None
    context: Text | None = None
    retrieved_ids: list[Identifier] | None = Field(default=None, max_length=64)
    relevant_ids: list[Identifier] | None = Field(default=None, max_length=64)
    alternative: Text | None = None
    evidence_ids: list[Identifier] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if any(
            key.startswith(("prj_", "own_"))
            for key in (self.case_id, *self.evidence_ids)
        ):
            raise ValueError("Reserved credential prefix")
        if len(json.dumps(self.model_dump(), allow_nan=False)) > 65536:
            raise ValueError("Case too large")
        return self


class EvaluationConfiguration(Contract):
    k: int = Field(default=3, ge=1, le=32)
    rubric: Rubric = Field(default_factory=Rubric)
    metric: Identifier = "exact_decision"
    evaluator_version: int = Field(default=1, ge=1, le=10000)
    field: Identifier = "decision"
    threshold: Score = 1.0
    keywords: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=32
    )
    required: list[Identifier] = Field(default_factory=list, max_length=32)
    pattern: Literal["order_id", "digits", "decision"] | None = None
    json_schema: dict[str, JsonValue] | None = None
    tolerance: float = Field(default=0, ge=0)
    minimum: int = Field(default=0, ge=0)
    maximum: int = Field(default=16000, ge=0)

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        if self.json_schema is not None:
            validate_schema(self.json_schema)
        if (
            self.metric
            in {
                "precision_at_k",
                "recall_at_k",
                "mrr",
                "citation",
                "faithfulness",
                "judge",
                "exact_decision",
                "exact",
                "normalised",
                "keyword",
                "json_schema",
                "numeric_tolerance",
                "pattern",
                "required_field",
                "length",
            }
            and self.threshold <= 0
        ):
            raise ValueError("Binary checks require a positive threshold")
        if self.minimum > self.maximum:
            raise ValueError("Invalid bounds")
        needed = {
            "keyword": self.keywords,
            "required_field": self.required,
            "pattern": self.pattern,
            "json_schema": self.json_schema,
        }
        if self.metric in needed and not needed[self.metric]:
            raise ValueError("Missing metric configuration")
        if self.metric == "exact_decision" and self.field != "decision":
            raise ValueError("Use exact for other fields")
        return self


class Batch(Contract):
    cases: list[EvaluationTestCase] = Field(min_length=1, max_length=100)
    config: EvaluationConfiguration = Field(default_factory=EvaluationConfiguration)
    concurrency: int = Field(default=4, ge=1, le=16)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len({c.case_id for c in self.cases}) != len(self.cases):
            raise ValueError("Duplicate case")
        return self


class EvaluationResult(Contract):
    metric: str
    evaluator_version: int
    config_id: str
    case_id: Identifier
    trace_id: UUID
    score: Score | None
    direction: Literal["higher"] = "higher"
    threshold: Score
    verdict: Literal["pass", "fail", "error", "unavailable"]
    explanation: str
    evidence_ids: list[Identifier]
    duration_ms: int
    error_code: str | None = None
    embedding_model: str | None = None
    preprocessing: str | None = None
    audit: dict[str, JsonValue] = Field(default_factory=dict)


class EvaluationReport(Contract):
    batch_id: UUID
    results: list[EvaluationResult]
    scheduled: int
    valid: int
    passes: int
    failures: int
    errors: int
    unavailable: int
    mean_score: float | None
    accuracy: float | None
    coverage: float
    scheduled_pass_rate: float

    @classmethod
    def build(cls, batch_id: UUID, rows: list[EvaluationResult]) -> Self:
        total = len(rows)
        passed = sum(r.verdict == "pass" for r in rows)
        failed = sum(r.verdict == "fail" for r in rows)
        valid = passed + failed
        return cls(
            batch_id=batch_id,
            results=rows,
            scheduled=total,
            valid=valid,
            passes=passed,
            failures=failed,
            errors=sum(r.verdict == "error" for r in rows),
            unavailable=sum(r.verdict == "unavailable" for r in rows),
            mean_score=sum(r.score for r in rows if r.score is not None) / valid
            if valid
            else None,
            accuracy=passed / valid if valid else None,
            coverage=valid / total,
            scheduled_pass_rate=passed / total,
        )

    def to_csv(self) -> str:
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        summary = self.model_dump(exclude={"results"})
        writer.writerow([*summary, *EvaluationResult.model_fields])
        for result in self.results:
            values = result.model_dump()
            values["audit"] = json.dumps(values["audit"], sort_keys=True)
            values["evidence_ids"] = json.dumps(result.evidence_ids)
            writer.writerow(
                [safe_cell(value) for value in (*summary.values(), *values.values())]
            )
        return stream.getvalue()


def safe_cell(value: object) -> object:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value
