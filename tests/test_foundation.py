import logging
from uuid import UUID, uuid4

import pytest
from aegis_api.main import create_app, require_key
from aegis_core.db import Project, ProjectKey, Settings
from aegis_core.projects import Unauthorized, provision
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

path = "/api/v1/projects"


async def create(client: AsyncClient) -> str:
    result = await client.post(path, json={"name": " Demo "})
    assert result.status_code == 201
    assert result.json()["name"] == "Demo"
    return str(result.json()["id"])


async def test_projects(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    first, second = await create(client), await create(client)
    url = f"{path}/{first}"
    page = (await client.get(path, params={"limit": 1})).json()
    more = (await client.get(path, params={"cursor": page["next_cursor"]})).json()
    assert more["next_cursor"] is None
    assert {row["id"] for row in page["items"] + more["items"]} == {first, second}
    assert (await client.patch(url, json={"name": "Renamed"})).status_code == 200
    assert (await client.get(url)).json()["name"] == "Renamed"
    async with sessions.begin() as db:
        other = {"Authorization": "Bearer " + await provision(db)}
    assert (await client.get(path, headers=other)).json()["items"] == []
    for method, endpoint, body in [
        ("GET", url, None),
        ("DELETE", url, None),
        ("PATCH", url, {"name": "Other"}),
        ("POST", url + "/keys", {"scope": "read"}),
    ]:
        assert (
            await client.request(method, endpoint, json=body, headers=other)
        ).status_code == 404
    assert (await client.delete(url)).status_code == 204
    assert (await client.get(url)).status_code == 404
    assert len((await client.get(path)).json()["items"]) == 1
    async with sessions() as db:
        project = await db.get(Project, UUID(first))
        assert project and project.archived_at


async def test_keys(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    a, b = UUID(await create(client)), UUID(await create(client))
    url = f"{path}/{a}/keys"
    issued = await client.post(url, json={"scope": "read"})
    assert issued.status_code == 201 and issued.headers["cache-control"] == "no-store"
    token = issued.json()["token"]
    key_id = UUID(issued.json()["id"])
    assert (
        await client.get(path, headers={"Authorization": "Bearer " + token})
    ).status_code == 401
    assert (await client.delete(f"{path}/{b}/keys/{key_id}")).status_code == 404
    async with sessions() as db:
        stored = await db.get(ProjectKey, key_id)
        assert stored and token != stored.verifier and token.startswith(stored.prefix)
        assert await require_key("read")(db, token, a) == key_id
        with pytest.raises(Unauthorized):
            await require_key("read")(db, token, b)
        with pytest.raises(Unauthorized):
            await require_key("write")(db, token, a)
    assert (await client.delete(f"{url}/{key_id}")).status_code == 204
    async with sessions() as db:
        with pytest.raises(Unauthorized):
            await require_key("read")(db, token, a)
    active = (await client.post(url, json={"scope": "write"})).json()
    assert (await client.delete(f"{path}/{a}")).status_code == 204
    async with sessions() as db:
        with pytest.raises(Unauthorized):
            await require_key("write")(db, active["token"], a)
        archived = await db.get(ProjectKey, UUID(active["id"]))
        assert archived and archived.revoked_at
    assert issued.headers["x-request-id"] in caplog.text
    assert token not in caplog.text and active["token"] not in caplog.text


async def test_errors(client: AsyncClient) -> None:
    client.headers.pop("authorization")
    for auth in ("", "Bearer invalid"):
        assert (
            await client.get(path, headers={"Authorization": auth})
        ).status_code == 401
    assert (await client.get("/missing")).json()["code"] == "not_found"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "  "},
        {"name": "x" * 101},
        {"name": 12},
        {"name": "demo", "owner_id": "untrusted"},
    ],
)
async def test_validation(client: AsyncClient, body: dict[str, object]) -> None:
    result = await client.post(path, json=body)
    assert result.status_code == 422
    assert result.json() == {
        "code": "invalid_input",
        "message": "Invalid request.",
        "request_id": result.headers["x-request-id"],
    }
    assert (await client.get(path + "?limit=101")).status_code == 422
    assert (
        await client.post(f"{path}/{uuid4()}/keys", json={"scope": "admin"})
    ).status_code == 422


async def test_probes(client: AsyncClient) -> None:
    assert (await client.get("/ready")).status_code == 200
    for settings in (
        Settings(redis_url=SecretStr("redis://127.0.0.1:1")),
        Settings(postgres_db="missing_" + uuid4().hex),
    ):
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app), base_url="http://local"
            ) as broken,
        ):
            assert (await broken.get("/health")).status_code == 200
            result = await broken.get("/ready")
            assert result.status_code == 503 and result.json()["code"] == "unavailable"
    assert (await client.get("/ready")).status_code == 200
