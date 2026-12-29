"""Coda dei lavori in background su Postgres (piano, evoluzione 2).

- `enqueue` aggiunge un lavoro; con una `key` non si duplica: se lo stesso lavoro è già in
  coda se ne aggiorna l'orario (utile per l'estrazione dopo l'ultimo messaggio).
- `JobRunner` prende un lavoro alla volta, in ordine di priorità e orario, solo quando chat e
  tavolo sono fermi (`gpu.activity`). Se la chat riparte, il lavoro in corso si interrompe e
  torna in coda senza contare come tentativo.
- Un errore riprova con attesa crescente (30 s, 2 min, 8 min…) fino a `max_attempts`; poi il
  lavoro resta «failed» con l'errore, visibile nel Monitor.
- All'avvio i lavori rimasti «running» (backend fermato a metà) tornano in coda.
"""

import asyncio
import contextlib
import contextvars
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Job, utcnow
from app.system import gpu

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[object]]

# Priorità: più basso = prima.
PRIORITY = {
    "routine_run": 1,
    "index_workspace": 2,
    "extract_memory": 3,
    "index_turn": 4,
    "backfill_turns": 6,
    "run_titles": 6,
    "memory_hygiene": 7,
}
JOB_TIMEOUT_S = 1800
KEEP_DONE = timedelta(days=3)


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(30 * 4 ** max(attempts - 1, 0), 3600))


def _aware(value: datetime) -> datetime:
    from datetime import UTC

    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def enqueue(
    sessionmaker: async_sessionmaker[AsyncSession],
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    key: str = "",
    delay_s: float = 0,
    max_attempts: int = 4,
) -> uuid.UUID:
    run_after = utcnow() + timedelta(seconds=delay_s)
    async with sessionmaker() as session:
        if key:
            if session.get_bind().dialect.name == "postgresql":
                # Cercare e poi inserire non basta: richieste insieme creerebbero doppioni.
                lock = func.hashtext(f"job:{kind}:{key}")
                await session.execute(select(func.pg_advisory_xact_lock(lock)))
            existing = await session.scalar(
                select(Job).where(Job.kind == kind, Job.key == key, Job.status == "queued")
            )
            if existing is not None:
                existing.payload, existing.run_after = payload or {}, run_after
                await session.commit()
                return existing.id
        job = Job(
            kind=kind,
            key=key,
            payload=payload or {},
            priority=PRIORITY.get(kind, 5),
            run_after=run_after,
            max_attempts=max_attempts,
        )
        session.add(job)
        await session.commit()
        return job.id


# Il lavoro in esecuzione (stesso id tra un tentativo e l'altro): i gestori lo usano come ambito
# delle azioni esterne che non devono ripetersi (routine).
current_job: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "current_job", default=None
)


class Preempted(Exception):  # noqa: N818 — non è un errore: il lavoro cede il posto
    pass


