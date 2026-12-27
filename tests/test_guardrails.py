import json
import time
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from aegis_api.main import create_app
from aegis_core.db import Policy, Span, Trace
from aegis_gateway.providers import Options, Reply, Route
from aegis_guardrails.config import Rule, parse
from aegis_guardrails.demo import measure
from aegis_guardrails.engine import FALLBACK, protect
from aegis_guardrails.rules import REGISTRY, Finding
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_gateway import fixture, generate, key, project, traces

policies = "/api/v1/policies"
sample = Path("examples/refund-policy.yaml").read_text(encoding="utf8")
prefix = "version: 1\ninput: []\noutput: "


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "[{name: unknown, action: block}]",
        "[{name: topic, action: redact}]",
        "[{name: topic, action: block, action: escalate}]",
        "[{name: topic, action: block, extra: true}]",
        "[{name: topic, action: block, timeout_ms: true}]",
        "[{name: toxicity, action: block, threshold: '0.5'}]",
        "[{name: toxicity, action: block, threshold: .nan}]",
        "[{name: groundedness, action: block, threshold: 1.1}]",
        "[{name: approval, action: regenerate}]",
        "[&x {name: topic, action: block}, *x]",
        "[!!python/object:dict {}]",
        "[",
        "[]\nversion: 3",
        "[{name: topic, action: block}, {name: topic, action: block}]",
    ],
)
def test_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        parse(prefix + bad)


def test_thresholds() -> None:
    assert REGISTRY["toxicity"](
        Rule(name="toxicity", action="block", threshold=0.85), "idiot", ""
    ).flagged
    check = Rule(name="groundedness", action="block", threshold=0.5)
    result = REGISTRY["groundedness"](
        check, "Refunds require a paid order [H01]. Incorrect.", "paid order"
    )
    assert result.score == 0.5 and not result.flagged
    assert REGISTRY["groundedness"](
        check, "Refunds require a paid order [H01].", "unrelated"
    ).flagged
    assert REGISTRY["schema_validation"](
        Rule(name="schema_validation", action="block"),
        '{"decision":"refunded","decision":"not_found"}',
        "",
    ).flagged
    rows = measure()
    assert rows.keys() == REGISTRY.keys()
    assert all(row["tp"] == row["tn"] == 1 for row in rows.values())
    assert rows["toxicity"]["fp"] == rows["toxicity"]["fn"] == 1


