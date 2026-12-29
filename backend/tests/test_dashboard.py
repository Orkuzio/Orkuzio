"""Dashboard: cosa aspetta l'utente, cosa è andato storto, decisioni e costi in una risposta."""

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    Conversation,
    EditProposal,
    Fact,
    Message,
    Team,
    TeamRun,
    TeamTask,
    Workspace,
)
from app.services import run_titles
from tests.conftest import FakeProvider
from tests.test_team import text_turn


async def test_an_empty_system_has_nothing_to_do(client: httpx.AsyncClient) -> None:
    data = (await client.get("/dashboard")).json()
    assert data["history"] == [] and data["projects"] == []
    assert data["system"]["running_runs"] == 0 and data["system"]["agents"] == []
    assert data["costs"]["month_usd"] == 0
    assert (await client.get("/dashboard/alerts")).json() == []


async def test_it_collects_what_needs_attention(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as session:
        team = Team(name="Squadra")
        conversation = Conversation(title="x", model="qwen3:8b")
        session.add_all([team, conversation])
        await session.flush()
        old = datetime.now(UTC) - timedelta(days=30)
        session.add_all([
            TeamRun(team_id=team.id, request="Sistema il totale", status="error",
                    error="Modello non raggiungibile"),
            TeamRun(team_id=team.id, request="Errore vecchio", status="error", created_at=old),
            TeamRun(team_id=team.id, request="Fermo", status="running"),
            TeamRun(team_id=team.id, request="Aggiungi il filtro", status="done",
                    summary="## Fatto\nFiltro aggiunto."),
            Fact(kind="decision", subject="Database", content="Si usa Postgres"),
            Fact(content="Da confermare", status="pending", review="new"),
            Message(conversation_id=conversation.id, role="assistant", content="ok",
                    cost_usd=0.25),
        ])  # fmt: skip
        await session.commit()

    data = (await client.get("/dashboard")).json()
    # Una cronologia sola, con il tavolo a parte e l'esito di ogni voce.
    assert {(e["title"], e["tag"], e["ok"]) for e in data["history"]} == {
        ("Sistema il totale", "Squadra", False),
        ("Aggiungi il filtro", "Squadra", True),
        ("Database", "decisione", True),
    }
    [project] = data["projects"]
    assert project["name"] == "Squadra" and project["completed_at"]
    costs = data["costs"]
    assert costs["today_usd"] == costs["week_usd"] == costs["month_usd"] == 0.25

    # In corso per il database ma nessuno lo sta eseguendo: è fermo, e viene prima del resto.
    todo = (await client.get("/dashboard/alerts")).json()
    assert [a["title"] for a in todo] == ["Sblocca la richiesta ferma · Squadra",
                                          "Rivedi un ricordo"]  # fmt: skip


async def test_the_alerts_say_what_matters(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    assert (await client.get("/dashboard/alerts")).json() == []
    async with sessionmaker() as session:
        team = Team(name="Squadra")
        conversation = Conversation(title="x", model="qwen3:8b")
        workspace = Workspace(name="demo", root_path="/tmp/demo")
        session.add_all([team, conversation, workspace])
        await session.flush()
        four_days = datetime.now(UTC) - timedelta(days=4, hours=1)
        session.add_all([
            EditProposal(workspace_id=workspace.id, path="a.py", kind="create", new_content="x",
                         diff="+x", created_at=four_days),
            TeamRun(team_id=team.id, request="Primo", status="done",
                    state={"verification": {"status": "contradicted", "label": "contraddetto"}}),
            TeamRun(team_id=team.id, request="Secondo", status="done",
                    state={"verification": {"status": "contradicted", "label": "contraddetto"}}),
        ])  # fmt: skip
        for status in ("stopped", "error"):
            run = TeamRun(team_id=team.id, request=f"Lavoro {status}", status=status)
            session.add(run)
            await session.flush()
            session.add(TeamTask(run_id=run.id, agent_name="Dev", section_name="Codice",
                                 instruction="x", status="error"))  # fmt: skip
        await session.commit()

    alerts = (await client.get("/dashboard/alerts")).json()
    # Lo stesso problema sullo stesso tavolo è una riga sola, e le urgenze vengono prima.
    assert [(a["kind"], a["level"]) for a in alerts] == [
        ("unverified", "alta"),
        ("proposals", "media"),
        ("incomplete_run", "media"),
    ]
    assert [a["title"] for a in alerts] == [
        "Correggi 2 risultati smentiti dalle prove · Squadra",
        "Approva una modifica",
        "Riprendi 2 richieste interrotte · Squadra",
    ]

    # «Archivia» toglie l'avviso, per i lavori a metà come per quelli contraddetti.
    assert [len(a["runs"]) for a in alerts] == [2, 0, 2]
    for run in [*alerts[0]["runs"], *alerts[2]["runs"]]:
        assert (await client.post(f"/assistant/dismiss/{run['run_id']}")).status_code == 204
    left = (await client.get("/dashboard/alerts")).json()
    assert [a["kind"] for a in left] == ["proposals"]
    assert alerts[0]["detail"].startswith("Più un altro simile")
    # La card principale ha solo il titolo breve dell'ultimo lavoro.
    assert alerts[0]["short"] in ("Primo", "Secondo")
    assert alerts[1]["short"] == "In attesa da 4 giorni"
    assert alerts[1]["detail"].startswith("In attesa da 4 giorni.")


async def test_history_uses_a_short_title_written_by_a_local_model(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    provider: FakeProvider,
) -> None:
    long = "In questo plugin è scritto fisso l'id del prodotto e bisogna renderlo dinamico " * 2
    async with sessionmaker() as session:
        team = Team(name="Squadra")
        session.add(team)
        await session.flush()
        session.add_all([TeamRun(team_id=team.id, request=long, status="done", summary="Fatto.")
                         for _ in range(2)])  # fmt: skip
        await session.commit()

    before = (await client.get("/dashboard")).json()["history"][0]
    assert before["title"].endswith("…") and before["full"].startswith("In questo plugin")

    provider.turns = [text_turn('Titolo: "ID prodotto dinamico."')]
    # La stessa richiesta due volte: il modello si chiama una volta sola.
    assert await run_titles.fill(sessionmaker, provider) == 2
    assert len(provider.calls) == 1
    history = (await client.get("/dashboard")).json()["history"]
    assert [e["title"] for e in history] == ["ID prodotto dinamico"] * 2
    assert await run_titles.fill(sessionmaker, provider) == 0
