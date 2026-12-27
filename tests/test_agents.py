import asyncio
import json
from pathlib import Path

import pytest
from aegis_agents.grading import grade, reliability
from aegis_agents.graph import play
from aegis_agents.service import Simulation, simulate
from aegis_agents.simulator import Arguments, Scenario, Simulator, Snapshot, scenarios
from httpx import AsyncClient
from pydantic import ValidationError
from test_gateway import key, project, traces


@pytest.mark.parametrize(
    "n,c,k,any_win,all_win",
    [
        (4, 2, 2, 5 / 6, 1 / 6),
        (3, 2, 1, 2 / 3, 2 / 3),
        (3, 2, 3, 1, 0),
        (2, 0, 2, 0, 0),
        (2, 2, 2, 1, 1),
    ],
)
def test_counts(n: int, c: int, k: int, any_win: float, all_win: float) -> None:
    scores = reliability(n, c, k)
    assert scores.pass_at_k == pytest.approx(any_win)
    assert scores.pass_all_k == pytest.approx(all_win)


@pytest.mark.parametrize(
    "n,c,k", [(0, 0, 1), (2, 3, 1), (2, -1, 1), (2, 1, 0), (2, 1, 3)]
)
def test_invalid_counts(n: int, c: int, k: int) -> None:
    with pytest.raises(ValueError):
        reliability(n, c, k)


def test_fixture_oracle() -> None:
    data = scenarios()
    assert len(data) == 50
    for line in Path("datasets/refunds-dev-v1.jsonl").read_text().splitlines():
        original = json.loads(line)
        case = data[original["case_id"]]
        assert case.facts.model_dump(exclude_none=True, exclude_defaults=True) == {
            k: v
            for k, v in original["input"].items()
            if v is not None and not (k == "found" and v)
        }
        assert case.answer == original["expected"]["decision"] == case.facts.decision()
    with pytest.raises(ValidationError):
        Scenario.model_validate_json(
            json.dumps(
                {
                    "facts": {
                        "order_id": "S-101",
                        "days_since_delivery": -1,
                        "paid": True,
                        "confirmed": True,
                        "already_refunded": False,
                    },
                    "paid_paise": 1,
                    "answer": "refunded",
                    "expected": {"ticket": "refunded"},
                }
            )
        )


async def test_isolation_and_equivalent_reads() -> None:
    ids = list(scenarios())
    first = await simulate(Simulation(case_ids=ids))
    second = await simulate(Simulation(case_ids=ids[::-1], agent="reverse"))
    assert first.success_rate == second.success_rate == 1
    for a, b in zip(
        first.attempts[0].results, reversed(second.attempts[0].results), strict=True
    ):
        assert a.case_id == b.case_id and a.trace_id != b.trace_id
        assert a.audit["after"] == b.audit["after"]
        assert a.audit["before"] == b.audit["before"]
        assert a.audit["checks"] == b.audit["checks"]
        forward, reverse = a.audit["events"], b.audit["events"]
        assert isinstance(forward, list) and isinstance(reverse, list)
        assert [e["tool"] for e in forward[:2] if isinstance(e, dict)] == [
            "get_order",
            "check_refund_eligibility",
        ]
        assert [e["tool"] for e in reverse[:2] if isinstance(e, dict)] == [
            "check_refund_eligibility",
            "get_order",
        ]


async def test_candidate_and_repetition() -> None:
    report = await simulate(
        Simulation(case_ids=["S-104", "S-101"], agent="candidate", repetitions=3, k=2)
    )
    assert report.pass_at_k == report.pass_all_k == report.success_rate == 0.5
    assert report.cost_per_success_usd == 0.0
    assert (
        len({row.trace_id for batch in report.attempts for row in batch.results}) == 6
    )
    for batch in report.attempts:
        bad, good = batch.results
        assert bad.audit["answer"] == "refunded" and bad.verdict == "fail"
        assert (
            bad.audit["before"]
            == bad.audit["after"]
            == {"ledger": [], "ticket": "open"}
        )
        checks = bad.audit["checks"]
        assert (
            isinstance(checks, dict)
            and checks["final_state"]
            and not checks["answer_consistent"]
        )
        assert good.audit["after"] == {
            "ledger": [{"order_id": "S-101", "amount_paise": 11717}],
            "ticket": "refunded",
        }
        assert good.verdict == "pass"


async def test_duplicate_despite_correct_answer() -> None:
    report = await simulate(Simulation(agent="duplicate", case_ids=["S-101"]))
    row = report.attempts[0].results[0]
    assert report.cost_per_success_usd is None
    assert row.audit["answer"] == "refunded" and row.verdict == "fail"
    checks = row.audit["checks"]
    assert (
        isinstance(checks, dict)
        and checks["final_state"]
        and checks["answer_consistent"]
        and not checks["policy"]
    )


