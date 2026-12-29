import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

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
from app.sharing.store import CLOUD_PATH, NODE_PREFIX, PROTOCOL, PROTOCOL_HEADER
from app.system import gpu


def _ns_to_ms(value: Any) -> int | None:
    return int(value) // 1_000_000 if isinstance(value, int) else None


def parse_model(raw: dict[str, Any]) -> ModelInfo:
    details = raw.get("details") or {}
    # Solo dal nodo server, per i suoi modelli cloud: contesto e prezzi.
    known = raw.get("aiorch") or {}
    return ModelInfo(
        name=raw["name"],
        provider="ollama",
        capabilities=list(raw.get("capabilities") or []),
        parameter_size=details.get("parameter_size") or None,
        size_bytes=raw.get("size"),
        remote=bool(raw.get("remote_host")),
        context_length=known.get("context_length"),
        price_in=known.get("price_in"),
        price_out=known.get("price_out"),
    )


def parse_chunk(raw: dict[str, Any]) -> list[ChatEvent]:
    """Traduce una riga NDJSON di /api/chat negli eventi del provider."""
    if error := raw.get("error"):
        raise ProviderError(str(error))
    events: list[ChatEvent] = []
    message = raw.get("message") or {}
    if thinking := message.get("thinking"):
        events.append(ThinkingDelta(thinking))
    if content := message.get("content"):
        events.append(TextDelta(content))
    for index, raw_call in enumerate(message.get("tool_calls") or []):
        function = raw_call.get("function") or {}
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            # Alcuni modelli restituiscono gli argomenti come stringa JSON.
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {"_raw": arguments}
        events.append(
            ToolCallDelta(
                ToolCall(
                    id=str(raw_call.get("id") or f"call_{index}"),
                    name=str(function.get("name") or ""),
                    arguments=arguments if isinstance(arguments, dict) else {},
                    extra=raw_call.get("extra"),
                )
            )
        )
    if raw.get("done"):
        events.append(
            Usage(
                tokens_in=raw.get("prompt_eval_count"),
                tokens_out=raw.get("eval_count"),
                duration_ms=_ns_to_ms(raw.get("total_duration")),
                gen_ms=_ns_to_ms(raw.get("eval_duration")),
                prompt_ms=_ns_to_ms(raw.get("prompt_eval_duration")),
                load_ms=_ns_to_ms(raw.get("load_duration")),
            )
        )
    return events


