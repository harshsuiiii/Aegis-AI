from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from aegis_core.db import EvaluationRow, Span, Trace
from aegis_core.projects import Missing
from aegis_gateway.providers import Route
from aegis_gateway.service import Accounting, Outcome
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession


class Meter(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None


class Totals(Meter):
    blocks: int
    escalations: int
    requests: int
    errors: int
    missing_cost: int
    missing_input: int
    missing_output: int


class Summary(Meter):
    policy_decision: str | None
    policy_version: int | None
    run_id: UUID | None
    version_id: UUID | None
    repetition: int | None
    kind: str
    case_id: str | None
    id: UUID
    created_at: datetime
    request_id: UUID
    model: str
    provider: str
    duration_ms: int
    status: str
    error_code: str | None


class Page(BaseModel):
    items: list[Summary]
    next_cursor: UUID | None


class AttemptView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    parent_id: UUID | None
    attempt: int
    duration_ms: int
    error_code: str | None


class Detail(Summary):
    policy_events: list[dict[str, object]] | None
    prompt: str
    content: str | None
    input_usd_per_million: Decimal | None
    output_usd_per_million: Decimal | None


class SavedScore(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    batch_id: UUID
    metric: str
    evaluator_version: int
    config_id: str
    threshold: float
    score: float | None
    verdict: str
    details: dict[str, object]


class Timeline(BaseModel):
    evaluation: SavedScore | None = None
    trace: Detail
    spans: list[AttemptView]


class Store:
    def __init__(self, db: AsyncSession, project_id: UUID):
        self.db = db
        self.project_id = project_id
        self.visible = select(Trace).where(Trace.project_id == project_id)

    async def save(
        self,
        request_id: UUID,
        model: str,
        route: Route,
        result: Outcome | Accounting,
        *,
        policy_version: int | None = None,
        decision: str | None = None,
        events: list[dict[str, object]] | None = None,
        error: str | None = None,
    ) -> Trace:
        # Deliberately exclude free text, including exception messages, at the ORM boundary.
        if isinstance(result, Outcome):
            error = result.attempts[-1].error_code
            result = Accounting.collect([result], result.duration_ms)
        status = decision if decision in ("block", "escalate") else "ok"
        trace = Trace(
            project_id=self.project_id,
            request_id=request_id,
            model=model,
            provider=route.provider.name,
            status="error" if error else status,
            error_code=error,
            policy_version=policy_version,
            policy_decision=decision,
            policy_events=events,
            duration_ms=result.duration_ms,
            prompt="[REDACTED]",
            content="[REDACTED]" if status == "ok" and not error else None,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            input_usd_per_million=route.input_rate,
            output_usd_per_million=route.output_rate,
            cost_usd=result.cost_usd,
        )
        self.db.add(trace)
        await self.db.flush()
        parent = None
        for i, attempt in enumerate(result.attempts, 1):
            span = Span(
                id=uuid4(),
                project_id=self.project_id,
                trace_id=trace.id,
                parent_id=parent,
                attempt=i,
                duration_ms=attempt.duration_ms,
                error_code=attempt.error_code,
            )
            self.db.add(span)
            parent = span.id
        await self.db.flush()
        return trace

    async def get(self, trace_id: UUID) -> Trace:
        row = await self.db.scalar(self.visible.where(Trace.id == trace_id))
        if row is None:
            raise Missing
        return row

    async def timeline(self, trace_id: UUID) -> Timeline:
        row = await self.get(trace_id)
        spans = await self.db.scalars(
            select(Span)
            .where(Span.project_id == self.project_id, Span.trace_id == trace_id)
            .order_by(Span.attempt)
        )
        evaluation = None
        if row.kind == "evaluation" or row.run_id is not None:
            result = await self.db.scalar(
                select(EvaluationRow).where(
                    EvaluationRow.project_id == self.project_id,
                    EvaluationRow.trace_id == trace_id,
                )
            )
            if result is not None:
                evaluation = SavedScore.model_validate(result)
        return Timeline(
            evaluation=evaluation,
            trace=Detail.model_validate(row),
            spans=[AttemptView.model_validate(s) for s in spans],
        )

    async def page(
        self,
        cursor: UUID | None,
        limit: int,
        status: str | None = None,
        model: str | None = None,
    ) -> Page:
        query = self.visible
        if status:
            query = query.where(Trace.status == status)
        if model:
            query = query.where(Trace.model == model)
        if cursor:
            row = await self.get(cursor)
            query = query.where(
                tuple_(Trace.created_at, Trace.id)
                < tuple_(literal(row.created_at), literal(row.id))
            )
        rows = list(
            await self.db.scalars(
                query.order_by(Trace.created_at.desc(), Trace.id.desc()).limit(
                    limit + 1
                )
            )
        )
        return Page(
            items=[Summary.model_validate(t) for t in rows[:limit]],
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
        )

    async def totals(self) -> Totals:
        result = await self.db.execute(
            select(
                func.count().label("requests"),
                func.count().filter(Trace.policy_decision == "block").label("blocks"),
                func.count()
                .filter(Trace.policy_decision == "escalate")
                .label("escalations"),
                func.count(Trace.error_code).label("errors"),
                func.sum(Trace.input_tokens).label("input_tokens"),
                func.sum(Trace.output_tokens).label("output_tokens"),
                func.sum(Trace.cost_usd).label("cost_usd"),
                (func.count() - func.count(Trace.cost_usd)).label("missing_cost"),
                (func.count() - func.count(Trace.input_tokens)).label("missing_input"),
                (func.count() - func.count(Trace.output_tokens)).label(
                    "missing_output"
                ),
            ).where(Trace.project_id == self.project_id, Trace.kind == "generation")
        )
        return Totals.model_validate(result.mappings().one())
