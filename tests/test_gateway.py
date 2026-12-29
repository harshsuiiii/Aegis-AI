import asyncio
import json
import logging
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from aegis_api.main import Generated, create_app
from aegis_core.db import Span, Trace
from aegis_gateway.providers import Options
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

api = "/api/v1"
generate = api + "/generate"
traces = api + "/traces"
fixture: dict[str, object] = {
    "model": "fixture-v1",
    "prompt": "Check order S-104",
    "guardrails": [],
    "evaluations": [],
}


async def project(client: httpx.AsyncClient) -> str:
    result = await client.post(api + "/projects", json={"name": "Synthetic"})
    return str(result.json()["id"])


async def key(client: httpx.AsyncClient, pid: str, scope: str) -> dict[str, str]:
    result = await client.post(f"{api}/projects/{pid}/keys", json={"scope": scope})
    assert result.status_code == 201
    return {"Authorization": "Bearer " + result.json()["token"]}


async def test_fixture_access(client: httpx.AsyncClient) -> None:
    a, b = await project(client), await project(client)
    read, write, other = (
        await key(client, a, "read"),
        await key(client, a, "write"),
        await key(client, b, "read"),
    )
    params = {"project_id": a}
    assert (await client.get(api + "/models", params=params, headers=read)).json()[
        "models"
    ] == ["fixture-candidate-v1", "fixture-v1", "handbook-v1"]
    for headers in [read, other, client.headers]:
        assert (
            await client.post(generate, params=params, json=fixture, headers=headers)
        ).status_code == 401
    invalid: list[dict[str, object]] = [
        {"model": "unknown"},
        {"guardrails": ["future"]},
        {"evaluations": ["future"]},
        {"prompt": " "},
    ]
    for change in invalid:
        assert (
            await client.post(
                generate, params=params, json=fixture | change, headers=write
            )
        ).status_code == 422
    for model, expected in [
        ("fixture-v1", "needs_confirmation"),
        ("fixture-candidate-v1", "refunded"),
    ]:
        response = await client.post(
            generate, params=params, json=fixture | {"model": model}, headers=write
        )
        assert response.status_code == 200
        payload = Generated.model_validate(response.json())
        assert payload.decision == "allow" and payload.content is not None
        assert json.loads(payload.content)["decision"] == expected
        assert payload.usage.cost_usd is None and payload.usage.input_tokens is None
    url = f"{traces}/{payload.trace_id}"
    assert (await client.get(url, params=params, headers=other)).status_code == 401
    assert (
        await client.get(url, params={"project_id": b}, headers=other)
    ).status_code == 404
    assert (
        await client.get(api + "/usage", params={"project_id": b}, headers=other)
    ).json()["requests"] == 0
    page = (await client.get(traces, params=params | {"limit": 1}, headers=read)).json()
    assert page["items"][0]["id"] == str(payload.trace_id)
    tail = (
        await client.get(
            traces, params=params | {"cursor": page["next_cursor"]}, headers=read
        )
    ).json()
    assert len(tail["items"]) == 1 and tail["next_cursor"] is None
    assert tail["items"][0]["id"] != str(payload.trace_id)
    assert (await client.get(api + "/usage", params=params, headers=read)).json()[
        "missing_cost"
    ] == 2
    extra = await client.post(f"{api}/projects/{a}/keys", json={"scope": "read"})
    token = extra.json()
    revoked = {"Authorization": "Bearer " + token["token"]}
    assert (await client.get(url, params=params, headers=revoked)).status_code == 200
    assert (
        await client.delete(f"{api}/projects/{a}/keys/{token['id']}")
    ).status_code == 204
    assert (await client.get(url, params=params, headers=revoked)).status_code == 401
    assert (await client.delete(f"{api}/projects/{a}")).status_code == 204
    assert (await client.get(url, params=params, headers=read)).status_code == 401


