import uuid

import httpx

from app.config import Settings
from app.services.chat import LANGUAGE_RULE, make_title
from tests.conftest import FakeProvider, parse_sse


def test_make_title() -> None:
    assert make_title("  Ciao\n  mondo ") == "Ciao mondo"
    assert make_title("") == "Nuova conversazione"
    long = "parola " * 20
    title = make_title(long, max_len=20)
    assert len(title) <= 20 and title.endswith("…") and "  " not in title


async def test_models_hides_embeddings_and_flags_remote(client: httpx.AsyncClient) -> None:
    body = (await client.get("/models")).json()
    assert body["default"] == "qwen3:8b"
    assert [(m["name"], m["remote"]) for m in body["models"]] == [
        ("@ollama/agente-cli", False),
        ("@ollama/gemma3:12b", False),
        ("@ollama/kimi:cloud", True),
        ("@ollama/llama3.2-vision:latest", False),
        ("@ollama/llama3:latest", False),
        ("@ollama/qwen3:8b", False),
    ]


async def _chat(client: httpx.AsyncClient, **payload: object) -> list[tuple[str, dict]]:
    response = await client.post("/chat", json=payload)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


async def test_chat_creates_conversation_and_persists(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    events = await _chat(client, content="Ricordi il modulo Budget?", think=False)

    names = [name for name, _ in events]
    assert names == ["meta", "thinking", "token", "token", "done"]
    meta, done = events[0][1], events[-1][1]
    assert meta["created"] is True and meta["model"] == "@ollama/qwen3:8b"
    assert done["tokens_out"] == 2 and done["duration_ms"] == 150
    assert provider.calls[0]["think"] is False
    assert provider.calls[0]["tools"] is None  # senza workspace niente strumenti

    conv = (await client.get(f"/conversations/{meta['conversation_id']}")).json()
    assert conv["title"] == "Ricordi il modulo Budget?"
    assert [(m["role"], m["content"]) for m in conv["messages"]] == [
        ("user", "Ricordi il modulo Budget?"),
        ("assistant", "Ciao Emanuele"),
    ]
    assert conv["messages"][1]["tokens_in"] == 12


async def test_second_turn_sends_full_history(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    first = await _chat(client, content="primo")
    conv_id = first[0][1]["conversation_id"]

    second = await _chat(client, conversation_id=conv_id, content="secondo", model="llama3.1:8b")

    assert len(second[0][1].pop("request_id")) == 16  # uno nuovo a ogni richiesta (traccia)
    assert second[0][1] == {
        "conversation_id": conv_id,
        "model": "@ollama/llama3.1:8b",
        "think": None,
        "auto": False,
        "created": False,
        "workspace_id": None,
        "tools": False,
        "specialist": "",
        "specialist_reason": "",
        "specialist_candidates": [],
        "skills": [],
    }
    model, history = provider.calls[1]["model"], provider.calls[1]["messages"]
    assert model == "llama3.1:8b"
    assert history[0].role == "system"
    assert [(m.role, m.content) for m in history[1:]] == [
        ("user", "primo"),
        ("assistant", "Ciao Emanuele"),
        ("user", "secondo"),
    ]
    listed = (await client.get("/conversations")).json()
    assert len(listed) == 1 and listed[0]["model"] == "@ollama/llama3.1:8b"


async def test_chat_unknown_conversation_is_404(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/chat", json={"conversation_id": str(uuid.uuid4()), "content": "ciao"}
    )
    assert response.status_code == 404


async def test_provider_error_emits_error_and_keeps_user_message(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.fail = "model 'x' not found"
    events = await _chat(client, content="ciao", model="x")

    assert [name for name, _ in events] == ["meta", "error"]
    assert events[1][1]["message"] == "model 'x' not found"
    conv = (await client.get(f"/conversations/{events[0][1]['conversation_id']}")).json()
    assert [m["role"] for m in conv["messages"]] == ["user"]


async def test_rename_and_delete(client: httpx.AsyncClient) -> None:
    conv_id = (await _chat(client, content="ciao"))[0][1]["conversation_id"]

    renamed = await client.patch(f"/conversations/{conv_id}", json={"title": "  Budget  "})
    assert renamed.json()["title"] == "Budget"

    assert (await client.delete(f"/conversations/{conv_id}")).status_code == 204
    assert (await client.get(f"/conversations/{conv_id}")).status_code == 404
    assert (await client.get("/conversations")).json() == []


async def test_token_required_when_configured(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    settings.api_token = "segreto"
    assert (await client.get("/models")).status_code == 401
    ok = await client.get("/models", headers={"Authorization": "Bearer segreto"})
    assert ok.status_code == 200


async def test_every_chat_asks_to_answer_in_the_user_language(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path, settings: Settings
) -> None:
    await client.post("/chat", json={"content": "Ciao, come va?"})
    plain = provider.calls[-1]["messages"][0]
    assert plain.role == "system" and LANGUAGE_RULE in plain.content
    assert plain.content.endswith("written in Italian: reply in Italian.")
    await client.post("/chat", json={"content": "What is an API and why is it useful?"})
    assert provider.calls[-1]["messages"][0].content.endswith("reply in English.")

    settings.workspace_roots = [str(tmp_path)]
    ws = await client.post("/workspaces", json={"name": "W", "root_path": str(tmp_path)})
    await client.post("/chat", json={"workspace_id": ws.json()["id"], "content": "Ciao"})
    agent = provider.calls[-1]["messages"][0]
    assert LANGUAGE_RULE in agent.content  # in fondo, dove pesa di più
    assert agent.content.index(LANGUAGE_RULE) > agent.content.index("Panoramica del progetto")
    assert "Rispondi in italiano" not in agent.content
