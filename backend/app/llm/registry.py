"""Registro dei modelli: tutti i provider vengono dal database, nessuno è integrato.

Riferimenti: `@ollama/qwen3:8b` → provider con slug `ollama`, modello `qwen3:8b`;
`@openrouter/anthropic/claude-sonnet-4.5` → slug `openrouter`. Un nome senza `@` (formato
delle versioni precedenti, es. `qwen3:8b`) va al primo provider di tipo Ollama.
Il registro implementa ModelProvider, quindi il resto del codice non sa da dove arriva un modello.
"""

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Provider
from app.llm.base import (
    ChatEvent,
    ChatMessage,
    ModelInfo,
    ModelProvider,
    ProviderError,
    RemoteModel,
)
from app.llm.cli_agent import AGENT_KINDS, CliAgentProvider
from app.llm.images import ComfyUIProvider, ImageRequest, ImageResult
from app.llm.ollama import OllamaProvider
from app.llm.openai_compat import OpenAICompatProvider
from app.security.secrets import decrypt
from app.system.hardware import gpu_name, is_this_machine

REF = re.compile(r"^@(?P<slug>[a-z0-9][a-z0-9-]*)/(?P<model>.+)$")
KINDS = ("ollama", "openai", "comfyui", *AGENT_KINDS)


def model_ref(slug: str, model_id: str) -> str:
    return f"@{slug}/{model_id}"


MODELS_SUFFIX = re.compile(r"/models/?$")


def split_base_url(base_url: str) -> str:
    """Base dell'API da un indirizzo incollato: chi incolla l'elenco dei modelli
    («https://api.groq.com/openai/v1/models») intende la base «…/openai/v1» (visto dal vivo:
    l'app chiedeva «…/models/models», che non esiste)."""
    return MODELS_SUFFIX.sub("", base_url.strip()).rstrip("/")


def make_client(
    kind: str, name: str, base_url: str, api_key: str | None, models_url: str | None = None
) -> Any:
    """Client per un tipo di provider: ha discover(), chat_stream() e aclose()."""
    if kind == "ollama":
        return OllamaProvider(base_url.rstrip("/"), api_key=api_key)
    if kind == "comfyui":
        return ComfyUIProvider(base_url)
    if kind in AGENT_KINDS:
        # Per gli agenti CLI "base_url" contiene il comando da eseguire.
        return CliAgentProvider(kind, base_url, name, api_key)
    return OpenAICompatProvider(name, split_base_url(base_url), api_key, models_url=models_url)


async def discover(
    kind: str, name: str, base_url: str, api_key: str | None, models_url: str | None = None
) -> list[RemoteModel]:
    client = make_client(kind, name, base_url, api_key, models_url)
    try:
        return await client.discover()
    finally:
        await client.aclose()


@dataclass
class ConfiguredProvider:
    slug: str
    name: str
    remote: bool
    client: Any
    models: list[ModelInfo] = field(default_factory=list)
    kind: str = "openai"
    # Indirizzo del server (o comando dell'agente): i modelli sullo stesso server locale si
    # mettono in fila, quelli su server diversi possono lavorare insieme.
    base_url: str = ""


ClientFactory = Callable[[str, str, str, str | None], Any]


def configured_from_record(
    record: Provider, factory: ClientFactory = make_client
) -> ConfiguredProvider:
    key = decrypt(record.api_key_encrypted) if record.api_key_encrypted else None
    client = factory(record.kind, record.name, record.base_url, key)
    models = [
        ModelInfo(
            name=model_ref(record.slug, str(m["id"])),
            provider=record.slug,
            capabilities=list(m.get("capabilities") or ["completion"]),
            # Un modello ":cloud" di un Ollama locale esce comunque dalla macchina.
            remote=record.remote or bool(m.get("remote")),
            context_length=m.get("context_length"),
            price_in=m.get("price_in"),
            price_out=m.get("price_out"),
        )
        for m in record.models or []
    ]
    return ConfiguredProvider(
        record.slug, record.name, record.remote, client, models, record.kind, record.base_url
    )


def steady_context(requested: int | None, limit: int | None) -> int | None:
    """Un contesto solo per ogni modello locale: Ollama lo ricarica ogni volta che cambia, e una
    chiamata piccola (piano, titolo) tra due grandi costava due caricamenti. Con quello che sta
    nella GPU (`limit`) la velocità è la stessa. Chi ne chiede di più lo ottiene."""
    if not limit:
        return requested  # remoto, o su una macchina che non conosciamo
    return max(requested or 0, min(limit, get_settings().agent_num_ctx))


