from typing import Literal
from uuid import UUID

from aegis_core.db import EvaluationRow, Regression, Span, Trace
from aegis_core.projects import Missing
from aegis_experiments.catalog import Body, Page
from aegis_experiments.reports import Conflict
from aegis_experiments.service import Experiments
from fastapi import APIRouter, Query
from sqlalchemy import func, select

from .dependencies import DB, Owned, ReadProject, WriteProject
from .failures import Diagnosis
from .insights import (
    Advice,
    Drift,
    Limits,
    SettingsPair,
    compare_rules,
    judge_drift,
    recommend,
)
from .regressions import Proposal, Regressions

router = APIRouter(prefix="/api/v1", tags=["Failure analysis"])


class ReviewDecision(Body):
    decision: Literal["approve", "reject"]


@router.get("/traces/{trace_id}/analysis")
async def inspect(trace_id: UUID, project_id: ReadProject, db: DB) -> Diagnosis:
    diagnosis, _ = await Regressions(db, project_id).inspect(trace_id)
    return diagnosis


@router.post("/traces/{trace_id}/propose")
async def propose(trace_id: UUID, project_id: WriteProject, db: DB) -> Proposal:
    return await Regressions(db, project_id).propose(trace_id)


@router.get("/regressions")
async def proposals(
    project_id: ReadProject,
    db: DB,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
) -> Page[Proposal]:
    return await Regressions(db, project_id).page(Regression, Proposal, cursor, limit)


@router.post("/regressions/{proposal_id}/review")
async def review(
    proposal_id: UUID, project_id: UUID, projects: Owned, db: DB, body: ReviewDecision
) -> Proposal:
    await projects.get(project_id, lock=True)
    return await Regressions(db, project_id).review(proposal_id, body.decision)


@router.post("/analysis/recommend")
async def advice(body: Limits, project_id: ReadProject, db: DB) -> Advice:
    try:
        pair = await Experiments(db, project_id).comparison(
            body.baseline, body.candidate
        )
    except Conflict:
        return Advice(limits=body, reason="Incompatible or unfinished runs")
    rows = await db.execute(
        select(Span.trace_id, func.count(Span.id))
        .join(Trace, Trace.id == Span.trace_id)
        .where(
            Trace.project_id == project_id,
            Span.project_id == project_id,
            Trace.run_id.in_([body.baseline, body.candidate]),
        )
        .group_by(Span.trace_id)
    )
    return recommend(pair, body, {k: v for k, v in rows})


@router.post("/analysis/guardrails")
async def probes(body: SettingsPair, project_id: ReadProject) -> dict[str, object]:
    return compare_rules(body)


@router.post("/analysis/drift")
async def drift(body: Drift, project_id: ReadProject, db: DB) -> dict[str, object]:
    ids = {body.before, body.after}
    rows = list(
        await db.scalars(
            select(EvaluationRow).where(
                EvaluationRow.project_id == project_id, EvaluationRow.batch_id.in_(ids)
            )
        )
    )
    if {row.batch_id for row in rows} != ids:
        raise Missing
    return judge_drift(body, rows)
