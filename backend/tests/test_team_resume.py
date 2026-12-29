"""Lavori del tavolo in background: pagina chiusa, Stop, spegnimento e ripresa all'avvio."""

import asyncio
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import EditProposal, TeamRun, TeamTask
from app.services.team.manager import MAX_RESUMES, TeamRunManager
from tests.conftest import FakeProvider, parse_sse, tool_turn
from tests.test_team import plan, text_turn


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "energy"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = (a, b) => a - b;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


def _gate(provider: FakeProvider, block_at: int) -> tuple[asyncio.Event, asyncio.Event]:
    """Dalla chiamata `block_at` (0-based) il modello si ferma finché `release` non scatta."""
    original = provider.chat_stream
    reached, release = asyncio.Event(), asyncio.Event()

    async def gated(model, messages, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if len(provider.calls) >= block_at and not release.is_set():
            reached.set()
            await release.wait()
        async for event in original(model, messages, **kwargs):
            yield event

    provider.chat_stream = gated  # type: ignore[method-assign]
    return reached, release


def _manager(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> TeamRunManager:
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    return TeamRunManager(registry, sessionmaker)


async def _team(client: httpx.AsyncClient, project: Path) -> dict:
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    return (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()


async def _run(
    sessionmaker: async_sessionmaker[AsyncSession], run_id
) -> tuple[TeamRun, list[TeamTask]]:  # noqa: ANN001
    async with sessionmaker() as session:
        run = await session.get(TeamRun, run_id)
        tasks = list(await session.scalars(
            select(TeamTask).where(TeamTask.run_id == run_id).order_by(TeamTask.position)
        ))  # fmt: skip
    assert run is not None
    return run, tasks


async def test_nobody_watching_does_not_stop_the_run_and_it_can_be_reattached(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    team = await _team(client, project)
    provider.turns = [plan(("Leo", "Analizza")), text_turn("Analisi fatta."), text_turn("Sintesi.")]
    reached, release = _gate(provider, 1)  # si ferma su Leo
    manager = _manager(client, sessionmaker)
    client._transport.app.state.team_runs = manager  # type: ignore[attr-defined]  # noqa: SLF001
    run_id = await manager.start(uuid.UUID(team["id"]), "x")  # nessuna pagina collegata
    await asyncio.wait_for(reached.wait(), 5)
    live = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()["live"]
    assert live is not None and live["phase"] == "working" and live["seq"] > 1
    release.set()
    events = parse_sse(
        (await client.get(f"/teams/{team['id']}/runs/{run_id}/events", params={"after": 1})).text
    )
    assert events[0][1]["seq"] == 2 and events[-1][0] == "done"
    run, tasks = await _run(sessionmaker, run_id)
    assert run.status == "done" and tasks[0].output == "Analisi fatta."
    assert (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()["live"] is None


async def test_stop_closes_the_run(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    team = await _team(client, project)
    provider.turns = [plan(("Leo", "Analizza"))]
    reached, _ = _gate(provider, 1)
    started = asyncio.create_task(
        client.post(f"/teams/{team['id']}/runs", json={"request": "Come funziona il totale?"})
    )
    await asyncio.wait_for(reached.wait(), 5)
    async with sessionmaker() as session:
        run_id = await session.scalar(select(TeamRun.id))
    assert (await client.post(f"/teams/{team['id']}/runs/{run_id}/stop")).status_code == 204
    names = [n for n, _ in parse_sse((await started).text)]
    assert names[-1] == "stopped"
    run, tasks = await _run(sessionmaker, run_id)
    assert run.status == "stopped" and [t.status for t in tasks] == ["error"]
    assert [a["status"] for a in tasks[0].attempts or []] == ["stopped"]
    assert (await client.post(f"/teams/{team['id']}/runs/{run_id}/stop")).status_code == 409


async def test_restart_resumes_from_the_unfinished_task(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    team = await _team(client, project)
    provider.turns = [
        plan(("Leo", "Analizza il totale"), ("Max", "Correggi il totale")),
        text_turn("Il totale sottrae invece di sommare."),
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b"),
    ]
    reached, _ = _gate(provider, 3)  # Max ha proposto la modifica, poi il backend si spegne
    first = _manager(client, sessionmaker)
    run_id = await first.start(uuid.UUID(team["id"]), "Sistema il totale")
    assert run_id is not None
    await asyncio.wait_for(reached.wait(), 5)
    await first.shutdown()

    run, tasks = await _run(sessionmaker, run_id)
    assert run.status == "running"  # non chiuso: verrà ripreso
    assert [t.status for t in tasks] == ["done", "running", "pending"]  # poi la revisione
    async with sessionmaker() as session:
        stale = await session.scalar(select(EditProposal))
    assert stale is not None and stale.status == "pending"

    # Nuovo avvio: Leo non lavora di nuovo, Max rifà il suo compito.
    provider.chat_stream = type(provider).chat_stream.__get__(provider)  # type: ignore[method-assign]
    provider.calls.clear()
    provider.turns = [
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b"),
        text_turn("Ho corretto il totale."),
        text_turn("Va bene.\nESITO: OK"),  # la revisione aggiunta dopo chi scrive
        text_turn("Riepilogo finale."),
    ]
    second = _manager(client, sessionmaker)
    assert await second.resume_all() == [run_id]
    events = [e async for e in second.subscribe(run_id)]
    names = [e.event for e in events]
    assert "resumed" in names and names[-1] == "done"
    resumed = next(e.data for e in events if e.event == "resumed")
    assert resumed["discarded"] == 1
    assert len(provider.calls) == 4  # Max (2 passi) + revisione + sintesi: niente piano né Leo
    max_prompt = provider.calls[0]["messages"][-1].content
    assert "Il totale sottrae invece di sommare." in max_prompt
    # Ripresa precisa: sa cosa aveva già fatto il tentativo interrotto.
    assert "Ripresa: un tentativo precedente" in max_prompt
    assert "propose_edit(src/budget.ts)" in max_prompt

    run, tasks = await _run(sessionmaker, run_id)
    assert run.status == "done" and (run.summary or "").endswith("Riepilogo finale.")
    assert run.state is not None and run.state["resumes"] == 1
    assert [t.output for t in tasks][:2] == [
        "Il totale sottrae invece di sommare.",
        "Ho corretto il totale.",
    ]
    async with sessionmaker() as session:
        statuses = sorted(p.status for p in await session.scalars(select(EditProposal)))
    assert statuses == ["pending", "rejected"]  # la proposta interrotta è scartata, una sola resta
    # Storico dei tentativi (Execution): Leo uno, Max due (l'interrotto con la sua conversazione).
    assert [len(t.attempts or []) for t in tasks] == [1, 2, 1]  # poi la revisione
    interrupted, retried = tasks[1].attempts or []
    assert interrupted["status"] == "interrupted" and interrupted["conversation_id"]
    assert retried["status"] == "done" and retried["conversation_id"] == str(
        tasks[1].conversation_id
    )
    assert interrupted["execution"] != retried["execution"]


async def test_runs_that_keep_failing_or_emergency_stop_are_not_resumed(
    client: httpx.AsyncClient,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    team = await _team(client, project)
    async with sessionmaker() as session:
        tired = TeamRun(team_id=uuid.UUID(team["id"]), request="a", state={"resumes": MAX_RESUMES})
        fresh = TeamRun(team_id=uuid.UUID(team["id"]), request="b", state={})
        session.add_all([tired, fresh])
        await session.commit()
        tired_id, fresh_id = tired.id, fresh.id
    manager = _manager(client, sessionmaker)
    assert await manager.resume_all(emergency_stop=True) == []
    tired_run, _ = await _run(sessionmaker, tired_id)
    fresh_run, _ = await _run(sessionmaker, fresh_id)
    assert fresh_run.status == "stopped" and "emergenza" in (fresh_run.error or "")
    assert tired_run.status == "stopped"  # anche lui: con l'arresto attivo non riparte niente

    async with sessionmaker() as session:
        again = TeamRun(team_id=uuid.UUID(team["id"]), request="c", state={"resumes": MAX_RESUMES})
        session.add(again)
        await session.commit()
        again_id = again.id
    assert await manager.resume_all() == []
    again_run, _ = await _run(sessionmaker, again_id)
    assert again_run.status == "error" and "Interrotto" in (again_run.error or "")


async def test_activity_collects_runs_proposals_and_routines(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    team = await _team(client, project)
    provider.turns = [
        plan(("Max", "Correggi il totale")),
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b"),
        text_turn("Proposta fatta."),
        text_turn("Va bene.\nESITO: OK"),  # la revisione aggiunta dopo chi scrive
        text_turn("Sintesi."),
    ]
    await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema il totale"})
    data = (await client.get("/activity")).json()
    assert data["counts"]["running"] == 0 and data["counts"]["to_approve"] == 1
    run = data["team_runs"][0]
    assert run["team"] == "Squadra" and run["status"] == "done"
    assert (run["tasks_done"], run["tasks_total"]) == (2, 2)
    pending = data["pending_proposals"][0]
    assert pending["path"] == "src/budget.ts" and pending["workspace_name"] == "E"
    assert pending["source"]["kind"] == "team" and pending["source"]["run_id"] == run["id"]
    assert pending["source"]["title"].startswith("Max: Sistema il totale")

    await client.post(f"/proposals/{pending['id']}/apply")
    data = (await client.get("/activity")).json()
    assert data["pending_proposals"] == []
    assert data["applied_proposals"][0]["revertible"] is True


async def test_a_routine_can_be_run_by_the_team_without_anyone_watching(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from app.db.models import Message, Routine
    from app.services import routines

    team = await _team(client, project)
    created = await client.post("/routines", json={
        "name": "Controllo totale", "prompt": "Controlla che il totale sommi le voci.",
        "team_id": team["id"],
    })  # fmt: skip
    assert created.status_code == 201
    routine = created.json()
    assert routine["team_id"] == team["id"]
    assert routine["workspace_id"] == team["workspace_id"]  # il workspace è quello del tavolo
    provider.turns = [
        plan(("Leo", "Controlla il totale")),
        text_turn("Il totale sottrae invece di sommare."),
        text_turn("Sintesi: il totale va corretto."),
    ]
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    report = await routines.run(
        uuid.UUID(routine["id"]), sessionmaker, registry,
        default_model="qwen3:8b", num_ctx=4096, max_steps=4, reschedule=False,
    )  # fmt: skip
    assert report == "Sintesi: il totale va corretto."
    async with sessionmaker() as session:
        run = await session.scalar(select(TeamRun))
        row = await session.get(Routine, uuid.UUID(routine["id"]))
        assert run is not None and row is not None
        assert run.status == "done" and (run.state or {}).get("unattended") is True
        assert row.last_status == "ok" and row.conversation_id is not None
        messages = list(await session.scalars(
            select(Message).where(Message.conversation_id == row.conversation_id)
            .order_by(Message.created_at)
        ))  # fmt: skip
        task = await session.scalar(select(TeamTask))
    assert [m.role for m in messages] == ["user", "assistant"]
    assert f"/team?team={team['id']}&run={run.id}" in messages[1].content
    assert task is not None and task.status == "done"
    # Tavolo inesistente: la routine non si salva.
    missing = await client.post("/routines", json={
        "name": "x", "prompt": "Controlla il totale.", "team_id": str(uuid.uuid4()),
    })  # fmt: skip
    assert missing.status_code == 404


async def test_a_chat_hands_a_request_to_the_table_and_gets_the_summary_back(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from app.db.models import Conversation, Message, Team

    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    other = (
        await client.post("/workspaces", json={"name": "Altro", "root_path": str(project.parent)})
    ).json()
    foreign = (
        await client.post("/teams", json={"name": "Altro", "workspace_id": other["id"]})
    ).json()
    async with sessionmaker() as session:
        chat = Conversation(title="Totale", model="qwen3:8b", workspace_id=uuid.UUID(ws["id"]))
        session.add(chat)
        await session.flush()
        session.add(Message(conversation_id=chat.id, role="user", content="Spiega il totale"))
        session.add(Message(conversation_id=chat.id, role="assistant",
                            content="Il totale sottrae invece di sommare."))  # fmt: skip
        await session.commit()
        chat_id = chat.id

    # Privacy: una chat in un workspace non si affida al tavolo di un altro workspace.
    refused = await client.post("/teams/delegate", json={
        "conversation_id": str(chat_id), "team_id": foreign["id"],
    })  # fmt: skip
    assert refused.status_code == 422

    provider.turns = [
        plan(("Leo", "Correggi il totale")),
        text_turn("Ho corretto il totale."),
        text_turn("Sintesi: totale corretto."),
    ]
    response = await client.post("/teams/delegate", json={"conversation_id": str(chat_id)})
    assert response.status_code == 202
    data = response.json()
    assert data["created_team"] is True and data["team_name"] == "Tavolo · E"
    manager = client._transport.app.state.team_runs  # type: ignore[attr-defined]  # noqa: SLF001
    events = [e.event async for e in manager.subscribe(uuid.UUID(data["run_id"]))]
    assert events[-1] == "done"

    async with sessionmaker() as session:
        run = await session.get(TeamRun, uuid.UUID(data["run_id"]))
        team = await session.get(Team, uuid.UUID(data["team_id"]))
        messages = list(await session.scalars(
            select(Message).where(Message.conversation_id == chat_id).order_by(Message.created_at)
        ))  # fmt: skip
    assert run is not None and team is not None
    assert str(team.workspace_id) == ws["id"]  # il tavolo nuovo è dello stesso workspace
    assert run.request.startswith("Spiega il totale")  # l'ultimo messaggio dell'utente…
    assert "Il totale sottrae invece di sommare." in run.request  # …con il contesto della chat
    assert "Affidato al tavolo «Tavolo · E»" in messages[2].content
    assert messages[-1].content.startswith("**Dal tavolo**\n\nSintesi: totale corretto.")
    assert f"/team?team={team.id}&run={run.id}" in messages[-1].content


async def test_waiting_for_the_gpu_is_written_in_the_trace(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.team import runner

    monkeypatch.setattr(runner, "MIN_WAIT_MS", 0)
    team = await _team(client, project)
    provider.turns = [plan(("Leo", "Analizza")), text_turn("Analisi fatta."), text_turn("Sintesi.")]
    manager = _manager(client, sessionmaker)
    client._transport.app.state.team_runs = manager  # type: ignore[attr-defined]  # noqa: SLF001
    run_id = await manager.start(uuid.UUID(team["id"]), "x")
    assert run_id is not None
    await client.get(f"/teams/{team['id']}/runs/{run_id}/events")
    trace = (await client.get(f"/trace/{run_id.hex[:16]}")).json()
    waits = [e for e in trace["events"] if e["kind"] == "wait"]
    assert ("gpu", "Leo") in [(w["wait"], w["who"]) for w in waits]
    assert "wait_gpu_ms" in trace["totals"]
