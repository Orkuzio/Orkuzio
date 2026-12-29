import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Provider
from app.llm.base import ChatMessage, ProviderError
from app.llm.openai_compat import OpenAICompatProvider, RemoteModel
from app.llm.registry import ConfiguredProvider, ModelRegistry
from app.security.secrets import decrypt
from tests.conftest import FakeProvider

OPENROUTER = {
    "name": "OpenRouter",
    "base_url": "https://openrouter.ai/api/v1",
    "api_key": "sk-or-segreta",
    "models": [{"id": "anthropic/claude-sonnet-4.5", "capabilities": ["completion", "tools"]}],
}


async def test_registry_routes_refs_to_providers() -> None:
    ollama = FakeProvider()
    remote = OpenAICompatProvider("X", "https://x.test/v1", None)
    registry = ModelRegistry()
    await registry.set_configured([
        ConfiguredProvider("ollama", "Ollama", False, ollama, kind="ollama"),
        ConfiguredProvider("openrouter", "OpenRouter", True, remote),
    ])  # fmt: skip

    assert registry.resolve("@ollama/qwen3:8b") == (ollama, "qwen3:8b")
    # Nomi senza "@" (versioni precedenti) → primo provider Ollama.
    assert registry.normalize("kiwi_kiwi/Qwen3.8:q4k") == "@ollama/kiwi_kiwi/Qwen3.8:q4k"
    assert registry.resolve("qwen3:8b") == (ollama, "qwen3:8b")
    assert registry.normalize("auto") == "auto"
    assert registry.resolve("@openrouter/anthropic/claude") == (remote, "anthropic/claude")
    with pytest.raises(ProviderError, match="«gemini» non configurato"):
        registry.resolve("@gemini/gemini-2.5-pro")
    await registry.aclose()


async def test_registry_without_ollama_explains_what_to_do() -> None:
    registry = ModelRegistry()
    assert await registry.list_models() == []
    with pytest.raises(ProviderError, match="Nessun provider Ollama attivo"):
        registry.resolve("qwen3:8b")


async def test_ollama_provider_is_configurable(client: httpx.AsyncClient) -> None:
    # Il provider Ollama creato al primo avvio si modifica come gli altri: si tolgono modelli…
    ollama = next(p for p in (await client.get("/providers")).json() if p["slug"] == "ollama")
    assert ollama["kind"] == "ollama" and ollama["remote"] is False
    kimi = next(m for m in ollama["models"] if m["id"] == "kimi:cloud")
    assert kimi["remote"] is True  # modello ":cloud" remoto anche se il provider è locale
    keep = [m for m in ollama["models"] if m["id"] in ("qwen3:8b", "kimi:cloud")]
    await client.patch(f"/providers/{ollama['id']}", json={"models": keep})
    names = [m["name"] for m in (await client.get("/models")).json()["models"]]
    assert names == ["@ollama/kimi:cloud", "@ollama/qwen3:8b"]
    # …e si disattiva: niente modelli, e la chat lo dice chiaramente.
    await client.patch(f"/providers/{ollama['id']}", json={"enabled": False})
    assert (await client.get("/models")).json()["models"] == []
    response = await client.post("/chat", json={"model": "qwen3:8b", "content": "ciao"})
    assert "Nessun provider Ollama attivo" in response.text


