import json
import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.memory.extraction import parse_extraction, transcript
from app.memory.service import get_memory
from tests.conftest import FakeProvider, parse_sse, tool_turn


def extraction_turn(facts: list[dict], entities=(), relations=()) -> list:  # noqa: ANN001
    body = {"facts": facts, "entities": list(entities), "relations": list(relations)}
    return [TextDelta(f"<think>ok</think>```json\n{json.dumps(body)}\n```"), Usage(1, 1, 1)]


BUDGET_FACT = {
    "kind": "problem",
    "subject": "mioBudget · modulo Budget",
    "content": "Nel modulo Budget di mioBudget il totale con IVA sottraeva l'IVA invece di "
    "aggiungerla in src/app/budget/budget.service.ts.",
    "confidence": 0.9,
    "entities": ["mioBudget", "modulo Budget", "budget.service.ts"],
}
SOLUTION_FACT = {
    "kind": "solution",
    "subject": "mioBudget · modulo Budget",
    "content": "Soluzione: in budget.service.ts usare roundCents(subtotal + vat) al posto di "
    "roundCents(subtotal - vat) nel modulo Budget.",
    "confidence": 0.9,
    "entities": ["budget.service.ts"],
}


def test_parse_extraction_is_strict() -> None:
    text = json.dumps(
        {
            "facts": [
                BUDGET_FACT,
                {"kind": "strano", "content": "Usa sempre Python 3.12 nei progetti."},
                {"content": "corto"},
                "non un oggetto",
                {"kind": "decision", "content": "Si usa Qdrant per i vettori.", "replaces": "x"},
            ],
            "entities": [{"name": "mioBudget", "kind": "project"}, {"name": "", "kind": "x"}],
            "relations": [
                {"source": "modulo Budget", "target": "mioBudget", "kind": "part of"},
                {"source": "a", "target": "A", "kind": "self"},
            ],
        }
    )
    result = parse_extraction(f"prima {text} dopo", known_ids={"abc"})
    assert [f.kind for f in result.facts] == ["problem", "fact", "decision"]
    assert result.facts[2].replaces is None  # id sconosciuto
    names = {e.name for e in result.entities}
    assert {"mioBudget", "modulo Budget", "budget.service.ts"} <= names
    assert [(r.source, r.target) for r in result.relations] == [("modulo Budget", "mioBudget")]
    assert parse_extraction("niente json", set()).facts == []


def test_transcript_keeps_the_latest_part() -> None:
    turns = [("user", "a" * 100), ("assistant", "b" * 100)]
    assert transcript(turns).startswith("User: a")
    assert transcript(turns, limit=50).startswith("[…]")


