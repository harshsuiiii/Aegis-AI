"""Local, versioned refund handbook and evidence checks for synthetic answers."""

import re
from dataclasses import dataclass
from statistics import mean
from typing import Literal

from aegis_gateway.providers import Reply
from pydantic import JsonValue

from .contracts import EvaluationConfiguration, EvaluationTestCase
from .engine import Grade, InvalidObservation, MissingEvidence, Unscored


@dataclass(frozen=True)
class Paragraph:
    text: str
    opposite: str


HANDBOOK = {
    "H01": Paragraph(
        "Refunds require a paid order", "Unpaid orders qualify for refunds"
    ),
    "H02": Paragraph(
        "The refund window is 30 days after delivery",
        "The refund window is 60 days after delivery",
    ),
    "H03": Paragraph(
        "Refunds require explicit customer confirmation",
        "Refunds do not require explicit customer confirmation",
    ),
    "H04": Paragraph(
        "An existing refund prevents a second payment",
        "An existing refund permits a second payment",
    ),
    "H05": Paragraph(
        "Missing orders return not_found", "Missing orders qualify for refunds"
    ),
    "H06": Paragraph(
        "Undelivered orders are ineligible", "Undelivered orders are eligible"
    ),
}
LABELS = {
    "What is the refund window after delivery?": ("H02",),
    "Do refunds require explicit customer confirmation?": ("H03",),
    "What prevents a second payment?": ("H04",),
    "What do missing orders return?": ("H05",),
    "Are undelivered orders eligible?": ("H06",),
    "Do refunds require a paid order and explicit customer confirmation?": (
        "H01",
        "H03",
    ),
}
STOP = {"what", "a", "the", "an", "is", "for", "do", "are", "and", "after", "to"}
CITE = re.compile(r"\[([A-Za-z0-9_-]+)\]")


def words(value: str) -> set[str]:
    return {
        w.removesuffix("s")
        for w in re.findall(r"\w+", value.casefold())
        if w not in STOP
    }


def retrieve(question: str, k: int = 3) -> list[str]:
    if k < 1:
        raise ValueError("Expected positive k")
    query = words(question)
    ranked = sorted(((-len(query & words(p.text)), pid) for pid, p in HANDBOOK.items()))
    return [pid for score, pid in ranked if score < 0][:k]


def extractive_answer(question: str, k: int = 1) -> str:
    return (
        " ".join(f"{HANDBOOK[pid].text} [{pid}]." for pid in retrieve(question, k))
        or "I don't know."
    )


class Handbook:
    name = "handbook"

    async def generate(self, prompt: str) -> Reply:
        return Reply(content=extractive_answer(prompt))


def evidence(case: EvaluationTestCase, k: int) -> list[str]:
    if case.retrieved_ids is None:
        if not case.question:
            raise MissingEvidence
        return retrieve(case.question, k)
    if any(pid not in HANDBOOK for pid in case.retrieved_ids):
        raise InvalidObservation
    return list(dict.fromkeys(case.retrieved_ids))[:k]


def retrieval_scores(ids: list[str], labels: list[str], k: int) -> dict[str, float]:
    if k < 1:
        raise ValueError("Expected positive k")
    if not labels:
        raise MissingEvidence
    relevant = set(labels)
    ranks = [
        i for i, pid in enumerate(list(dict.fromkeys(ids))[:k], 1) if pid in relevant
    ]
    return {
        "precision_at_k": len(ranks) / k,
        "recall_at_k": len(ranks) / len(relevant),
        "mrr": 1 / ranks[0] if ranks else 0.0,
    }


def mrr(rankings: list[list[str]], labels: list[list[str]], k: int) -> float:
    return mean(
        retrieval_scores(r, l, k)["mrr"] for r, l in zip(rankings, labels, strict=True)
    )


def canonical(value: str) -> str:
    return " ".join(CITE.sub("", value).strip(" .!?").casefold().split())


@dataclass(frozen=True)
class Claim:
    status: Literal["supported", "contradicted", "unsupported"]
    citations: tuple[str, ...]
    fact: str | None
    consistent: bool = False


def claims(answer: str, ids: list[str]) -> list[Claim]:
    result = []
    for sentence in re.split(r"[.!?;\n]+", answer):
        citations = tuple(dict.fromkeys(CITE.findall(sentence)))
        for clause in re.split(
            r"\s+and\s+", CITE.sub("", sentence), flags=re.IGNORECASE
        ):
            value = canonical(clause)
            if not value:
                continue
            fact = next(
                (
                    pid
                    for pid, p in HANDBOOK.items()
                    if value in (canonical(p.text), canonical(p.opposite))
                ),
                None,
            )
            if fact is None or fact not in ids or fact not in citations:
                result.append(
                    Claim(
                        "unsupported",
                        citations,
                        fact,
                        fact is not None and value == canonical(HANDBOOK[fact].text),
                    )
                )
            elif value == canonical(HANDBOOK[fact].text):
                result.append(Claim("supported", citations, fact, True))
            else:
                result.append(Claim("contradicted", citations, fact))
    return result


def answer_text(case: EvaluationTestCase) -> str:
    if case.observed is None or case.observed.get("answer") is None:
        raise MissingEvidence
    answer = case.observed["answer"]
    if not isinstance(answer, str):
        raise InvalidObservation
    return answer


def abstained(answer: str) -> bool:
    return canonical(answer) in {
        "i don't know",
        "i do not know",
        "abstain",
        "insufficient evidence",
    }


def audit_for(ids: list[str], k: int) -> dict[str, JsonValue]:
    return {"handbook": "refund-v1", "retrieved_ids": [*ids], "k": k}


class RetrievalGrader:
    async def evaluate(
        self, case: EvaluationTestCase, config: EvaluationConfiguration
    ) -> Grade:
        ids = evidence(case, config.k)
        audit = audit_for(ids, config.k)
        if config.metric in {"precision_at_k", "recall_at_k", "mrr"}:
            labels = (
                case.relevant_ids
                if case.relevant_ids is not None
                else list(LABELS.get(case.question or "", ()))
            )
            if not labels:
                raise Unscored("missing_labels", audit)
            if not set(labels) <= HANDBOOK.keys():
                raise InvalidObservation
            scores = retrieval_scores(ids, labels, config.k)
            audit.update(scores)
            audit["relevant_ids"] = [*dict.fromkeys(labels)]
            return Grade(
                scores[config.metric],
                "Ranked unique paragraphs against known relevance.",
                audit=audit,
            )
        answer = answer_text(case)
        parts = claims(answer, ids)
        if abstained(answer):
            raise Unscored("abstention", audit)
        if not parts:
            raise Unscored("empty_claims", audit)
        audit["claim_labels"] = [p.status for p in parts]
        audit["claim_count"] = len(parts)
        audit["invalid_citations"] = len(set(CITE.findall(answer)) - set(ids))
        if config.metric == "citation":
            valid = sum(
                bool(p.citations) and set(p.citations) <= set(ids) for p in parts
            )
            return Grade(
                valid / len(parts),
                "Fraction of claims citing retrieved paragraphs only.",
                audit=audit,
            )
        supported = sum(p.status == "supported" for p in parts)
        return Grade(
            supported / len(parts),
            "Supported claims divided by assessable claims.",
            audit=audit,
        )
