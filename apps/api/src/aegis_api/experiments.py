from typing import Annotated, Literal
from uuid import UUID

from aegis_core.db import (
    Dataset,
    Experiment,
    Job,
    PromptVersion,
    ReleaseCheck,
    Run,
    Snapshot,
)
from aegis_experiments.catalog import (
    Catalog,
    Named,
    Page,
    Prompt,
    Revision,
    Selection,
    Start,
    Version,
)
from aegis_experiments.imports import ImportBody, Record, Split, Tag
from aegis_experiments.jobs import Progress, cancel
from aegis_experiments.reports import Comparison, Observation, SavedRun
from aegis_experiments.service import Experiments
from aegis_experiments.telemetry import tracer
from aegis_gateway.providers import Options, Route
from aegisai.contracts import Check, Report
from fastapi import APIRouter, Header, HTTPException, Query, Response
from sqlalchemy import select

from .dependencies import DB, Name, ReadProject, WriteProject
from .release import decide

Limit = Annotated[int, Query(ge=1, le=100)]


def experiment_router(routes: dict[str, Route], options: Options) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["Experiments"])

    @router.post("/datasets", status_code=201)
    async def create_dataset(body: Name, project_id: WriteProject, db: DB) -> Named:
        return await Catalog(db, project_id).create(Dataset, body.name)

    @router.get("/datasets")
    async def datasets(
        project_id: ReadProject, db: DB, cursor: UUID | None = None, limit: Limit = 25
    ) -> Page[Named]:
        return await Catalog(db, project_id).page(Dataset, Named, cursor, limit)

    @router.post("/datasets/{dataset_id}/versions", status_code=201)
    async def publish(
        dataset_id: UUID, body: ImportBody, project_id: WriteProject, db: DB
    ) -> Version:
        return await Catalog(db, project_id).publish(dataset_id, body)

    @router.get("/datasets/{dataset_id}/versions")
    async def versions(
        dataset_id: UUID,
        project_id: ReadProject,
        db: DB,
        cursor: UUID | None = None,
        limit: Limit = 25,
    ) -> Page[Version]:
        catalog = Catalog(db, project_id)
        await catalog.get(Dataset, dataset_id)
        return await catalog.page(Snapshot, Version, cursor, limit, dataset_id)

    @router.get("/versions/{version_id}/cases")
    async def cases(
        version_id: UUID,
        project_id: ReadProject,
        db: DB,
        split: Split | None = None,
        tag: Annotated[list[Tag] | None, Query(max_length=16)] = None,
        cursor: str | None = None,
        limit: Limit = 25,
    ) -> Page[Record]:
        catalog = Catalog(db, project_id)
        records = await catalog.records(
            await catalog.get(Snapshot, version_id),
            Selection(split=split, tags=tag or []),
        )
        if cursor:
            records = [r for r in records if r.case_id > cursor]
        return Page(
            items=records[:limit],
            next_cursor=records[limit - 1].case_id if len(records) > limit else None,
        )

    @router.post("/experiments", status_code=201)
    async def create_experiment(body: Name, project_id: WriteProject, db: DB) -> Named:
        return await Catalog(db, project_id).create(Experiment, body.name)

    @router.get("/experiments")
    async def experiments(
        project_id: ReadProject, db: DB, cursor: UUID | None = None, limit: Limit = 25
    ) -> Page[Named]:
        return await Catalog(db, project_id).page(Experiment, Named, cursor, limit)

    @router.post("/experiments/{experiment_id}/prompts", status_code=201)
    async def create_prompt(
        experiment_id: UUID, body: Prompt, project_id: WriteProject, db: DB
    ) -> Revision:
        return await Catalog(db, project_id).prompt(experiment_id, body)

    @router.get("/experiments/{experiment_id}/prompts")
    async def prompts(
        experiment_id: UUID,
        project_id: ReadProject,
        db: DB,
        cursor: UUID | None = None,
        limit: Limit = 25,
    ) -> Page[Revision]:
        catalog = Catalog(db, project_id)
        await catalog.get(Experiment, experiment_id)
        return await catalog.page(PromptVersion, Revision, cursor, limit, experiment_id)

    @router.get("/jobs/{job_id}")
    async def progress(job_id: UUID, project_id: ReadProject, db: DB) -> Progress:
        return Progress.model_validate(await Catalog(db, project_id).get(Job, job_id))

    @router.post("/jobs/{job_id}/cancel")
    async def cancel_job(job_id: UUID, project_id: WriteProject, db: DB) -> Progress:
        return await cancel(db, project_id, job_id)

    @router.post(
        "/experiments/{experiment_id}/runs",
        status_code=201,
        responses={202: {"model": SavedRun}},
    )
    async def start(
        experiment_id: UUID,
        body: Start,
        project_id: WriteProject,
        db: DB,
        idempotency_key: Annotated[
            str, Header(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
        ],
        response: Response,
        queued: bool | None = None,
    ) -> SavedRun:
        try:
            with tracer.start_as_current_span(
                "run.submit", record_exception=False
            ) as span:
                saved = await Experiments(db, project_id).start(
                    experiment_id,
                    body,
                    idempotency_key,
                    routes[body.model],
                    options,
                    queued,
                )
                span.set_attribute("run_id", str(saved.id))
            if saved.manifest.get("execution") == "queued":
                response.status_code = 202
                response.headers["Location"] = (
                    f"/api/v1/jobs/{saved.id}?project_id={project_id}"
                )
            return saved
        except ValueError as exc:
            raise HTTPException(422) from exc

    @router.get("/experiments/{experiment_id}/runs")
    async def runs(
        experiment_id: UUID,
        project_id: ReadProject,
        db: DB,
        cursor: UUID | None = None,
        limit: Limit = 25,
    ) -> Page[SavedRun]:
        catalog = Catalog(db, project_id)
        await catalog.get(Experiment, experiment_id)
        return await catalog.page(Run, SavedRun, cursor, limit, experiment_id)

    @router.get("/runs/{run_id}")
    async def inspect(run_id: UUID, project_id: ReadProject, db: DB) -> SavedRun:
        return SavedRun.model_validate(await Catalog(db, project_id).get(Run, run_id))

    @router.get("/runs/{run_id}/results")
    async def results(
        run_id: UUID,
        project_id: ReadProject,
        db: DB,
        cursor: str | None = None,
        limit: Limit = 25,
    ) -> Page[Observation]:
        rows = await Experiments(db, project_id).results(run_id)
        if cursor:
            rows = [row for row in rows if row.case_id > cursor]
        return Page(
            items=rows[:limit],
            next_cursor=rows[limit - 1].case_id if len(rows) > limit else None,
        )

    @router.get(
        "/compare",
        response_model=Comparison,
        responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
    )
    async def comparison(
        baseline: UUID,
        candidate: UUID,
        project_id: ReadProject,
        db: DB,
        format: Literal["json", "csv"] = "json",
    ) -> Comparison | Response:
        report = await Experiments(db, project_id).comparison(baseline, candidate)
        if format == "csv":
            return Response(
                report.changes_csv(),
                media_type="text/csv",
                headers={"Content-Disposition": "attachment; filename=changes.csv"},
            )
        return report

    @router.post("/release-checks", status_code=201)
    async def check(body: Check, project_id: WriteProject, db: DB) -> Report:
        pair = await Experiments(db, project_id).comparison(
            body.baseline, body.candidate
        )
        report = decide(pair, body.quality_gates)
        db.add(
            ReleaseCheck(
                id=report.id,
                created_at=report.created_at,
                project_id=project_id,
                baseline=body.baseline,
                candidate=body.candidate,
                version_id=report.version_id,
                report=report.model_dump(mode="json"),
            )
        )
        await db.flush()
        return report

    @router.get("/release-checks/{check_id}")
    async def release(check_id: UUID, project_id: ReadProject, db: DB) -> Report:
        saved = await Catalog(db, project_id).get(ReleaseCheck, check_id)
        return Report.model_validate(saved.report)

    @router.get("/release-checks")
    async def releases(
        project_id: ReadProject, db: DB, cursor: UUID | None = None, limit: Limit = 25
    ) -> Page[Report]:
        query = select(ReleaseCheck).where(ReleaseCheck.project_id == project_id)
        if cursor:
            query = query.where(ReleaseCheck.id > cursor)
        rows = list(await db.scalars(query.order_by(ReleaseCheck.id).limit(limit + 1)))
        return Page(
            items=[Report.model_validate(r.report) for r in rows[:limit]],
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
        )

    return router
