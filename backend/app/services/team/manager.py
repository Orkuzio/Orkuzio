"""Lavori del tavolo in background: non dipendono dalla pagina aperta e riprendono dopo un riavvio.

- `start` registra il lavoro e lo esegue in un task del processo; gli eventi vanno in un buffer
  numerato (`seq` dentro i dati di ogni evento) a cui ci si può collegare e ricollegare.
- Chiudere la pagina non ferma il lavoro: per fermarlo c'è `stop`.
- `shutdown` (spegnimento del backend) interrompe i lavori senza chiuderli: restano «running».
- `resume_all` all'avvio li riprende dai compiti non finiti (al massimo `MAX_RESUMES` volte, per
  non ripartire all'infinito se è proprio il lavoro a far cadere il processo).
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from fastapi.sse import ServerSentEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import TeamRun, TeamTask
from app.llm.base import ModelProvider
from app.services.team.prompts import _event
from app.services.team.runner import _finish, create_run, execute_run
from app.system import gpu

log = logging.getLogger(__name__)

MAX_RESUMES = 3
# Eventi tenuti in memoria per chi si ricollega (i token sono tanti: oltre si tengono gli ultimi).
MAX_BUFFER = 20_000
KEEP_FINISHED_S = 600


@dataclass
class LiveRun:
    run_id: uuid.UUID
    team_id: uuid.UUID
    events: list[ServerSentEvent] = field(default_factory=list)
    seq: int = 0
    phase: str = "planning"
    finished: bool = False
    # Domanda sul cloud in attesa: chi si collega dopo la riceve comunque.
    consent_request: ServerSentEvent | None = None
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task[None] | None = None

    async def push(self, event: ServerSentEvent) -> None:
        self.seq += 1
        data = event.data if isinstance(event.data, dict) else {}
        numbered = ServerSentEvent(data={**data, "seq": self.seq}, event=event.event)
        if event.event == "phase":
            self.phase = str(data.get("phase", self.phase))
        elif event.event == "consent_request":
            self.consent_request = numbered
        elif event.event == "consent":
            self.consent_request = None
        self.events.append(numbered)
        if len(self.events) > MAX_BUFFER:
            del self.events[: len(self.events) - MAX_BUFFER]
        async with self.changed:
            self.changed.notify_all()

    async def close(self) -> None:
        self.finished = True
        self.consent_request = None
        async with self.changed:
            self.changed.notify_all()


def _seq(event: ServerSentEvent) -> int:
    return int(event.data.get("seq", 0)) if isinstance(event.data, dict) else 0


class TeamRunManager:
    def __init__(
        self,
        provider: ModelProvider,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        num_ctx: int | None = None,
        max_steps: int = 12,
        max_tokens: int | None = None,
        max_tasks: int | None = None,
    ) -> None:
        self.provider = provider
        self.sessionmaker = sessionmaker
        self.num_ctx = num_ctx
        self.max_steps = max_steps
        self.max_tokens = max_tokens
        self.max_tasks = max_tasks
        self.live: dict[uuid.UUID, LiveRun] = {}
        self.shutting_down = False

    # --- avvio, ripresa, arresto ---------------------------------------------------------

    async def start(
        self,
        team_id: uuid.UUID,
        request: str,
        attachment_ids: list[str] | None = None,
        *,
        simulate: bool = False,
        state: dict[str, Any] | None = None,
    ) -> uuid.UUID | None:
        run_id = await create_run(self.sessionmaker, team_id, request, attachment_ids, state)
        if run_id is not None:
            self._launch(run_id, team_id, resume=False, simulate=simulate)
        return run_id

    async def execute_planned(self, run_id: uuid.UUID) -> bool:
        """Esegue un piano simulato così com'è (senza ripianificare)."""
        async with self.sessionmaker() as session:
            run = await session.get(TeamRun, run_id)
            live = self.live.get(run_id)
            if run is None or run.status != "planned" or (live is not None and not live.finished):
                return False
            run.status = "running"
            team_id = run.team_id
            await session.commit()
        self._launch(run_id, team_id, resume=False)
        return True

    async def revise_planned(self, team_id: uuid.UUID, run_id: uuid.UUID, feedback: str) -> None:
        """Il coordinatore rifà il piano con il commento dell'utente; poi torna da approvare."""
        from app.services.team.plan_review import prepare_revision

        live = self.live.get(run_id)
        if live is not None and not live.finished:
            from app.services.team.plan_review import PlanError

            raise PlanError("Il piano si sta già preparando")
        async with self.sessionmaker() as session:
            await prepare_revision(session, team_id, run_id, feedback)
        self._launch(run_id, team_id, resume=False, simulate=True)

    def _launch(
        self, run_id: uuid.UUID, team_id: uuid.UUID, *, resume: bool, simulate: bool = False
    ) -> LiveRun:
        self.live.pop(run_id, None)
        live = LiveRun(run_id, team_id)
        self.live[run_id] = live
        live.task = asyncio.create_task(self._execute(live, resume=resume, simulate=simulate))
        return live

    async def _execute(self, live: LiveRun, *, resume: bool, simulate: bool = False) -> None:
        try:
            async with gpu.activity.busy("team"):
                async for event in execute_run(
                    self.provider, self.sessionmaker, live.run_id, resume=resume,
                    num_ctx=self.num_ctx, max_steps=self.max_steps,
                    shutting_down=lambda: self.shutting_down,
                    max_tokens=self.max_tokens, max_tasks=self.max_tasks, simulate=simulate,
                ):  # fmt: skip
                    await live.push(event)
        except asyncio.CancelledError:
            if not self.shutting_down:
                await live.push(_event("stopped", run_id=str(live.run_id)))
        except Exception as exc:  # noqa: BLE001 — un errore inatteso chiude il lavoro, non il processo
            log.exception("Lavoro del tavolo %s fallito", live.run_id)
            await _finish(self.sessionmaker, live.run_id, "error", str(exc))
            await live.push(_event("error", message=f"Errore inatteso: {exc}"))
        finally:
            await live.close()
            # Chi si ricollega subito dopo la fine trova ancora gli ultimi eventi.
            asyncio.get_running_loop().call_later(KEEP_FINISHED_S, self._forget, live)

    def _forget(self, live: LiveRun) -> None:
        if self.live.get(live.run_id) is live:
            del self.live[live.run_id]

    async def resume(self, run_id: uuid.UUID) -> bool:
        """Riprende un lavoro fermato o in errore (su richiesta dell'utente): i compiti non
        riusciti ripartono, quelli finiti restano; i tentativi precedenti restano nello storico."""
        async with self.sessionmaker() as session:
            run = await session.get(TeamRun, run_id)
            live = self.live.get(run_id)
            if run is None or run.status not in ("stopped", "error", "done"):
                return False
            if live is not None and not live.finished:
                return False
            tasks = list(await session.scalars(
                select(TeamTask).where(TeamTask.run_id == run_id, TeamTask.status == "error")
            ))  # fmt: skip
            if run.status == "done" and not tasks:
                return False  # finito e tutto riuscito: niente da riprendere
            for task in tasks:
                task.status = "pending"
            run.status, run.error = "running", None
            # Ripresa voluta dall'utente: un budget esaurito prima non blocca i compiti ripresi
            # (il tempo riparte comunque da questa esecuzione).
            state = {k: v for k, v in (run.state or {}).items() if k != "budget"}
            run.state = {**state, "manual_resumes": int(state.get("manual_resumes", 0)) + 1}
            team_id = run.team_id
            await session.commit()
        self._launch(run_id, team_id, resume=True)
        return True

    async def stop(self, run_id: uuid.UUID) -> bool:
        live = self.live.get(run_id)
        if live is None or live.task is None or live.task.done():
            return False
        live.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await live.task
        return True

    async def stop_all(self) -> int:
        """Arresto di emergenza: ferma (e chiude) tutti i lavori in corso."""
        running = [r for r, live in self.live.items() if not live.finished]
        for run_id in running:
            await self.stop(run_id)
        return len(running)

    async def shutdown(self) -> None:
        """Spegnimento: i lavori si interrompono ma restano «running», da riprendere."""
        self.shutting_down = True
        tasks = [live.task for live in self.live.values() if live.task and not live.task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def resume_all(self, *, emergency_stop: bool = False) -> list[uuid.UUID]:
        """All'avvio: riprende i lavori rimasti «running» (o li chiude, vedi sotto)."""
        async with self.sessionmaker() as session:
            runs = list(await session.scalars(select(TeamRun).where(TeamRun.status == "running")))
            stale = [(r.id, r.team_id, dict(r.state or {})) for r in runs]
        resumed = []
        for run_id, team_id, state in stale:
            if run_id in self.live or state.get("routine"):
                continue  # i lavori delle routine li riprende la coda, con la routine
            attempts = int(state.get("resumes", 0))
            if emergency_stop:
                await _finish(self.sessionmaker, run_id, "stopped", "Arresto di emergenza attivo")
                continue
            if attempts >= MAX_RESUMES:
                message = f"Interrotto {attempts} volte durante l'esecuzione: non lo riprendo"
                await _finish(self.sessionmaker, run_id, "error", message)
                continue
            async with self.sessionmaker() as session:
                row = await session.get(TeamRun, run_id)
                assert row is not None
                row.state = {**state, "resumes": attempts + 1}
                await session.commit()
            self._launch(run_id, team_id, resume=True)
            resumed.append(run_id)
        if resumed:
            log.info("Ripresi %d lavori del tavolo", len(resumed))
        return resumed

    # --- eventi ------------------------------------------------------------------------

    def status(self, run_id: uuid.UUID) -> dict[str, Any] | None:
        """Per chi apre un lavoro in corso: a che punto è il flusso degli eventi."""
        live = self.live.get(run_id)
        if live is None or live.finished:
            return None
        return {"seq": live.seq, "phase": live.phase}

    async def subscribe(self, run_id: uuid.UUID, after: int = 0) -> AsyncIterator[ServerSentEvent]:
        """Gli eventi dopo `after`, poi quelli nuovi fino alla fine del lavoro."""
        live = self.live.get(run_id)
        if live is None:
            return
        last = after
        if live.consent_request is not None and _seq(live.consent_request) <= after:
            yield live.consent_request  # la domanda resta da rispondere
        while True:
            pending = [e for e in live.events if _seq(e) > last]
            for event in pending:
                last = _seq(event)
                yield event
            if live.finished and not [e for e in live.events if _seq(e) > last]:
                return
            async with live.changed:
                if live.seq == last and not live.finished:
                    await live.changed.wait()


_manager: TeamRunManager | None = None


def get_manager() -> TeamRunManager | None:
    return _manager


def set_manager(manager: TeamRunManager | None) -> None:
    global _manager
    _manager = manager
