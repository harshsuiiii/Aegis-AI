"""Project-scoped inspection, dry runs and independent synthetic annotations."""

from typing import Literal
from uuid import UUID

from aegis_agents.service import Simulation, simulate
from aegis_agents.simulator import scenarios
from aegis_core.db import EvaluationRow, FrozenCase, ProjectKey, Review, Trace
from aegis_core.projects import Missing
from aegis_evaluators.storage import save_report
from aegis_experiments.imports import ImportBody, Record, parse
from aegis_experiments.reports import Conflict
from aegis_guardrails.config import parse as parse_policy
from aegis_guardrails.demo import measure
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, select

from .dependencies import DB, Owned, ReadProject, WriteProject
from .policies import Publication

router = APIRouter(prefix="/api/v1")
Reviewer = Literal["amber", "jade", "indigo", "self"]


def reviewer_id(request: Request, alias: Reviewer) -> str:
    account_id = getattr(request.state, "account_id", None)
    if account_id and alias == "self":
        return str(account_id)
    if account_id or alias == "self":
        raise HTTPException(403)
    return alias


Label = Literal["pass", "fail", "uncertain"]
Reason = Literal["consistent", "confirmation", "eligibility", "duplicate", "evidence"]


class Annotation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trace_id: UUID
    reviewer: Reviewer
    label: Label
    rationale: Reason


@router.get("/projects/{project_id}/keys")
async def keys(
    project_id: UUID,
    projects: Owned,
    db: DB,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
) -> dict[str, object]:
    await projects.get(project_id)
    query = select(ProjectKey).where(
        ProjectKey.project_id == project_id, ProjectKey.revoked_at.is_(None)
    )
    if cursor:
        query = query.where(ProjectKey.id > cursor)
    rows = list(await db.scalars(query.order_by(ProjectKey.id).limit(limit + 1)))
    return {
        "items": [
            {
                "id": r.id,
                "scope": r.scope,
                "prefix": r.prefix,
                "created_at": r.created_at,
            }
            for r in rows[:limit]
        ],
        "next_cursor": rows[limit - 1].id if len(rows) > limit else None,
    }


@router.post("/datasets/preview")
async def preview(project_id: WriteProject, body: ImportBody) -> dict[str, object]:
    rows = parse(body)
    return {
        "size": len(rows),
        "sample": [
            {"case_id": r.case_id, "decision": r.expected.decision} for r in rows[:5]
        ],
    }


@router.post("/policies/validate")
async def validate(
    project_id: UUID, projects: Owned, body: Publication
) -> dict[str, object]:
    await projects.get(project_id)
    try:
        policy = parse_policy(body.yaml)
    except ValueError as exc:
        raise HTTPException(422) from exc
    probes = []
    for stage, rules in (("input", policy.input), ("output", policy.output)):
        thresholds = {
            rule.name: rule.threshold for rule in rules if rule.threshold is not None
        }
        scores = measure(
            thresholds.get("toxicity", 0.85), thresholds.get("groundedness", 0.8)
        )
        for rule in rules:
            probes.append({"stage": stage, "name": rule.name, **scores[rule.name]})
    return {"version": policy.version, "probes": probes}


@router.get("/evaluations")
async def scores(
    project_id: ReadProject,
    db: DB,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
) -> dict[str, object]:
    query = select(EvaluationRow).where(EvaluationRow.project_id == project_id)
    if cursor:
        query = query.where(EvaluationRow.id > cursor)
    rows = list(await db.scalars(query.order_by(EvaluationRow.id).limit(limit + 1)))
    return {
        "items": [
            {
                "case_id": r.case_id,
                "trace_id": r.trace_id,
                "batch_id": r.batch_id,
                "metric": r.metric,
                "score": r.score,
                "verdict": r.verdict,
                "explanation": r.details.get("explanation"),
                "evidence": r.details.get("evidence_ids"),
            }
            for r in rows[:limit]
        ],
        "next_cursor": rows[limit - 1].id if len(rows) > limit else None,
    }


