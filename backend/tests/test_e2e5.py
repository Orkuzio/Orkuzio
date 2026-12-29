"""E2E-5 — Collaudo complessivo: un lavoro con più agenti, un'azione MCP vera, un'interruzione a
metà, la ripresa dopo un «riavvio» e la verifica. Controlla insieme Q1 (capacità), Q2 (memoria e
fonti), Q3 (tentativi e consumi), Q4 (revisione indipendente) e le azioni esterne che non si
ripetono."""

import json
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import TeamRun, TeamTask, ToolReceipt
from app.llm.base import TextDelta, Usage
from app.mcp_client.manager import McpManager
from app.memory.service import get_memory
from tests.conftest import FakeProvider, tool_turn
from tests.test_mcp_client import demo, manager  # noqa: F401 — fixture
from tests.test_team_resume import _gate, _manager

FACT = "Nel progetto il modulo Budget conserva gli importi in centesimi interi"
LEO_STORY = "Ho segnato la revisione e il totale sottrae invece di sommare."
HANDOFF = (
    "\n\n## Consegna\n- Fatto: {done}\n- File: {files}\n- Verifiche: nessuna\n- Da fare: niente"
)


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "budget"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = (a, b) => a - b;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


def _text(text: str) -> list:
    return [TextDelta(text), Usage(20, 10, 100)]


