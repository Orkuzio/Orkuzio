"""Interfaccia comune ai provider di modelli (Ollama ora, cloud in fase 4)."""

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]


NAME_MAX = 64  # quanto sta nelle colonne della conversazione; anche i servizi si fermano qui


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Dati del servizio da rimandare insieme alla chiamata (es. la «thought_signature» di
    # Gemini 3 in extra_content: senza, la richiesta successiva con strumenti viene rifiutata).
    extra: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        # Nome e id li scrive il modello o il servizio. Visto dal vivo: un modello ha messo una
        # frase intera al posto del nome, il salvataggio è fallito e il lavoro si è fermato.
        if len(self.name) > NAME_MAX:
            object.__setattr__(self, "name", self.name[:NAME_MAX])
        if len(self.id) > NAME_MAX:  # con l'impronta: due id lunghi restano diversi
            digest = hashlib.sha256(self.id.encode()).hexdigest()[:16]
            object.__setattr__(self, "id", f"{self.id[: NAME_MAX - 17]}-{digest}")


@dataclass(frozen=True)
class ImagePart:
    mime: str
    data_b64: str


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str
    # Solo user: immagini allegate (per i modelli con capability "vision").
    images: tuple[ImagePart, ...] = ()
    # Solo assistant: chiamate a strumenti richieste dal modello.
    tool_calls: tuple[ToolCall, ...] = ()
    # Solo tool: a quale strumento/chiamata risponde il messaggio.
    tool_name: str | None = None
    tool_call_id: str | None = None


@dataclass(frozen=True)
class ModelInfo:
    name: str
    provider: str
    capabilities: list[str] = field(default_factory=list)
    parameter_size: str | None = None
    size_bytes: int | None = None
    # True quando il modello gira fuori dalla macchina (es. modelli ":cloud" di Ollama).
    remote: bool = False
    context_length: int | None = None
    # Prezzo in dollari per milione di token (None = gratis o sconosciuto).
    price_in: float | None = None
    price_out: float | None = None


@dataclass(frozen=True)
class RemoteModel:
    """Un modello offerto da un servizio, prima che l'utente lo scelga."""

    id: str
    capabilities: list[str]
    context_length: int | None = None
    description: str | None = None
    remote: bool = False
    price_in: float | None = None
    price_out: float | None = None


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    text: str


@dataclass(frozen=True)
class ToolCallDelta:
    call: ToolCall


@dataclass(frozen=True)
class Usage:
    tokens_in: int | None
    tokens_out: int | None
    # Tempo totale della chiamata (caricamento del modello compreso).
    duration_ms: int | None
    # Solo la generazione dei token di risposta: è il tempo da cui si calcola la velocità.
    gen_ms: int | None = None
    # Elaborazione del prompt e caricamento del modello in memoria (Ollama).
    prompt_ms: int | None = None
    load_ms: int | None = None
    # Costo dichiarato dal servizio (es. Claude Code), in dollari: vince sul calcolo dai prezzi.
    cost_usd: float | None = None


ChatEvent = TextDelta | ThinkingDelta | ToolCallDelta | Usage


class ProviderError(Exception):
    """Errore restituito dal provider (modello inesistente, servizio giù, ecc.)."""


class ModelProvider(Protocol):
    """`workdir` serve solo agli agenti CLI (Claude Code, Copilot): la cartella del workspace in
    cui lavorano. I provider di modelli lo ignorano."""

    name: str

    async def list_models(self) -> list[ModelInfo]: ...

    def chat_stream(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        think: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int | None = None,
        workdir: str | None = None,
    ) -> AsyncIterator[ChatEvent]: ...