class ModelRegistry:
    name = "registry"

    def __init__(self, client_factory: ClientFactory = make_client) -> None:
        # Sostituibile nei test per usare un provider finto al posto di Ollama.
        self._factory = client_factory
        self._configured: dict[str, ConfiguredProvider] = {}

    @property
    def configured(self) -> dict[str, ConfiguredProvider]:
        return self._configured

    async def reload(self, session: AsyncSession) -> None:
        records = (
            await session.scalars(
                select(Provider).where(Provider.enabled).order_by(Provider.created_at)
            )
        ).all()
        fresh: dict[str, ConfiguredProvider] = {}
        for record in records:
            try:
                fresh[record.slug] = configured_from_record(record, self._factory)
            except ValueError:
                continue  # chiave non decifrabile: il provider resta fuori finché non si corregge
        await self._replace(fresh)

    async def set_configured(self, providers: list[ConfiguredProvider]) -> None:
        await self._replace({p.slug: p for p in providers})

    async def _replace(self, fresh: dict[str, ConfiguredProvider]) -> None:
        old, self._configured = self._configured, fresh
        for slug, provider in old.items():
            if fresh.get(slug) is None or fresh[slug].client is not provider.client:
                await provider.client.aclose()

    async def aclose(self) -> None:
        await self._replace({})

    def normalize(self, ref: str) -> str:
        """`qwen3:8b` → `@<primo provider Ollama>/qwen3:8b`; gli altri restano uguali."""
        if ref == "auto" or ref.startswith("@"):
            return ref
        ollama = next((p for p in self._configured.values() if p.kind == "ollama"), None)
        return model_ref(ollama.slug, ref) if ollama else ref

    async def list_models(self) -> list[ModelInfo]:
        return [m for provider in self._configured.values() for m in provider.models]

    def server_of(self, ref: str) -> str:
        """Chiave del server che esegue un modello (per le code del tavolo di lavoro)."""
        match = REF.match(self.normalize(ref))
        provider = self._configured.get(match["slug"]) if match else None
        if provider is None:
            return ref
        return provider.base_url.rstrip("/") or provider.slug

    async def context_limit(self, ref: str) -> int | None:
        """Contesto massimo che sta nella GPU di questa macchina per un modello Ollama locale
        (None: remoto, su un'altra macchina o sconosciuto)."""
        match = REF.match(self.normalize(ref))
        provider = self._configured.get(match["slug"]) if match else None
        if match and provider and getattr(provider.client, "shared", False):
            return await provider.client.shared_context_limit(match["model"])
        if (
            provider is None or match is None or provider.kind != "ollama" or provider.remote
            or not hasattr(provider.client, "gpu_context_limit")
            or not is_this_machine(provider.base_url)
        ):  # fmt: skip
            return None
        from app.system.hardware import gpu_memory_gb

        vram = gpu_memory_gb()
        if not vram:
            return None
        from app.llm.gpu_fit import local_kv_bytes

        return await provider.client.gpu_context_limit(match["model"], vram, local_kv_bytes())

    def resolve(self, ref: str) -> tuple[Any, str]:
        match = REF.match(self.normalize(ref))
        if not match:
            raise ProviderError(
                f"Nessun provider Ollama attivo per «{ref}»: configuralo nelle impostazioni"
            )
        provider = self._configured.get(match["slug"])
        if provider is None:
            raise ProviderError(f"Provider «{match['slug']}» non configurato o disattivato")
        return provider.client, match["model"]

    async def hardware(self, ref: str) -> dict[str, object] | None:
        """Su cosa gira un modello locale: quota in VRAM e nome della GPU (se il server Ollama è
        questa macchina). None per i modelli remoti o i provider che non lo dicono."""
        try:
            client, model_id = self.resolve(ref)
        except ProviderError:
            return None
        if isinstance(client, ComfyUIProvider):
            gpu = gpu_name() if is_this_machine(client.base_url) else None
            return {"gpu": gpu} if gpu else None
        if not isinstance(client, OllamaProvider) or client.cloud:
            return None
        share = await client.gpu_share(model_id)
        gpu = gpu_name() if is_this_machine(client.base_url) else None
        if share is None and gpu is None:
            return None
        return {"gpu_percent": share, "gpu": gpu}

    async def embed(self, ref: str, texts: list[str]) -> list[list[float]]:
        client, model_id = self.resolve(ref)
        embed = getattr(client, "embed", None)
        if embed is None:
            raise ProviderError(f"{ref} non calcola embedding")
        return await embed(model_id, texts)

    def is_remote(self, ref: str) -> bool:
        """Il modello manda i dati fuori dalla macchina? (per la privacy dell'indice)"""
        match = REF.match(self.normalize(ref))
        provider = self._configured.get(match["slug"]) if match else None
        if provider is None:
            return False
        model_id = match["model"] if match else ""
        listed = next(
            (m for m in provider.models if m.name == model_ref(provider.slug, model_id)), None
        )
        return (
            provider.remote
            or bool(listed and listed.remote)
            or getattr(provider.client, "cloud", False)
        )

    async def generate_images(self, ref: str, req: ImageRequest) -> ImageResult:
        client, model_id = self.resolve(ref)
        generate = getattr(client, "generate_images", None)
        if generate is None:
            raise ProviderError(f"{ref} non genera immagini")
        return await generate(model_id, req)

    async def health(self) -> dict[str, str]:
        """Stato dei provider Ollama (gli altri non si interrogano: costano e serve la chiave)."""
        status: dict[str, str] = {}
        for provider in self._configured.values():
            if provider.kind != "ollama":
                continue
            try:
                await provider.client.list_models()
                status[provider.slug] = "ok"
            except ProviderError as exc:
                status[provider.slug] = str(exc)
        return status

    async def unload(self, ref: str) -> None:
        """Libera la memoria occupata da un modello, se il suo server lo sa fare."""
        client, model = self.resolve(ref)
        if unload := getattr(client, "unload", None):
            await unload(model)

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
        provider, model_id = self.resolve(model)
        num_ctx = steady_context(num_ctx, await self.context_limit(model))
        async for event in provider.chat_stream(
            model_id, messages, think=think, tools=tools, num_ctx=num_ctx, workdir=workdir
        ):
            yield event


# Per i controlli di tipo: il registro rispetta l'interfaccia dei provider.
_: type[ModelProvider] = ModelRegistry
