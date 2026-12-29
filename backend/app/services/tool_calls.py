"""Ciclo di vita delle azioni verso servizi esterni (MCP) nei lavori che possono ripartire.

Un compito del tavolo o una routine può essere interrotto (riavvio, Stop, la chat che riprende la
GPU, un errore) e ripartire. Le azioni esterne (inviare, creare, modificare) non devono ripetersi
senza che nessuno lo sappia. Per ogni chiamata a uno strumento MCP non di sola lettura:

1. `before`: guarda la ricevuta della stessa azione nello stesso lavoro.
   - già **riuscita** → si restituisce il risultato salvato, niente nuovo invio;
   - **esito incerto** (partita senza risposta) → si chiede conferma prima di ripeterla;
   - nessuna, ma nello stesso lavoro un tentativo *precedente* ha già usato lo stesso strumento
     con argomenti diversi → possibile doppione riformulato: si chiede conferma;
   poi scrive la ricevuta `started` e la salva **prima** dell'invio.
2. `after`: riuscita → `done` col risultato; il servizio ha risposto con un errore, o la conferma
   è stata negata → la ricevuta torna com'era (l'azione non è avvenuta); tempo scaduto,
   connessione caduta o interruzione → `uncertain`.
3. All'avvio, le ricevute rimaste `started` (il processo si è fermato a metà) diventano
   `uncertain`. Dall'Attività l'utente dice com'è andata (`resolve`).

In una routine nessuno può confermare: ciò che chiede conferma non parte.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ToolReceipt, utcnow
from app.llm.base import ToolCall
from app.security import audit
from app.tools.base import ToolResult

STARTED, DONE, UNCERTAIN = "started", "done", "uncertain"
NOT_EXECUTED = ("rejected", "timeout", "blocked", "auth")


class Scoped(Protocol):
    @property
    def idempotency_scope(self) -> str: ...
    @property
    def execution_id(self) -> str: ...
    @property
    def actor(self) -> str: ...
    @property
    def request_id(self) -> str: ...
    @property
    def conversation_id(self) -> uuid.UUID: ...


def is_external(name: str) -> bool:
    return "__" in name  # strumenti MCP: «server__strumento»


def receipt_key(scope: str, call: ToolCall) -> str:
    canonical = json.dumps(call.arguments, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(f"{scope}|{call.name}|{canonical}".encode()).hexdigest()


@dataclass
class Guard:
    """Cosa fare di una chiamata prima di eseguirla."""

    key: str = ""  # "" = nessuna ricevuta (chat, sola lettura, strumento interno)
    replay: ToolResult | None = None  # già riuscita: questo è il risultato, non si esegue
    approval_reason: str = ""  # da confermare prima di eseguire
    previous: dict[str, Any] | None = None  # ricevuta com'era prima (per tornare indietro)
    note: str = ""  # per il registro


async def before(
    session: AsyncSession, prepared: Scoped, call: ToolCall, *, read_only: bool
) -> Guard:
    scope = prepared.idempotency_scope
    if not scope or not is_external(call.name) or read_only:
        return Guard()
    key = receipt_key(scope, call)
    row = await session.get(ToolReceipt, key)
    if row is not None and row.status == DONE:
        return Guard(
            key,
            replay=ToolResult(
                row.content + "\n\n(Azione già eseguita prima dell'interruzione: non ripetuta.)",
                {**(row.display or {}), "replayed": True},
            ),
            note="già eseguita prima dell'interruzione: non ripetuta",
        )
    guard = Guard(key)
    if row is not None:  # started (di un altro giro) o uncertain
        guard.previous = {"status": UNCERTAIN, "execution": row.execution}
        guard.approval_reason = (
            "Esito incerto: questa stessa azione era partita prima di un'interruzione e non si sa "
            "se è arrivata. Ripeterla?"
        )
        guard.note = "esito incerto di un tentativo precedente: chiesta conferma"
    else:
        earlier = await session.scalar(
            select(ToolReceipt)
            .where(
                ToolReceipt.scope == scope,
                ToolReceipt.tool == call.name,
                ToolReceipt.execution != prepared.execution_id,
            )
            .limit(1)
        )
        if earlier is not None:
            guard.approval_reason = (
                f"In un tentativo precedente di questo lavoro {call.name} è già stata eseguita "
                "con argomenti diversi: potrebbe essere un doppione. Eseguirla?"
            )
            guard.note = "stesso strumento già usato in un tentativo precedente: chiesta conferma"
        row = ToolReceipt(key=key, tool=call.name, content="", scope=scope)
        session.add(row)
    row.status, row.execution = STARTED, prepared.execution_id
    row.args = audit.redact(call.arguments)
    row.actor, row.request_id = prepared.actor[:120], prepared.request_id
    row.conversation_id = prepared.conversation_id
    await session.commit()  # salvata prima dell'invio: un riavvio a metà la trova
    return guard


async def after(session: AsyncSession, guard: Guard, result: ToolResult) -> ToolResult:
    """Aggiorna la ricevuta con l'esito; restituisce il risultato (annotato se incerto)."""
    if not guard.key or guard.replay is not None:
        return result
    row = await session.get(ToolReceipt, guard.key)
    if row is None:
        return result
    status = str(result.display.get("status") or "")
    if status == UNCERTAIN:
        row.status = UNCERTAIN
        row.content = result.content
    elif result.is_error or status in NOT_EXECUTED:
        if guard.previous is None:
            await session.delete(row)
        else:
            row.status, row.execution = guard.previous["status"], guard.previous["execution"]
    else:
        row.status, row.content, row.display = DONE, result.content, dict(result.display)
    await session.commit()
    return result


