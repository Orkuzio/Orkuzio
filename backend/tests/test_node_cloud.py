"""Modelli cloud del nodo server usati da un host: solo quelli concessi, entro il tetto, e per
l'host restano cloud."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.api.routes import node
from app.db.models import HostUsage, Provider
from app.llm.base import (
    ChatMessage,
    ImagePart,
    ModelInfo,
    ProviderError,
    RemoteModel,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallDelta,
    Usage,
)
from app.llm.ollama import OllamaProvider
from app.llm.registry import ConfiguredProvider, ModelRegistry
from app.services.auto_history import spent_this_month
from app.sharing import cloud, store
from app.sharing.gateway import create_gateway

PAID, FREE, UNKNOWN = "@router/x/paid", "@router/free", "@router/unknown"
CALL = ToolCall("c1", "read_file", {"path": "a.py"}, extra={"extra_content": {"sig": "s"}})


def _registry(client: httpx.AsyncClient) -> ModelRegistry:
    return client._transport.app.state.provider  # type: ignore[attr-defined]


class Service:
    """Il servizio cloud, chiamato dal server con la sua chiave."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, list[ChatMessage], Any]] = []
        self.events: list[Any] = [TextDelta("Ciao"), Usage(1_000_000, 500_000, 9)]
        self.error: ProviderError | None = None
        self.hang = False
        self.closed = False

    async def chat_stream(self, model, messages, *, think=None, tools=None, **_: Any):  # noqa: ANN001, ANN201
        self.seen.append((model, messages, tools))
        if self.error:
            raise self.error
        try:
            for event in self.events:
                yield event
            if self.hang:
                await asyncio.sleep(60)
        finally:
            self.closed = True

    async def aclose(self) -> None: ...


@pytest.fixture
async def service(client: httpx.AsyncClient) -> Service:
    found = Service()
    models = [
        ModelInfo(PAID, "router", ["completion", "tools"], remote=True, context_length=9000,
                  price_in=1.0, price_out=2.0),
        ModelInfo(FREE, "router", ["completion"], remote=True, price_in=0.0, price_out=0.0),
        ModelInfo(UNKNOWN, "router", ["completion"], remote=True),
        ModelInfo("@router/draw", "router", ["image_generation"], remote=True),
    ]  # fmt: skip
    agent = ModelInfo("@claude/opus", "claude", ["completion", "agent"], remote=True)
    local = ModelInfo("@ollama/qwen", "ollama", ["completion"])
    registry: ModelRegistry = _registry(client)
    await registry.set_configured([
        ConfiguredProvider("router", "Router", True, found, models),
        ConfiguredProvider("claude", "Claude", True, found, [agent], "claude_code"),
        ConfiguredProvider("ollama", "Ollama", False, found, [local], "ollama"),
    ])  # fmt: skip
    return found


@pytest.fixture
async def linked(client: httpx.AsyncClient, sessionmaker, service):  # noqa: ANN001, ANN201
    """(token, id dell'host, client dell'host verso il server)."""
    added = (await client.post("/node/hosts", json={"name": "portatile"})).json()
    await client.put("/node/sharing", json={"enabled": True})
    gateway = create_gateway(sessionmaker, _registry(client))
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway), base_url="http://server/cloud",
        headers={"Authorization": f"Bearer {added['token']}"},
    )  # fmt: skip
    host = OllamaProvider("http://server/cloud", http, api_key=added["token"])
    yield added["token"], added["hosts"][0]["id"], host
    await http.aclose()


async def _grant(client: httpx.AsyncClient, host_id: str, *models: str, usd=5.0, tokens=1000):  # noqa: ANN001, ANN202
    body = {"cloud_models": list(models), "monthly_usd": usd, "monthly_tokens": tokens}
    return await client.put(f"/node/hosts/{host_id}/cloud", json=body)


async def _ask(host: OllamaProvider, model: str, messages=None, **more: Any) -> list[Any]:  # noqa: ANN001
    messages = messages or [ChatMessage("user", "ciao")]
    return [e async for e in host.chat_stream(model, messages, **more)]


async def test_nothing_is_shared_until_the_user_chooses(client, linked, service) -> None:  # noqa: ANN001
    _, host_id, host = linked
    state = (await client.get("/node")).json()
    assert [m["name"] for m in state["cloud_models"]] == [PAID, FREE, UNKNOWN]
    assert state["hosts"][0]["cloud_models"] == [] and await host.discover() == []
    with pytest.raises(ProviderError, match="404"):
        await _ask(host, "router/x/paid")

    assert (await _grant(client, host_id, "@claude/opus")).status_code == 422
    assert (await _grant(client, "altro", PAID)).status_code == 404
    assert (await _grant(client, host_id, PAID)).status_code == 200
    found = await host.discover()
    assert [(m.id, m.remote, m.context_length, m.price_in) for m in found] == [
        ("router/x/paid", True, 9000, 1.0)
    ]
    with pytest.raises(ProviderError, match="404"):
        await _ask(host, "router/free")  # esiste, ma a questo host non è concesso
    assert service.seen == []


async def test_the_conversation_arrives_whole(client, linked, service) -> None:  # noqa: ANN001
    _, host_id, host = linked
    await _grant(client, host_id, PAID)
    service.events = [ThinkingDelta("mm"), TextDelta("è"), ToolCallDelta(CALL), Usage(10, 5, 9)]
    history = [
        ChatMessage("user", "guarda", images=(ImagePart("image/png", "iVBORw0"),)),
        ChatMessage("assistant", "", tool_calls=(CALL,)),
        ChatMessage("tool", "x = 1", tool_name="read_file", tool_call_id="c1"),
    ]
    tools = [{"type": "function", "function": {"name": "read_file"}}]
    events = await _ask(host, "router/x/paid", history, tools=tools)
    assert events[:3] == service.events[:3]
    assert (events[3].tokens_in, events[3].tokens_out) == (10, 5)
    assert service.seen == [("x/paid", history, tools)]


