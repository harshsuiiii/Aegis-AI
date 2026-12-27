import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import JsonValue, TypeAdapter

from .contracts import (
    Batch,
    EvaluationConfiguration,
    EvaluationReport,
    EvaluationResult,
    EvaluationTestCase,
    Score,
)


class Unscored(Exception):
    """Preserve safe diagnostics even when there is no score."""

    def __init__(self, code: str, audit: dict[str, JsonValue], *, failed: bool = False):
        super().__init__(code)
        self.code = code
        self.audit = audit
        self.failed = failed


class MissingEvidence(Exception):
    """No observation or reference was available."""


class InvalidObservation(Exception):
    """The selected value cannot be scored with this metric."""


@dataclass(frozen=True)
class Grade:
    score: float
    explanation: str
    embedding_model: str | None = None
    preprocessing: str | None = None
    audit: dict[str, JsonValue] = field(default_factory=dict)


class BaseEvaluator(Protocol):
    async def evaluate(
        self, case: EvaluationTestCase, config: EvaluationConfiguration
    ) -> Grade: ...


class EvaluatorRegistry:
    def __init__(self) -> None:
        self._items: dict[tuple[str, int], BaseEvaluator] = {}

    def register(self, name: str, version: int, grader: BaseEvaluator) -> None:
        key = (name, version)
        if key in self._items:
            raise ValueError("Duplicate evaluator")
        self._items[key] = grader

    def resolve(self, config: EvaluationConfiguration) -> BaseEvaluator:
        try:
            return self._items[config.metric, config.evaluator_version]
        except KeyError:
            raise ValueError("Unknown metric version") from None


score_type = TypeAdapter(Score)


class EvaluationRunner:
    def __init__(self, registry: EvaluatorRegistry):
        self.registry = registry

    async def run(self, batch: Batch, batch_id: UUID | None = None) -> EvaluationReport:
        config = batch.config
        grader = self.registry.resolve(config)
        settings = config.model_dump()
        if config.metric != "judge":
            settings.pop("rubric")
        if config.metric not in {
            "precision_at_k",
            "recall_at_k",
            "mrr",
            "citation",
            "faithfulness",
            "judge",
        }:
            settings.pop("k")
        config_id = hashlib.sha256(
            json.dumps(settings, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        slots = asyncio.Semaphore(batch.concurrency)
        deadline = 5.0
        if config.metric == "judge" and config.rubric.model == "ollama-local":
            calls = 4 if config.rubric.mode == "pairwise" else 2
            deadline = calls * config.rubric.timeout_seconds + 1

        async def one(case: EvaluationTestCase) -> EvaluationResult:
            async with slots:
                start = monotonic()
                audit: dict[str, JsonValue] = {}
                grade = None
                score = None
                error = None
                verdict: Literal["pass", "fail", "error", "unavailable"]
                try:
                    async with asyncio.timeout(deadline):
                        candidate = await grader.evaluate(case, config)
                    if (
                        not isinstance(candidate, Grade)
                        or not isinstance(candidate.explanation, str)
                        or not all(
                            x is None or isinstance(x, str)
                            for x in (
                                candidate.embedding_model,
                                candidate.preprocessing,
                            )
                        )
                    ):
                        raise InvalidObservation
                    score = score_type.validate_python(candidate.score)
                    grade = candidate
                    audit = candidate.audit
                    verdict = "pass" if score >= config.threshold else "fail"
                    explanation = grade.explanation
                except Unscored as exc:
                    verdict = "error" if exc.failed else "unavailable"
                    explanation = "Unable to assign a supported score."
                    error = exc.code
                    audit = exc.audit
                except MissingEvidence:
                    verdict = "unavailable"
                    explanation = "Required evidence is absent."
                    error = "missing_evidence"
                except Exception as exc:  # noqa: BLE001 - isolate plugin failures per case
                    verdict = "error"
                    explanation = "No valid score was produced."
                    error = (
                        "invalid_observation"
                        if isinstance(exc, InvalidObservation)
                        else "grader_error"
                    )
                return EvaluationResult(
                    metric=config.metric,
                    evaluator_version=config.evaluator_version,
                    config_id=config_id,
                    case_id=case.case_id,
                    trace_id=uuid4(),
                    score=score,
                    threshold=config.threshold,
                    verdict=verdict,
                    explanation=explanation,
                    evidence_ids=case.evidence_ids,
                    duration_ms=round((monotonic() - start) * 1000),
                    error_code=error,
                    audit=audit,
                    embedding_model=grade.embedding_model if grade else None,
                    preprocessing=grade.preprocessing if grade else None,
                )

        rows = await asyncio.gather(*(one(case) for case in batch.cases))
        return EvaluationReport.build(batch_id or uuid4(), list(rows))
