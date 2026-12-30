from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    postgres_password: SecretStr
    postgres_db: str = "aegis"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=55432, ge=1, le=65535)
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:56379")

    def engine(self) -> AsyncEngine:
        url = URL.create(
            "postgresql+asyncpg",
            username="aegis",
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
        return create_async_engine(
            url, hide_parameters=True, pool_pre_ping=True, connect_args={"timeout": 3}
        )


class Base(DeclarativeBase):
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Owner(Base):
    __tablename__ = "owners"
    verifier: Mapped[str] = mapped_column(String(64), unique=True)


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("role IN ('admin','editor','viewer')", name="ck_account_role"),
    )
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"), index=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(12))
    disabled: Mapped[bool] = mapped_column(default=False)


class LoginSession(Base):
    __tablename__ = "login_sessions"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    verifier: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    idle_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Project(Base):
    __tablename__ = "projects"
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectKey(Base):
    __tablename__ = "project_keys"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    scope: Mapped[str] = mapped_column(String(16))
    prefix: Mapped[str] = mapped_column(String(12))
    verifier: Mapped[str] = mapped_column(String(64), unique=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Scoped(Base):
    __abstract__ = True
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))


class Dataset(Scoped):
    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("project_id", "id"),)
    name: Mapped[str]


class Snapshot(Scoped):
    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("dataset_id", "version"),
        ForeignKeyConstraint(
            ["project_id", "dataset_id"], ["datasets.project_id", "datasets.id"]
        ),
    )
    dataset_id: Mapped[UUID]
    version: Mapped[int]
    digest: Mapped[str]
    size: Mapped[int]
    counts: Mapped[dict[str, int]] = mapped_column(JSON)


class FrozenCase(Scoped):
    __tablename__ = "test_cases"
    __table_args__ = (
        UniqueConstraint("version_id", "case_id"),
        ForeignKeyConstraint(
            ["project_id", "version_id"],
            ["dataset_versions.project_id", "dataset_versions.id"],
        ),
    )
    version_id: Mapped[UUID]
    case_id: Mapped[str]
    payload: Mapped[dict[str, object]] = mapped_column(JSON)


class Experiment(Scoped):
    __tablename__ = "experiments"
    __table_args__ = (UniqueConstraint("project_id", "id"),)
    name: Mapped[str]


class PromptVersion(Scoped):
    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("experiment_id", "version"),
        UniqueConstraint("experiment_id", "id"),
        ForeignKeyConstraint(
            ["project_id", "experiment_id"],
            ["experiments.project_id", "experiments.id"],
        ),
    )
    experiment_id: Mapped[UUID]
    version: Mapped[int]
    template: Mapped[str]
    digest: Mapped[str]


class Run(Scoped):
    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("project_id", "id", "version_id"),
        UniqueConstraint("project_id", "key_digest"),
        ForeignKeyConstraint(
            ["project_id", "version_id"],
            ["dataset_versions.project_id", "dataset_versions.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "experiment_id"],
            ["experiments.project_id", "experiments.id"],
        ),
        ForeignKeyConstraint(
            ["experiment_id", "prompt_id"],
            ["prompt_versions.experiment_id", "prompt_versions.id"],
        ),
    )
    experiment_id: Mapped[UUID]
    version_id: Mapped[UUID]
    prompt_id: Mapped[UUID]
    key_digest: Mapped[str]
    request_digest: Mapped[str]
    manifest: Mapped[dict[str, object]] = mapped_column(JSON)
    summary: Mapped[dict[str, object]] = mapped_column(JSON)
    status: Mapped[str]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Scoped):
    """A queued run and its job share the same UUID."""

    __tablename__ = "jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "id", "version_id"],
            ["runs.project_id", "runs.id", "runs.version_id"],
            name="fk_job_run",
        ),
        Index("ix_jobs_reconcile", "state", "lease_until"),
        CheckConstraint(
            "state IN ('pending','queued','running','completed','failed','cancelled')",
            name="ck_job_state",
        ),
        CheckConstraint(
            "processed >= 0 AND processed <= total AND total > 0 AND attempts BETWEEN 0 AND 3",
            name="ck_job_progress",
        ),
    )
    version_id: Mapped[UUID]
    state: Mapped[str]
    total: Mapped[int]
    processed: Mapped[int] = mapped_column(default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token: Mapped[UUID | None]
    error_code: Mapped[str | None]
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(default=0)


class Policy(Scoped):
    __tablename__ = "policies"
    __table_args__ = (UniqueConstraint("project_id", "version"),)
    version: Mapped[int]
    config: Mapped[dict[str, object]] = mapped_column(JSON)


class Trace(Base):
    __tablename__ = "traces"
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint(
            "run_id", "case_id", "repetition", name="uq_run_case_repetition"
        ),
        ForeignKeyConstraint(
            ["project_id", "run_id", "version_id"],
            ["runs.project_id", "runs.id", "runs.version_id"],
            name="fk_trace_run",
        ),
        ForeignKeyConstraint(
            ["version_id", "case_id"],
            ["test_cases.version_id", "test_cases.case_id"],
            name="fk_trace_case",
        ),
        CheckConstraint(
            "(run_id IS NULL AND version_id IS NULL AND repetition IS NULL) OR (run_id IS NOT NULL AND version_id IS NOT NULL AND case_id IS NOT NULL AND repetition IS NOT NULL AND repetition > 0)",
            name="ck_trace_run_membership",
        ),
        ForeignKeyConstraint(
            ["project_id", "policy_version"],
            ["policies.project_id", "policies.version"],
            name="fk_trace_policy",
        ),
        Index("ix_trace_project_time", "project_id", "created_at", "id"),
    )
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    policy_version: Mapped[int | None]
    policy_decision: Mapped[str | None]
    policy_events: Mapped[list[dict[str, object]] | None] = mapped_column(JSON)
    kind: Mapped[str] = mapped_column(server_default="generation")
    case_id: Mapped[str | None]
    run_id: Mapped[UUID | None]
    version_id: Mapped[UUID | None]
    repetition: Mapped[int | None]
    request_id: Mapped[UUID] = mapped_column(unique=True)
    model: Mapped[str]
    provider: Mapped[str]
    status: Mapped[str]
    error_code: Mapped[str | None]
    duration_ms: Mapped[int]
    prompt: Mapped[str]
    content: Mapped[str | None]
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    input_usd_per_million: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    output_usd_per_million: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(32, 14))