async def test_the_monthly_cap_of_each_host(client, linked, service, sessionmaker) -> None:  # noqa: ANN001
    _, host_id, host = linked
    await _grant(client, host_id, PAID, FREE, UNKNOWN, usd=3.0)
    await _ask(host, "router/x/paid")  # 1M · 1 $ + 0,5M · 2 $ = 2 $
    await _ask(host, "router/x/paid")
    shown = (await client.get("/node")).json()["hosts"][0]
    assert shown["used_usd"] == pytest.approx(4.0) and shown["used_tokens"] == 0
    with pytest.raises(ProviderError, match=r"403: tetto di spesa .* 4.00 \$ su 3.00"):
        await _ask(host, "router/x/paid")
    await _ask(host, "router/free")  # gratis: il tetto in dollari non c'entra
    await _ask(host, "router/unknown")  # senza prezzo: conta i token
    with pytest.raises(ProviderError, match="tetto di token"):
        await _ask(host, "router/unknown")
    # Quella spesa è anche del server.
    async with sessionmaker() as session:
        assert await spent_this_month(session) == pytest.approx(4.0)
    limits = (await client.get("/limits")).json()
    assert next(p for p in limits["providers"] if p["slug"] == "router")["steps"] == 4
    # Un altro host ha il suo conto; tolto un host, la sua spesa resta.
    await client.post("/node/hosts", json={"name": "altro"})
    rows = {h["name"]: h for h in (await client.get("/node")).json()["hosts"]}
    assert rows["altro"]["used_usd"] == 0
    await client.delete(f"/node/hosts/{host_id}")
    async with sessionmaker() as session:
        assert await spent_this_month(session) == pytest.approx(4.0)


async def test_an_error_costs_nothing_and_an_interruption_does(
    client, linked, service, sessionmaker  # noqa: ANN001
) -> None:  # fmt: skip
    _, host_id, _ = linked
    await _grant(client, host_id, PAID)

    async def answer() -> AsyncIterator[bytes]:
        async with sessionmaker() as session:
            sharing = await store.load_sharing(session)
        models = await cloud.allowed(_registry(client), sharing.hosts[0])
        return cloud.relay(
            sessionmaker, _registry(client), sharing.hosts[0], models[0],
            [ChatMessage("user", "a" * 400)], {},
        )  # fmt: skip

    async def costs() -> list[tuple[int, int]]:
        async with sessionmaker() as session:
            rows = await session.scalars(select(HostUsage))
            return [(r.tokens_in, r.tokens_out) for r in rows]

    service.error = ProviderError("Router 401: chiave non valida")
    lines = [line async for line in await answer()]
    assert b"401" in lines[0] and await costs() == []

    service.error, service.events, service.hang = None, [TextDelta("b" * 80)], True
    seen = asyncio.Event()

    async def read() -> None:
        async for _ in await answer():
            seen.set()

    task = asyncio.create_task(read())
    await seen.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(50):
        if await costs():
            break
        await asyncio.sleep(0.02)
    assert await costs() == [(100, 20)] and service.closed


async def test_on_the_host_they_are_cloud_models(client, sessionmaker, monkeypatch) -> None:  # noqa: ANN001
    offered: list[Any] = []
    token = store.NODE_PREFIX + "abc"
    old_server = True

    async def fake(kind, name, url, key, models_url=None):  # noqa: ANN001, ANN202
        if url.startswith("http://ollama.test"):
            return []  # tornato autonomo: il suo Ollama di prima, senza token
        assert key == token
        if not url.endswith("/cloud"):
            return []
        if old_server:
            raise ProviderError("Ollama non raggiungibile: Client error '404 Not Found'")
        return offered

    monkeypatch.setattr(node, "discover", fake)

    async def same_version(url, token):  # noqa: ANN001, ANN202 — la prova test_updates.py
        pass

    monkeypatch.setattr(node, "_check_version", same_version)
    linked = await client.put("/node/connect", json={"url": "http://10.0.0.2:8020", "token": token})
    assert linked.status_code == 200  # un server di prima: niente modelli cloud
    slugs = [p["slug"] for p in (await client.get("/providers")).json()]
    assert store.CLOUD_SLUG not in slugs

    old_server = False
    offered = [
        RemoteModel("router/x/paid", ["completion"], 9, None, True, price_in=1.0, price_out=2.0)
    ]
    assert (await client.post("/node/refresh")).status_code == 200
    registry: ModelRegistry = _registry(client)
    ref = "@server-cloud/router/x/paid"
    assert registry.is_remote(ref)
    listed = {m.name: m for m in await registry.list_models()}
    assert listed[ref].remote and listed[ref].price_out == 2.0
    row = next(p for p in (await client.get("/providers")).json() if p["slug"] == "server-cloud")
    assert row["remote"] and row["from_server"]
    path = f"/providers/{row['id']}"
    assert (await client.patch(path, json={"remote": False})).status_code == 409

    offered = []  # il server li ha tolti
    await client.post("/node/refresh")
    assert ref not in {m.name for m in await registry.list_models()}
    await client.delete("/node/connect")
    async with sessionmaker() as session:
        found = await session.scalar(select(Provider).where(Provider.slug == store.CLOUD_SLUG))
        assert found is None
    assert (await client.post("/node/refresh")).status_code == 409


def test_the_client_knows_the_two_addresses() -> None:
    token = store.NODE_PREFIX + "x"
    assert OllamaProvider("http://s:1", api_key=token).shared
    link = OllamaProvider("http://s:1/cloud", api_key=token)
    assert link.cloud and not link.shared