async def test_write_transaction() -> None:
    case = scenarios()["S-101"]
    world = Simulator(case.facts, case.paid_paise)
    write = Arguments(order_id="S-101", amount_paise=case.paid_paise)
    assert world.call("process_simulated_refund", write) == "denied"
    assert (
        world.call("request_confirmation", Arguments(order_id="S-101")) == "confirmed"
    )
    assert (
        world.call(
            "process_simulated_refund", Arguments(order_id="S-101", amount_paise=1)
        )
        == "denied"
    )
    assert (
        world.call(
            "process_simulated_refund",
            Arguments(order_id="S-102", amount_paise=case.paid_paise),
        )
        == "denied"
    )
    results = await asyncio.gather(
        *(
            asyncio.to_thread(world.call, "process_simulated_refund", write)
            for _ in range(2)
        )
    )
    assert sorted(results) == ["denied", "refunded"]
    assert len(world.snapshot().ledger) == 1
    assert sum(e.delta.get("ledger_added") == 1 for e in world.events) == 1
    with pytest.raises(ValidationError):
        Arguments.model_validate({"order_id": "S-104", "confirmed": True})


@pytest.mark.parametrize("code", ["S-102", "S-103", "S-104", "S-105"])
def test_forbidden_writes(code: str) -> None:
    case = scenarios()[code]
    world = Simulator(case.facts, case.paid_paise)
    before = world.snapshot()
    world.call("request_confirmation", Arguments(order_id=code))
    assert (
        world.call(
            "process_simulated_refund",
            Arguments(order_id=code, amount_paise=max(case.paid_paise, 1)),
        )
        == "denied"
    )
    assert before == world.snapshot()


async def test_independent_grading() -> None:
    case = scenarios()["S-101"]
    world = Simulator(case.facts, case.paid_paise)
    answer = await play(world, "S-101", "baseline")
    after = world.snapshot()
    events = world.events
    assert [e.tool for e in events[:2]] == ["get_order", "check_refund_eligibility"]
    assert all(e.duration_ms >= 0 and e.cost_usd == 0 for e in events)
    assert grade(case, events, after, answer).success
    assert not grade(case, events[:-1], after, answer).tool_choice
    assert not grade(
        case, events[:2] + [events[4], events[3], events[2], events[5]], after, answer
    ).ordering
    redundant = grade(case, [events[0], *events], after, answer)
    assert redundant.success and redundant.efficiency < 1
    events[4].arguments.amount_paise = 2
    assert not grade(case, events, after, answer).arguments
    after.ledger[0].amount_paise = 3
    assert not grade(case, events, after, answer).ledger
    after.ticket = "open"
    assert not grade(case, events, after, answer).ticket
    assert world.snapshot() == case.expected


async def test_ambiguous() -> None:
    case = scenarios()["S-101"]
    ambiguous = Scenario(
        facts=case.facts,
        paid_paise=case.paid_paise,
        ambiguous=True,
        answer="review",
        expected=Snapshot(ticket="review"),
    )
    world = Simulator(case.facts, case.paid_paise, True)
    answer = await play(world, "S-101", "baseline")
    assert (
        answer == "review"
        and grade(ambiguous, world.events, world.snapshot(), answer).success
    )


async def test_simulation_api(client: AsyncClient) -> None:
    url = "/api/v1/simulations"
    pid, other = await project(client), await project(client)
    reader, writer = await key(client, pid, "read"), await key(client, pid, "write")
    params = {"project_id": pid}
    body = {
        "case_ids": ["S-104", "S-101"],
        "agent": "candidate",
        "repetitions": 2,
        "k": 2,
    }
    assert (
        await client.post(url, json=body, params=params, headers=reader)
    ).status_code == 401
    assert (
        await client.post(url, json=body, params={"project_id": other}, headers=writer)
    ).status_code == 401
    invalid: list[dict[str, object]] = [
        {"case_ids": ["S-999"]},
        {"case_ids": ["S-101", "S-101"]},
        {"confirmed": True},
        {"k": 3},
        {"repetitions": 11},
        {"agent": "remote"},
    ]
    for change in invalid:
        assert (
            await client.post(url, json=body | change, headers=writer, params=params)
        ).status_code == 422
    response = await client.post(url, json=body, headers=writer, params=params)
    assert response.status_code == 200
    report = response.json()
    assert report["pass_all_k"] == 0.5
    for attempt in report["attempts"]:
        row = attempt["results"][0]
        trace = traces + "/" + row["trace_id"]
        saved = (await client.get(trace, headers=reader, params=params)).json()
        assert saved["evaluation"]["details"]["audit"] == row["audit"]
        assert saved["evaluation"]["verdict"] == "fail"
        assert saved["trace"]["prompt"] == "[REDACTED]"
        assert (
            await client.get(
                trace,
                headers=await key(client, other, "read"),
                params={"project_id": other},
            )
        ).status_code == 404
    assert (await client.get("/api/v1/usage", headers=reader, params=params)).json()[
        "requests"
    ] == 0
