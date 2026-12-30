import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID, uuid4

import httpx
from aegis_agents.service import Report as SimulationReport
from aegis_agents.service import Simulation, simulate
from aegis_core.db import Settings
from aegis_core.projects import (
    Missing,
    Scope,
    Unauthorized,
)
from aegis_evaluators.contracts import Batch, EvaluationReport
from aegis_evaluators.engine import EvaluationRunner
from aegis_evaluators.graders import standard_registry
from aegis_evaluators.rag import Handbook
from aegis_evaluators.storage import save_report
from aegis_experiments.imports import InvalidImport, digest
from aegis_experiments.reports import Conflict
from aegis_gateway.providers import Options, Route, routes
from aegis_gateway.service import permitted
from aegis_guardrails.config import Action
from aegis_guardrails.config import Name as RuleName
from aegis_guardrails.engine import protect
from aegis_tracing.store import Meter, Store, Timeline, Totals
from aegis_tracing.store import Page as TracePage
from fastapi import FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.exceptions import HTTPException

from .analysis import router as analysis_router
from .auth import router as auth_router
from .dashboard import router as dashboard_router
from .dependencies import DB, Name, Owned, ReadProject, WriteProject, require_key
from .experiments import experiment_router
from .metrics import render
from .policies import active
from .policies import router as policy_router

__all__ = ["create_app", "require_key"]


class ProjectView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str


class Page(BaseModel):
    items: list[ProjectView]
    next_cursor: UUID | None


class KeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Scope


class IssuedKey(KeyRequest):
    id: UUID
    prefix: str
    token: str


class Error(BaseModel):
    code: str
    message: str
    request_id: str


class Failure(Error):
    trace_id: UUID


class Generation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=16000, pattern=r"\S")
    guardrails: list[RuleName] = Field(default_factory=list, max_length=7)
    evaluations: list[str] = Field(default_factory=list, max_length=0)


class Generated(BaseModel):
    trace_id: UUID
    decision: Action
    content: str | None
    usage: Meter


def error(request: Request, status: int) -> JSONResponse:
    code, message = {
        401: ("unauthorized", "Invalid or expired credentials."),
        403: ("forbidden", "Insufficient permissions."),
        404: ("not_found", "Resource unavailable."),
        405: ("method_not_allowed", "Method unavailable."),
        409: ("conflict", "Incompatible version, runs or idempotency key."),
        429: ("rate_limited", "Request limit reached. Try again later."),
        422: ("invalid_input", "Invalid request."),
        503: ("unavailable", "Dependency unavailable."),
    }.get(status, ("request_failed", "Request failed."))
    return JSONResponse(
        Error(
            code=code, message=message, request_id=request.state.request_id
        ).model_dump(),
        status_code=status,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
    )


path = "/api/v1/projects"


