"""Strumenti che gli agenti possono chiamare. Ogni strumento produce un testo per il modello
e un oggetto `display` per l'interfaccia."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Workspace

# I risultati troppo lunghi vengono tagliati: il contesto dei modelli locali è limitato.
MAX_RESULT_CHARS = 12_000


Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class ToolContext:
    # None nelle conversazioni senza workspace (strumenti web e attività).
    workspace: Workspace | None
    session: AsyncSession
    conversation_id: uuid.UUID | None
    # Tavolo di lavoro: file con le modifiche proposte in questa esecuzione (percorso → testo).
    # Lo leggono read_file e search; propose_edit lo aggiorna. Condiviso tra gli agenti.
    overlay: dict[str, str] | None = None
    # Eventi verso l'interfaccia mentre lo strumento lavora (es. richiesta di approvazione).
    emit: Emit | None = None
    # Dalla policy: anche ciò che di solito parte da solo va confermato (contenuti esterni).
    force_approval: bool = False
    # Nessuno davanti allo schermo (routine): ciò che va confermato non parte.
    unattended: bool = False
    # Perché serve la conferma (es. esito incerto di un tentativo precedente): la vede l'utente.
    approval_reason: str = ""

    @property
    def ws(self) -> Workspace:
        if self.workspace is None:
            raise ValueError("Questo strumento serve dentro un workspace")
        return self.workspace


@dataclass
class ToolResult:
    content: str
    display: dict[str, Any] = field(default_factory=dict)
    is_error: bool = False

    def for_model(self) -> str:
        text = self.content
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "\n[… risultato troncato: restringi la richiesta]"
        return f"ERRORE: {text}" if self.is_error else text


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Handler
    # Gli strumenti che scrivono (anche solo come proposta) compaiono diversamente nella UI.
    writes: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def obj(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}
