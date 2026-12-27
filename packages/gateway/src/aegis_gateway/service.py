import asyncio
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic
from uuid import UUID

import httpx
from redis.asyncio import Redis

from .providers import Options, Reply, Route


@dataclass(frozen=True)
class Attempt:
    duration_ms: int
    error_code: str | None


@dataclass(frozen=True)
class Outcome:
    reply: Reply | None
    attempts: list[Attempt]
    duration_ms: int
    cost_usd: Decimal | None


@dataclass(frozen=True)
class Accounting:
    """Aggregate completed provider usage without retaining candidate content."""

    attempts: list[Attempt]
    duration_ms: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None

    @classmethod
    def collect(cls, calls: list[Outcome], duration_ms: int) -> "Accounting":
        attempts = [attempt for call in calls for attempt in call.attempts]
        replies = [call.reply for call in calls if call.reply is not None]

        def total(values: list[int | None]) -> int | None:
            if not calls or len(values) != len(calls) or None in values:
                return None
            return sum(value for value in values if value is not None)

        costs = [call.cost_usd for call in calls if call.cost_usd is not None]
        return cls(
            attempts,
            duration_ms,
            total([r.input_tokens for r in replies]),
            total([r.output_tokens for r in replies]),
            sum(costs, Decimal(0)) if costs and len(costs) == len(calls) else None,
        )


def estimate(route: Route, reply: Reply | None) -> Decimal | None:
    if (
        reply is None
        or reply.input_tokens is None
        or reply.output_tokens is None
        or route.input_rate is None
        or route.output_rate is None
    ):
        return None
    return (
        reply.input_tokens * route.input_rate + reply.output_tokens * route.output_rate
    ) / 1_000_000


async def permitted(cache: Redis, project_id: UUID, limit: int) -> bool:
    # The expiry starts on the first request and never slides on later ones.
    async with cache.pipeline(transaction=True) as pipe:
        key = f"aegis:generate:{project_id}"
        pipe.incr(key)
        pipe.expire(key, 60, nx=True)
        count, _ = await pipe.execute()
    return bool(count <= limit)


def elapsed(start: float) -> int:
    return round((monotonic() - start) * 1000)


async def run(route: Route, prompt: str, options: Options) -> Outcome:
    start = monotonic()
    attempts: list[Attempt] = []
    reply = None
    for index in range(options.attempts):
        before = monotonic()
        code = None
        try:
            async with asyncio.timeout(options.timeout):
                reply = await route.provider.generate(prompt)
        except (TimeoutError, httpx.TimeoutException):
            code = "timeout"
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            code = (
                "transient" if status in (408, 429, 500, 502, 503, 504) else "rejected"
            )
        except httpx.NetworkError:
            code = "transient"
        except (ValueError, LookupError, TypeError, AttributeError, httpx.HTTPError):
            code = "invalid_response"
        attempts.append(Attempt(elapsed(before), code))
        if code not in ("timeout", "transient") or index + 1 == options.attempts:
            break
        await asyncio.sleep(0.05 * 2**index)
    return Outcome(reply, attempts, elapsed(start), estimate(route, reply))