class JobRunner:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        activity: gpu.Activity | None = None,
        *,
        poll_s: float = 2.0,
        quiet_s: float = gpu.QUIET_S,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.activity = activity or gpu.activity
        self.handlers: dict[str, Handler] = {}
        # Lavori che si possono interrompere e rifare (idempotenti).
        self.preemptible: set[str] = set()
        self.poll_s, self.quiet_s = poll_s, quiet_s
        self._task: asyncio.Task[None] | None = None
        self._running: tuple[uuid.UUID, str, asyncio.Task[object]] | None = None
        self._preempted: set[uuid.UUID] = set()
        self._wake = asyncio.Event()
        self._pending: set[asyncio.Task[uuid.UUID]] = set()
        self.paused = False
        self.activity.on_interactive.append(self.preempt)

    def register(self, kind: str, handler: Handler, *, preemptible: bool = True) -> None:
        self.handlers[kind] = handler
        if preemptible:
            self.preemptible.add(kind)

    async def enqueue(
        self, kind: str, payload: dict[str, Any] | None = None, **kw: Any
    ) -> uuid.UUID:
        job_id = await enqueue(self.sessionmaker, kind, payload, **kw)
        self._wake.set()
        return job_id

    def schedule(self, kind: str, payload: dict[str, Any] | None = None, **kw: Any) -> None:
        """Da codice sincrono: accoda senza aspettare."""
        task = asyncio.create_task(self.enqueue(kind, payload, **kw))
        self._pending.add(task)
        task.add_done_callback(self._queued)

    def _queued(self, task: asyncio.Task[uuid.UUID]) -> None:
        self._pending.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.warning("Lavoro non accodato: %s", task.exception())

    # --- ciclo ---------------------------------------------------------------------------

    async def start(self) -> None:
        async with self.sessionmaker() as session:
            await session.execute(
                update(Job).where(Job.status == "running").values(status="queued")
            )
            await session.commit()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        with contextlib.suppress(ValueError):
            self.activity.on_interactive.remove(self.preempt)
        if self._running:
            self._preempted.add(self._running[0])
            self._running[2].cancel()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

    def preempt(self) -> None:
        """La chat o il tavolo sono partiti: il lavoro interrompibile in corso cede la GPU."""
        if self._running and self._running[1] in self.preemptible:
            self._preempted.add(self._running[0])
            self._running[2].cancel()

    async def _loop(self) -> None:
        while True:
            try:
                if self.paused:
                    await asyncio.sleep(self.poll_s)
                    continue
                await self.activity.wait_for_quiet(self.quiet_s)
                if not await self.run_once():
                    self._wake.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), self.poll_s)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — il ciclo non deve mai fermarsi
                log.exception("Coda dei lavori")
                await asyncio.sleep(self.poll_s)

    async def _claim(self) -> Job | None:
        async with self.sessionmaker() as session:
            job = await session.scalar(
                select(Job)
                .where(Job.status == "queued", Job.run_after <= utcnow())
                .order_by(Job.priority, Job.run_after)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.status, job.started_at = "running", utcnow()
            job.attempts += 1
            await session.commit()
            await session.refresh(job)
            session.expunge(job)
            return job

    async def run_once(self) -> bool:
        """Esegue il prossimo lavoro pronto. False se non ce n'erano."""
        job = await self._claim()
        if job is None:
            return False
        handler = self.handlers.get(job.kind)
        error: str | None = None
        preempted = False
        if handler is None:
            error = f"Nessun gestore per «{job.kind}»"
        else:

            async def body() -> object:
                async with self.activity.busy("background"):
                    return await asyncio.wait_for(handler(job.payload), JOB_TIMEOUT_S)

            token = current_job.set(job.id)
            task = asyncio.create_task(body())  # copia il contesto: il gestore vede il lavoro
            current_job.reset(token)
            self._running = (job.id, job.kind, task)
            try:
                await task
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if job.id not in self._preempted or (me is not None and me.cancelling()):
                    # È il ciclo stesso a fermarsi (spegnimento): il lavoro torna in coda
                    # all'avvio successivo (resta «running» e start() lo rimette in coda).
                    raise
                preempted = True
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"[:2000]
            finally:
                self._running = None
                self._preempted.discard(job.id)
        await self._finish(job, error, preempted)
        return True

    async def _finish(self, job: Job, error: str | None, preempted: bool) -> None:
        async with self.sessionmaker() as session:
            row = await session.get(Job, job.id)
            if row is None:  # tolto nel frattempo (reset)
                return
            if preempted:
                row.status, row.attempts = "queued", max(row.attempts - 1, 0)
                row.run_after = utcnow()
            elif error is None:
                row.status, row.finished_at, row.last_error = "done", utcnow(), ""
            elif row.attempts < row.max_attempts:
                row.status, row.last_error = "queued", error
                row.run_after = utcnow() + backoff(row.attempts)
                log.warning("Lavoro %s (%s) fallito, riprovo: %s", row.kind, row.key, error)
            else:
                row.status, row.finished_at, row.last_error = "failed", utcnow(), error
                log.error("Lavoro %s (%s) fallito definitivamente: %s", row.kind, row.key, error)
            await session.execute(
                delete(Job).where(Job.status == "done", Job.finished_at < utcnow() - KEEP_DONE)
            )
            await session.commit()

    # --- stato ---------------------------------------------------------------------------

    async def summary(self) -> dict[str, Any]:
        async with self.sessionmaker() as session:
            counts = dict(
                (await session.execute(select(Job.status, func.count()).group_by(Job.status))).all()
            )
            recent = list(
                await session.scalars(
                    select(Job)
                    .where(Job.status.in_(("queued", "running", "failed")))
                    .order_by(Job.status.desc(), Job.priority, Job.run_after)
                    .limit(20)
                )
            )
        return {
            "counts": {s: int(counts.get(s, 0)) for s in ("queued", "running", "done", "failed")},
            "paused": self.paused,
            "gpu": self.activity.snapshot(),
            "jobs": [
                {
                    "id": str(j.id),
                    "kind": j.kind,
                    "key": j.key,
                    "status": j.status,
                    "attempts": j.attempts,
                    "max_attempts": j.max_attempts,
                    "run_after": _aware(j.run_after).isoformat(),
                    "last_error": j.last_error,
                }
                for j in recent
            ],
        }

    async def retry_failed(self) -> int:
        async with self.sessionmaker() as session:
            result = await session.execute(
                update(Job)
                .where(Job.status == "failed")
                .values(status="queued", attempts=0, run_after=utcnow())
            )
            await session.commit()
        self._wake.set()
        return int(getattr(result, "rowcount", 0) or 0)

    async def clear(self) -> None:
        """Toglie tutti i lavori (reset): quello in corso viene interrotto."""
        if self._running:
            self._preempted.add(self._running[0])
            self._running[2].cancel()
        async with self.sessionmaker() as session:
            await session.execute(delete(Job))
            await session.commit()


_runner: JobRunner | None = None


def get_jobs() -> JobRunner | None:
    return _runner


def set_jobs(runner: JobRunner | None) -> None:
    global _runner  # noqa: PLW0603
    _runner = runner
