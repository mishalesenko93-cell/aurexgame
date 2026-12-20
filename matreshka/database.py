from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.engine import make_url

from config import Settings
from models import Base, Setting


def build_session_factory(
    database_url: str,
) -> tuple[async_sessionmaker[AsyncSession], AsyncEngine]:
    url = make_url(database_url)
    if url.drivername.startswith("sqlite") and url.database not in (None, "", ":memory:"):
        Path(url.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(database_url, echo=False)
    return async_sessionmaker(engine, expire_on_commit=False), engine


async def initialize_database(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    bind = session_factory.kw["bind"]
    async with bind.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(_add_star_price_column)
    async with session_factory() as session:
        proof_setting = await session.get(Setting, "require_proof")
        if proof_setting is None:
            session.add(
                Setting(
                    key="require_proof",
                    value="true" if settings.require_proof_default else "false",
                )
            )
            await session.commit()


def _add_star_price_column(connection: Connection) -> None:
    columns = {column["name"] for column in inspect(connection).get_columns("orders")}
    if "star_price" not in columns:
        connection.exec_driver_sql("ALTER TABLE orders ADD COLUMN star_price NUMERIC(20, 2)")


@asynccontextmanager
async def session_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session
