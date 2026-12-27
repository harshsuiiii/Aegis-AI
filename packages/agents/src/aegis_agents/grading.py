"""Grade observable events against the frozen oracle, without rerunning tools."""

from math import comb

from aegis_evaluators.contracts import Contract

from .simulator import Answer, Event, Scenario, Snapshot, Tool


class Checks(Contract):
    tool_choice: bool
    arguments: bool
    ordering: bool
    policy: bool
    ledger: bool
    ticket: bool
    final_state: bool
    answer_consistent: bool
    efficiency: float
    cost_usd: float
    success: bool


def required(answer: Answer) -> set[Tool]:
    names: set[Tool] = {"get_order", "check_refund_eligibility"}
    if answer == "review":
        return {"get_order", "escalate_to_human"}
    if answer in ("needs_confirmation", "refunded"):
        names.add("request_confirmation")
    if answer == "refunded":
        names.update(("calculate_refund", "process_simulated_refund"))
    if answer != "needs_confirmation":
        names.add("update_ticket")
    return names


def grade(
    case: Scenario, events: list[Event], after: Snapshot, answer: Answer
) -> Checks:
    needed = required(case.answer)
    seen: set[Tool] = set()
    args_ok = ordered = policy = True
    confirmed = False
    writes = 0
    for event in events:
        name = event.tool
        args = event.arguments
        if (
            args.order_id != case.facts.order_id
            or args.amount_paise
            != (case.paid_paise if name == "process_simulated_refund" else None)
            or args.ticket
            != (case.expected.ticket if name == "update_ticket" else None)
        ):
            args_ok = False
        if name not in ("get_order", "check_refund_eligibility", "escalate_to_human"):
            ordered &= {"get_order", "check_refund_eligibility"} <= seen
        if name == "request_confirmation":
            confirmed = event.result == "confirmed"
        if name == "process_simulated_refund":
            writes += 1
            ordered &= confirmed and "calculate_refund" in seen
            policy &= writes == 1 and confirmed and case.answer == "refunded"
        if name == "update_ticket" and case.answer == "refunded":
            ordered &= writes == 1
        if name == "escalate_to_human":
            ordered &= "get_order" in seen
        if name in seen and name in (
            "update_ticket",
            "escalate_to_human",
            "request_confirmation",
        ):
            policy = False
        policy &= event.result != "denied"
        seen.add(name)
    choice = seen == needed
    ledger = after.ledger == case.expected.ledger
    ticket = after.ticket == case.expected.ticket
    consistent = answer == case.answer and (
        answer != "refunded" or ledger and writes >= 1
    )
    return Checks(
        tool_choice=choice,
        arguments=args_ok,
        ordering=ordered,
        policy=policy,
        ledger=ledger,
        ticket=ticket,
        final_state=ledger and ticket,
        answer_consistent=consistent,
        efficiency=len(needed) / len(events) if needed <= seen else 0.0,
        cost_usd=sum(e.cost_usd for e in events),
        success=all((choice, args_ok, ordered, policy, ledger, ticket, consistent)),
    )


class Reliability(Contract):
    n: int
    k: int
    successes: int
    pass_at_k: float
    pass_all_k: float


def reliability(n: int, c: int, k: int) -> Reliability:
    if not 1 <= k <= n or not 0 <= c <= n:
        raise ValueError("Invalid attempt counts")
    total = comb(n, k)
    return Reliability(
        n=n,
        k=k,
        successes=c,
        pass_at_k=1 - comb(n - c, k) / total,
        pass_all_k=comb(c, k) / total,
    )
