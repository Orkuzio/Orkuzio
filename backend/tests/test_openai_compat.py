import json

import httpx
import pytest

from app.llm.base import (
    ChatMessage,
    ImagePart,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallDelta,
    Usage,
)
from app.llm.openai_compat import OpenAICompatProvider, StreamParser, to_openai_message


def test_messages_in_openai_format() -> None:
    call = ToolCall("call_1", "search", {"query": "total"})
    assert to_openai_message(ChatMessage("assistant", "", tool_calls=(call,))) == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "search", "arguments": '{"query": "total"}'}}
        ],
    }  # fmt: skip
    tool = ChatMessage("tool", "risultato", tool_name="search", tool_call_id="call_1")
    assert to_openai_message(tool) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "risultato",
    }
    image = ChatMessage("user", "cosa vedi?", images=(ImagePart("image/png", "QUJD"),))
    assert to_openai_message(image)["content"] == [
        {"type": "text", "text": "cosa vedi?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]


def test_stream_parser_assembles_tool_call_fragments() -> None:
    parser = StreamParser()
    chunks = [
        {"choices": [{"delta": {"reasoning_content": "penso"}}]},
        {"choices": [{"delta": {"content": "Cerco"}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"que'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": 'ry": "total"}'}}]}}]},
        {"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 9}},
    ]  # fmt: skip
    events = [e for chunk in chunks for e in parser.feed(chunk)]
    assert events == [ThinkingDelta("penso"), TextDelta("Cerco")]
    assert parser.finish(1234) == [
        ToolCallDelta(ToolCall("c1", "search", {"query": "total"})),
        Usage(tokens_in=40, tokens_out=9, duration_ms=1234),
    ]


def test_stream_parser_raises_on_error_chunk() -> None:
    with pytest.raises(ProviderError, match="quota"):
        StreamParser().feed({"error": {"message": "quota esaurita"}})


def _client(handler: httpx.MockTransport) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        "OpenRouter",
        "https://example.test/v1",
        "sk-test",
        client=httpx.AsyncClient(transport=handler, base_url="https://example.test/v1/"),
    )


async def test_chat_stream_over_sse() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        lines = [
            {"choices": [{"delta": {"content": "Ciao"}}]},
            {"choices": [{"delta": {"content": "!"}}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
        ]
        body = "".join(f"data: {json.dumps(x)}\n\n" for x in lines) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    tools = [{"type": "function", "function": {"name": "search"}}]
    events = [
        e
        async for e in _client(httpx.MockTransport(handler)).chat_stream(
            "anthropic/claude", [ChatMessage("user", "ciao")], tools=tools, num_ctx=999
        )
    ]
    assert seen["url"] == "https://example.test/v1/chat/completions"
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["model"] == "anthropic/claude" and body["tools"] == tools
    assert body["stream_options"] == {"include_usage": True} and "options" not in body
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta("Ciao"), TextDelta("!")]
    usage = events[-1]
    assert isinstance(usage, Usage) and usage.tokens_out == 2


async def test_http_error_message_is_extracted() -> None:
    provider = _client(httpx.MockTransport(
        lambda r: httpx.Response(401, json={"error": {"message": "Invalid API key"}})))  # fmt: skip
    with pytest.raises(ProviderError, match="OpenRouter 401: Invalid API key"):
        _ = [e async for e in provider.chat_stream("x", [ChatMessage("user", "ciao")])]


async def test_discover_reads_capabilities_when_available() -> None:
    listing = {
        "data": [
            {"id": "openai/gpt-x", "context_length": 128000,
             "architecture": {"input_modalities": ["text", "image"]},
             "supported_parameters": ["tools", "reasoning"]},
            {"id": "models/gemini-2.5-pro"},
        ]
    }  # fmt: skip
    provider = _client(httpx.MockTransport(lambda r: httpx.Response(200, json=listing)))
    models = await provider.discover()
    assert [(m.id, m.capabilities, m.context_length) for m in models] == [
        ("gemini-2.5-pro", ["completion"], None),
        ("openai/gpt-x", ["completion", "vision", "tools", "thinking"], 128000),
    ]


def test_finish_reports_generation_time() -> None:
    parser = StreamParser()
    parser.feed({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 50}})
    assert parser.finish(2000, gen_ms=1000)[-1] == Usage(5, 50, 2000, gen_ms=1000)


def test_a_pasted_models_url_becomes_the_base() -> None:
    """Visto dal vivo: base «https://api.groq.com/openai/v1/models», l'app chiedeva
    «…/models/models» (404)."""
    from app.llm.registry import split_base_url

    assert (
        split_base_url("https://api.groq.com/openai/v1/models") == "https://api.groq.com/openai/v1"
    )
    assert (
        split_base_url("https://api.groq.com/openai/v1/models/") == "https://api.groq.com/openai/v1"
    )
    assert split_base_url("https://api.mistral.ai/v1/") == "https://api.mistral.ai/v1"