class Span(Base):
    __tablename__ = "spans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "trace_id"], ["traces.project_id", "traces.id"]
        ),
        UniqueConstraint("trace_id", "attempt"),
        UniqueConstraint("trace_id", "id"),
        ForeignKeyConstraint(
            ["trace_id", "parent_id"],
            ["spans.trace_id", "spans.id"],
            name="fk_span_parent",
        ),
    )
    project_id: Mapped[UUID]
    trace_id: Mapped[UUID]
    parent_id: Mapped[UUID | None]
    attempt: Mapped[int]
    error_code: Mapped[str | None]
    duration_ms: Mapped[int]


class EvaluationRow(Base):
    __tablename__ = "evaluation_results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "trace_id"], ["traces.project_id", "traces.id"]
        ),
        UniqueConstraint("trace_id", "metric", "evaluator_version", "config_id"),
        UniqueConstraint("project_id", "batch_id", "case_id"),
    )
    project_id: Mapped[UUID]
    trace_id: Mapped[UUID]
    batch_id: Mapped[UUID]
    case_id: Mapped[str]
    metric: Mapped[str]
    evaluator_version: Mapped[int]
    config_id: Mapped[str]
    score: Mapped[float | None]
    threshold: Mapped[float]
    verdict: Mapped[str]
    duration_ms: Mapped[int]
    error_code: Mapped[str | None]
    details: Mapped[dict[str, object]] = mapped_column(JSON)


class Review(Scoped):
    __tablename__ = "reviews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "trace_id"], ["traces.project_id", "traces.id"]
        ),
        UniqueConstraint("project_id", "trace_id", "reviewer"),
    )
    trace_id: Mapped[UUID]
    reviewer: Mapped[str]
    label: Mapped[str]
    rationale: Mapped[str]


class ReleaseCheck(Scoped):
    __tablename__ = "release_checks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "baseline", "version_id"],
            ["runs.project_id", "runs.id", "runs.version_id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "candidate", "version_id"],
            ["runs.project_id", "runs.id", "runs.version_id"],
        ),
    )
    baseline: Mapped[UUID]
    candidate: Mapped[UUID]
    version_id: Mapped[UUID]
    report: Mapped[dict[str, object]] = mapped_column(JSON)


class Regression(Scoped):
    __tablename__ = "regressions"
    __table_args__ = (
        UniqueConstraint("project_id", "case_id"),
        ForeignKeyConstraint(
            ["project_id", "trace_id"], ["traces.project_id", "traces.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "published_id"],
            ["dataset_versions.project_id", "dataset_versions.id"],
        ),
        CheckConstraint(
            "status IN ('pending','approved','rejected') AND (status = 'approved') = (published_id IS NOT NULL) AND (status = 'pending') = (reviewed_at IS NULL)",
            name="ck_regression_review",
        ),
    )
    trace_id: Mapped[UUID]
    case_id: Mapped[str]
    record: Mapped[dict[str, object]] = mapped_column(JSON)
    status: Mapped[str]
    published_id: Mapped[UUID | None]
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
