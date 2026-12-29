"""Assistente proattivo: spento di default, briefing dai dati, azioni solo su conferma."""

import uuid
from datetime import timedelta
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.assistant import service
from app.db.models import (
    Conversation,
    Fact,
    Job,
    Message,
    Routine,
    Task,
    TeamRun,
    TeamTask,
    ToolReceipt,
    utcnow,
)
from tests.conftest import FakeProvider
from tests.test_team import text_turn
from tests.test_team_resume import _team, plan, project  # noqa: F401 — fixture


async def test_off_by_default_and_scheduled_only_when_enabled(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    data = (await client.get("/assistant/briefing")).json()
    assert data["settings"]["enabled"] is False and data["briefing"] is None

    class Jobs:
        def __init__(self) -> None:
            self.queued: list[tuple[str, float]] = []

        async def enqueue(self, kind, payload, *, key, delay_s, max_attempts):  # noqa: ANN001, ANN202
            self.queued.append((kind, delay_s))

    jobs = Jobs()
    await service.schedule(sessionmaker, jobs)
    assert jobs.queued == []  # spento: niente in calendario
    async with sessionmaker() as session:
        await service.save_settings(session, {"enabled": True, "at_time": "07:15"})
    await service.schedule(sessionmaker, jobs)
    assert [k for k, _ in jobs.queued] == ["assistant_briefing"]
    assert 0 < jobs.queued[0][1] <= 86_400
    # Il lavoro della coda ad assistente spento non genera niente.
    async with sessionmaker() as session:
        await service.save_settings(session, {"enabled": False})
        session.add(Job(kind="assistant_briefing", key="daily", payload={}))
        await session.commit()
    await service.schedule(sessionmaker, None)
    async with sessionmaker() as session:
        assert await session.scalar(select(Job).where(Job.kind == "assistant_briefing")) is None
    await service.run_job(sessionmaker, None)
    assert (await client.get("/assistant/briefing")).json()["briefing"] is None
    bad = await client.put("/assistant/settings", json={"at_time": "25:00"})
    assert bad.status_code == 422


async def test_briefing_finds_what_needs_attention_and_writes_to_its_chat(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    project: Path,  # noqa: F811
) -> None:
    team = await _team(client, project)
    now = utcnow()
    async with sessionmaker() as session:
        run = TeamRun(team_id=uuid.UUID(team["id"]), request="Sistema il totale", status="stopped",
                      state={})  # fmt: skip
        session.add(run)
        await session.flush()
        session.add(TeamTask(run_id=run.id, agent_name="Max", section_name="Codice",
                             instruction="correggi", status="error"))  # fmt: skip
        session.add(TeamRun(team_id=uuid.UUID(team["id"]), request="Rivedi", status="done",
                            state={"verification": {"status": "contradicted",
                                   "label": "approvato ma contraddetto dalle prove",
                                   "evidence": ["$ npm test → uscita 1"]}}))  # fmt: skip
        session.add(
            ToolReceipt(key="k", tool="notion__create_page", content="", status="uncertain")
        )
        session.add(Routine(name="Notte", prompt="Controlla tutto", last_status="error",
                            last_error="Ollama non risponde"))  # fmt: skip
        session.add(Task(title="Aggiornare le dipendenze", created_at=now - timedelta(days=10)))
        due = (now - timedelta(days=1)).date().isoformat()
        session.add(Fact(kind="decision", content="Usiamo Postgres invece di SQLite",
                         details={"revisit_on": due}))  # fmt: skip
        await session.commit()
        run_id = run.id

    data = (await client.post("/assistant/briefing")).json()
    kinds = [i["kind"] for i in data["items"]]
    assert {"incomplete_run", "unverified", "uncertain_actions", "routine_error", "stale_tasks",
            "decision_revisit"} <= set(kinds)  # fmt: skip
    priorities = [i["priority"] for i in data["items"]]
    assert priorities == sorted(priorities, key=["alta", "media", "bassa", "info"].index)
    incomplete = next(i for i in data["items"] if i["kind"] == "incomplete_run")
    assert incomplete["action"] == {"kind": "resume_run", "team_id": team["id"],
                                    "run_id": str(run_id)}  # fmt: skip

    # Il briefing arriva nella chat dell'assistente (una sola, riusata).
    await client.post("/assistant/briefing")
    async with sessionmaker() as session:
        chats = list(await session.scalars(
            select(Conversation).where(Conversation.title == "Assistente · briefing")
        ))  # fmt: skip
        assert len(chats) == 1
        messages = list(await session.scalars(
            select(Message).where(Message.conversation_id == chats[0].id)
        ))  # fmt: skip
    assert len(messages) == 2 and "Briefing dell'assistente" in messages[0].content
    assert "Priorità alta" in messages[0].content

    # Ignorato: non compare più.
    assert (await client.post(f"/assistant/dismiss/{run_id}")).status_code == 204
    again = (await client.post("/assistant/briefing")).json()
    assert "incomplete_run" not in [i["kind"] for i in again["items"]]


async def test_resume_a_stopped_run_only_on_request(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    project: Path,  # noqa: F811
) -> None:
    team = await _team(client, project)
    async with sessionmaker() as session:
        run = TeamRun(team_id=uuid.UUID(team["id"]), request="Analizza", status="stopped",
                      plan_notes="", state={})  # fmt: skip
        session.add(run)
        await session.flush()
        agent = team["agents"][0]
        session.add(TeamTask(
            run_id=run.id, agent_id=uuid.UUID(agent["id"]), agent_name=agent["name"],
            section_name="x", instruction="Analizza il totale", status="error", output="Interrotto",
        ))  # fmt: skip
        await session.commit()
        run_id = run.id
    provider.turns = [text_turn("Analisi fatta."), text_turn("Sintesi.")]
    response = await client.post(f"/teams/{team['id']}/runs/{run_id}/resume")
    assert response.status_code == 202
    manager = client._transport.app.state.team_runs  # type: ignore[attr-defined]  # noqa: SLF001
    events = [e.event async for e in manager.subscribe(run_id)]
    assert events[-1] == "done"
    async with sessionmaker() as session:
        done = await session.get(TeamRun, run_id)
        task = await session.scalar(select(TeamTask).where(TeamTask.run_id == run_id))
    assert done is not None and done.status == "done" and (done.state or {})["manual_resumes"] == 1
    assert task is not None and task.output == "Analisi fatta."
    # Già finito: non si riprende.
    again = await client.post(f"/teams/{team['id']}/runs/{run_id}/resume")
    assert again.status_code == 409


# --- difetti emersi dalla revisione di RUNTIME_MAP.md -----------------------------------------


async def _stopped_run(  # noqa: ANN202
    sessionmaker,
    team,
    *,
    hours_ago: int = 0,
    state: dict | None = None,  # noqa: ANN001
):
    async with sessionmaker() as session:
        run = TeamRun(team_id=uuid.UUID(team["id"]), request="Analizza", status="stopped",
                      plan_notes="", state=state or {},
                      created_at=utcnow() - timedelta(hours=hours_ago))  # fmt: skip
        session.add(run)
        await session.flush()
        agent = team["agents"][0]
        session.add(TeamTask(
            run_id=run.id, agent_id=uuid.UUID(agent["id"]), agent_name=agent["name"],
            section_name="x", instruction="Analizza il totale", status="error", output="Interrotto",
        ))  # fmt: skip
        await session.commit()
        return run.id


async def test_resumed_runs_get_a_fresh_time_budget_and_a_spent_budget_is_cleared(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    project: Path,  # noqa: F811
) -> None:
    team = await _team(client, project)
    manager = None
    # D1: fermato due ore fa (oltre i 90 minuti del budget) e D2: budget già esaurito prima.
    cases: list[tuple[int, dict[str, str] | None]] = [
        (2, None),
        (0, {"budget": "400000 token usati su 400000"}),
    ]
    for hours_ago, state in cases:
        kwargs = {"hours_ago": hours_ago, "state": state}
        run_id = await _stopped_run(sessionmaker, team, hours_ago=hours_ago, state=state)
        provider.turns = [text_turn("Analisi fatta."), text_turn("Sintesi.")]
        assert (await client.post(f"/teams/{team['id']}/runs/{run_id}/resume")).status_code == 202
        manager = client._transport.app.state.team_runs  # type: ignore[attr-defined]  # noqa: SLF001
        events = [e.event async for e in manager.subscribe(run_id)]
        assert "budget" not in events, kwargs
        async with sessionmaker() as session:
            task = await session.scalar(select(TeamTask).where(TeamTask.run_id == run_id))
        assert task is not None and task.output == "Analisi fatta.", kwargs


async def test_a_chat_always_hears_how_the_delegated_run_ended(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    project: Path,  # noqa: F811
) -> None:
    from app.services.team.runner import _finish

    team = await _team(client, project)
    async with sessionmaker() as session:
        chat = Conversation(title="c", model="m")
        session.add(chat)
        await session.flush()
        run = TeamRun(team_id=uuid.UUID(team["id"]), request="x", status="running",
                      plan_notes="", state={"chat": str(chat.id)})  # fmt: skip
        session.add(run)
        await session.commit()
        chat_id, run_id = chat.id, run.id
    await _finish(sessionmaker, run_id, "stopped", None)  # Stop dell'utente
    await _finish(sessionmaker, run_id, "stopped", None)  # già chiuso: nessun secondo avviso
    async with sessionmaker() as session:
        messages = list(await session.scalars(
            select(Message).where(Message.conversation_id == chat_id)
        ))  # fmt: skip
    assert len(messages) == 1
    assert "fermato prima della fine" in messages[0].content and str(run_id) in messages[0].content


async def test_a_team_routine_retried_after_an_error_resumes_the_same_run(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    project: Path,  # noqa: F811
) -> None:
    from app.services import routines
    from app.services.jobs import current_job

    team = await _team(client, project)
    routine = (await client.post("/routines", json={
        "name": "Notte", "prompt": "Controlla il totale ogni notte.", "team_id": team["id"],
    })).json()  # fmt: skip
    job = uuid.uuid4()
    run_id = await _stopped_run(sessionmaker, team, state={
        "routine": routine["id"], "routine_job": str(job), "unattended": True,
        "budget": "esaurito",
    })  # fmt: skip
    async with sessionmaker() as session:
        row = await session.get(TeamRun, run_id)
        assert row is not None
        row.status = "error"
        await session.commit()
    provider.turns = [text_turn("Analisi fatta."), text_turn("Sintesi della notte.")]
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    token = current_job.set(job)
    try:
        report = await routines.run(
            uuid.UUID(routine["id"]), sessionmaker, registry, default_model="qwen3:8b",
            num_ctx=4096, max_steps=4, reschedule=False,
        )  # fmt: skip
    finally:
        current_job.reset(token)
    assert report == "Sintesi della notte."
    async with sessionmaker() as session:
        runs = list(await session.scalars(select(TeamRun)))
    assert [r.id for r in runs] == [run_id]  # nessun lavoro nuovo: stesse ricevute
    assert runs[0].status == "done"


async def test_run_detail_keeps_conflicts_and_activity_shows_queued_routine_runs(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    project: Path,  # noqa: F811
) -> None:
    team = await _team(client, project)
    conflicts = [{"path": "src/budget.ts", "agents": ["Max", "Ada"]}]
    async with sessionmaker() as session:
        done = TeamRun(team_id=uuid.UUID(team["id"]), request="x", status="done",
                       plan_notes="", state={"conflicts": conflicts})  # fmt: skip
        queued = TeamRun(team_id=uuid.UUID(team["id"]), request="y", status="running",
                         plan_notes="", state={"routine": "r", "unattended": True})  # fmt: skip
        session.add_all([done, queued])
        await session.commit()
        done_id, queued_id = done.id, queued.id
    detail = (await client.get(f"/teams/{team['id']}/runs/{done_id}")).json()
    assert detail["conflicts"] == conflicts
    runs = (await client.get("/activity")).json()["team_runs"]
    assert next(r for r in runs if r["id"] == str(queued_id))["phase"] == "queued"
