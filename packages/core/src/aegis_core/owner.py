"""Provision one local owner. Capture stdout privately."""

import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker

from .db import Settings
from .projects import provision


async def main() -> None:
    engine = Settings().engine()
    try:
        async with async_sessionmaker(engine).begin() as db:
            token = await provision(db)
        print(token)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
