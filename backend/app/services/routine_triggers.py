"""Routine avviate da un evento nel workspace (oltre a quelle a orario).

- **commit**: parte a ogni nuovo commit (HEAD diverso dall'ultimo visto).
- **changes**: parte quando i file del workspace cambiano (diff e file nuovi rispetto a HEAD),
  dopo `QUIET` senza altre modifiche: un salvataggio dopo l'altro non la fa partire ogni volta.

Un controllo leggero ogni `INTERVAL_S` (un ciclo nel processo, non la coda: niente righe di
lavoro a ogni minuto) confronta lo stato git con `routine.trigger_state` e mette in coda
`routine_run` con il motivo. Al primo controllo (routine nuova, workspace cambiato, riavvio con
stato perso) registra solo lo stato attuale: niente avvii arretrati. Con l'arresto di emergenza
non parte niente.
"""

import asyncio
import contextlib
import hashlib
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Routine, Workspace, utcnow
from app.services.routines import EVENT_TRIGGERS
from app.workspace import git

log = logging.getLogger(__name__)

INTERVAL_S = 60
QUIET = timedelta(minutes=10)


def _commit_info(root: str) -> tuple[str | None, str]:
    head = git.head(root)
    if head is None:
        return None, ""
    try:
        subject = git.run_git(root, "log", "-1", "--format=%h %s").strip()
    except git.GitError:
        subject = head[:7]
    return head, subject


def _changes_hash(root: str) -> str | None:
    """Impronta delle modifiche non committate: diff rispetto a HEAD più i file nuovi."""
    try:
        diff = git.run_git(root, "diff", "HEAD", "--no-color", "--no-ext-diff")
        untracked = git.run_git(root, "ls-files", "--others", "--exclude-standard")
    except git.GitError:
        return None
    return hashlib.sha256(f"{diff}\0{untracked}".encode()).hexdigest()


def _aware(value: str) -> datetime:
    return datetime.fromisoformat(value)


def evaluate(
    schedule: str, state: dict[str, Any], observed: tuple[str | None, str], now: datetime
) -> tuple[dict[str, Any], str | None]:
    """(nuovo stato, motivo per partire o None). Funzione pura: la provano i test."""
    value, label = observed
    if value is None:
        return state, None  # niente git (o errore): si riprova al prossimo giro
    if schedule == "commit":
        if "head" not in state:
            return {"head": value}, None
        if value != state["head"]:
            return {"head": value}, f"nuovo commit {label}"
        return state, None
    # changes
    if "seen" not in state:
        return {"seen": value, "since": now.isoformat(), "fired": value}, None
    if value != state["seen"]:
        return {**state, "seen": value, "since": now.isoformat()}, None
    if value != state.get("fired") and now - _aware(state["since"]) >= QUIET:
        return {**state, "fired": value}, "file del workspace cambiati"
    return state, None


async def check_once(
    sessionmaker: async_sessionmaker[AsyncSession], jobs: Any, now: datetime | None = None
) -> list[tuple[uuid.UUID, str]]:
    """Un giro di controllo: restituisce le routine messe in coda con il motivo."""
    from app.security import policy

    if policy.stop_active():
        return []
    now = now or utcnow()
    fired: list[tuple[uuid.UUID, str]] = []
    async with sessionmaker() as session:
        rows = list(
            await session.scalars(
                select(Routine).where(
                    Routine.enabled.is_(True),
                    Routine.schedule.in_(EVENT_TRIGGERS),
                    Routine.workspace_id.is_not(None),
                )
            )
        )
        for routine in rows:
            workspace = await session.get(Workspace, routine.workspace_id)
            if workspace is None:
                continue
            if routine.schedule == "commit":
                observed = await asyncio.to_thread(_commit_info, workspace.root_path)
            else:
                observed = (await asyncio.to_thread(_changes_hash, workspace.root_path), "")
            state, reason = evaluate(
                routine.schedule, dict(routine.trigger_state or {}), observed, now
            )
            if state != (routine.trigger_state or {}):
                routine.trigger_state = state
            if reason and routine.last_status not in ("running", "queued"):
                routine.last_status = "queued"
                fired.append((routine.id, reason))
        await session.commit()
    for routine_id, reason in fired:
        log.info("Routine %s avviata: %s", routine_id, reason)
        if jobs is not None:
            await jobs.enqueue(
                "routine_run", {"routine_id": str(routine_id), "reason": reason},
                key=str(routine_id), max_attempts=3,
            )  # fmt: skip
    return fired


class RoutineTriggers:
    """Il ciclo dei controlli, avviato e fermato con l'app."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], jobs: Any) -> None:
        self.sessionmaker = sessionmaker
        self.jobs = jobs
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(INTERVAL_S)
            try:
                await check_once(self.sessionmaker, self.jobs)
            except Exception:  # noqa: BLE001 — un giro andato male non ferma i successivi
                log.exception("Controllo delle routine a evento non riuscito")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