async def _chat(client: httpx.AsyncClient, **payload: object) -> list:
    response = await client.post("/chat", json={"model": "qwen3:8b", **payload})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def test_extraction_saves_facts_entities_and_relations(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.reply = ["Il totale sottraeva l'IVA: va usato subtotal + vat."]
    conv = (await _chat(client, content="Perché il totale con IVA è sbagliato?"))[0][1]
    provider.turns = [
        extraction_turn(
            [BUDGET_FACT, SOLUTION_FACT],
            entities=[{"name": "mioBudget", "kind": "project", "description": "app di budget"}],
            relations=[{"source": "modulo Budget", "target": "mioBudget", "kind": "part of"}],
        )
    ]
    status = (
        await client.post("/memory/extract", json={"conversation_id": conv["conversation_id"]})
    ).json()
    assert status["facts"] == 2 and status["entities"] == 3 and status["conversations_read"] == 1
    # Il modello di estrazione è quello delle impostazioni, senza ragionamento.
    assert provider.calls[-1]["model"] == "qwen3:8b" and provider.calls[-1]["think"] is False
    assert "Perché il totale con IVA" in provider.calls[-1]["messages"][-1].content

    # Una seconda estrazione senza messaggi nuovi non chiama il modello.
    calls = len(provider.calls)
    await client.post("/memory/extract", json={"conversation_id": conv["conversation_id"]})
    assert len(provider.calls) == calls

    graph = (await client.get("/memory/graph")).json()
    project = next(n for n in graph["nodes"] if n["name"] == "mioBudget")
    assert project["kind"] == "project" and project["description"] == "app di budget"
    assert graph["edges"][0]["kind"] == "part of"
    file_node = next(n for n in graph["nodes"] if n["name"] == "budget.service.ts")
    assert file_node["facts"] == 2
    facts = (await client.get(f"/memory/entities/{file_node['id']}/facts")).json()
    assert {f["kind"] for f in facts} == {"problem", "solution"}


async def test_duplicates_are_skipped_and_updates_supersede(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    memory = get_memory()
    assert memory is not None
    first = await memory.add_fact(
        "Il progetto mioBudget usa Expo SDK 55 e React Native.", kind="project"
    )
    assert first is not None
    again = await memory.add_fact(
        "Il progetto mioBudget usa Expo SDK 55 e React Native.", kind="project", confidence=0.95
    )
    assert again is None
    assert len((await client.get("/memory/facts")).json()) == 1

    # Un'estrazione che contraddice il fatto lo sostituisce (lo storico resta).
    provider.reply = ["Ok, passiamo a Expo SDK 56."]
    conv = (await _chat(client, content="Aggiorniamo mioBudget a Expo SDK 56"))[0][1]
    provider.turns = [
        extraction_turn(
            [
                {
                    "kind": "project",
                    "subject": "mioBudget",
                    "content": "Il progetto mioBudget usa Expo SDK 56 e React Native.",
                    "replaces": str(first.id),
                }
            ]
        )
    ]
    await client.post("/memory/extract", json={"conversation_id": conv["conversation_id"]})
    # Il modello vede il fatto noto con il suo id, per poterlo sostituire.
    assert str(first.id) in provider.calls[-1]["messages"][-1].content
    facts = (await client.get("/memory/facts")).json()
    assert [f["content"] for f in facts] == [
        "Il progetto mioBudget usa Expo SDK 56 e React Native."
    ]
    history = (await client.get(f"/memory/facts/{facts[0]['id']}/history")).json()
    assert history[0]["content"].endswith("SDK 55 e React Native.")
    assert history[0]["status"] == "superseded"


async def test_user_edits_pins_and_deletes(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/memory/facts",
        json={"content": "Uso una RTX 5060 Ti con 16 GB di VRAM.", "kind": "profile"},
    )
    fact = created.json()
    assert created.status_code == 201 and fact["pinned"] and fact["source"] == "user"
    assert (
        await client.post(
            "/memory/facts",
            json={"content": "Uso una RTX 5060 Ti con 16 GB di VRAM.", "kind": "profile"},
        )
    ).status_code == 409

    edited = (
        await client.patch(
            f"/memory/facts/{fact['id']}",
            json={"content": "Uso una RTX 5060 Ti con 16 GB di VRAM e 62 GB di RAM."},
        )
    ).json()
    assert edited["id"] != fact["id"] and edited["pinned"]  # nuova versione, sempre nel profilo
    unpinned = (await client.patch(f"/memory/facts/{edited['id']}", json={"pinned": False})).json()
    assert unpinned["id"] == edited["id"] and not unpinned["pinned"]

    assert (await client.delete(f"/memory/facts/{edited['id']}")).status_code == 204
    assert (await client.get("/memory/facts")).json() == []
    deleted = (await client.get("/memory/facts", params={"status_filter": "deleted"})).json()
    assert [f["id"] for f in deleted] == [edited["id"]]


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "mioBudget"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.ts").write_text("export const a = 1;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def test_new_chat_remembers_the_budget_problem(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Criterio della fase 3: «Ricordi il problema del modulo Budget?» in una chat nuova."""
    ws = (
        await client.post("/workspaces", json={"name": "mioBudget", "root_path": str(project)})
    ).json()
    memory = get_memory()
    assert memory is not None
    await memory.save_extraction(
        parse_extraction(
            json.dumps(
                {
                    "facts": [BUDGET_FACT, SOLUTION_FACT],
                    "relations": [
                        {
                            "source": "budget.service.ts",
                            "target": "modulo Budget",
                            "kind": "part of",
                        }
                    ],
                }
            ),
            set(),
        ),
        workspace_id=uuid.UUID(ws["id"]),
        conversation_id=None,
    )
    await client.post(
        "/memory/facts", json={"content": "Rispondi sempre in modo conciso.", "kind": "preference"}
    )
    events = await _chat(
        client, workspace_id=ws["id"], content="Ricordi il problema del modulo Budget?"
    )
    system = provider.calls[-1]["messages"][0].content
    assert "Cosa sai dell'utente e dei suoi progetti" in system
    assert "budget.service.ts" in system and "subtotal + vat" in system
    assert "Rispondi sempre in modo conciso" in system  # profilo: sempre presente
    assert "Collegamenti noti" in system
    assert {f["kind"] for f in dict(events)["context"]["facts"]} >= {"problem", "solution"}

    # Fuori dal workspace i fatti del workspace non compaiono, il profilo sì.
    await _chat(client, content="Ricordi il problema del modulo Budget?")
    system = provider.calls[-1]["messages"][0].content
    assert "budget.service.ts" not in system and "conciso" in system


async def test_recall_and_remember_tools(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = (
        await client.post("/workspaces", json={"name": "mioBudget", "root_path": str(project)})
    ).json()
    provider.turns = [
        tool_turn(
            "remember",
            content="Nel modulo Budget i centesimi si arrotondano con "
            "roundCents in shared/money.ts.",
            kind="decision",
            subject="Budget",
        ),
        tool_turn("recall", query="arrotondamento centesimi modulo Budget"),
        [TextDelta("Fatto."), Usage(1, 1, 1)],
    ]
    events = await _chat(client, workspace_id=ws["id"], content="ricorda e richiama")
    results = [d for n, d in events if n == "tool_result"]
    assert results[0]["ok"] and results[0]["display"]["saved"]
    assert "roundCents in shared/money.ts" in results[1]["preview"]
    facts = (await client.get("/memory/facts")).json()
    assert facts[0]["source"] == "agent" and facts[0]["workspace_id"] == ws["id"]


async def test_extraction_is_scheduled_after_a_turn(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    import asyncio

    memory = get_memory()
    assert memory is not None
    memory.auto_extract, memory.delay_s = True, 0.05
    provider.reply = ["Preferisci risposte in italiano, va bene."]
    await _chat(client, content="Rispondimi sempre in italiano")
    provider.turns = [
        extraction_turn(
            [
                {
                    "kind": "preference",
                    "subject": "lingua",
                    "content": "L'utente vuole risposte in italiano.",
                }
            ]
        )
    ]
    for _ in range(50):
        await asyncio.sleep(0.05)
        if (await client.get("/memory/status")).json()["facts"]:
            break
    facts = (await client.get("/memory/facts", params={"pinned": True})).json()
    assert [f["content"] for f in facts] == ["L'utente vuole risposte in italiano."]
