import re
from collections import Counter
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from aegis_core.db import (
    Dataset,
    Experiment,
    FrozenCase,
    PromptVersion,
    Regression,
    Run,
    Scoped,
    Snapshot,
)
from aegis_core.projects import Missing
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .imports import CaseID, ImportBody, Record, Split, Tag, digest, parse
from .reports import Conflict


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Prompt(Body):
    template: str = Field(min_length=1, max_length=500, default="Check order {case_id}")

    @model_validator(mode="after")
    def check(self) -> Self:
        rest = self.template.replace("{case_id}", "").replace("{input}", "")
        if self.template.count("{case_id}") != 1 or re.search(
            r"[{}@\x00-\x1f]|prj_|own_|S-[0-9]{3}", rest
        ):
            raise ValueError("Use one case_id and optional input placeholder")
        return self


class Selection(Body):
    split: Split | None = None
    tags: list[Tag] = Field(default_factory=list, max_length=16)
    case_ids: list[CaseID] = Field(default_factory=list, max_length=100)

    def matches(self, item: Record) -> bool:
        return (
            (self.split is None or item.split == self.split)
            and set(self.tags) <= set(item.tags)
            and (not self.case_ids or item.case_id in self.case_ids)
        )


class Start(Body):
    version_id: UUID
    prompt_id: UUID
    model: Literal["fixture-v1", "fixture-candidate-v1"]
    filters: Selection = Field(default_factory=Selection)
    withhold: list[CaseID] = Field(default_factory=list, max_length=100)


class Named(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str


class Version(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime
    dataset_id: UUID
    version: int
    digest: str
    size: int
    counts: dict[str, int]


class Revision(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    experiment_id: UUID
    version: int
    digest: str
    template: str


class Page[T](BaseModel):
    items: list[T]
    next_cursor: UUID | str | None = None


def paginate[T](items: list[T], cursor: UUID | None, limit: int) -> Page[T]:
    return Page(items=items[:limit], next_cursor=cursor if len(items) > limit else None)


class Catalog:
    def __init__(self, db: AsyncSession, project_id: UUID):
        self.db = db
        self.project_id = project_id

    async def get[T: Scoped](
        self, model: type[T], item_id: UUID, lock: bool = False
    ) -> T:
        query = select(model).where(
            model.project_id == self.project_id, model.id == item_id
        )
        obj = await self.db.scalar(query.with_for_update() if lock else query)
        if obj is None:
            raise Missing
        return obj

    async def create(self, model: type[Dataset] | type[Experiment], name: str) -> Named:
        obj = model(project_id=self.project_id, name=name)
        self.db.add(obj)
        await self.db.flush()
        return Named.model_validate(obj)

    async def page[T: Scoped, V: BaseModel](
        self,
        model: type[T],
        view: type[V],
        cursor: UUID | None,
        limit: int,
        parent: UUID | None = None,
    ) -> Page[V]:
        query = select(model).where(model.project_id == self.project_id)
        if model is Snapshot:
            query = query.where(Snapshot.dataset_id == parent)
        if model is Run:
            query = query.where(Run.experiment_id == parent)
        if model is PromptVersion:
            query = query.where(PromptVersion.experiment_id == parent)
        if cursor:
            query = query.where(model.id > cursor)
        rows = list(await self.db.scalars(query.order_by(model.id).limit(limit + 1)))
        return paginate(
            [view.model_validate(r) for r in rows],
            rows[limit - 1].id if len(rows) > limit else None,
            limit,
        )

    async def publish(
        self, dataset_id: UUID, body: ImportBody, *, reviewed: bool = False
    ) -> Version:
        await self.get(Dataset, dataset_id, True)
        if not reviewed and await self.db.scalar(
            select(Regression.id)
            .join(Snapshot, Snapshot.id == Regression.published_id)
            .where(
                Regression.project_id == self.project_id,
                Snapshot.dataset_id == dataset_id,
            )
            .limit(1)
        ):
            raise Conflict
        rows = parse(body)
        last = await self.db.scalar(
            select(func.max(Snapshot.version)).where(
                Snapshot.dataset_id == dataset_id,
                Snapshot.project_id == self.project_id,
            )
        )
        payloads = [row.model_dump(mode="json") for row in rows]
        snapshot = Snapshot(
            project_id=self.project_id,
            dataset_id=dataset_id,
            version=(last or 0) + 1,
            digest=digest(payloads),
            size=len(rows),
            counts=dict(Counter(row.expected.decision for row in rows)),
        )
        self.db.add(snapshot)
        await self.db.flush()
        self.db.add_all(
            [
                FrozenCase(
                    project_id=self.project_id,
                    version_id=snapshot.id,
                    case_id=row.case_id,
                    payload=payload,
                )
                for row, payload in zip(rows, payloads, strict=True)
            ]
        )
        await self.db.flush()
        return Version.model_validate(snapshot)

    async def prompt(self, experiment_id: UUID, body: Prompt) -> Revision:
        await self.get(Experiment, experiment_id, True)
        last = await self.db.scalar(
            select(func.max(PromptVersion.version)).where(
                PromptVersion.experiment_id == experiment_id,
                PromptVersion.project_id == self.project_id,
            )
        )
        obj = PromptVersion(
            project_id=self.project_id,
            experiment_id=experiment_id,
            version=(last or 0) + 1,
            template=body.template,
            digest=digest(body.template),
        )
        self.db.add(obj)
        await self.db.flush()
        return Revision.model_validate(obj)

    async def records(self, snapshot: Snapshot, filters: Selection) -> list[Record]:
        rows = list(
            await self.db.scalars(
                select(FrozenCase)
                .where(
                    FrozenCase.project_id == self.project_id,
                    FrozenCase.version_id == snapshot.id,
                )
                .order_by(FrozenCase.case_id)
            )
        )
        if digest([r.payload for r in rows]) != snapshot.digest:
            raise ValueError("Snapshot mismatch")
        return [
            record
            for r in rows
            if filters.matches(record := Record.model_validate(r.payload))
        ]
