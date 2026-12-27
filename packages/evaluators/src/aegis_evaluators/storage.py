from uuid import UUID, uuid4

from aegis_core.db import EvaluationRow, Trace
from sqlalchemy.ext.asyncio import AsyncSession

from .contracts import EvaluationReport, EvaluationResult


async def save_report(
    db: AsyncSession, project_id: UUID, report: EvaluationReport
) -> None:
    """Store only synthetic identifiers and metric metadata, never case text."""
    for row in report.results:
        db.add(
            Trace(
                id=row.trace_id,
                kind="evaluation",
                case_id=row.case_id,
                request_id=uuid4(),
                project_id=project_id,
                model=row.metric,
                provider="local",
                status="error" if row.error_code else "ok",
                error_code=row.error_code,
                duration_ms=row.duration_ms,
                prompt="[REDACTED]",
                content=None,
            )
        )
    await db.flush()
    for row in report.results:
        db.add(result_row(project_id, report.batch_id, row))
    await db.flush()


def result_row(
    project_id: UUID, batch_id: UUID, row: EvaluationResult
) -> EvaluationRow:
    return EvaluationRow(
        project_id=project_id,
        batch_id=batch_id,
        trace_id=row.trace_id,
        case_id=row.case_id,
        metric=row.metric,
        evaluator_version=row.evaluator_version,
        config_id=row.config_id,
        score=row.score,
        threshold=row.threshold,
        verdict=row.verdict,
        duration_ms=row.duration_ms,
        error_code=row.error_code,
        details=row.model_dump(
            mode="json",
            include={
                "audit",
                "explanation",
                "direction",
                "evidence_ids",
                "embedding_model",
                "preprocessing",
            },
        ),
    )