async def test_discover_reads_the_configured_models_endpoint_and_skips_non_chat_models() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/v1beta/models":
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-3-flash"}, {"name": "models/text-embedding-005"},
            ]})  # fmt: skip
        return httpx.Response(200, json={"data": [
            {"id": "openai/gpt-oss-120b"}, {"id": "whisper-large-v3"},
            {"id": "canopylabs/orpheus-v1-english"}, {"id": "meta-llama/llama-prompt-guard-2-22m"},
        ]})  # fmt: skip

    transport = httpx.MockTransport(handler)
    default = OpenAICompatProvider(
        "Groq", "https://api.groq.com/openai/v1", "k",
        client=httpx.AsyncClient(transport=transport, base_url="https://api.groq.com/openai/v1/"),
    )  # fmt: skip
    found = {m.id: m.capabilities for m in await default.discover()}
    assert seen[-1] == "https://api.groq.com/openai/v1/models"
    assert found["openai/gpt-oss-120b"] == ["completion"]
    assert found["whisper-large-v3"] == ["audio"]
    assert found["canopylabs/orpheus-v1-english"] == ["speech"]
    assert found["meta-llama/llama-prompt-guard-2-22m"] == ["moderation"]
    custom = OpenAICompatProvider(
        "Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "k",
        client=httpx.AsyncClient(transport=transport,
                                 base_url="https://generativelanguage.googleapis.com/v1beta/openai/"),
        models_url="https://generativelanguage.googleapis.com/v1beta/models",
    )  # fmt: skip
    found = {m.id: m.capabilities for m in await custom.discover()}
    assert seen[-1] == "https://generativelanguage.googleapis.com/v1beta/models"
    assert found == {"gemini-3-flash": ["completion"], "text-embedding-005": ["embedding"]}
    custom.models_url = "/v1beta/models"  # dal dominio, non dalla base
    await custom.discover()
    assert seen[-1] == "https://generativelanguage.googleapis.com/v1beta/models"


async def test_a_wrong_models_endpoint_says_where_it_looked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "unknown url"}})

    provider = _client(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match=r"404 su https://example.test/v1/models.*sbagliato"):
        await provider.discover()


def test_gemini_thought_signature_goes_back_with_the_call() -> None:
    """Visto dal vivo: «Function call is missing a thought_signature» a ogni passo con Gemini 3."""
    from app.llm.base import ChatMessage, ToolCallDelta
    from app.llm.openai_compat import StreamParser, to_openai_message

    parser = StreamParser()
    parser.feed({"choices": [{"delta": {"tool_calls": [{
        "index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"path": "a"}'},
        "extra_content": {"google": {"thought_signature": "sig=="}},
    }]}}]})  # fmt: skip
    [call] = [e.call for e in parser.finish(10) if isinstance(e, ToolCallDelta)]
    assert call.extra == {"extra_content": {"google": {"thought_signature": "sig=="}}}
    sent = to_openai_message(ChatMessage("assistant", "", tool_calls=(call,)))
    assert sent["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "sig=="}}


async def test_gemini_gets_a_placeholder_signature_for_calls_made_by_other_models() -> None:
    """Visto dal vivo: dopo la salita da un modello locale, Gemini rifiutava la storia
    («Function call is missing a thought_signature»)."""
    import json as _json

    from app.llm.base import ChatMessage, ToolCall
    from app.llm.openai_compat import GEMINI_SKIP_SIGNATURE

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(_json.loads(request.content))
        body = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    base = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini = OpenAICompatProvider("Gemini", base, "k", client=httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=base))  # fmt: skip
    local_call = ToolCall("c1", "read_file", {"path": "a.php"})
    signed = {"extra_content": {"google": {"thought_signature": "vera"}}}
    own_call = ToolCall("c2", "read_file", {"path": "b.php"}, extra=signed)
    history = [
        ChatMessage("user", "leggi"),
        ChatMessage("assistant", "", tool_calls=(local_call,)),
        ChatMessage("tool", "…", tool_call_id="c1"),
        ChatMessage("assistant", "", tool_calls=(own_call,)),
        ChatMessage("tool", "…", tool_call_id="c2"),
    ]
    async for _ in gemini.chat_stream("gemini-3.5-flash", history):
        pass
    calls = [m["tool_calls"][0] for m in sent[0]["messages"] if m.get("tool_calls")]
    assert calls[0]["extra_content"]["google"]["thought_signature"] == GEMINI_SKIP_SIGNATURE
    assert calls[1]["extra_content"]["google"]["thought_signature"] == "vera"


async def test_a_silent_service_is_a_clear_transient_error() -> None:
    """Visto dal vivo: Gemini senza risposta per minuti, la revisione ferma ad aspettare."""
    from app.llm.base import ChatMessage
    from app.runtime.model_health import classify

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("silenzio", request=request)

    provider = _client(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="nessuna risposta in 90 s") as caught:
        async for _ in provider.chat_stream("m", [ChatMessage("user", "ciao")]):
            pass
    assert classify(str(caught.value)) is False  # temporaneo: saltato per 2 minuti


def test_openrouter_errors_show_the_real_reason() -> None:
    from app.llm.openai_compat import _error_detail

    raw = "google/gemma-4-26b-a4b-it:free is temporarily rate-limited upstream. Retry shortly."
    metadata = {"raw": raw, "provider_name": "Google AI Studio"}
    upstream = json.dumps(
        {"error": {"message": "Provider returned error", "code": 429, "metadata": metadata}}
    )
    detail = _error_detail(upstream)
    assert detail.startswith(
        "Provider returned error: google/gemma-4-26b-a4b-it:free is temporarily"
    )
    assert detail.endswith("(fornitore: Google AI Studio)")
    # Il motivo del fornitore a volte è a sua volta un JSON: se ne prende il messaggio.
    nested = json.dumps({"error": {"message": "Provider returned error", "metadata": {
        "raw": json.dumps({"error": {"message": "Quota exceeded"}}),
    }}})  # fmt: skip
    assert _error_detail(nested) == "Provider returned error: Quota exceeded"
    assert _error_detail(json.dumps({"error": {"message": "Invalid key"}})) == "Invalid key"