async def interrupted(
    sessionmaker: async_sessionmaker[AsyncSession], key: str, reason: str
) -> None:
    """La chiamata è stata interrotta mentre era in corso (Stop, lavoro fermato)."""
    async with sessionmaker() as session:
        row = await session.get(ToolReceipt, key)
        if row is not None and row.status == STARTED:
            row.status, row.content = UNCERTAIN, reason
            await session.commit()


async def mark_interrupted_at_startup(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    """All'avvio nessuna chiamata è in corso: quelle rimaste `started` hanno esito incerto."""
    async with sessionmaker() as session:
        result = await session.execute(
            update(ToolReceipt)
            .where(ToolReceipt.status == STARTED)
            .values(status=UNCERTAIN, content="Interrotta da un riavvio mentre era in corso.",
                    updated_at=utcnow())
        )  # fmt: skip
        await session.commit()
        return int(getattr(result, "rowcount", 0) or 0)


async def uncertain(session: AsyncSession, limit: int = 50) -> list[ToolReceipt]:
    return list(
        await session.scalars(
            select(ToolReceipt)
            .where(ToolReceipt.status == UNCERTAIN)
            .order_by(ToolReceipt.updated_at.desc())
            .limit(limit)
        )
    )


async def resolve(session: AsyncSession, key: str, happened: bool) -> ToolReceipt | None:
    """L'utente dice com'è andata: avvenuta (non si ripeterà) o non avvenuta (si può rifare)."""
    row = await session.get(ToolReceipt, key)
    if row is None or row.status != UNCERTAIN:
        return None
    if happened:
        row.status = DONE
        row.content = (row.content + "\n" if row.content else "") + (
            "Confermata dall'utente: l'azione è avvenuta."
        )
    else:
        await session.delete(row)
    await audit.record(
        None, session=session, kind="admin", name="tool_receipt", actor="utente",
        outcome="ok", request_id=row.request_id, conversation_id=row.conversation_id,
        args={"tool": row.tool}, detail="avvenuta" if happened else "non avvenuta",
    )  # fmt: skip
    await session.commit()
    return row
