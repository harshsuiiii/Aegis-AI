import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest
from aegis_api.main import create_app
from aegis_core.db import Settings
from aegis_core.projects import provision
from aegis_gateway.providers import Options
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    name = "aegis_test_" + uuid4().hex
    admin = Settings()

    async def manage(action: str) -> None:
        engine = admin.engine().execution_options(isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.exec_driver_sql(f"{action} DATABASE {name}")
        finally:
            await engine.dispose()

    asyncio.run(manage("CREATE"))
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("POSTGRES_DB", name)
            assert Settings().postgres_db == name
            config = Config("alembic.ini")
            command.upgrade(config, "head")
            command.check(config)
            command.downgrade(config, "base")
            command.upgrade(config, "head")
            yield
    finally:
        asyncio.run(manage("DROP"))


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = Settings().engine()
    try:
        yield async_sessionmaker(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def client(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app(
        gateway=Options(ollama_model=None, litellm_alias=None, litellm_key=None, rpm=60)
    )
    async with sessions.begin() as db:
        token = await provision(db)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://local",
            headers={"Authorization": "Bearer " + token},
        ) as http,
    ):
        yield http
