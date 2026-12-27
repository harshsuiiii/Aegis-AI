import asyncio
import json
from datetime import UTC, datetime
from time import perf_counter_ns
from uuid import UUID, uuid4

from aegis_core.db import (
    EvaluationRow,
    Experiment,
    Job,
    Outbox,
    Project,
    PromptVersion,
    Run,
    Snapshot,
    Trace,
)
from aegis_core.projects import Missing
from aegis_evaluators.contracts import Batch, EvaluationTestCase
from aegis_evaluators.engine import EvaluationRunner
from aegis_evaluators.graders import standard_registry
from aegis_evaluators.storage import result_row
from aegis_gateway.providers import Fixture, Options, Route
from aegis_gateway.service import Outcome, run
from aegis_tracing.store import Store
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select

from .catalog import Catalog, Start
from .imports import Decision, Record, digest
from .reports import Comparison, Conflict, Observation, SavedRun, compare, summary

decision_type = TypeAdapter(Decision)


def list_ids(saved: Run) -> list[str]:
    ids = saved.manifest["case_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("Invalid manifest")
    return ids


class Experiments(Catalog):
    async def start(
        self,
        experiment_id: UUID,
        body: Start,
        key: str,
        route: Route,
        options: Options,
        queued: bool | None = None,
    ) -> SavedRun:
        # A short project lock serialises competing keys for these local fixture batches.
        active = await self.db.scalar(
            select(Project.id)
            .where(Project.id == self.project_id, Project.archived_at.is_(None))
            .with_for_update()
        )
        if active is None:
            raise Missing
        identity: list[object] = [str(experiment_id), body.model_dump(mode="json")]
        if queued is not None:
            identity.append(queued)
        fingerprint = digest(identity)
        previous = await self.db.scalar(
            select(Run).where(
                Run.project_id == self.project_id, Run.key_digest == digest(key)
            )
        )
        if previous:
            if previous.request_digest != fingerprint:
                raise Conflict
            return SavedRun.model_validate(previous)
        await self.get(Experiment, experiment_id)
        prompt = await self.get(PromptVersion, body.prompt_id)
        if prompt.experiment_id != experiment_id:
            raise Missing
        snapshot = await self.get(Snapshot, body.version_id)
        cases = await self.records(snapshot, body.filters)
        ids = [r.case_id for r in cases]
        if (
            not ids
            or not set(body.withhold) <= set(ids)
            or not set(body.filters.case_ids) <= set(ids)
        ):
            raise ValueError("Invalid selection")
        if not isinstance(route.provider, Fixture):
            raise TypeError("Expected local fixture")
        responses = route.provider.responses.copy()
        background = queued if queued is not None else len(ids) > 10
        manifest = {
            "execution": "queued" if background else "inline",
            "contract": "refund-run-v1",
            "snapshot_digest": snapshot.digest,
            "dataset_version": snapshot.version,
            "dataset_id": str(snapshot.dataset_id),
            "version_id": str(snapshot.id),
            "case_ids": ids,
            "prompt_id": str(prompt.id),
            "prompt_version": prompt.version,
            "prompt_digest": prompt.digest,
            "fixture_digest": digest(responses),
            "model": body.model,
            "filters": body.filters.model_dump(mode="json"),
            "withhold": body.withhold,
            "metric": "exact_decision",
            "evaluator_version": 1,
            "threshold": 1.0,
            "attempts": options.attempts,
            "timeout_seconds": options.timeout,
            "repetitions": 1,
            "input_usd_per_million": str(route.input_rate)
            if route.input_rate is not None
            else None,
            "output_usd_per_million": str(route.output_rate)
            if route.output_rate is not None
            else None,
        }
        saved = Run(
            project_id=self.project_id,
            experiment_id=experiment_id,
            version_id=snapshot.id,
            prompt_id=prompt.id,
            key_digest=digest(key),
            request_digest=fingerprint,
            status="running",
            summary={},
            manifest=manifest,
        )
        self.db.add(saved)
        await self.db.flush()
        if background:
            saved.status = "pending"
            self.db.add(
                Job(
                    id=saved.id,
                    project_id=self.project_id,
                    version_id=snapshot.id,
                    state="pending",
                    total=len(ids),
                )
            )
            await self.db.flush()
            self.db.add(Outbox(id=saved.id))
            await self.db.flush()
            return SavedRun.model_validate(saved)
        await self.score(saved, body, route, options, cases, prompt)
        await self.finish(saved)
        return SavedRun.model_validate(saved)

    async def score(
        self,
        saved: Run,
        body: Start,
        route: Route,
        options: Options,
        cases: list[Record],
        prompt: PromptVersion,
    ) -> None:
        if not isinstance(route.provider, Fixture):
            raise TypeError("Expected local fixture")
        responses = route.provider.responses.copy()
        if (
            digest(responses) != saved.manifest["fixture_digest"]
            or prompt.digest != saved.manifest["prompt_digest"]
        ):
            raise ValueError("Frozen revision unavailable")
        slots = asyncio.Semaphore(8)
        timings: dict[str, float] = {}

        async def generate(item: Record) -> Outcome | None:
            if item.case_id in body.withhold or item.case_id not in responses:
                return None
            text = prompt.template.format(
                case_id=item.case_id, input=item.input.model_dump_json()
            )
            async with slots:
                start = perf_counter_ns()
                outcome = await run(route, text, options)
                timings[item.case_id] = (perf_counter_ns() - start) / 1_000_000
                return outcome

        outcomes = await asyncio.gather(*(generate(r) for r in cases))
        batch = []
        observed: list[Decision | None] = []
        errors: list[str | None] = []
        for case, outcome in zip(cases, outcomes, strict=True):
            value = None
            error = None
            if outcome and outcome.reply:
                try:
                    value = decision_type.validate_python(
                        json.loads(outcome.reply.content)["decision"]
                    )
                except (KeyError, TypeError, ValueError, ValidationError):
                    error = "invalid_decision"
            elif outcome:
                error = outcome.attempts[-1].error_code or "provider_failure"
            errors.append(error)
            observed.append(value)
            batch.append(
                EvaluationTestCase(
                    case_id=case.case_id,
                    input=case.input.model_dump(),
                    expected={"decision": case.expected.decision},
                    observed={"decision": value} if value else None,
                    evidence_ids=case.evidence_ids,
                )
            )
        report = await EvaluationRunner(standard_registry()).run(
            Batch(cases=batch), saved.id
        )
        store = Store(self.db, self.project_id)
        for case, outcome, row, decision, error in zip(
            cases, outcomes, report.results, observed, errors, strict=True
        ):
            if error:
                row.verdict = "error"
                row.error_code = error
                row.explanation = "Provider did not return a valid decision."
            if outcome:
                trace = await store.save(uuid4(), body.model, route, outcome)
            else:
                trace = Trace(
                    id=uuid4(),
                    project_id=self.project_id,
                    request_id=uuid4(),
                    kind="withheld",
                    model=body.model,
                    provider="fixture",
                    status="unavailable",
                    error_code="missing_evidence",
                    duration_ms=0,
                    prompt="[REDACTED]",
                )
                self.db.add(trace)
            trace.run_id = saved.id
            trace.version_id = saved.version_id
            trace.case_id = case.case_id
            trace.repetition = 1
            row.trace_id = trace.id
            await self.db.flush()
            result = result_row(self.project_id, saved.id, row)
            result.details.update(
                {
                    "expected": case.expected.decision,
                    "observed": decision,
                    "provider_ms": timings.get(case.case_id),
                }
            )
            self.db.add(result)
        await self.db.flush()

    async def finish(self, saved: Run) -> None:
        results = await self.results(saved.id)
        if sorted(r.case_id for r in results) != sorted(list_ids(saved)):
            raise ValueError("Incomplete result set")
        saved.summary = summary(results)
        saved.status = (
            "complete" if all(o.score is not None for o in results) else "incomplete"
        )
        saved.finished_at = datetime.now(UTC)
        await self.db.flush()

    async def results(self, run_id: UUID) -> list[Observation]:
        await self.get(Run, run_id)
        records = await self.db.execute(
            select(Trace, EvaluationRow)
            .join(EvaluationRow, EvaluationRow.trace_id == Trace.id)
            .where(
                Trace.project_id == self.project_id,
                Trace.run_id == run_id,
                EvaluationRow.project_id == self.project_id,
                EvaluationRow.batch_id == run_id,
            )
            .order_by(Trace.case_id)
        )
        return [observation(t, r) for t, r in records]

    async def comparison(self, baseline: UUID, candidate: UUID) -> Comparison:
        a = SavedRun.model_validate(await self.get(Run, baseline))
        b = SavedRun.model_validate(await self.get(Run, candidate))
        if any(r.status not in ("complete", "incomplete") for r in (a, b)):
            raise Conflict
        left = await self.results(baseline)
        right = await self.results(candidate)
        return compare(a, b, left, right)


def observation(trace: Trace, row: EvaluationRow) -> Observation:
    return Observation.model_validate(
        {
            "case_id": row.case_id,
            "trace_id": trace.id,
            "expected": row.details["expected"],
            "observed": row.details["observed"],
            "evidence_ids": row.details["evidence_ids"],
            "score": row.score,
            "verdict": row.verdict,
            "error_code": row.error_code,
            "duration_ms": row.details.get("provider_ms", trace.duration_ms),
            "cost_usd": trace.cost_usd,
        }
    )
