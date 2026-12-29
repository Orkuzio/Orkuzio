"""Q2 — Piano del contesto e memoria condivisa: un solo sistema, sezioni per modalità,
isolamento tra workspace, ricordi globali solo se classificati, fonti tracciate."""

import json
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.agents.auto import Rung
from app.config import Settings
from app.db.models import TeamRun, TeamTask, Workspace
from app.llm.base import TextDelta, Usage
from app.memory.service import get_memory
from app.runtime.context import MemoryQuery, build_context, fit
from tests.conftest import FakeProvider, parse_sse

A_FACT = "Nel progetto Alfa il modulo Budget conserva gli importi in centesimi interi"
B_FACT = "Nel progetto Beta il modulo Budget conserva gli importi come numeri decimali"
LOOSE_FACT = "Nella chat libera il modulo Budget era solo un esempio di importi"
GLOBAL_FACT = "Rispondi sempre in modo conciso e diretto"
QUERY = "Come conserva gli importi il modulo Budget?"


@pytest.fixture
def roots(tmp_path: Path, settings: Settings) -> tuple[Path, Path]:
    settings.workspace_roots = [str(tmp_path)]
    out = []
    for name in ("alfa", "beta"):
        (tmp_path / name / "src").mkdir(parents=True)
        (tmp_path / name / "src" / "a.ts").write_text("export const a = 1;\n")
        out.append(tmp_path / name)
    return out[0], out[1]


async def _memories(client: httpx.AsyncClient, roots: tuple[Path, Path]) -> tuple[dict, dict]:
    a = (await client.post("/workspaces", json={"name": "Alfa", "root_path": str(roots[0])})).json()
    b = (await client.post("/workspaces", json={"name": "Beta", "root_path": str(roots[1])})).json()
    memory = get_memory()
    assert memory is not None
    for content, workspace, kind in (
        (A_FACT, a["id"], "fact"), (B_FACT, b["id"], "fact"), (LOOSE_FACT, None, "fact"),
        (GLOBAL_FACT, None, "preference"),
    ):  # fmt: skip
        await memory.add_fact(content, kind=kind, workspace_id=uuid.UUID(workspace) if workspace
                              else None, source="user", review=False)  # fmt: skip
    return a, b


async def _chat_system(client: httpx.AsyncClient, provider: FakeProvider, **body: object) -> str:
    provider.calls.clear()
    parse_sse((await client.post("/chat", json={"model": "qwen3:8b", "content": QUERY,
                                                 **body})).text)  # fmt: skip
    return provider.calls[0]["messages"][0].content


async def test_memory_is_isolated_and_globals_are_only_explicit(
    client: httpx.AsyncClient, provider: FakeProvider, roots: tuple[Path, Path]
) -> None:
    a, _ = await _memories(client, roots)
    inside = await _chat_system(client, provider, workspace_id=a["id"])
    assert A_FACT in inside and GLOBAL_FACT in inside  # il suo workspace e i globali
    assert B_FACT not in inside  # mai un altro workspace
    assert LOOSE_FACT not in inside  # senza workspace ma non classificato globale: fuori
    outside = await _chat_system(client, provider)
    assert LOOSE_FACT in outside and GLOBAL_FACT in outside
    assert A_FACT not in outside and B_FACT not in outside
    # La classificazione si cambia solo per i ricordi senza workspace.
    facts = (await client.get("/memory/facts")).json()
    loose = next(f for f in facts if f["content"] == LOOSE_FACT)
    assert loose["is_global"] is False
    assert (await client.patch(f"/memory/facts/{loose['id']}", json={"is_global": True})).json()[
        "is_global"
    ] is True  # fmt: skip
    assert LOOSE_FACT in await _chat_system(client, provider, workspace_id=a["id"])
    refused = await client.post("/memory/facts", json={
        "content": "Ricordo di prova abbastanza lungo", "workspace_id": a["id"], "is_global": True,
    })  # fmt: skip
    assert refused.status_code == 422


