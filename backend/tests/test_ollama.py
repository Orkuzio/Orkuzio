import json

import httpx
import pytest

from app.llm.base import ChatMessage, ProviderError, TextDelta, ThinkingDelta, Usage
from app.llm.ollama import OllamaProvider, parse_chunk, parse_model


def test_parse_chunk_thinking_and_content() -> None:
    raw = {"message": {"role": "assistant", "content": "Ciao", "thinking": "uhm"}, "done": False}
    assert parse_chunk(raw) == [ThinkingDelta("uhm"), TextDelta("Ciao")]


def test_parse_chunk_done_has_usage_in_ms() -> None:
    raw = {
        "message": {"role": "assistant", "content": ""},
        "done": True,
        "prompt_eval_count": 17,
        "eval_count": 191,
        "total_duration": 3_731_108_063,
    }
    assert parse_chunk(raw) == [Usage(tokens_in=17, tokens_out=191, duration_ms=3731)]


def test_parse_chunk_error_raises() -> None:
    with pytest.raises(ProviderError, match="model not found"):
        parse_chunk({"error": "model not found"})


def test_parse_model_marks_cloud_as_remote() -> None:
    cloud = parse_model(
        {
            "name": "kimi:cloud",
            "size": 320,
            "remote_host": "https://ollama.com",
            "capabilities": ["completion"],
            "details": {"parameter_size": "1.04T"},
        }
    )
    local = parse_model({"name": "qwen3:8b", "size": 5, "details": {}})
    assert cloud.remote and cloud.parameter_size == "1.04T"
    assert not local.remote and local.capabilities == [] and local.parameter_size is None


def _provider(handler: httpx.MockTransport) -> OllamaProvider:
    return OllamaProvider(
        "http://ollama", client=httpx.AsyncClient(transport=handler, base_url="http://ollama")
    )


async def test_chat_stream_sends_payload_and_parses_lines() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        lines = [
            {"message": {"content": "Ci"}, "done": False},
            {"message": {"content": "ao"}, "done": False},
            {"message": {"content": ""}, "done": True, "eval_count": 2},
        ]
        return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines))

    provider = _provider(httpx.MockTransport(handler))
    events = [
        e
        async for e in provider.chat_stream("qwen3:8b", [ChatMessage("user", "ciao")], think=False)
    ]

    assert seen == {
        "model": "qwen3:8b",
        "messages": [{"role": "user", "content": "ciao"}],
        "stream": True,
        "think": False,
        "keep_alive": "30m",  # richiesta interattiva: il modello resta caricato
        "options": {"num_predict": 12_288},  # tetto alla singola risposta
    }
    assert events == [TextDelta("Ci"), TextDelta("ao"), Usage(None, 2, None)]


async def test_a_response_cut_by_the_output_cap_is_an_error_not_an_answer() -> None:
    """Visto dal vivo: qwen3:8b in un ciclo, 162.000 token in 50 minuti. Il tetto la ferma, e
    la risposta troncata diventa un errore (in Auto si sale di gradino), non una risposta."""

    def handler(request: httpx.Request) -> httpx.Response:
        lines = [
            {"message": {"content": "bla "}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "length",
             "eval_count": 12_288},
        ]  # fmt: skip
        return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines))

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="Risposta interrotta dopo 12288 token"):
        _ = [e async for e in provider.chat_stream("qwen3:8b", [ChatMessage("user", "x")])]


async def test_chat_stream_http_error_becomes_provider_error() -> None:
    provider = _provider(
        httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "model 'x' not found"}))
    )
    with pytest.raises(ProviderError, match="404: model 'x' not found"):
        _ = [e async for e in provider.chat_stream("x", [ChatMessage("user", "ciao")])]


async def test_list_models_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError, match="non raggiungibile"):
        await _provider(httpx.MockTransport(handler)).list_models()


async def test_discover_hides_cloud_models_on_a_local_server() -> None:
    tags = {"models": [
        {"name": "qwen3:8b", "capabilities": ["completion", "tools"], "details": {}},
        {"name": "kimi-k2.6:cloud", "remote_host": "https://ollama.com",
         "capabilities": ["completion"], "details": {}},
    ]}  # fmt: skip
    local = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=tags)))
    assert [m.id for m in await local.discover()] == ["qwen3:8b"]


async def test_ollama_cloud_uses_key_and_marks_models_remote() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools", "vision"]})
        return httpx.Response(200, json={"models": [{"name": "kimi-k2.6", "details": {}}]})

    cloud = OllamaProvider("https://ollama.com", api_key="ok-key")
    await cloud.aclose()
    cloud._client = httpx.AsyncClient(  # noqa: SLF001 — client finto con le stesse intestazioni
        transport=httpx.MockTransport(handler), base_url="https://ollama.com",
        headers={"Authorization": "Bearer ok-key"},
    )  # fmt: skip
    models = await cloud.discover()
    assert [(m.id, m.remote, m.capabilities) for m in models] == [
        ("kimi-k2.6", True, ["completion", "tools", "vision"])  # capability da /api/show
    ]
    assert seen and all(h == "Bearer ok-key" for h in seen)
    # Anche senza chiave (solo per elencare i modelli) ollama.com resta cloud.
    assert OllamaProvider("https://ollama.com").cloud
    assert not OllamaProvider("http://192.168.1.50:11434").cloud


def test_usage_has_generation_prompt_and_load_times() -> None:
    raw = {
        "message": {"content": ""}, "done": True, "prompt_eval_count": 40, "eval_count": 120,
        "total_duration": 3_000_000_000, "eval_duration": 1_500_000_000,
        "prompt_eval_duration": 200_000_000, "load_duration": 1_100_000_000,
    }  # fmt: skip
    assert parse_chunk(raw) == [Usage(40, 120, 3000, gen_ms=1500, prompt_ms=200, load_ms=1100)]


async def test_gpu_share_from_ps() -> None:
    ps = {"models": [
        {"name": "qwen3:8b", "size": 6_000, "size_vram": 6_000},
        {"name": "qwen3:32b", "size": 20_000, "size_vram": 12_000},
    ]}  # fmt: skip
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=ps)))
    assert await provider.gpu_share("qwen3:8b") == 100
    assert await provider.gpu_share("qwen3:32b") == 60  # in parte su CPU
    assert await provider.gpu_share("gemma3:12b") is None  # non caricato
