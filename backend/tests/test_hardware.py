import httpx
import pytest

from app.llm import registry as registry_module
from app.llm.ollama import OllamaProvider
from app.llm.registry import ConfiguredProvider, ModelRegistry
from app.system import hardware
from tests.conftest import FakeProvider, parse_sse


def test_is_this_machine() -> None:
    assert hardware.is_this_machine("http://127.0.0.1:11434")
    assert hardware.is_this_machine("http://localhost:11434")
    assert not hardware.is_this_machine("https://ollama.com")


async def test_registry_hardware_for_local_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    ps = {"models": [{"name": "qwen3:8b", "size": 10, "size_vram": 10}]}
    local = OllamaProvider("http://127.0.0.1:11434")
    await local.aclose()
    local._client = httpx.AsyncClient(  # noqa: SLF001
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=ps)),
        base_url="http://127.0.0.1:11434",
    )
    cloud = OllamaProvider("https://ollama.com", api_key="k")
    monkeypatch.setattr(registry_module, "gpu_name", lambda: "RTX 5060 Ti")
    registry = ModelRegistry()
    await registry.set_configured([
        ConfiguredProvider("ollama", "Ollama", False, local, kind="ollama"),
        ConfiguredProvider("cloud", "Ollama Cloud", True, cloud, kind="ollama"),
        ConfiguredProvider("or", "OR", True, FakeProvider()),
    ])  # fmt: skip
    assert await registry.hardware("@ollama/qwen3:8b") == {"gpu_percent": 100, "gpu": "RTX 5060 Ti"}
    assert await registry.hardware("@cloud/kimi-k2.6") is None  # remoto: niente GPU nostra
    assert await registry.hardware("@or/x") is None
    await registry.aclose()


async def test_done_event_reports_request_totals_and_gpu(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001

    async def fake_hardware(ref: str) -> dict:
        return {"gpu_percent": 100, "gpu": "RTX 5060 Ti"}

    monkeypatch.setattr(registry, "hardware", fake_hardware)
    response = await client.post("/chat", json={"model": "qwen3:8b", "content": "ciao"})
    done = parse_sse(response.text)[-1][1]
    assert done["tokens_in"] == 12 and done["tokens_out"] == 2 and done["remote"] is False
    assert done["gpu_percent"] == 100 and done["gpu"] == "RTX 5060 Ti"
    conv = (
        await client.get(f"/conversations/{parse_sse(response.text)[0][1]['conversation_id']}")
    ).json()
    reply = conv["messages"][-1]
    assert reply["gpu_percent"] == 100 and reply["gpu"] == "RTX 5060 Ti"


def test_a_local_model_always_gets_the_same_context() -> None:
    from app.llm.registry import steady_context

    # Piano (8192), agente (32768) e chiamate senza contesto: stesso valore, nessuna ricarica.
    assert {steady_context(n, 32_768) for n in (None, 4_096, 8_192, 32_768)} == {32_768}
    assert steady_context(8_192, 131_072) == 32_768  # non oltre quello degli agenti
    assert steady_context(16_384, 8_192) == 16_384  # chi ne chiede di più lo ottiene
    assert steady_context(4_096, None) == 4_096 and steady_context(None, None) is None


async def test_registry_sends_the_steady_context(monkeypatch) -> None:
    from app.llm.base import ChatMessage, TextDelta
    from app.llm.registry import ModelRegistry

    seen: list[int | None] = []

    class Client:
        async def chat_stream(self, model, messages, *, num_ctx=None, **_):
            seen.append(num_ctx)
            yield TextDelta("ok")

    async def limit(self, ref):
        return 16_384

    monkeypatch.setattr(ModelRegistry, "resolve", lambda self, ref: (Client(), ref))
    monkeypatch.setattr(ModelRegistry, "context_limit", limit)
    for asked in (None, 8_192, 16_384):
        async for _ in ModelRegistry().chat_stream("m", [ChatMessage("user", "x")], num_ctx=asked):
            pass
    assert seen == [16_384] * 3