async def test_e2e_2_delegated_table_gets_memory_with_traced_sources_and_no_past_chats(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    roots: tuple[Path, Path],
    sessionmaker,  # noqa: ANN001
) -> None:
    """E2E-2: una chat affida al tavolo nel workspace Alfa: memoria corretta, fonti tracciate,
    nessuna conversazione passata."""
    from app.db.models import Conversation, Message

    a, _ = await _memories(client, roots)
    async with sessionmaker() as session:
        chat = Conversation(title="Importi", model="qwen3:8b", workspace_id=uuid.UUID(a["id"]))
        session.add(chat)
        await session.flush()
        session.add(Message(conversation_id=chat.id, role="user", content=QUERY))
        await session.commit()
        chat_id = chat.id
    plan = {"tasks": [{"agent": "Leo", "instruction": QUERY, "after": []}]}
    provider.turns = [
        [TextDelta(json.dumps(plan)), Usage(1, 1, 1)],
        [
            TextDelta(
                "Centesimi interi.\n\n## Consegna\n- Fatto: verificato\n- File: nessuno\n"
                "- Verifiche: nessuna\n- Da fare: niente"
            ),
            Usage(1, 1, 1),
        ],  # fmt: skip
        [TextDelta("Sintesi."), Usage(1, 1, 1)],
    ]
    provider.calls.clear()
    data = (await client.post("/teams/delegate", json={"conversation_id": str(chat_id)})).json()
    manager = client._transport.app.state.team_runs  # type: ignore[attr-defined]  # noqa: SLF001
    events = [e.event async for e in manager.subscribe(uuid.UUID(data["run_id"]))]
    assert events[-1] == "done"

    agent_system = provider.calls[1]["messages"][0].content
    assert A_FACT in agent_system and GLOBAL_FACT in agent_system  # memoria anche al tavolo
    assert B_FACT not in agent_system and LOOSE_FACT not in agent_system  # isolamento
    assert "Dalle conversazioni passate" not in agent_system  # Q2-a

    async with sessionmaker() as session:
        task = await session.scalar(select(TeamTask))
        run = await session.get(TeamRun, uuid.UUID(data["run_id"]))
    assert task is not None and run is not None
    context = (task.attempts or [])[-1]["context"]
    assert context["facts"] and {s["name"] for s in context["sections"]} >= {"facts"}
    assert "conversations" not in {s["name"] for s in context["sections"]}
    trace = (await client.get(f"/trace/{run.id.hex[:16]}")).json()
    [ctx] = [e for e in trace["events"] if e["kind"] == "context"]
    assert ctx["who"] == "Leo" and len(ctx["sources"]["facts"]) == len(context["facts"])


def test_fit_keeps_priority_order_truncates_then_excludes() -> None:
    sections = [("tasks", "t" * 500), ("specialist", "s" * 400), ("facts", "f" * 900),
                ("project", "p" * 300)]  # fmt: skip
    kept, report = fit(sections, 1_400)
    assert [r["name"] for r in report] == ["specialist", "project", "facts", "tasks"]
    assert [r["status"] for r in report] == ["inclusa", "inclusa", "tagliata", "esclusa: budget"]
    assert kept[0].startswith("s") and kept[2].endswith("finestra del modello]")


async def test_local_only_workspace_sends_no_memory_to_a_remote_model(
    sessionmaker,
    tmp_path: Path,  # noqa: ANN001
) -> None:
    workspace = Workspace(id=uuid.uuid4(), name="segreto", root_path=str(tmp_path),
                          privacy_policy="local_only")  # fmt: skip
    remote = Rung("kimi:cloud", None, True)
    async with sessionmaker() as session:
        built = await build_context(
            session, workspace=workspace, request=QUERY, tools=[], project=False,
            memory=MemoryQuery(uuid.uuid4(), QUERY, remote, mode="chat"),
        )  # fmt: skip
    assert built.memory is not None
    assert {s["status"] for s in built.memory["sections"]} == {"esclusa: workspace solo locale"}


@pytest.mark.parametrize(
    ("mode", "remote", "seen"),
    [("chat", False, True), ("team", False, False), ("chat", True, False)],
)
async def test_the_chat_gets_the_project_readme(
    sessionmaker,  # noqa: ANN001
    tmp_path: Path, mode: str, remote: bool, seen: bool,
) -> None:  # fmt: skip
    (tmp_path / "README.md").write_text("I centesimi avanzati vanno sulle prime rate.")
    workspace = Workspace(id=uuid.uuid4(), name="w", root_path=str(tmp_path),
                          privacy_policy="local_only")  # fmt: skip
    async with sessionmaker() as session:
        built = await build_context(
            session, workspace=workspace, request=QUERY, tools=[], project=False,
            memory=MemoryQuery(uuid.uuid4(), QUERY, Rung("m", None, remote), mode=mode),
        )  # fmt: skip
    assert ("vanno sulle prime rate" in built.system) is seen


def test_colleague_handoff_comes_before_the_story() -> None:
    from app.services.team.planning import PlannedTask
    from app.services.team.prompts import task_prompt

    done = TeamTask(agent_name="Max", section_name="Codice", instruction="x", output="Racconto "
                    "lungo del lavoro.", handoff={"done": "corretto il totale",
                    "files": ["src/a.ts"], "checks": "npm test", "todo": ""})  # fmt: skip
    task = PlannedTask(None, None, "Rivedi", ())  # type: ignore[arg-type]
    prompt = task_prompt("Sistema", task, [done])
    assert prompt.index("Consegna:") < prompt.index("Racconto:")
    assert "- File: src/a.ts" in prompt and "- Da fare: niente" in prompt
