"""Provider generico per le API compatibili con OpenAI (/chat/completions).

Copre OpenAI, Gemini (endpoint OpenAI-compatibile di Google), OpenRouter, LM Studio, vLLM e i
proxy di terze parti (es. per Antigravity): cambia solo base URL e chiave.
"""

import json
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from app.llm.base import (
    ChatEvent,
    ChatMessage,
    ModelInfo,
    ProviderError,
    RemoteModel,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallDelta,
    Usage,
)

if TYPE_CHECKING:
    from app.llm.images import ImageRequest, ImageResult


def to_openai_message(message: ChatMessage) -> dict[str, Any]:
    if message.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id or message.tool_name or "call",
            "content": message.content,
        }
    if message.role == "assistant" and message.tool_calls:
        return {
            "role": "assistant",
            "content": message.content or None,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    **(c.extra or {}),
                }
                for c in message.tool_calls
            ],
        }
    if message.images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": message.content}]
        parts += [
            {"type": "image_url", "image_url": {"url": f"data:{i.mime};base64,{i.data_b64}"}}
            for i in message.images
        ]
        return {"role": message.role, "content": parts}
    return {"role": message.role, "content": message.content}


@dataclass
class _PendingCall:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)
    extra: dict[str, Any] | None = None

    def finish(self, index: int) -> ToolCall:
        raw = "".join(self.arguments).strip()
        try:
            args = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            args = {"_raw": raw}
        return ToolCall(
            id=self.id or f"call_{index}",
            name=self.name,
            arguments=args if isinstance(args, dict) else {},
            extra=self.extra,
        )


class StreamParser:
    """Accumula i chunk SSE di /chat/completions e produce gli eventi del provider."""

    def __init__(self) -> None:
        self.calls: dict[int, _PendingCall] = {}
        self.usage: dict[str, Any] | None = None

    def feed(self, chunk: dict[str, Any]) -> list[ChatEvent]:
        if error := chunk.get("error"):
            message = error.get("message") if isinstance(error, dict) else error
            raise ProviderError(str(message))
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        events: list[ChatEvent] = []
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            # DeepSeek/OpenRouter usano "reasoning_content" o "reasoning" per il ragionamento.
            thinking = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(thinking, str) and thinking:
                events.append(ThinkingDelta(thinking))
            if content := delta.get("content"):
                events.append(TextDelta(content))
            for raw in delta.get("tool_calls") or []:
                pending = self.calls.setdefault(
                    int(raw.get("index", len(self.calls))), _PendingCall()
                )
                pending.id = raw.get("id") or pending.id
                if isinstance(raw.get("extra_content"), dict):
                    pending.extra = {"extra_content": raw["extra_content"]}
                function = raw.get("function") or {}
                pending.name = function.get("name") or pending.name
                arguments = function.get("arguments")
                if isinstance(arguments, dict):  # alcuni server mandano già l'oggetto
                    arguments = json.dumps(arguments)
                if arguments:
                    pending.arguments.append(arguments)
        return events

    def finish(self, duration_ms: int, gen_ms: int | None = None) -> list[ChatEvent]:
        events: list[ChatEvent] = [
            ToolCallDelta(call.finish(i)) for i, call in sorted(self.calls.items())
        ]
        usage = self.usage or {}
        events.append(
            Usage(
                tokens_in=usage.get("prompt_tokens"),
                tokens_out=usage.get("completion_tokens"),
                duration_ms=duration_ms,
                gen_ms=gen_ms,
            )
        )
        return events


def _price(raw: dict[str, Any], key: str) -> float | None:
    """OpenRouter dà il prezzo per token in dollari (stringa): qui per milione di token."""
    value = (raw.get("pricing") or {}).get(key)
    if value is None:
        return None
    try:
        price = float(str(value)) * 1_000_000
    except (TypeError, ValueError):
        return None
    return round(price, 6) if price >= 0 else None


