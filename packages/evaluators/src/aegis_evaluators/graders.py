import hashlib
import json
import math
import re
from decimal import Decimal
from typing import Protocol

from aegis_gateway.providers import Route
from jsonschema import Draft202012Validator
from pydantic import JsonValue

from .contracts import EvaluationConfiguration, EvaluationTestCase
from .engine import EvaluatorRegistry, Grade, InvalidObservation, MissingEvidence
from .judge import Judge
from .rag import RetrievalGrader

PATTERNS = {
    "order_id": r"S-[0-9]{3}",
    "digits": r"[0-9]+",
    "decision": r"[a-z]+(?:_[a-z]+)*",
}


def selected(source: dict[str, JsonValue] | None, field: str) -> JsonValue:
    if source is None or source.get(field) is None:
        raise MissingEvidence
    return source[field]


def text(value: object) -> str:
    if value is None:
        raise MissingEvidence
    if not isinstance(value, str):
        raise InvalidObservation
    return value


def number(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidObservation
    return Decimal(str(value))


def binary(ok: bool, rule: str) -> Grade:
    return Grade(float(ok), rule + (" matched." if ok else " did not match."))


class Deterministic:
    async def evaluate(
        self, case: EvaluationTestCase, config: EvaluationConfiguration
    ) -> Grade:
        data = case.observed
        if data is None:
            raise MissingEvidence
        metric = config.metric
        if metric == "required_field":
            return binary(all(k in data for k in config.required), "Required fields")
        if metric == "json_schema":
            return binary(
                Draft202012Validator(config.json_schema or {}).is_valid(data),
                "JSON Schema",
            )
        value = selected(data, config.field)
        if metric == "keyword":
            answer = text(value)
            return binary(
                all(k in answer for k in config.keywords), "All literal keywords"
            )
        if metric == "length":
            return binary(
                config.minimum <= len(text(value)) <= config.maximum, "Inclusive length"
            )
        if metric == "pattern":
            return binary(
                re.fullmatch(PATTERNS[config.pattern or ""], text(value)) is not None,
                "Full pattern",
            )
        reference = selected(case.expected, config.field)
        if metric == "normalised":
            return binary(
                text(value).strip().casefold() == text(reference).strip().casefold(),
                "Trimmed case-folded text",
            )
        if metric == "numeric_tolerance":
            return binary(
                abs(number(value) - number(reference))
                <= Decimal(str(config.tolerance)),
                "Absolute tolerance",
            )
        # Canonical JSON distinguishes bool, int and float even inside nested values.
        return binary(
            json.dumps(value, sort_keys=True) == json.dumps(reference, sort_keys=True),
            "Typed exact value",
        )


class Embeddings(Protocol):
    @property
    def model(self) -> str: ...
    @property
    def preprocessing(self) -> str: ...
    async def embed(self, value: str) -> list[float]: ...


class LocalWords:
    model = "word-hash-2048-v1"
    preprocessing = "casefold, Unicode word counts"

    async def embed(self, value: str) -> list[float]:
        vector = [0.0] * 2048
        for token in re.findall(r"\w+", value.casefold()):
            index = int.from_bytes(
                hashlib.blake2s(token.encode(), digest_size=4).digest()
            ) % len(vector)
            vector[index] += 1
        return vector


class Similarity:
    def __init__(self, embeddings: Embeddings):
        self.embeddings = embeddings

    async def evaluate(
        self, case: EvaluationTestCase, config: EvaluationConfiguration
    ) -> Grade:
        if config.metric == "context_relevance":
            left, right = text(case.question), text(case.context)
        else:
            left = text(selected(case.observed, config.field))
            right = (
                text(case.question)
                if config.metric == "answer_relevance"
                else text(selected(case.expected, config.field))
            )
        a, b = await self.embeddings.embed(left), await self.embeddings.embed(right)
        if len(a) != len(b) or not all(math.isfinite(n) for n in a + b):
            raise InvalidObservation
        norm = math.hypot(*a) * math.hypot(*b)
        if not norm:
            raise MissingEvidence
        cosine = math.fsum(x * y for x, y in zip(a, b, strict=True)) / norm
        if not math.isfinite(cosine) or not math.isfinite(norm):
            raise InvalidObservation
        return Grade(
            max(-1.0, min(1.0, cosine)),
            "Cosine similarity of the selected texts.",
            self.embeddings.model,
            self.embeddings.preprocessing,
        )


def standard_registry(
    embeddings: Embeddings | None = None, *, judge_route: Route | None = None
) -> EvaluatorRegistry:
    registry = EvaluatorRegistry()
    for name in (
        "exact_decision",
        "exact",
        "normalised",
        "keyword",
        "json_schema",
        "numeric_tolerance",
        "pattern",
        "required_field",
        "length",
    ):
        registry.register(name, 1, Deterministic())
    for name in ("embedding_similarity", "answer_relevance", "context_relevance"):
        registry.register(name, 1, Similarity(embeddings or LocalWords()))
    for metric in ("precision_at_k", "recall_at_k", "mrr", "citation", "faithfulness"):
        registry.register(metric, 1, RetrievalGrader())
    registry.register("judge", 1, Judge(judge_route))
    return registry