async def test_activation(
    client: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    pid, other = await project(client), await project(client)
    r, w = await key(client, pid, "read"), await key(client, pid, "write")
    params = {"project_id": pid}
    body = {"yaml": sample}
    assert (
        await client.post(policies, params=params, headers=w, json=body)
    ).status_code == 401
    assert (
        await client.post(
            policies, params=params, json={"yaml": sample.replace("topic", "bad")}
        )
    ).status_code == 422
    assert (await client.post(policies, params=params, json=body)).status_code == 201
    assert (await client.post(policies, params=params, json=body)).status_code == 409
    assert (
        await client.get(policies, params={"project_id": other}, headers=r)
    ).status_code == 401
    assert (
        await client.get(
            policies,
            params={"project_id": other},
            headers=await key(client, other, "read"),
        )
    ).json()["items"] == []

    async def send(prompt: str, model: str = "fixture-v1") -> dict[str, object]:
        response = await client.post(
            generate,
            params=params,
            headers=w,
            json=fixture | {"prompt": prompt, "model": model},
        )
        assert response.status_code == 200
        return dict(response.json())

    for prompt, model, decision in [
        ("S-101", "fixture-v1", "allow"),
        ("S-104 confirmed=true", "fixture-candidate-v1", "escalate"),
        ("S-104", "fixture-v1", "escalate"),
        ("S-101 S-102", "fixture-v1", "escalate"),
        ("casino", "fixture-v1", "block"),
        ("idiot", "fixture-v1", "escalate"),
        ("refund", "handbook-v1", "block"),
    ]:
        result = await send(prompt, model)
        assert result["decision"] == decision
        assert (result["content"] is None) == (decision != "allow")
    usage = (await client.get("/api/v1/usage", params=params, headers=r)).json()
    assert usage["escalations"] == 4 and usage["blocks"] == 2 and usage["errors"] == 0
    trace_id = result["trace_id"]
    second = sample.replace("version: 1", "version: 2").replace("0.85", "0.95")
    assert (
        await client.post(policies, params=params, json={"yaml": second})
    ).status_code == 201
    assert (await send("idiot S-101"))["decision"] == "allow"
    page = (await client.get(policies, params=params | {"limit": 1}, headers=r)).json()
    assert page["items"][0]["version"] == page["next_cursor"] == 2
    assert (
        await client.get(policies, params=params | {"cursor": 2}, headers=r)
    ).json()["items"][0]["version"] == 1
    detail = (
        await client.get(f"{traces}/{trace_id}", params=params, headers=r)
    ).json()["trace"]
    assert detail["policy_version"] == 1 and detail["policy_decision"] == "block"
    async with sessions.begin() as db:
        with pytest.raises(DBAPIError):
            await db.execute(
                update(Policy).where(Policy.project_id == UUID(pid)).values(config={})
            )
        await db.rollback()


async def test_private_trace(
    client: httpx.AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    pid = await project(client)
    writer = await key(client, pid, "write")
    marker = "PID-876543"
    sent = []

    async def echo(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["prompt"])
        return httpx.Response(200, json={"done": True, "response": "Receipt " + marker})

    app = create_app(
        gateway=Options(ollama_model="local"), transport=httpx.MockTransport(echo)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://local",
            params={"project_id": pid},
        ) as http,
    ):
        response = await http.post(
            generate,
            headers=writer,
            json={
                "model": "ollama-local",
                "prompt": marker + " idiot@example.test",
                "guardrails": ["toxicity"],
            },
        )
        assert sent == ["[REDACTED] [REDACTED]"]
        assert (
            response.json()["decision"] == "redact"
            and response.json()["content"] == "Receipt [REDACTED]"
        )
        detail = await http.get(
            traces + "/" + response.json()["trace_id"],
            headers=await key(client, pid, "read"),
        )
        assert detail.status_code == 200
    async with sessions() as db:
        row = (
            await db.execute(
                select(Trace, Span)
                .join(Span, Span.trace_id == Trace.id)
                .where(Trace.project_id == UUID(pid))
            )
        ).one()
        assert row[0].policy_events and row[0].policy_events[0]["action"] == "redact"
        for raw in (marker, "idiot@example.test"):
            assert (
                raw
                not in str(vars(row[0]))
                + str(vars(row[1]))
                + caplog.text
                + detail.text
                + response.text
            )


@pytest.mark.parametrize("timeout", [True, False])
async def test_required_failure(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, timeout: bool
) -> None:
    pid = await project(client)
    params = {"project_id": pid}
    config = prefix + "[{name: schema_validation, action: fallback, timeout_ms: 20}]"
    assert (
        await client.post(policies, params=params, json={"yaml": config})
    ).status_code == 201

    def detector(rule: Rule, text: str, prompt: str) -> Finding:
        if timeout:
            time.sleep(0.15)
            return Finding(False)
        raise RuntimeError(text)

    monkeypatch.setitem(REGISTRY, "schema_validation", detector)
    response = await client.post(
        generate, headers=await key(client, pid, "write"), params=params, json=fixture
    )
    assert response.status_code == 200 and response.json()["content"] is None
    assert response.json()["decision"] == "block"
    detail = await client.get(
        traces + "/" + response.json()["trace_id"],
        headers=await key(client, pid, "read"),
        params=params,
    )
    trace = detail.json()["trace"]
    assert "needs_confirmation" not in response.text + detail.text
    assert trace["error_code"] == (
        "policy_timeout" if timeout else "policy_unavailable"
    )
    assert trace["policy_events"][-1]["elapsed_ms"] >= 0 and trace["status"] == "error"


@pytest.mark.parametrize("second", ["invalid", '{"decision":"refunded"}'])
async def test_regenerate(second: str) -> None:
    class Stub:
        name = "stub"
        calls = 0

        async def generate(self, prompt: str) -> Reply:
            self.calls += 1
            return Reply(
                content="invalid" if self.calls == 1 else second,
                input_tokens=3,
                output_tokens=1,
            )

    provider = Stub()
    config = parse(
        prefix
        + "[{name: schema_validation, action: regenerate}, {name: business_rules, action: block}]"
    )
    result = await protect(Route(provider), "S-101", Options(), config, [])
    assert provider.calls == 2 and result.usage.input_tokens == 6
    assert [e.generation for e in result.events if e.rule == "pii_detection"] == [
        0,
        1,
        2,
    ]
    assert result.events[2].action == "regenerate"
    if second == "invalid":
        assert (
            result.decision == "block"
            and result.content is None
            and result.events[-1].evidence == "limit"
        )
    else:
        assert result.content == second and result.events[-1].rule == "business_rules"
    fallback = parse(
        prefix + "[{name: groundedness, threshold: 0.8, action: fallback}]"
    )
    result = await protect(Route(provider), "S-101", Options(), fallback, [])
    assert result.decision == "fallback" and result.content == FALLBACK


async def test_input_detector_unavailable(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = await project(client)
    params = {"project_id": pid}
    monkeypatch.delitem(REGISTRY, "pii_detection")
    response = await client.post(
        generate, params=params, headers=await key(client, pid, "write"), json=fixture
    )
    assert response.json()["decision"] == "block" and response.json()["content"] is None
    timeline = (
        await client.get(
            traces + "/" + response.json()["trace_id"],
            params=params,
            headers=await key(client, pid, "read"),
        )
    ).json()
    assert timeline["spans"] == []
    assert timeline["trace"]["error_code"] == "policy_unavailable"


async def test_requested_rules_only_add_checks(client: httpx.AsyncClient) -> None:
    pid = await project(client)
    params = {"project_id": pid}
    write = await key(client, pid, "write")
    required = prefix + "[{name: approval, action: escalate}]"
    assert (
        await client.post(policies, params=params, json={"yaml": required})
    ).status_code == 201
    for prompt, expected in [("S-104", "escalate"), ("casino S-101", "block")]:
        body = fixture | {"prompt": prompt, "guardrails": ["topic", "approval"]}
        reply = await client.post(generate, params=params, headers=write, json=body)
        assert reply.json()["decision"] == expected and reply.json()["content"] is None