# Modelli che non fanno chat, riconosciuti dal nome quando l'elenco non lo dice (Groq, OpenAI,
# Mistral…): trascrizione, voce, embedding, moderazione e filtri. Visto dal vivo su Groq:
# whisper, orpheus e prompt-guard nell'elenco come se fossero modelli di chat.
NOT_CHAT = (
    (re.compile(r"whisper|transcri|speech-to-text|\bstt\b", re.I), "audio"),
    (re.compile(r"\btts\b|orpheus|playai-tts|-tts|text-to-speech", re.I), "speech"),
    (re.compile(r"embed", re.I), "embedding"),
    (re.compile(r"moderation|prompt-guard|llama-guard|safeguard", re.I), "moderation"),
    (re.compile(r"dall-e|gpt-image|imagen", re.I), "image_generation"),
)


def _capabilities_from_listing(raw: dict[str, Any]) -> list[str]:
    """OpenRouter descrive le capability; OpenAI e Gemini no (le imposta l'utente). I modelli
    che dal nome non fanno chat non ricevono «completion»: non finiscono negli agenti."""
    model_id = str(raw.get("id") or raw.get("name") or "")
    if not raw.get("architecture"):
        for pattern, capability in NOT_CHAT:
            if pattern.search(model_id):
                return [capability]
    caps = ["completion"]
    modalities = (raw.get("architecture") or {}).get("input_modalities") or []
    if "image" in modalities:
        caps.append("vision")
    if "image" in ((raw.get("architecture") or {}).get("output_modalities") or []):
        caps.append("image_generation")
    params = raw.get("supported_parameters") or []
    if "tools" in params:
        caps.append("tools")
    if "reasoning" in params:
        caps.append("thinking")
    return caps


READ_TIMEOUT_S = 90.0
# Valore documentato da Google per le chiamate senza firma (fatte da altri modelli o inserite).
GEMINI_SKIP_SIGNATURE = "skip_thought_signature_validator"


