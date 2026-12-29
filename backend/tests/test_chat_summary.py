"""Contesto della chat: quanto è pieno, e «riassumi e riparti» senza perdere i messaggi."""

import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import ProviderError, TextDelta, Usage
from tests.conftest import FakeProvider, parse_sse

MODEL = "@ollama/qwen3:8b"


async def _chat(client: httpx.AsyncClient, content: str, **more: object) -> list:
    response = await client.post("/chat", json={"content": content, "model": MODEL, **more})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def _summary(client: httpx.AsyncClient, conversation: str, model: str = MODEL) -> list:
    response = await client.post(f"/conversations/{conversation}/summary", json={"model": model})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def test_the_model_restarts_from_the_summary_and_messages_stay(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.turns = [[TextDelta("Uso Postgres."), Usage(10, 5, 5)]]
    conversation = (await _chat(client, "Che database uso? SEGRETO-VECCHIO"))[0][1][
        "conversation_id"
    ]
    provider.turns = [[TextDelta("## Deciso\n- Postgres"), Usage(50, 9, 5)]]
    events = await _summary(client, conversation)
    assert [n for n, _ in events] == ["progress", "summary"]
    content = events[-1][1]["content"]
    assert "- Postgres" in content and "**Assistente:** Uso Postgres." in content
    assert "SEGRETO-VECCHIO" in provider.calls[-1]["messages"][1].content

    await _chat(client, "e adesso?", conversation_id=conversation)
    sent = [m for m in provider.calls[-1]["messages"] if m.role != "system"]
    assert [m.role for m in sent] == ["user", "assistant", "user"]
    assert content in sent[0].content and sent[-1].content == "e adesso?"

    saved = (await client.get(f"/conversations/{conversation}")).json()["messages"]
    assert [m["role"] for m in saved] == ["user", "assistant", "summary", "user", "assistant"]

    # Un secondo riassunto parte dal primo e legge solo i messaggi nuovi.
    provider.turns = [[TextDelta("## Deciso\n- Postgres, sempre"), Usage(5, 5, 5)]]
    await _summary(client, conversation)
    prompt = provider.calls[-1]["messages"][1].content
    assert "Riassunto fin qui" in prompt and "e adesso?" in prompt


async def test_a_failed_summary_leaves_the_chat_alone(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    conversation = (await _chat(client, "ciao"))[0][1]["conversation_id"]
    provider.turns = [[Usage(5, 0, 5)]]  # nessun testo
    assert (await _summary(client, conversation))[-1][0] == "error"
    provider.fail = str(ProviderError("giù"))
    assert (await _summary(client, conversation))[-1][0] == "error"
    saved = (await client.get(f"/conversations/{conversation}")).json()["messages"]
    assert [m["role"] for m in saved] == ["user", "assistant"]


async def test_summary_needs_something_new_and_respects_privacy(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    settings: Settings,
    tmp_path: Path,
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    missing = await client.post(f"/conversations/{uuid.uuid4()}/summary", json={})
    assert missing.status_code == 404
    folder = tmp_path / "progetto"
    folder.mkdir()
    workspace = (
        await client.post(
            "/workspaces",
            json={"name": "p", "root_path": str(folder)},  # solo locale di partenza
        )
    ).json()
    events = await _chat(client, "ciao", workspace_id=workspace["id"])
    url = f"/conversations/{events[0][1]['conversation_id']}/summary"
    calls = len(provider.calls)
    refused = await client.post(url, json={"model": "@ollama/kimi:cloud"})
    assert refused.status_code == 422 and "solo locale" in refused.text
    assert len(provider.calls) == calls
    # Auto: solo modelli locali; subito dopo non c'è più niente da riassumere.
    assert (await _summary(client, events[0][1]["conversation_id"], "auto"))[-1][0] == "summary"
    assert (await client.post(url, json={})).status_code == 422


async def test_long_chats_are_summarized_in_parts(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def limit(self: object, ref: str) -> int:
        return 8_192

    monkeypatch.setattr("app.llm.registry.ModelRegistry.context_limit", limit)
    conversation = (await _chat(client, "x" * 7_000))[0][1]["conversation_id"]
    for _ in range(3):
        await _chat(client, "y" * 7_000, conversation_id=conversation)
    events = await _summary(client, conversation)
    parts = [d for n, d in events if n == "progress"]
    assert len(parts) == parts[0]["parts"] > 1 and events[-1][0] == "summary"
    assert provider.calls[-1]["num_ctx"] == 8_192


async def test_done_says_how_full_the_context_is(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def limit(self: object, ref: str) -> int:
        return 8_192

    monkeypatch.setattr("app.llm.registry.ModelRegistry.context_limit", limit)
    provider.turns = [[TextDelta("ok"), Usage(6_000, 500, 5)]]
    events = await _chat(client, "ciao")
    assert events[-1][1]["window"] == {"used": 6_500, "size": 8_192}
    saved = (await client.get(f"/conversations/{events[0][1]['conversation_id']}")).json()
    assert saved["messages"][-1]["meta"]["window"] == {"used": 6_500, "size": 8_192}