def to_ollama_message(message: ChatMessage, *, extra: bool = False) -> dict[str, Any]:
    """Con `extra` anche i dati del servizio nelle chiamate: li capisce solo il nodo server."""
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.images:
        out["images"] = [img.data_b64 for img in message.images]
    if message.tool_calls:
        out["tool_calls"] = [
            {"id": c.id, "function": {"name": c.name, "arguments": c.arguments}}
            | ({"extra": c.extra} if extra and c.extra else {})
            for c in message.tool_calls
        ]
    if message.tool_name:
        out["tool_name"] = message.tool_name
    if message.tool_call_id:
        out["tool_call_id"] = message.tool_call_id
    return out


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        client: httpx.AsyncClient | None = None,
        *,
        api_key: str | None = None,
    ) -> None:
        self.base_url = base_url
        # Ollama Cloud (https://ollama.com, con chiave): tutti i modelli sono remoti.
        # Con il token di un nodo server dell'utente i modelli non sono «cloud».
        node = bool(api_key) and api_key.startswith(NODE_PREFIX)
        # I modelli cloud del server, invece, cloud restano: i testi escono da casa.
        self.server_cloud = node and base_url.rstrip("/").endswith(CLOUD_PATH)
        self.shared = node and not self.server_cloud
        self.cloud = "ollama.com" in base_url or (bool(api_key) and not self.shared)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        if node:
            headers[PROTOCOL_HEADER] = str(PROTOCOL)
        self._client = client or httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=httpx.Timeout(10.0, read=300.0)
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_models(self) -> list[ModelInfo]:
        try:
            response = await self._client.get("/api/tags")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama non raggiungibile: {exc}") from exc
        return [parse_model(m) for m in response.json().get("models", [])]

    async def gpu_share(self, model: str) -> int | None:
        """Quota del modello caricata in VRAM (0-100) secondo /api/ps: 100 = tutto su GPU,
        meno = in parte su CPU/RAM (più lento). None se il modello non risulta caricato."""
        try:
            response = await self._client.get("/api/ps")
            response.raise_for_status()
        except httpx.HTTPError:
            return None
        for loaded in response.json().get("models", []):
            if loaded.get("name") == model or loaded.get("model") == model:
                size, vram = loaded.get("size") or 0, loaded.get("size_vram") or 0
                return round(vram * 100 / size) if size else None
        return None

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        """Vettori per i testi (es. bge-m3), con /api/embed."""
        try:
            response = await self._client.post(
                "/api/embed", json={"model": model, "input": texts, "truncate": True}
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama non raggiungibile: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(f"Embedding con {model}: {response.text[:200]}")
        return [list(map(float, v)) for v in response.json().get("embeddings", [])]

    async def _show_capabilities(self, model: str) -> list[str]:
        try:
            response = await self._client.post("/api/show", json={"model": model})
            if response.status_code < 400:
                return list(response.json().get("capabilities") or [])
        except httpx.HTTPError:
            pass
        return []

    async def gpu_context_limit(
        self, model: str, vram_gb: float, element_bytes: float = 2.0
    ) -> int | None:
        """Contesto che sta nella GPU per questo modello (vedi gpu_fit), con la cache per
        modello: metadati e dimensione non cambiano finché il modello resta quello."""
        from app.llm.gpu_fit import context_that_fits

        if self.cloud or model.endswith(":cloud"):
            return None
        cache: dict[str, int | None] = self.__dict__.setdefault("_fit_cache", {})
        if model in cache:
            return cache[model]
        try:
            shown = await self._client.post("/api/show", json={"model": model})
            tags = await self._client.get("/api/tags")
            shown.raise_for_status()
            tags.raise_for_status()
            size = next((int(m.get("size") or 0) for m in tags.json().get("models", [])
                         if m.get("name") == model), 0)  # fmt: skip
            limit = context_that_fits(
                shown.json().get("model_info") or {}, size, vram_gb, element_bytes
            )
        except (httpx.HTTPError, ValueError):
            return None  # niente metadati: niente limite (resta l'accorciamento)
        cache[model] = limit
        return limit

    async def discover(self) -> list[RemoteModel]:
        """Modelli disponibili con le loro capability.

        Su un server locale i modelli ":cloud" vengono esclusi: passano da ollama.com e senza
        un account non funzionano (401). Si usano con un provider "Ollama Cloud" con chiave.
        """
        found = []
        for m in sorted(await self.list_models(), key=lambda m: m.name):
            if m.remote and not self.cloud:
                continue
            capabilities = m.capabilities or await self._show_capabilities(m.name)
            found.append(
                RemoteModel(
                    id=m.name,
                    capabilities=capabilities or ["completion"],
                    description=m.parameter_size,
                    remote=self.cloud or m.remote,
                    context_length=m.context_length,
                    price_in=m.price_in,
                    price_out=m.price_out,
                )
            )
        return found

    async def shared_context_limit(self, model: str) -> int | None:
        """Sul nodo host: quanto contesto sta nella GPU del server, detto da lui."""
        cache: dict[str, int | None] = self.__dict__.setdefault("_shared_cache", {})
        if model not in cache:
            try:
                shown = await self._client.post("/api/show", json={"model": model})
                shown.raise_for_status()
                cache[model] = shown.json().get("aiorch_context_limit")
            except (httpx.HTTPError, ValueError):
                return None
        return cache[model]

    async def unload(self, model: str) -> None:
        """Toglie il modello dalla memoria subito (serve la GPU ad altro)."""
        with contextlib.suppress(httpx.HTTPError):
            await self._client.post("/api/generate", json={"model": model, "keep_alive": 0})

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
            "messages": [to_ollama_message(m, extra=self.server_cloud) for m in messages],
            "stream": True,
        }
        if think is not None:
            payload["think"] = think
        if tools:
            payload["tools"] = tools
        from app.config import get_settings

        # Tetto alla singola risposta: senza, un modello in un ciclo genera senza fine (visto:
        # 162.000 token in 50 minuti) e blocca Ollama anche per le altre app.
        max_output = get_settings().agent_max_output_tokens
        options: dict[str, Any] = {"num_predict": max_output} if max_output else {}
        if num_ctx:
            options["num_ctx"] = num_ctx
        if options:
            payload["options"] = options
        if (keep := gpu.keep_alive()) and not self.cloud:
            payload["keep_alive"] = keep  # il modello della chat resta caricato
        try:
            async with self._client.stream("POST", "/api/chat", json=payload) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")
                    try:
                        parsed = json.loads(body)
                        # «detail» lo scrive il nodo server, «error» Ollama.
                        detail = parsed.get("error") or parsed.get("detail") or body
                    except json.JSONDecodeError:
                        detail = body
                    if self.server_cloud:
                        raise ProviderError(f"Nodo server {response.status_code}: {detail}")
                    if response.status_code == 401:
                        detail = (
                            "chiave di Ollama Cloud mancante o non valida (impostala nel provider)"
                            if self.cloud
                            else "modello cloud senza account: usa un provider «Ollama Cloud» con "
                            "la chiave di ollama.com/settings/keys"
                        )
                    raise ProviderError(f"Ollama {response.status_code}: {detail}")
                async for line in response.aiter_lines():
                    if line.strip():
                        raw = json.loads(line)
                        for event in parse_chunk(raw):
                            yield event
                        if raw.get("done") and raw.get("done_reason") == "length" and max_output:
                            # Troncata dal tetto: non è una risposta finita, va trattata come un
                            # errore del modello (in Auto si sale di gradino).
                            produced = raw.get("eval_count") or 0
                            if produced < max_output:
                                # Visto dal vivo: «dopo 1715 token, tetto 12288» era il contesto
                                # pieno (prompt lungo), non il tetto.
                                raise ProviderError(
                                    f"Risposta interrotta dopo {produced} token: contesto del "
                                    f"modello pieno (prompt di {raw.get('prompt_eval_count')} "
                                    f"token, contesto {num_ctx or 'predefinito'})"
                                )
                            raise ProviderError(
                                f"Risposta interrotta dopo {produced} token: "
                                f"superato il tetto per risposta ({max_output})"
                            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama non raggiungibile: {exc}") from exc
