import sys
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from aegis_api.release import decide
from aegis_experiments.reports import Comparison
from aegisai import Aegis, AegisError, Gates
from aegisai.cli import main
from aegisai.render import render
from test_experiments import api, credentials, five

DEFAULT = {
    "decision_accuracy": {"minimum": 1.0},
    "coverage": {"minimum": 1.0},
    "minimum_cases": 5,
    "policy_violations": {"maximum": 0},
}


async def test_decisions(client: httpx.AsyncClient) -> None:
    q, r, w = await credentials(client)
    foreign, reader, writer = await credentials(client)

    async def post(path: str, body: dict[str, object]) -> str:
        result = await client.post(
            api + path + q, headers=w | {"Idempotency-Key": str(uuid4())}, json=body
        )
        assert result.status_code == 201
        return str(result.json()["id"])

    ds = await post("/datasets", {"name": "Test"})
    snapshot = await post(
        f"/datasets/{ds}/versions", {"format": "jsonl", "content": five}
    )
    exp = await post("/experiments", {"name": "Release"})
    prompt = await post(f"/experiments/{exp}/prompts", {})

    async def run(model: str = "fixture-v1", withhold: bool = False) -> str:
        return await post(
            f"/experiments/{exp}/runs",
            {
                "model": model,
                "version_id": snapshot,
                "prompt_id": prompt,
                "withhold": ["S-104"] if withhold else [],
            },
        )

    base = await run()
    candidate = await run("fixture-candidate-v1")
    url = api + "/release-checks"
    payload = {"baseline": base, "candidate": candidate, "quality_gates": DEFAULT}
    assert (
        await client.post(url + foreign, headers=writer, json=payload)
    ).status_code == 404
    assert (await client.post(url + q, headers=r, json=payload)).status_code == 401
    assert (
        await client.post(url + q, headers=w, json=payload | {"candidate": base})
    ).status_code == 409
    assert (
        await client.post(url + q, headers=w, json=payload | {"status": "pass"})
    ).status_code == 422
    for right, status in [
        (candidate, "fail"),
        (await run(), "pass"),
        (await run(withhold=True), "incomplete"),
    ]:
        result = await client.post(
            url + q, headers=w, json=payload | {"candidate": right}
        )
        assert result.status_code == 201
        saved = result.json()
        assert saved["status"] == status
        detail = url + "/" + saved["id"]
        assert (await client.get(detail + q, headers=r)).json() == saved
        assert (await client.get(detail + foreign, headers=reader)).status_code == 404
        if status == "fail":
            assert saved["regressions"] == saved["rules"][-1]["case_ids"] == ["S-104"]
        if status == "incomplete":
            assert saved["missing"] == ["S-104"] and saved["paired"] == 4
    assert (await client.get(url + foreign, headers=reader)).json()["items"] == []
    page = (await client.get(url + q + "&limit=2", headers=r)).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    assert (
        len(
            (
                await client.get(url + q + "&cursor=" + page["next_cursor"], headers=r)
            ).json()["items"]
        )
        == 1
    )
    raw = await client.get(
        api + "/compare" + q + f"&baseline={base}&candidate={candidate}", headers=r
    )
    pair = Comparison.model_validate(raw.json())

    def check(**limits: object) -> Gates:
        return Gates.model_validate(DEFAULT | limits)

    # Missing prices outrank known failures. Measured zero is distinct.
    report = decide(pair, check(cost_usd={"maximum": 0}))
    assert report.status == "incomplete" and report.rules[0].status == "fail"
    assert (
        next(r for r in report.rules if r.name == "cost_usd").observed is None
        and len(report.missing) == 5
    )
    for i, p in enumerate(pair.pairs):
        p.candidate.cost_usd = Decimal("0.01")
        p.candidate.duration_ms = float(i + 1)
    relaxed = check(
        decision_accuracy={"minimum": 0.8},
        policy_violations={"maximum": 1},
        cost_usd={"maximum": 0.05},
        latency_p95_ms={"maximum": 5},
    )
    report = decide(pair, relaxed)
    assert report.status == "pass" and report.passes == 4
    assert decide(pair, check(minimum_cases=6)).status == "incomplete"
    for kind in ("json", "markdown", "html"):
        text = render(report, kind)
        assert all(
            s in text
            for s in (candidate, base, "S-104", "0.05", "refund-gates-v1", "0.8")
        )
    assert "<script>" not in render(
        report.model_copy(update={"candidate_model": "<script>"}), "html"
    )
    failed = decide(
        pair, check(cost_usd={"maximum": 0.04}, latency_p95_ms={"maximum": 4})
    )
    assert [rule.name for rule in failed.rules if rule.status == "fail"] == [
        "decision_accuracy",
        "cost_usd",
        "latency_p95_ms",
        "policy_violations",
    ]
    assert failed.rules[-2].case_ids == ["S-105"]
    pair.pairs[0].candidate.duration_ms = None
    assert decide(pair, relaxed).missing == ["S-101"]


@pytest.mark.parametrize("mode", ["timeout", "malformed", "unauthorized"])
def test_client_errors(mode: str) -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/v1/generate"
        assert req.extensions["timeout"]["read"] == 4
        if mode == "timeout":
            raise httpx.ReadTimeout("private")
        if mode == "malformed":
            return httpx.Response(200, text="private")
        return httpx.Response(
            401,
            headers={"X-Request-ID": "id"},
            json={"code": "unauthorized", "message": "private"},
        )

    with (
        Aegis(
            "http://test",
            "fixture",
            uuid4(),
            timeout=4,
            transport=httpx.MockTransport(handle),
        ) as client,
        pytest.raises(AegisError) as error,
    ):
        client.generate("fixture-v1", "private")
    assert "private" not in str(error.value)
    if mode == "unauthorized":
        assert error.value.status == 401 and error.value.request_id == "id"
    else:
        assert error.value.code == (
            "timeout" if mode == "timeout" else "invalid_response"
        )


def test_invalid_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AEGIS_URL", "http://localhost")
    monkeypatch.setenv("AEGIS_API_KEY", "fixture")
    monkeypatch.setenv("AEGIS_PROJECT_ID", str(uuid4()))
    monkeypatch.setattr(sys, "argv", ["aegis", "init"])
    assert main() == 0 and main() == 2
    path = Path("aegis.yaml")
    valid = path.read_text()
    monkeypatch.setattr(
        sys,
        "argv",
        ["aegis", "check", "--baseline", str(uuid4()), "--candidate", str(uuid4())],
    )
    for invalid in [
        "[]",
        valid + "  minimum_cases: 1",
        valid + "  unknown: 2",
        valid + "  cost_usd: null",
        valid.replace("1.0", ".nan"),
        valid.replace("5", "true"),
        "quality_gates: &a [*a]",
    ]:
        path.write_text(invalid)
        assert main() == 2
