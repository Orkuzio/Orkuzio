"""Esecuzione di un agente con limiti e risultato strutturato.

`stream_reply` resta il ciclo modello-strumenti (lo usa direttamente la chat, che trasmette gli
eventi al browser). `run_agent` lo avvolge per chi ha bisogno del risultato: il testo finale
(quello dopo l'ultimo strumento), modello, statistiche, esito, e le evidenze (strumenti usati,
proposte di modifica).
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.base import ModelProvider


@dataclass(frozen=True)
class Limits:
    """Limiti di un giro dell'agente (il budget di un lavoro del tavolo sta sopra)."""

    max_steps: int = 12
    num_ctx: int | None = None
    # Budget dell'esecuzione (0 = nessuno): token e minuti di tutto il giro dell'agente.
    max_tokens: int = 0
    max_minutes: int = 0
    # Token letti (somma dei passi) oltre cui si chiede di chiudere (0 = nessun tetto).
    read_tokens: int = 0

    @classmethod
    def from_settings(cls, *, max_steps: int, num_ctx: int | None) -> "Limits":
        from app.config import get_settings

        settings = get_settings()
        return cls(max_steps, num_ctx, settings.agent_max_execution_tokens,
                   settings.agent_max_execution_minutes)  # fmt: skip


@dataclass
class AgentResult:
    status: str = "done"  # done | error
    text: str = ""
    model: str | None = None
    stats: dict[str, Any] | None = None
    error: str | None = None
    # Serve un modello remoto e non c'è il permesso: i dati della richiesta di escalation.
    escalation: dict[str, Any] | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)  # nome ed esito di ogni strumento
    proposals: list[str] = field(default_factory=list)  # id delle proposte di modifica
    # Salite di modello in Auto: da, a, perché (es. il modello non si carica, credito finito).
    escalations: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "done"


async def run_agent(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: Any,
    limits: Limits,
    on_event: Callable[[ServerSentEvent], Awaitable[None]] | None = None,
) -> AgentResult:
    from app.services.chat.stream import stream_reply

    result = AgentResult(model=prepared.ladder[0].model if prepared.ladder else None)
    text: list[str] = []
    async for event in stream_reply(
        provider,
        sessionmaker,
        prepared,
        num_ctx=limits.num_ctx,
        max_steps=limits.max_steps,
        max_tokens=limits.max_tokens,
        max_minutes=limits.max_minutes,
        read_tokens=limits.read_tokens,
    ):
        data = event.data if isinstance(event.data, dict) else {}
        if event.event in ("step", "tool_call", "retract"):
            text = []  # il risultato è l'ultimo testo, dopo gli strumenti
        elif event.event == "token":
            text.append(str(data.get("text", "")))
        elif event.event == "tool_result":
            display = data.get("display") if isinstance(data.get("display"), dict) else {}
            result.tools.append(
                {"name": data.get("name"), "ok": bool(data.get("ok", True)),
                 "status": (display or {}).get("status")}
            )  # fmt: skip
        elif event.event == "escalate":
            result.escalations.append(
                {k: data.get(k) for k in ("from", "to", "reason")}  # fmt: skip
            )
        elif event.event == "proposal" and data.get("id"):
            if data.get("status") == "rejected":  # ritirata: il modello è stato sostituito
                result.proposals = [p for p in result.proposals if p != str(data["id"])]
            else:
                result.proposals.append(str(data["id"]))
        elif event.event == "done":
            result.stats, result.model = data, data.get("model", result.model)
        elif event.event == "error":
            result.status, result.error = "error", str(data.get("message") or "errore")
        elif event.event == "escalation_request":
            result.status, result.escalation = "error", data
            result.error = (
                f"Serve il modello remoto {data.get('to_label')} ({data.get('reason')}), ma "
                "il cloud non è permesso qui."
            )
        if on_event is not None:
            await on_event(event)
    result.text = "".join(text).strip()
    return result
