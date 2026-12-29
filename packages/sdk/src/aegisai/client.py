"""Synchronous, project-bound client. No database or backend dependencies."""

import math
import os
from types import TracebackType
from typing import Literal, Self, TypeVar
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError

from .contracts import (
    Check,
    Comparison,
    Evaluation,
    Generated,
    Resource,
    Response,
    SavedReport,
)

T = TypeVar("T", bound=Response)


class AegisError(Exception):
    def __init__(
        self,
        code: str,
        request_id: str | None = None,
        status: int | None = None,
        trace_id: str | None = None,
    ):
        self.code = code
        self.request_id = request_id
        self.status = status
        self.trace_id = trace_id
        super().__init__(f"{code} (HTTP {status}, request {request_id})")


class Aegis:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        project_id: str | UUID | None = None,
        *,
        read_key: str | None = None,
        timeout: float = 30,
        transport: httpx.BaseTransport | None = None,
    ):
        self.project_id = UUID(str(project_id or os.environ["AEGIS_PROJECT_ID"]))
        if not api_key or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Invalid credential or timeout")
        try:
            url = httpx.URL(base_url)
        except httpx.InvalidURL:
            raise AegisError("invalid_url") from None
        if (
            url.scheme not in ("http", "https")
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise AegisError("invalid_url")
        self._write = api_key
        self._read = read_key or api_key
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1/",
            timeout=timeout,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _call(
        self,
        schema: type[T],
        path: str,
        *,
        body: dict[str, object] | None = None,
        params: dict[str, str] | None = None,
        key: str | None = None,
    ) -> T:
        headers = {
            "Authorization": "Bearer " + (self._read if body is None else self._write)
        }
        if key:
            headers["Idempotency-Key"] = key
        try:
            res = self._http.request(
                "GET" if body is None else "POST",
                path,
                params={"project_id": str(self.project_id), **(params or {})},
                headers=headers,
                json=body,
            )
        except httpx.TimeoutException:
            raise AegisError("timeout") from None
        except httpx.HTTPError:
            raise AegisError("transport_error") from None
        rid = res.headers.get("X-Request-ID")
        try:
            data = res.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise AegisError("invalid_response", rid, res.status_code)
        rid = rid or data.get("request_id")
        if not res.is_success:
            raise AegisError(
                data.get("code", "request_failed"),
                rid,
                res.status_code,
                data.get("trace_id"),
            )
        try:
            return schema.model_validate({**data, "request_id": rid})
        except ValidationError:
            raise AegisError("invalid_response", rid, res.status_code) from None

    def generate(self, model: str, prompt: str) -> Generated:
        return self._call(
            Generated, "generate", body={"model": model, "prompt": prompt}
        )

    def evaluate(
        self,
        content: str,
        *,
        format: Literal["jsonl", "csv"] = "jsonl",
        candidate: str = "fixture-candidate-v1",
        withhold: tuple[str, ...] = (),
    ) -> Evaluation:
        dataset = self._call(Resource, "datasets", body={"name": "SDK refunds"})
        snapshot = self._call(
            Resource,
            f"datasets/{dataset.id}/versions",
            body={"format": format, "content": content},
        )
        experiment = self._call(
            Resource,
            "experiments",
            body={"name": f"SDK release {str(snapshot.id)[:8]}"},
        )
        root = f"experiments/{experiment.id}"
        prompt = self._call(Resource, root + "/prompts", body={})

        def run(model: str, excluded: tuple[str, ...]) -> Resource:
            return self._call(
                Resource,
                root + "/runs",
                params={"queued": "false"},
                key=str(uuid4()),
                body={
                    "model": model,
                    "version_id": str(snapshot.id),
                    "prompt_id": str(prompt.id),
                    "withhold": excluded,
                },
            )

        left = run("fixture-v1", ())
        right = run(candidate, withhold)
        return Evaluation(
            baseline=left.id, candidate=right.id, request_id=right.request_id
        )

    def compare(self, baseline: UUID, candidate: UUID) -> Comparison:
        return self._call(
            Comparison,
            "compare",
            params={"baseline": str(baseline), "candidate": str(candidate)},
        )

    def check(self, config: Check) -> SavedReport:
        return self._call(
            SavedReport,
            "release-checks",
            body=config.model_dump(mode="json", exclude_none=True),
        )

    def report(self, check_id: UUID) -> SavedReport:
        return self._call(SavedReport, f"release-checks/{check_id}")