async def test_seed_creates_ollama_once(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm.base import RemoteModel
    from app.services import provider_seed

    async def fake_discover(kind, name, url, key):  # noqa: ANN001, ANN202
        assert (kind, url) == ("ollama", "http://192.168.1.50:11434")
        return [
            RemoteModel("qwen3:8b", ["completion", "tools"]),
            RemoteModel("bge-m3:latest", ["embedding"]),
            RemoteModel("kimi:cloud", ["completion"], remote=True),
        ]

    monkeypatch.setattr(provider_seed, "discover", fake_discover)
    async with sessionmaker() as session:
        created = await provider_seed.seed_default_providers(session, "http://192.168.1.50:11434")
        assert created is not None and created.slug == "ollama" and created.kind == "ollama"
        # Niente embedding e niente ":cloud" (senza account Ollama darebbero 401).
        assert [m["id"] for m in created.models] == ["qwen3:8b"]
        await session.delete(created)
        await session.commit()
        # Eliminato dall'utente: al riavvio non torna.
        assert await provider_seed.seed_default_providers(session, "http://x") is None
        assert (await session.scalars(select(Provider))).all() == []


async def test_provider_crud_hides_and_encrypts_key(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    created = await client.post("/providers", json=OPENROUTER)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["slug"] == "openrouter" and body["has_key"] is True
    assert "sk-or-segreta" not in created.text

    async with sessionmaker() as session:
        row = await session.scalar(select(Provider).where(Provider.slug == "openrouter"))
        assert row is not None and row.api_key_encrypted != "sk-or-segreta"
        assert decrypt(row.api_key_encrypted or "") == "sk-or-segreta"

    # Il modello configurato compare tra quelli disponibili, come remoto.
    models = (await client.get("/models")).json()["models"]
    claude = next(m for m in models if m["name"] == "@openrouter/anthropic/claude-sonnet-4.5")
    assert claude["remote"] is True and claude["provider"] == "openrouter"

    assert (await client.post("/providers", json=OPENROUTER)).status_code == 409

    patched = await client.patch(f"/providers/{body['id']}", json={"api_key": "", "enabled": False})
    assert patched.json()["has_key"] is False
    names = [m["name"] for m in (await client.get("/models")).json()["models"]]
    assert not any(n.startswith("@openrouter/") for n in names)  # disattivato

    assert (await client.delete(f"/providers/{body['id']}")).status_code == 204
    assert [p["slug"] for p in (await client.get("/providers")).json()] == ["ollama"]


async def test_local_provider_and_custom_slug(client: httpx.AsyncClient) -> None:
    lmstudio = {
        "name": "LM Studio",
        "slug": "lms",
        "base_url": "http://127.0.0.1:1234/v1",
        "remote": False,
        "models": [{"id": "qwen2.5-7b", "capabilities": ["completion", "tools"]}],
    }
    body = (await client.post("/providers", json=lmstudio)).json()
    assert body["slug"] == "lms" and body["has_key"] is False
    models = (await client.get("/models")).json()["models"]
    assert next(m for m in models if m["name"] == "@lms/qwen2.5-7b")["remote"] is False


async def test_discover_uses_saved_key(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str | None] = {}
    original_init = OpenAICompatProvider.__init__

    def spy_init(self, name, base_url, api_key, **kw):  # noqa: ANN001, ANN003
        seen["key"] = api_key
        original_init(self, name, base_url, api_key, **kw)

    async def fake_discover(self) -> list[RemoteModel]:  # noqa: ANN001
        return [RemoteModel("openai/gpt-x", ["completion", "tools"])]

    monkeypatch.setattr(OpenAICompatProvider, "__init__", spy_init)
    monkeypatch.setattr(OpenAICompatProvider, "discover", fake_discover)
    provider_id = (await client.post("/providers", json=OPENROUTER)).json()["id"]

    found = await client.post("/providers/discover", json={"provider_id": provider_id})
    assert found.json() == [
        {"id": "openai/gpt-x", "capabilities": ["completion", "tools"],
         "context_length": None, "description": None, "remote": False,
         "price_in": None, "price_out": None}
    ]  # fmt: skip
    assert seen["key"] == "sk-or-segreta"


async def test_chat_with_configured_provider(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_stream(self, model, messages, **kwargs):  # noqa: ANN001, ANN003, ANN202
        from app.llm.base import TextDelta, Usage

        assert model == "anthropic/claude-sonnet-4.5"
        assert isinstance(messages[-1], ChatMessage)
        yield TextDelta("dal cloud")
        yield Usage(1, 2, 3)

    monkeypatch.setattr(OpenAICompatProvider, "chat_stream", fake_stream)
    await client.post("/providers", json=OPENROUTER)
    response = await client.post(
        "/chat", json={"model": "@openrouter/anthropic/claude-sonnet-4.5", "content": "ciao"}
    )
    assert "dal cloud" in response.text and "event: done" in response.text


async def test_a_provider_keeps_its_models_endpoint_and_fixes_a_pasted_models_url(
    client: httpx.AsyncClient,
) -> None:
    created = (await client.post("/providers", json={
        "name": "Groq", "kind": "openai", "base_url": "https://api.groq.com/openai/v1/models",
    })).json()  # fmt: skip
    assert created["base_url"] == "https://api.groq.com/openai/v1"
    assert created["models_url"] is None
    patched = (await client.patch(f"/providers/{created['id']}", json={
        "base_url": "https://api.mistral.ai/v1/models", "models_url": "/v1/models",
    })).json()  # fmt: skip
    assert patched["base_url"] == "https://api.mistral.ai/v1"
    assert patched["models_url"] == "/v1/models"
    cleared = (await client.patch(f"/providers/{created['id']}", json={"models_url": ""})).json()
    assert cleared["models_url"] is None
