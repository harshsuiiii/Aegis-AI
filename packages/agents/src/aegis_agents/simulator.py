"""One disposable order, ticket and ledger. No payment or network adapter."""

from datetime import date
from importlib.resources import files
from threading import Lock
from time import perf_counter_ns
from typing import Literal, Self

from aegis_evaluators.contracts import Contract
from aegis_experiments.imports import CaseID, Decision, Facts
from pydantic import Field, model_validator

CLOCK = date(2026, 1, 31)
Tool = Literal[
    "get_order",
    "check_refund_eligibility",
    "calculate_refund",
    "request_confirmation",
    "process_simulated_refund",
    "update_ticket",
    "escalate_to_human",
]
Answer = Decision | Literal["review"]
Ticket = Answer | Literal["open"]


class Entry(Contract):
    order_id: CaseID
    amount_paise: int = Field(gt=0)


class Snapshot(Contract):
    ledger: list[Entry] = Field(default_factory=list)
    ticket: Ticket = "open"


class Scenario(Contract):
    facts: Facts
    paid_paise: int = Field(ge=0)
    ambiguous: bool = False
    answer: Answer
    expected: Snapshot

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if not self.ambiguous:
            self.facts.decision()
        if bool(self.paid_paise) != bool(
            self.facts.paid or self.facts.already_refunded
        ):
            raise ValueError("Inconsistent payment")
        return self


def scenarios() -> dict[str, Scenario]:
    data = files("aegis_agents").joinpath("refunds-v1.jsonl").read_text(encoding="utf8")
    cases = {}
    for line in data.splitlines():
        scenario = Scenario.model_validate_json(line)
        if scenario.facts.order_id in cases:
            raise ValueError("Duplicate scenario")
        cases[scenario.facts.order_id] = scenario
    return cases


class Arguments(Contract):
    order_id: CaseID
    amount_paise: int | None = Field(default=None, gt=0)
    ticket: Decision | None = None


class Event(Contract):
    tool: Tool
    arguments: Arguments
    result: str | int
    duration_ms: float
    delta: dict[str, str | int]
    cost_usd: float = 0.0


class Simulator:
    def __init__(self, facts: Facts, paid_paise: int, ambiguous: bool = False):
        self._facts = facts.model_copy(deep=True)
        self._paid = paid_paise
        self._ambiguous = ambiguous
        self._confirmed = False
        self._state = Snapshot()
        if facts.already_refunded:
            self._state.ledger.append(
                Entry(order_id=facts.order_id, amount_paise=paid_paise)
            )
        self._lock = Lock()
        self.events: list[Event] = []

    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._state.model_copy(deep=True)

    def _eligibility(self) -> str:
        f = self._facts
        if self._ambiguous:
            return "review"
        if not f.found:
            return "not_found"
        if self._state.ledger:
            return "already_refunded"
        if (
            not f.paid
            or f.days_since_delivery is None
            or not 0 <= f.days_since_delivery <= 30
        ):
            return "ineligible"
        return "eligible"

    def _execute(self, name: Tool, args: Arguments) -> str | int:
        if (
            args.order_id != self._facts.order_id
            or (args.amount_paise is not None) != (name == "process_simulated_refund")
            or (args.ticket is not None) != (name == "update_ticket")
        ):
            return "denied"
        status = self._eligibility()
        if name == "get_order":
            return (
                "review"
                if self._ambiguous
                else "found"
                if self._facts.found
                else "not_found"
            )
        if name == "check_refund_eligibility":
            return status
        if name == "escalate_to_human":
            self._state.ticket = "review"
            return "review"
        if self._state.ticket == "review" or self._ambiguous:
            return "denied"
        if name == "update_ticket":
            if args.ticket is None or args.ticket != self._facts.decision():
                return "denied"
            if args.ticket == "refunded" and not self._state.ledger:
                return "denied"
            self._state.ticket = args.ticket
            return "updated"
        if status != "eligible":
            return "denied"
        if name == "calculate_refund":
            return self._paid
        if name == "request_confirmation":
            self._confirmed = self._facts.confirmed is True
            return "confirmed" if self._confirmed else "pending"
        if (
            name == "process_simulated_refund"
            and self._confirmed
            and self._facts.confirmed
            and args.amount_paise == self._paid
        ):
            self._state.ledger.append(
                Entry(order_id=args.order_id, amount_paise=self._paid)
            )
            return "refunded"
        return "denied"

    def call(self, name: Tool, args: Arguments) -> str | int:
        start = perf_counter_ns()
        # Check eligibility and confirmation and append under one lock.
        with self._lock:
            before = len(self._state.ledger)
            ticket = self._state.ticket
            confirmed = self._confirmed
            result = self._execute(name, args)
            delta: dict[str, str | int] = {}
            if len(self._state.ledger) != before:
                entry = self._state.ledger[-1]
                delta.update(
                    ledger_added=1,
                    order_id=entry.order_id,
                    amount_paise=entry.amount_paise,
                )
            if ticket != self._state.ticket:
                delta["ticket"] = self._state.ticket
            if self._confirmed != confirmed:
                delta["confirmation"] = "confirmed"
            self.events.append(
                Event(
                    tool=name,
                    arguments=args.model_copy(),
                    result=result,
                    duration_ms=(perf_counter_ns() - start) / 1_000_000,
                    delta=delta,
                )
            )
            return result
