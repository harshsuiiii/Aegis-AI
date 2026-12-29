"""Serialise proposal and publication on the project, then the target dataset."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from aegis_core.db import (
    Dataset,
    EvaluationRow,
    FrozenCase,
    Project,
    Regression,
    Snapshot,
    Trace,
)
from aegis_core.projects import Missing
from aegis_experiments.catalog import Catalog
from aegis_experiments.imports import ImportBody, Record
from aegis_experiments.reports import Conflict
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from .failures import Diagnosis, diagnose


class Proposal(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    trace_id: UUID
    case_id: str
    record: Record
    status: Literal["pending", "approved", "rejected"]
    published_id: UUID | None
    reviewed_at: datetime | None


class Regressions(Catalog):
    async def inspect(self, trace_id: UUID) -> tuple[Diagnosis, Record | None]:
        result = (
            await self.db.execute(
                select(Trace, EvaluationRow)
                .outerjoin(
                    EvaluationRow,
                    (EvaluationRow.trace_id == Trace.id)
                    & (EvaluationRow.project_id == Trace.project_id),
                )
                .where(Trace.id == trace_id, Trace.project_id == self.project_id)
            )
        ).one_or_none()
        if not result:
            raise Missing
        trace, score = result
        diagnosis = diagnose(trace, score)
        if not (
            score
            and score.verdict == "fail"
            and score.metric == "exact_decision"
            and trace.run_id
            and trace.version_id
        ):
            return diagnosis, None
        frozen = await self.db.scalar(
            select(FrozenCase).where(
                FrozenCase.version_id == trace.version_id,
                FrozenCase.project_id == self.project_id,
                FrozenCase.case_id == trace.case_id,
            )
        )
        if not frozen:
            raise Missing
        original = Record.model_validate(frozen.payload)
        if original.split != "dev":
            return diagnosis, None
        # Rebuild from typed facts. Drop original prose, tags, prompts and output.
        clean = Record(
            case_id=original.case_id,
            split="dev",
            source="synthetic-v1",
            input=original.input,
            expected=original.expected,
            tags=["regression"],
            rationale="Check the frozen refund decision against the order facts.",
            evidence_ids=original.evidence_ids,
        )
        diagnosis.can_propose = True
        return diagnosis, clean

    async def propose(self, trace_id: UUID) -> Proposal:
        _, clean = await self.inspect(trace_id)
        if clean is None:
            raise Conflict
        if not await self.db.scalar(
            select(Project)
            .where(Project.id == self.project_id, Project.archived_at.is_(None))
            .with_for_update()
        ):
            raise Missing
        existing = await self.db.scalar(
            select(Regression).where(
                Regression.project_id == self.project_id,
                Regression.case_id == clean.case_id,
            )
        )
        if existing:
            if existing.record != clean.model_dump(mode="json"):
                raise Conflict
            return Proposal.model_validate(existing)
        row = Regression(
            project_id=self.project_id,
            trace_id=trace_id,
            case_id=clean.case_id,
            status="pending",
            record=clean.model_dump(mode="json"),
        )
        self.db.add(row)
        await self.db.flush()
        return Proposal.model_validate(row)

    async def review(
        self, proposal_id: UUID, decision: Literal["approve", "reject"]
    ) -> Proposal:
        # Caller holds the owner project lock for this transaction.
        row = await self.get(Regression, proposal_id, True)
        if row.status != "pending":
            raise Conflict
        if decision == "approve":
            prior = list(
                await self.db.scalars(
                    select(Regression)
                    .where(
                        Regression.project_id == self.project_id,
                        Regression.status == "approved",
                    )
                    .order_by(Regression.case_id)
                )
            )
            if len(prior) >= 100:
                raise Conflict
            if prior:
                assert prior[0].published_id
                dataset_id = (
                    await self.get(Snapshot, prior[0].published_id)
                ).dataset_id
            else:
                dataset_id = (await self.create(Dataset, "Reviewed regressions")).id
            records = [Record.model_validate(r.record) for r in [*prior, row]]
            body = ImportBody(
                format="jsonl", content="\n".join(r.model_dump_json() for r in records)
            )
            version = await self.publish(dataset_id, body, reviewed=True)
            row.published_id = version.id
        row.status = "approved" if decision == "approve" else "rejected"
        row.reviewed_at = datetime.now(UTC)
        await self.db.flush()
        return Proposal.model_validate(row)
