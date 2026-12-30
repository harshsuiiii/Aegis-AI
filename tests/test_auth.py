import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from aegis_api.accounts import manage, validate_password
from aegis_core.db import Account, LoginSession
from aegis_core.projects import authenticate, provision, verifier
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

api = "/api/v1"
auth = api + "/auth"
Sessions = async_sessionmaker[AsyncSession]


def credentials() -> dict[str, str]:
    return {"username": "user" + uuid4().hex, "password": token_urlsafe(32)}


async def change(
    client: AsyncClient,
    sessions: Sessions,
    action: str,
    data: dict[str, str],
    role: str | None = None,
) -> None:
    async with sessions.begin() as db:
        owner = await authenticate(db, client.headers["authorization"].split()[1])
        await manage(db, owner, action, data["username"], role, data["password"])


async def login(client: AsyncClient, data: dict[str, str]) -> dict[str, str]:
    response = await client.post(auth + "/login", json=data)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return {"Authorization": "Bearer " + response.json()["token"]}


@pytest.mark.parametrize("role", ["admin", "editor", "viewer"])
async def test_roles(client: AsyncClient, sessions: Sessions, role: str) -> None:
    data = credentials()
    await change(client, sessions, "create", data, role)
    pid = (await client.post(api + "/projects", json={"name": "One"})).json()["id"]
    async with sessions.begin() as db:
        other = await provision(db)
    foreign = (
        await client.post(
            api + "/projects",
            headers={"Authorization": "Bearer " + other},
            json={"name": "Two"},
        )
    ).json()["id"]
    headers = await login(client, data)
    assert (await client.get(auth + "/session", headers=headers)).json() == {
        "username": data["username"],
        "role": role,
    }
    assert (await client.get(auth + "/projects", headers=headers)).json() == [
        {"id": pid, "name": "One"}
    ]
    assert (
        await client.get(api + "/datasets?project_id=" + foreign, headers=headers)
    ).status_code == 401
    assert (
        await client.get(api + "/datasets?project_id=" + pid, headers=headers)
    ).status_code == 200
    write = await client.post(
        api + "/datasets?project_id=" + pid, headers=headers, json={"name": "Dataset"}
    )
    assert write.status_code == (403 if role == "viewer" else 201)
    rename = await client.patch(
        api + "/projects/" + pid, headers=headers, json={"name": "Renamed"}
    )
    assert rename.status_code == (200 if role == "admin" else 403)
    keys = await client.get(api + "/projects/" + pid + "/keys", headers=headers)
    assert keys.status_code == (200 if role == "admin" else 403)
    assert (
        await client.get(
            api + "/reviews?reviewer=amber&project_id=" + pid, headers=headers
        )
    ).status_code == 403
    assert (
        await client.get(
            api + "/reviews?reviewer=self&project_id=" + pid, headers=headers
        )
    ).status_code == 200
    assert (
        await client.post(
            api + "/reviews?project_id=" + pid,
            headers=headers,
            json={
                "trace_id": str(uuid4()),
                "reviewer": "jade",
                "label": "pass",
                "rationale": "consistent",
            },
        )
    ).status_code == 403
    await client.delete(api + "/projects/" + pid)
    assert (
        await client.get(api + "/datasets?project_id=" + pid, headers=headers)
    ).status_code == 401


async def test_revocation(client: AsyncClient, sessions: Sessions) -> None:
    data = credentials()
    await change(client, sessions, "create", data, "admin")
    first = await login(client, data)
    second = await login(client, data)
    assert first != second
    assert (await client.post(auth + "/logout", headers=first)).status_code == 204
    assert (await client.get(auth + "/session", headers=first)).status_code == 401
    assert (await client.get(auth + "/session", headers=second)).status_code == 200
    await change(client, sessions, "role", data, "viewer")
    assert (await client.get(auth + "/session", headers=second)).status_code == 401
    for action in ("revoke", "disable"):
        headers = await login(client, data)
        await change(client, sessions, action, data)
        assert (await client.get(auth + "/session", headers=headers)).status_code == 401
    assert (await client.post(auth + "/login", json=data)).status_code == 401
    new = data | {"password": token_urlsafe(32)}
    await change(client, sessions, "reset", new)
    assert (await client.post(auth + "/login", json=data)).status_code == 401
    await login(client, new)


async def test_storage_and_timeouts(client: AsyncClient, sessions: Sessions) -> None:
    data = credentials()
    await change(client, sessions, "create", data, "viewer")
    pid = (await client.post(api + "/projects", json={"name": "One"})).json()["id"]
    for column in ("idle_until", "expires_at"):
        headers = await login(client, data)
        token = headers["Authorization"].split()[1]
        where = LoginSession.verifier == verifier(token)
        soon = datetime.now(UTC) + timedelta(minutes=1)
        async with sessions.begin() as db:
            encoded = await db.scalar(
                select(Account.password_hash).where(
                    Account.username == data["username"]
                )
            )
            assert (
                encoded
                and encoded.startswith("$argon2id$")
                and data["password"] not in encoded
            )
            await db.execute(update(LoginSession).where(where).values(idle_until=soon))
        assert (
            await client.get(api + "/models?project_id=" + pid, headers=headers)
        ).status_code == 200
        async with sessions.begin() as db:
            row = await db.scalar(select(LoginSession).where(where))
            assert row and row.idle_until > soon and row.verifier != token
            setattr(row, column, datetime.now(UTC) - timedelta(seconds=1))
        assert (await client.get(auth + "/session", headers=headers)).status_code == 401


async def test_generic_errors_and_throttle(
    client: AsyncClient, sessions: Sessions
) -> None:
    data = credentials()
    with pytest.raises(ValueError):
        validate_password(data["username"], "short")
    await change(client, sessions, "create", data, "viewer")
    bad = await client.post(auth + "/login", json=data | {"password": "invalid"})
    assert bad.status_code == 401
    unknown = credentials()
    for _ in range(8):
        result = await client.post(auth + "/login", json=unknown)
        assert result.status_code == 401 and unknown["password"] not in result.text
        assert result.json()["message"] == bad.json()["message"]
    assert (await client.post(auth + "/login", json=unknown)).status_code == 429
    invalid = await client.post(auth + "/login", json=data | {"role": "admin"})
    assert invalid.status_code == 422 and data["password"] not in invalid.text
    assert (await client.get(auth + "/session")).status_code == 401


def test_public_snapshot() -> None:
    saved = json.loads(Path("docs/portfolio/rehearsal.json").read_text(encoding="utf8"))
    public = json.loads(
        Path("apps/dashboard/app/demo/sample.json").read_text(encoding="utf8")
    )
    assert public == {
        "rows": [
            {k: row[k] for k in ("id", "baseline", "candidate", "expected")}
            for row in saved["rows"]
        ],
        "replay": {
            k: saved["replay"][k]
            for k in ("answer", "tools", "before", "after", "ticket")
        },
        "checks": [
            {k: check[k] for k in ("status", "scheduled", "paired", "passes", "rules")}
            for check in saved["checks"]
        ],
    }
    assert saved["checks"][1]["missing"] == ["S-104"]
    assert [gate["status"] for gate in public["checks"]] == [
        "fail",
        "incomplete",
        "pass",
    ]
