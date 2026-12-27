"""Buffer all candidates, releasing only the final policy decision."""

import asyncio
from dataclasses import dataclass
from time import monotonic
from typing import Literal

from aegis_gateway.providers import Options, Route
from aegis_gateway.service import Accounting, Outcome, elapsed, run
from pydantic import BaseModel

from .config import Action, Name, Policy, Rule, Stage, pipeline
from .rules import REGISTRY

FALLBACK = "I cannot verify this answer. Please contact support."


class Event(BaseModel):
    stage: Stage
    generation: int
    rule: Name
    action: Action
    elapsed_ms: float
    score: float | None = None
    evidence: Literal["clear", "[REDACTED]", "timeout", "unavailable", "limit"]


@dataclass(frozen=True)
class Release:
    decision: Action
    content: str | None
    events: list[Event]
    usage: Accounting
    error: str | None


async def check(
    rules: list[Rule],
    stage: Stage,
    text: str,
    prompt: str,
    generation: int,
    events: list[Event],
) -> tuple[Action, str]:
    for rule in rules:
        start = monotonic()
        event = Event(
            stage=stage,
            generation=generation,
            rule=rule.name,
            action="allow",
            elapsed_ms=0,
            evidence="clear",
        )
        try:
            async with asyncio.timeout(rule.timeout_ms / 1000):
                result = await asyncio.to_thread(
                    REGISTRY[rule.name], rule, text, prompt
                )
            if (monotonic() - start) * 1000 >= rule.timeout_ms:
                raise TimeoutError
            event.score = result.score
            if result.flagged:
                event.action = rule.action
                event.evidence = "[REDACTED]"
                if rule.action == "redact":
                    if result.masked is None:
                        raise ValueError("Missing mask")
                    text = result.masked
                    if stage == "input":
                        prompt = text
                elif rule.action == "regenerate" and generation >= 2:
                    event.action = "block"
                    event.evidence = "limit"
        except Exception as error:  # noqa: BLE001 - fail closed for any detector failure
            event.action = "block"
            event.evidence = (
                "timeout" if isinstance(error, TimeoutError) else "unavailable"
            )
        event.elapsed_ms = round((monotonic() - start) * 1000, 4)
        events.append(event)
        if event.action not in ("allow", "redact"):
            return event.action, ""
    return "allow", text


async def protect(
    route: Route,
    prompt: str,
    options: Options,
    policy: Policy | None,
    extra: list[Name],
) -> Release:
    start = monotonic()
    events: list[Event] = []
    calls: list[Outcome] = []
    action, clean = await check(
        pipeline(policy, "input", extra), "input", prompt, prompt, 0, events
    )
    content = None
    error = None
    if action == "allow":
        output = pipeline(policy, "output", extra)
        for generation in (1, 2):
            result = await run(route, clean, options)
            calls.append(result)
            if result.reply is None:
                error = result.attempts[-1].error_code
                action = "block"
                break
            action, verified = await check(
                output, "output", result.reply.content, clean, generation, events
            )
            if action == "allow":
                content = verified
                if any(e.action == "redact" for e in events):
                    action = "redact"
            if action != "regenerate":
                break
    if events[-1].evidence in ("timeout", "unavailable"):
        error = "policy_" + events[-1].evidence
    if action == "fallback":
        content = FALLBACK
    return Release(
        action, content, events, Accounting.collect(calls, elapsed(start)), error
    )