def create_app(
    settings: Settings | None = None,
    *,
    gateway: Options | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    # Reuse Uvicorn handlers when hosted. Never include request bodies in spans.
    spans = logging.getLogger("aegis.spans")
    if logging.getLogger("uvicorn").handlers and not spans.handlers:
        spans.handlers = logging.getLogger("uvicorn").handlers
        spans.propagate = False
    options = gateway or Options()
    client = httpx.AsyncClient(
        transport=transport, timeout=options.timeout, trust_env=False
    )
    registry = routes(options, client)
    registry["handbook-v1"] = Route(Handbook())
    settings = settings or Settings()
    engine = settings.engine()
    cache = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=1,
        socket_timeout=1,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await client.aclose()
            await cache.aclose()
            await engine.dispose()

    app = FastAPI(
        title="AegisAI",
        version="0.15.0",
        lifespan=lifespan,
        responses={s: {"model": Error} for s in (401, 404, 422, 503)},
    )
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.state.login_cache = cache
    app.state.login_slots = asyncio.Semaphore(2)
    app.include_router(auth_router)

    @app.middleware("http")
    async def envelope(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = str(uuid4())
        try:
            response = await call_next(request)
        except Unauthorized:
            response = error(request, 401)
        except Conflict:
            response = error(request, 409)
        except Missing:
            response = error(request, 404)
        except (SQLAlchemyError, RedisError, OSError, TimeoutError):
            response = error(request, 503)
        except Exception:  # noqa: BLE001 - never expose exception details to clients
            response = error(request, 500)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        logging.getLogger("uvicorn.error").info(
            json.dumps(
                {
                    "request_id": request.state.request_id,
                    "route": getattr(request.scope.get("route"), "path", "unknown"),
                    "status": response.status_code,
                }
            )
        )
        return response

    @app.exception_handler(InvalidImport)
    async def import_error(request: Request, exc: InvalidImport) -> JSONResponse:
        return JSONResponse(
            {
                "code": "invalid_import",
                "message": "Dataset row rejected.",
                "request_id": request.state.request_id,
                "row": exc.row,
                "reason": exc.reason,
            },
            status_code=422,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error(request, 422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error(request, exc.status_code)

    @app.get("/metrics", response_class=Response)
    async def metrics(db: DB) -> Response:
        return Response(await render(db), media_type="text/plain; version=0.0.4")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        try:
            async with asyncio.timeout(3):
                async with engine.connect() as conn:
                    await conn.execute(
                        text(
                            "SELECT projects.id FROM projects, traces, spans, evaluation_results, runs, policies, jobs, outbox, reviews, accounts, login_sessions LIMIT 0"
                        )
                    )
                await cache.ping()
        except Exception as failure:
            raise HTTPException(503) from failure
        return {"status": "ready"}

    @app.post(path, status_code=201)
    async def create(body: Name, projects: Owned) -> ProjectView:
        return ProjectView.model_validate(await projects.create(body.name))

    @app.get(path)
    async def listing(
        projects: Owned,
        cursor: UUID | None = None,
        limit: int = Query(25, ge=1, le=100),
    ) -> Page:
        rows, next_cursor = await projects.page(cursor, limit)
        return Page(
            items=[ProjectView.model_validate(p) for p in rows], next_cursor=next_cursor
        )

    @app.get(path + "/{project_id}")
    async def read(project_id: UUID, projects: Owned) -> ProjectView:
        return ProjectView.model_validate(await projects.get(project_id))

    @app.patch(path + "/{project_id}")
    async def rename(project_id: UUID, body: Name, projects: Owned) -> ProjectView:
        return ProjectView.model_validate(await projects.rename(project_id, body.name))

    @app.delete(path + "/{project_id}", status_code=204)
    async def archive(project_id: UUID, projects: Owned) -> None:
        await projects.archive(project_id)

    @app.post(path + "/{project_id}/keys", status_code=201)
    async def issue(project_id: UUID, body: KeyRequest, projects: Owned) -> IssuedKey:
        key, token = await projects.issue(project_id, body.scope)
        return IssuedKey(scope=body.scope, id=key.id, prefix=key.prefix, token=token)

    @app.delete(path + "/{project_id}/keys/{key_id}", status_code=204)
    async def revoke(project_id: UUID, key_id: UUID, projects: Owned) -> None:
        await projects.revoke(project_id, key_id)

    @app.get("/api/v1/models")
    async def models(project_id: ReadProject) -> dict[str, list[str]]:
        return {"models": sorted(registry)}

    @app.post(
        "/api/v1/generate",
        response_model=Generated,
        responses={
            429: {"model": Error},
            502: {"model": Failure},
            504: {"model": Failure},
        },
    )
    async def generate(
        request: Request, body: Generation, project_id: WriteProject, db: DB
    ) -> Generated | JSONResponse:
        route = registry.get(body.model)
        if route is None:
            raise HTTPException(422)
        if not await permitted(cache, project_id, options.rpm):
            raise HTTPException(429)
        async with app.state.sessions() as lookup:
            policy = await active(lookup, project_id)
        result = await protect(route, body.prompt, options, policy, body.guardrails)
        provider_failed = bool(
            result.usage.attempts and result.usage.attempts[-1].error_code
        )
        trace = await Store(db, project_id).save(
            UUID(request.state.request_id),
            body.model,
            route,
            result.usage,
            policy_version=policy.version if policy else None,
            decision=None if provider_failed else result.decision,
            events=[event.model_dump(mode="json") for event in result.events],
            error=result.error,
        )
        if provider_failed:
            timeout = trace.error_code == "timeout"
            failure = Failure(
                code="provider_timeout" if timeout else "provider_failure",
                message="Provider did not complete generation.",
                request_id=request.state.request_id,
                trace_id=trace.id,
            )
            # Return normally so the transaction commits the failure and its spans.
            return JSONResponse(
                failure.model_dump(mode="json"), status_code=504 if timeout else 502
            )
        return Generated(
            trace_id=trace.id,
            decision=result.decision,
            content=result.content,
            usage=Meter.model_validate(trace),
        )

    @app.get("/api/v1/traces")
    async def traces(
        project_id: ReadProject,
        db: DB,
        cursor: UUID | None = None,
        limit: int = Query(25, ge=1, le=100),
        status: str | None = None,
        model: str | None = None,
    ) -> TracePage:
        return await Store(db, project_id).page(cursor, limit, status, model)

    @app.get("/api/v1/traces/{trace_id}")
    async def detail(project_id: ReadProject, trace_id: UUID, db: DB) -> Timeline:
        return await Store(db, project_id).timeline(trace_id)

    @app.get("/api/v1/usage")
    async def usage(project_id: ReadProject, db: DB) -> Totals:
        return await Store(db, project_id).totals()

    evaluator = EvaluationRunner(
        standard_registry(judge_route=registry.get("ollama-local"))
    )

    @app.post(
        "/api/v1/evaluations",
        response_model=EvaluationReport,
        responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
    )
    async def evaluate(
        request: Request,
        body: Batch,
        project_id: WriteProject,
        db: DB,
        format: Literal["json", "csv"] = "json",
    ) -> EvaluationReport | Response:
        try:
            report = await evaluator.run(body, UUID(request.state.request_id))
        except ValueError as exc:
            raise HTTPException(422) from exc
        if body.config.metric == "judge":
            fingerprints = {
                c.case_id: digest([str(project_id), c.model_dump(mode="json")])
                for c in body.cases
            }
            for result in report.results:
                result.audit["case_digest"] = fingerprints[result.case_id]
        await save_report(db, project_id, report)
        if format == "csv":
            return Response(
                report.to_csv(),
                media_type="text/csv",
                headers={"Content-Disposition": "attachment; filename=evaluations.csv"},
            )
        return report

    @app.post("/api/v1/simulations")
    async def simulations(
        body: Simulation, project_id: WriteProject, db: DB
    ) -> SimulationReport:
        try:
            result = await simulate(body)
        except ValueError as exc:
            raise HTTPException(422) from exc
        for batch in result.attempts:
            await save_report(db, project_id, batch)
        return result

    app.include_router(analysis_router)
    app.include_router(dashboard_router)
    app.include_router(policy_router)
    app.include_router(experiment_router(registry, options))
    return app
