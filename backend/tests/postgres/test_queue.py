"""Quello che SQLite non riproduce: migrazioni, blocchi e concorrenza della coda su Postgres vero.

Si lanciano con `make test-postgres` (un Postgres usa e getta); altrimenti sono saltati.
"""

import asyncio
import os
from collections.abc import AsyncIterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db.models import Base, Job
from app.services.jobs import JobRunner, enqueue

URL = os.environ.get("AIORCH_TEST_POSTGRES_URL", "")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not URL, reason="serve Postgres: make test-postgres"),
]


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(URL, pool_size=12)
    async with engine.begin() as conn:
        await conn.execute(delete(Job))
    # Connessioni già aperte: aprendole al momento, le richieste si metterebbero in fila da sole.
    opened = await asyncio.gather(*(engine.connect() for _ in range(12)))
    await asyncio.gather(*(c.close() for c in opened))
    yield engine
    await engine.dispose()


@pytest.fixture
def pg(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def test_migrations_match_the_models(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        diff = await conn.run_sync(
            lambda c: compare_metadata(MigrationContext.configure(c), Base.metadata)
        )
    assert diff == []


async def test_many_workers_never_claim_the_same_job(pg: async_sessionmaker[AsyncSession]) -> None:
    for n in range(12):
        await enqueue(pg, "lavoro", {"n": n})
    workers = [JobRunner(pg) for _ in range(12)]
    claimed = [j.id for j in await asyncio.gather(*(w._claim() for w in workers)) if j]
    assert claimed and len(claimed) == len(set(claimed))


async def test_a_locked_job_is_skipped(pg: async_sessionmaker[AsyncSession]) -> None:
    first = await enqueue(pg, "routine_run")  # priorità più alta: sarebbe il primo
    second = await enqueue(pg, "lavoro")
    async with pg() as other:
        await other.execute(select(Job).where(Job.id == first).with_for_update())
        job = await asyncio.wait_for(JobRunner(pg)._claim(), 5)
    assert job is not None and job.id == second


async def test_the_same_key_is_queued_once_even_concurrently(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    ids = await asyncio.gather(*(enqueue(pg, "index_workspace", key="w1") for _ in range(10)))
    async with pg() as session:
        rows = list(await session.scalars(select(Job)))
    assert len(rows) == 1 and set(ids) == {rows[0].id}


async def test_a_failed_job_goes_back_in_the_queue(pg: async_sessionmaker[AsyncSession]) -> None:
    async def boom(_payload: dict) -> None:
        raise RuntimeError("rotto")

    runner = JobRunner(pg)
    runner.register("lavoro", boom)
    await runner.enqueue("lavoro")
    assert await runner.run_once()
    summary = await runner.summary()
    assert summary["counts"]["queued"] == 1 and "rotto" in summary["jobs"][0]["last_error"]