async def test_e2e_5_full_run_with_mcp_interruption_resume_and_verification(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    manager: McpManager,  # noqa: F811
    demo: Path,  # noqa: F811
) -> None:
    # --- impianto: workspace, memoria, servizio MCP (agenda), tavolo --------------------------
    ws = (
        await client.post("/workspaces", json={"name": "Budget", "root_path": str(project)})
    ).json()
    memory = get_memory()
    assert memory is not None
    await memory.add_fact(FACT, workspace_id=uuid.UUID(ws["id"]), source="user", review=False)
    server = (await client.post("/mcp-servers", json={
        "name": "Agenda", "transport": "stdio", "command": sys.executable, "args": [str(demo)],
        "approval": "never",
    })).json()  # fmt: skip
    assert isinstance(server, dict) and server.get("status") == "ok", server
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        model = "auto" if agent["name"] == "Vera" else "qwen3:8b"
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": model})
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest"]})

    plan = {"tasks": [
        {"agent": "Leo", "instruction": "Segna la revisione del modulo Budget in agenda il "
         "2026-12-04 e analizza come conserva gli importi", "after": []},
        {"agent": "Max", "instruction": "Correggi il totale", "criteria": "il totale somma a e b",
         "after": [1]},
        {"agent": "Vera", "instruction": "Rivedi la correzione", "after": [2]},
    ]}  # fmt: skip
    add_event = tool_turn("agenda__add_event", day="2026-12-04", title="Revisione Budget")
    provider.turns = [_text(json.dumps(plan)), add_event]

    # --- prima esecuzione: Leo agisce sull'agenda, poi il processo si ferma ------------------
    reached, _ = _gate(provider, 2)  # dopo l'azione MCP di Leo, prima della sua risposta
    first = _manager(client, sessionmaker)
    run_id = await first.start(uuid.UUID(team["id"]), "Sistema il totale del modulo Budget")
    assert run_id is not None
    import asyncio

    await asyncio.wait_for(reached.wait(), 10)
    await first.shutdown()
    agenda = json.loads((demo.parent / "agenda.json").read_text())
    assert (
        sum(e.get("title") == "Revisione Budget" and e.get("day") == "2026-12-04" for e in agenda)
        == 1
    )
    async with sessionmaker() as session:
        [receipt] = list(await session.scalars(select(ToolReceipt)))
        assert receipt.status == "done" and receipt.tool == "agenda__add_event"
        leo_offered = {t["function"]["name"] for t in provider.calls[1]["tools"]}

    # Q1: Leo (generale) ha i servizi collegati ma non modifica file.
    assert "agenda__add_event" in leo_offered and "propose_edit" not in leo_offered
    # Q2: Leo riceve la memoria del workspace.
    assert FACT in provider.calls[1]["messages"][0].content

    # --- ripresa dopo il «riavvio» -----------------------------------------------------------
    provider.chat_stream = type(provider).chat_stream.__get__(provider)  # type: ignore[method-assign]
    provider.calls.clear()
    provider.turns = [
        add_event,  # Leo rifà la stessa azione: la ricevuta la riproduce, l'agenda non cambia
        _text(
            LEO_STORY + HANDOFF.format(done="evento segnato, causa trovata", files="src/budget.ts")
        ),  # fmt: skip
        tool_turn(
            "propose_edit",
            path="src/budget.ts",
            old_text="a - b",
            new_text="a + b",
            explanation="somma",
        ),  # fmt: skip
        _text(
            "Corretto."
            + HANDOFF.format(done="somma al posto della sottrazione", files="src/budget.ts")
        ),  # fmt: skip
        _text("Il diff somma a e b.\nESITO: OK"),
        _text("Sintesi finale."),
    ]
    second = _manager(client, sessionmaker)
    assert await second.resume_all() == [run_id]
    events = [(e.event, e.data) async for e in second.subscribe(run_id)]
    names = [n for n, _ in events]
    assert names[-1] == "done" and "resumed" in names

    # Azione esterna non ripetuta dopo la ripresa.
    agenda = json.loads((demo.parent / "agenda.json").read_text())
    assert (
        sum(e.get("title") == "Revisione Budget" and e.get("day") == "2026-12-04" for e in agenda)
        == 1
    )
    leo_replay = next(d for n, d in events if n == "task_event" and d["event"] == "tool_result")
    assert leo_replay["data"]["display"].get("replayed") is True

    # Ripresa precisa e tentativi: Leo continua il tentativo interrotto, non ne consuma uno.
    leo_prompt = provider.calls[0]["messages"][-1].content
    assert "Ripresa: un tentativo precedente" in leo_prompt
    async with sessionmaker() as session:
        tasks = list(await session.scalars(
            select(TeamTask).where(TeamTask.run_id == run_id).order_by(TeamTask.position)
        ))  # fmt: skip
        run = await session.get(TeamRun, run_id)
    assert run is not None and run.status == "done"
    leo, max_, vera = tasks
    assert [a["status"] for a in leo.attempts or []] == ["interrupted", "done"]
    assert (leo.attempts or [])[-1].get("continues") == (leo.attempts or [])[0]["execution"]
    assert leo.handoff and leo.handoff["done"] == "evento segnato, causa trovata"

    # Q1: Max (coding) modifica ma non ha i servizi collegati.
    max_call = next(c for c in provider.calls if "Correggi il totale" in c["messages"][-1].content
                    and "Da rivedere" not in c["messages"][-1].content)  # fmt: skip
    max_offered = {t["function"]["name"] for t in max_call["tools"]}
    assert "propose_edit" in max_offered and not any("__" in n for n in max_offered)
    # Max riceve la consegna di Leo prima del racconto.
    max_prompt = max_call["messages"][-1].content
    assert max_prompt.index("Consegna:") < max_prompt.index("Racconto:")

    # Q4: Vera rivede con un modello diverso, senza i racconti, e decidono le prove.
    vera_call = next(
        c for c in provider.calls if "Da rivedere (solo fatti" in c["messages"][-1].content
    )
    assert vera_call["model"] == "llama3.2-vision:latest"
    assert LEO_STORY not in vera_call["messages"][-1].content
    assert "Criteri di accettazione:\nil totale somma a e b" in vera_call["messages"][-1].content
    assert vera.verification is not None and vera.verification["status"] == "approved"
    assert vera.verification["review"]["same_model"] is False

    # Q3: consumi registrati per il lavoro e per i tentativi.
    usage = (run.state or {}).get("usage")
    # Solo modelli locali: i token del lavoro (budget) contano solo quelli che costano.
    assert usage and usage["tasks"] == 3 and usage["tokens"] == 0
    assert all((t.attempts or [])[-1].get("usage") for t in tasks)

    # Q2: fonti del contesto tracciate per ogni agente.
    trace = (await client.get(f"/trace/{run_id.hex[:16]}")).json()
    who = {e["who"] for e in trace["events"] if e["kind"] == "context"}
    assert {"Leo", "Max", "Vera"} <= who