@pytest.mark.parametrize("scenario", ["timeout", "retry", "bad", "remote", "malformed"])
async def test_stubbed_http(
    client: httpx.AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    scenario: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pid = await project(client)
    read, write = await key(client, pid, "read"), await key(client, pid, "write")
    # UUID hex can contain ten consecutive digits and trigger phone masking.
    secret = f"synthetic-private-marker-{scenario}"
    caplog.set_level(logging.INFO)
    calls = 0

    async def stub(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content)
        if scenario == "remote":
            assert (
                request.url.path == "/v1/chat/completions"
                and body["model"] == "test-alias"
            )
            assert request.headers["authorization"] == "Bearer " + secret
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": secret}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        assert request.url.path == "/api/generate" and body == {
            "model": "test-local",
            "prompt": secret,
            "stream": False,
        }
        if scenario == "timeout":
            await asyncio.sleep(1)
        if scenario == "bad":
            return httpx.Response(400, text=secret)
        if scenario == "malformed":
            return httpx.Response(
                200, json={"done": True, "response": secret, "eval_count": -1}
            )
        if calls == 1:
            return httpx.Response(503, text=secret)
        return httpx.Response(
            200,
            json={
                "done": True,
                "response": secret,
                "prompt_eval_count": 10,
                "eval_count": 5,
            },
        )

    options = Options(
        ollama_model="test-local",
        litellm_alias="test-alias",
        litellm_key=SecretStr(secret),
        input_usd_per_million=Decimal(1),
        output_usd_per_million=Decimal(2),
        timeout=0.1,
        attempts=2,
        rpm=1,
    )
    app = create_app(gateway=options, transport=httpx.MockTransport(stub))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://local",
            params={"project_id": pid},
        ) as http,
    ):
        body = {
            "model": "remote" if scenario == "remote" else "ollama-local",
            "prompt": secret,
        }
        response = await http.post(generate, json=body, headers=write)
        assert response.status_code == {
            "timeout": 504,
            "bad": 502,
            "malformed": 502,
        }.get(scenario, 200)
        assert calls == (2 if scenario in ("timeout", "retry") else 1)
        assert (await http.post(generate, json=body, headers=write)).status_code == 429
        trace_id = response.json()["trace_id"]
        timeline = await http.get(f"{traces}/{trace_id}", headers=read)
        assert secret not in timeline.text and secret not in caplog.text
        trace = timeline.json()["trace"]
        spans = timeline.json()["spans"]
        assert trace["request_id"] == response.headers["x-request-id"]
        assert len(spans) == calls and spans[0]["parent_id"] is None
        if calls == 2:
            assert spans[1]["parent_id"] == spans[0]["id"]
            assert spans[0]["error_code"] == (
                "timeout" if scenario == "timeout" else "transient"
            )
        totals = (await http.get(api + "/usage", headers=read)).json()
        assert totals["requests"] == 1
        if scenario in ("retry", "remote"):
            reply = Generated.model_validate(response.json())
            assert reply.content == secret and trace["content"] == "[REDACTED]"
            assert totals["input_tokens"] == 10 and totals["output_tokens"] == 5
            if scenario == "remote":
                assert (
                    reply.usage.cost_usd
                    == Decimal("0.00002")
                    == Decimal(totals["cost_usd"])
                )
            else:
                assert reply.usage.cost_usd is None and totals["cost_usd"] is None
        else:
            assert secret not in response.text
            assert (
                trace["status"] == "error"
                and trace["error_code"]
                == {
                    "timeout": "timeout",
                    "bad": "rejected",
                    "malformed": "invalid_response",
                }[scenario]
            )
            assert totals["errors"] == 1
            assert totals["blocks"] == 0 and trace["policy_decision"] is None
            for field in ["input_tokens", "output_tokens", "cost_usd"]:
                assert trace[field] is None and totals[field] is None
        async with sessions() as db:
            row = await db.get(Trace, UUID(trace_id))
            assert row and row.prompt == "[REDACTED]" and secret not in str(vars(row))
            for span in await db.scalars(select(Span).where(Span.trace_id == row.id)):
                assert secret not in str(vars(span))
