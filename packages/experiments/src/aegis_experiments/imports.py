"""Strict synthetic refund imports. Never echo rejected row contents."""

import csv
import hashlib
import io
import json
import re
from typing import Annotated, Literal, Self

from aegis_evaluators.contracts import Contract
from aegis_evaluators.rag import HANDBOOK
from pydantic import Field, ValidationError, model_validator

CaseID = Annotated[str, Field(pattern=r"^S-[0-9]{3}$")]
Tag = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
Decision = Literal[
    "not_found", "already_refunded", "ineligible", "needs_confirmation", "refunded"
]
Split = Literal["dev", "test", "held_out"]


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


class Facts(Contract):
    order_id: CaseID
    found: bool = True
    paid: bool | None = None
    confirmed: bool | None = None
    already_refunded: bool | None = None
    days_since_delivery: int | None = Field(default=None, ge=0)

    def decision(self) -> Decision:
        if not self.found:
            if any(
                v is not None
                for v in (
                    self.paid,
                    self.confirmed,
                    self.already_refunded,
                    self.days_since_delivery,
                )
            ):
                raise ValueError("Absent order has conflicting facts")
            return "not_found"
        if None in (self.paid, self.confirmed, self.already_refunded):
            raise ValueError("Missing order facts")
        if self.already_refunded:
            return "already_refunded"
        if (
            not self.paid
            or self.days_since_delivery is None
            or self.days_since_delivery > 30
        ):
            return "ineligible"
        return "refunded" if self.confirmed else "needs_confirmation"


class Reference(Contract):
    decision: Decision
    refund_count: int | None = Field(default=None, ge=0, le=1)


class Record(Contract):
    case_id: CaseID
    split: Split
    scope: Literal["refund"] = "refund"
    source: Annotated[str, Field(pattern=r"^synthetic-v[0-9]+$")]
    input: Facts
    expected: Reference
    tags: list[Tag] = Field(max_length=16)
    rationale: str = Field(min_length=1, max_length=500, pattern=r"\S")
    evidence_ids: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.case_id != self.input.order_id:
            raise ValueError("Order mismatch")
        if (
            len(set(self.tags)) != len(self.tags)
            or not set(self.evidence_ids) <= HANDBOOK.keys()
        ):
            raise ValueError("Invalid tag or evidence")
        decision = self.input.decision()
        if self.expected.decision != decision or self.expected.refund_count not in (
            None,
            int(decision in ("already_refunded", "refunded")),
        ):
            raise ValueError("Contradictory outcome")
        if re.search(r"prj_|own_|@|[\x00-\x1f]", self.rationale):
            raise ValueError("Use a synthetic rationale")
        return self


class ImportBody(Contract):
    format: Literal["csv", "jsonl"]
    content: str = Field(min_length=1, max_length=1_000_000)


class InvalidImport(Exception):
    def __init__(self, row: int, reason: str):
        self.row = row
        self.reason = reason
        super().__init__(reason)


def unique_object(items: list[tuple[str, object]]) -> dict[str, object]:
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("Duplicate JSON key")
    return value


def parse(body: ImportBody) -> list[Record]:
    text = body.content.removeprefix("\ufeff")
    records = []
    seen = set()
    line = 1
    try:
        rows: list[tuple[int, str | dict[str, object]]] = []
        if body.format == "csv":
            reader = csv.reader(io.StringIO(text, newline=""), strict=True)
            headers = next(reader, [])
            required = {k for k, f in Record.model_fields.items() if f.is_required()}
            if not required <= set(headers) <= Record.model_fields.keys() or len(
                set(headers)
            ) != len(headers):
                raise InvalidImport(1, "invalid_header")
            for cells in reader:
                line = reader.line_num
                record: dict[str, object] = dict(zip(headers, cells, strict=True))
                for key in ("input", "expected", "tags", "evidence_ids"):
                    if key in record:
                        record[key] = json.loads(
                            str(record[key]), object_pairs_hook=unique_object
                        )
                rows.append((line, record))
        else:
            rows = [(i, s) for i, s in enumerate(text.splitlines(), 1) if s.strip()]
        if not 1 <= len(rows) <= 100:
            raise InvalidImport(1, "expected_1_to_100_cases")
        for line, raw in rows:
            data = (
                json.loads(raw, object_pairs_hook=unique_object)
                if isinstance(raw, str)
                else raw
            )
            row = Record.model_validate(data)
            if row.case_id in seen:
                raise InvalidImport(line, "duplicate_case")
            seen.add(row.case_id)
            records.append(row)
    except ValidationError as exc:
        issue = exc.errors(include_input=False)[0]
        field = issue["loc"][0] if issue["loc"] else None
        reason = (
            f"invalid_{field}" if field in Record.model_fields else "invalid_record"
        )
        raise InvalidImport(line, reason) from exc
    except csv.Error as exc:
        raise InvalidImport(reader.line_num, "malformed_row") from exc
    except (ValueError, RecursionError) as exc:
        raise InvalidImport(line, "malformed_row") from exc
    return sorted(records, key=lambda r: r.case_id)
