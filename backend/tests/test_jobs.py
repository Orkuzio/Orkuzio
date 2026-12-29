import asyncio
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Job
from app.services import jobs as jobs_module
from app.services.jobs import JobRunner, backoff, enqueue
from app.system.gpu import Activity
from tests.conftest import FakeProvider


async def _jobs(sessionmaker: async_sessionmaker[AsyncSession]) -> list[Job]:
    async with sessionmaker() as session:
        return list(await session.scalars(select(Job).order_by(Job.created_at)))


async def test_same_key_is_queued_once_and_priority_wins(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    first = await enqueue(sessionmaker, "extract_memory", {"n": 1}, key="c1", delay_s=0)
    again = await enqueue(sessionmaker, "extract_memory", {"n": 2}, key="c1", delay_s=0)
    await enqueue(sessionmaker, "index_workspace", {}, key="w1")
    assert first == again
    rows = await _jobs(sessionmaker)
    assert len(rows) == 2 and rows[0].payload == {"n": 2}  # l'ultimo turno sposta il lavoro

    done: list[str] = []
    runner = JobRunner(sessionmaker, Activity(), quiet_s=0)

    async def handler(kind: str) -> Any:
        async def run(payload: dict[str, Any]) -> None:
            done.append(kind)

        return run

    for kind in ("extract_memory", "index_workspace"):
        runner.register(kind, await handler(kind))
    while await runner.run_once():
        pass
    assert done == ["index_workspace", "extract_memory"]  # l'indice ha priorità più alta
    assert {j.status for j in await _jobs(sessionmaker)} == {"done"}


async def test_failure_retries_with_backoff_then_fails(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    runner = JobRunner(sessionmaker, Activity(), quiet_s=0)

    async def broken(_payload: dict[str, Any]) -> None:
        raise RuntimeError("Qdrant giù")

    runner.register("index_turn", broken)
    await enqueue(sessionmaker, "index_turn", {}, key="m1", max_attempts=2)
    assert await runner.run_once()
    [job] = await _jobs(sessionmaker)
    assert job.status == "queued" and job.attempts == 1 and "Qdrant giù" in job.last_error
    assert not await runner.run_once()  # aspetta il backoff
    async with sessionmaker() as session:
        row = await session.get(Job, job.id)
        assert row is not None
        row.run_after = jobs_module.utcnow()
        await session.commit()
    assert await runner.run_once()
    [job] = await _jobs(sessionmaker)
    assert job.status == "failed" and job.attempts == 2
    assert backoff(1).total_seconds() == 30 and backoff(3).total_seconds() == 480
    assert await runner.retry_failed() == 1
    assert (await _jobs(sessionmaker))[0].status == "queued"


async def test_chat_preempts_background_and_job_returns_to_queue(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    activity = Activity()
    runner = JobRunner(sessionmaker, activity, quiet_s=0, poll_s=0.05)
    started, finished = asyncio.Event(), []

    async def slow(_payload: dict[str, Any]) -> None:
        started.set()
        await asyncio.sleep(5)
        finished.append(True)

    runner.register("extract_memory", slow)
    await enqueue(sessionmaker, "extract_memory", {}, key="c1")
    work = asyncio.create_task(runner.run_once())
    await asyncio.wait_for(started.wait(), 2)
    async with activity.busy("chat"):  # parte la chat: il lavoro cede la GPU
        await asyncio.wait_for(work, 2)
    [job] = await _jobs(sessionmaker)
    assert not finished and job.status == "queued" and job.attempts == 0


async def test_background_waits_for_quiet() -> None:
    activity = Activity()
    async with activity.busy("chat"):
        waiting = asyncio.create_task(activity.wait_for_quiet(0.2))
        await asyncio.sleep(0.1)
        assert not waiting.done()  # chat attiva: il background aspetta
    await asyncio.sleep(0.05)
    assert not waiting.done()  # chat appena finita: aspetta ancora il silenzio
    await asyncio.wait_for(waiting, 1)


async def test_restart_requeues_running_jobs(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        session.add(Job(kind="index_workspace", key="w", status="running", attempts=1))
        await session.commit()
    runner = JobRunner(sessionmaker, Activity(), quiet_s=0)
    await runner.start()
    await runner.stop()
    assert (await _jobs(sessionmaker))[0].status == "queued"


async def test_jobs_endpoint(client: httpx.AsyncClient, provider: FakeProvider) -> None:
    body = (await client.get("/jobs")).json()
    assert body["jobs"] == [] and "background_allowed" in body["gpu"]


async def test_stop_with_a_running_job_does_not_hang(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """Spegnimento (o ricarica) mentre un lavoro gira: si ferma subito e il lavoro riparte dopo."""
    runner = JobRunner(sessionmaker, Activity(), quiet_s=0, poll_s=0.05)
    started = asyncio.Event()

    async def slow(_payload: dict[str, Any]) -> None:
        started.set()
        await asyncio.sleep(30)

    runner.register("index_workspace", slow)
    await enqueue(sessionmaker, "index_workspace", {}, key="w")
    await runner.start()
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(runner.stop(), 2)
    restarted = JobRunner(sessionmaker, Activity(), quiet_s=0)
    await restarted.start()
    await restarted.stop()
    assert (await _jobs(sessionmaker))[0].status == "queued"