class OpenAICompatProvider:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str | None,
        *,
        client: httpx.AsyncClient | None = None,
        models_url: str | None = None,
    ) -> None:
        self.name = name
        # Elenco dei modelli: GET <base>/models (OpenAI, Groq, Cerebras, Mistral, OpenRouter,
        # LM Studio, vLLM…) o l'indirizzo indicato nel provider.
        self.models_url = (models_url or "").strip() or "models"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            # Dati che non arrivano per 150 s: il servizio è fermo o sovraccarico (visto dal vivo:
            # Gemini senza risposta per minuti). Si passa oltre invece di aspettare 5 minuti.
            timeout=httpx.Timeout(15.0, read=READ_TIMEOUT_S),
        )

    @property
    def _gemini(self) -> bool:
        return "generativelanguage.googleapis.com" in str(self._client.base_url)

    def _for_service(self, message: dict[str, Any]) -> dict[str, Any]:
        """Gemini 3 con strumenti vuole la «thought_signature» su ogni chiamata della storia:
        quelle fatte da altri modelli (salita da un locale) non ce l'hanno, e Gemini prevede
        per questo un valore segnaposto. Visto dal vivo: «Function call is missing a
        thought_signature» a ogni passo dopo una salita."""
        if not self._gemini or not message.get("tool_calls"):
            return message
        calls = [
            call if call.get("extra_content") else {**call, "extra_content": {
                "google": {"thought_signature": GEMINI_SKIP_SIGNATURE}
            }}
            for call in message["tool_calls"]
        ]  # fmt: skip
        return {**message, "tool_calls": calls}

    async def aclose(self) -> None:
        await self._client.aclose()

    def _models_target(self) -> str:
        """Indirizzo dell'elenco: completo, dal dominio («/v1/models») o relativo alla base."""
        url = self.models_url
        if "://" in url:
            return url
        if url.startswith("/"):
            base = self._client.base_url
            return f"{base.scheme}://{base.netloc.decode()}{url}"
        return url

    async def discover(self) -> list[RemoteModel]:
        """Modelli offerti dal servizio (GET /models), per sceglierli dall'interfaccia."""
        try:
            response = await self._client.get(self._models_target())
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.name} non raggiungibile: {exc}") from exc
        if response.status_code >= 400:
            where = str(response.request.url) if response.request else self.models_url
            raise ProviderError(
                f"{self.name} {response.status_code} su {where}: {_error_detail(response.text)}"
                + (" (indirizzo dell'elenco dei modelli sbagliato? indicalo nel provider)"
                   if response.status_code == 404 else "")
            )  # fmt: skip
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.name}: l'elenco dei modelli non è JSON") from exc
        items = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
        models = []
        for raw in items or []:
            model_id = str(raw.get("id") or raw.get("name") or "").removeprefix("models/")
            if model_id:
                models.append(
                    RemoteModel(
                        id=model_id,
                        capabilities=_capabilities_from_listing(raw),
                        context_length=raw.get("context_length"),
                        description=(raw.get("name") if raw.get("name") != model_id else None),
                        price_in=_price(raw, "prompt"),
                        price_out=_price(raw, "completion"),
                    )
                )
        return sorted(models, key=lambda m: m.id)

    async def list_models(self) -> list[ModelInfo]:  # pragma: no cover - usa il registry
        return []

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        """Vettori dall'endpoint /embeddings (OpenAI, LM Studio, OpenRouter…)."""
        try:
            response = await self._client.post("embeddings", json={"model": model, "input": texts})
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.name} non raggiungibile: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(
                f"{self.name} {response.status_code}: {_error_detail(response.text)}"
            )
        data = sorted(response.json().get("data", []), key=lambda d: d.get("index", 0))
        return [list(map(float, d["embedding"])) for d in data]

    async def generate_images(self, model: str, req: "ImageRequest") -> "ImageResult":
        from app.llm.images import openai_generate_images

        return await openai_generate_images(self._client, self.name, model, req)

    async def chat_stream(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        think: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int | None = None,
        workdir: str | None = None,
    ) -> AsyncIterator[ChatEvent]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [self._for_service(to_openai_message(m)) for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
        parser = StreamParser()
        start = time.perf_counter()
        first_token: float | None = None
        try:
            async with self._client.stream("POST", "chat/completions", json=payload) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")
                    raise ProviderError(
                        f"{self.name} {response.status_code}: {_error_detail(body)}"
                    )
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    for event in parser.feed(json.loads(data)):
                        if first_token is None and isinstance(event, (TextDelta, ThinkingDelta)):
                            first_token = time.perf_counter()
                        yield event
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"{self.name}: nessuna risposta in {READ_TIMEOUT_S:g} s (timeout, servizio lento o "
                "sovraccarico)"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.name} non raggiungibile: {exc}") from exc
        end = time.perf_counter()
        gen_ms = int((end - first_token) * 1000) if first_token is not None else None
        for event in parser.finish(int((end - start) * 1000), gen_ms):
            yield event


def _error_detail(body: str) -> str:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return body[:300]
    if isinstance(parsed, list) and parsed:
        parsed = parsed[0]
    error = parsed.get("error", parsed) if isinstance(parsed, dict) else parsed
    if not isinstance(error, dict):
        return str(error)[:300]
    message = str(error.get("message") or error)
    # OpenRouter mette il motivo vero nei metadati: «Provider returned error» da solo non dice
    # se il limite è del fornitore (modelli :free congestionati) o dell'account.
    metadata = error.get("metadata")
    if isinstance(metadata, dict):
        raw = metadata.get("raw")
        if isinstance(raw, str) and raw.strip().startswith(("{", "[")):
            raw = _error_detail(raw)
        provider = metadata.get("provider_name")
        if raw:
            message = f"{message}: {str(raw).strip()}"
        if provider:
            message += f" (fornitore: {provider})"
    return message[:500]