@router.post("/traces/{trace_id}/replay", status_code=201)
async def replay(trace_id: UUID, project_id: WriteProject, db: DB) -> dict[str, UUID]:
    row = (
        await db.execute(
            select(Trace, EvaluationRow, FrozenCase)
            .join(EvaluationRow, EvaluationRow.trace_id == Trace.id)
            .join(
                FrozenCase,
                and_(
                    FrozenCase.version_id == Trace.version_id,
                    FrozenCase.case_id == Trace.case_id,
                ),
            )
            .where(
                Trace.project_id == project_id,
                EvaluationRow.project_id == project_id,
                FrozenCase.project_id == project_id,
                Trace.id == trace_id,
                Trace.run_id.is_not(None),
            )
        )
    ).first()
    if not row:
        raise Missing
    trace, score, frozen = row
    case = Record.model_validate(frozen.payload)
    scenario = scenarios().get(case.case_id)
    if (
        not scenario
        or scenario.facts != case.input
        or trace.model not in ("fixture-v1", "fixture-candidate-v1")
    ):
        raise Conflict
    report = await simulate(
        Simulation(
            case_ids=[case.case_id],
            agent="candidate" if trace.model == "fixture-candidate-v1" else "baseline",
        )
    )
    batch = report.attempts[0]
    result = batch.results[0]
    if result.audit["answer"] != score.details.get("observed"):
        raise Conflict
    result.audit["source_trace_id"] = str(trace_id)
    result.audit["source_run_id"] = str(trace.run_id)
    await save_report(db, project_id, batch)
    return {"trace_id": result.trace_id}


@router.get("/reviews")
async def blind(
    request: Request,
    project_id: ReadProject,
    db: DB,
    reviewer: Reviewer,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
) -> dict[str, object]:
    identity = reviewer_id(request, reviewer)
    # Never return another reviewer's annotation or an unlabelled verdict.
    query = (
        select(Trace, EvaluationRow, FrozenCase, Review)
        .join(EvaluationRow, EvaluationRow.trace_id == Trace.id)
        .join(
            FrozenCase,
            and_(
                FrozenCase.version_id == Trace.version_id,
                FrozenCase.case_id == Trace.case_id,
            ),
        )
        .outerjoin(
            Review,
            and_(
                Review.trace_id == Trace.id,
                Review.project_id == project_id,
                Review.reviewer == identity,
            ),
        )
        .where(
            Trace.project_id == project_id,
            EvaluationRow.project_id == project_id,
            FrozenCase.project_id == project_id,
            Trace.run_id.is_not(None),
            EvaluationRow.score.is_not(None),
        )
    )
    if cursor:
        query = query.where(Trace.id > cursor)
    rows = (await db.execute(query.order_by(Trace.id).limit(limit + 1))).all()
    items = []
    for trace, score, frozen, review in rows[:limit]:
        item: dict[str, object] = {
            "case_id": trace.case_id,
            "trace_id": trace.id,
            "facts": Record.model_validate(frozen.payload).input.model_dump(
                exclude_none=True
            ),
            "answer": score.details.get("observed"),
        }
        if review:
            item.update(
                label=review.label, rationale=review.rationale, verdict=score.verdict
            )
        items.append(item)
    return {
        "items": items,
        "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None,
    }


@router.post("/reviews", status_code=201)
async def annotate(
    request: Request, project_id: WriteProject, db: DB, body: Annotation
) -> dict[str, str]:
    identity = reviewer_id(request, body.reviewer)
    trace = await db.scalar(
        select(Trace)
        .where(
            Trace.id == body.trace_id,
            Trace.project_id == project_id,
            Trace.run_id.is_not(None),
        )
        .with_for_update()
    )
    if not trace:
        raise Missing
    score = await db.scalar(
        select(EvaluationRow).where(
            EvaluationRow.project_id == project_id,
            EvaluationRow.trace_id == trace.id,
            EvaluationRow.score.is_not(None),
        )
    )
    if not score:
        raise Missing
    if await db.scalar(
        select(Review.id).where(
            Review.project_id == project_id,
            Review.trace_id == trace.id,
            Review.reviewer == identity,
        )
    ):
        raise Conflict
    db.add(
        Review(
            project_id=project_id,
            reviewer=identity,
            **body.model_dump(exclude={"reviewer"}),
        )
    )
    await db.flush()
    return {"label": body.label, "verdict": score.verdict}
