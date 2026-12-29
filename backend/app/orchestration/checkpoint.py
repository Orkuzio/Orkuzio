"""Ripresa precisa di un compito: cosa aveva già fatto il tentativo interrotto.

Un compito interrotto (riavvio, Stop) riparte da capo, ma non alla cieca: dai messaggi del
tentativo precedente (la sua conversazione resta nello storico dei tentativi) si ricava cosa
aveva già letto, cercato, eseguito e proposto. L'agente lo riceve nel prompt e non rifà i passi
che gli servono solo per orientarsi. Le proposte non approvate del tentativo interrotto sono
state scartate: se servono vanno rifatte (lo dice il prompt).
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Message

MAX_STEPS = 25
ARG_KEYS = ("path", "query", "command", "pattern", "url")


def _describe(name: str, args: dict[str, Any]) -> str:
    detail = next((str(args[k]) for k in ARG_KEYS if args.get(k)), "")
    return f"{name}({detail[:120]})" if detail else name


async def previous_attempt(session: AsyncSession, attempts: list[dict[str, Any]] | None) -> str:
    """Testo per il prompt dal tentativo interrotto più recente ("" se non ce n'è)."""
    interrupted = [
        a for a in attempts or []
        if a.get("status") in ("interrupted", "stopped", "error") and a.get("conversation_id")
    ]  # fmt: skip
    if not interrupted:
        return ""
    last = interrupted[-1]
    calls = list(
        await session.scalars(
            select(Message)
            .where(
                Message.conversation_id == uuid.UUID(str(last["conversation_id"])),
                Message.role == "assistant",
            )
            .order_by(Message.created_at)
        )
    )
    steps = [
        _describe(str(c.get("name", "")), c.get("arguments") or {})
        for m in calls
        for c in (m.tool_calls or [])
        if c.get("name")
    ]
    if not steps:
        return ""
    shown = steps[-MAX_STEPS:]
    lines = [
        f"Ripresa: un tentativo precedente di questo compito si è interrotto "
        f"({last.get('status')}). Aveva già fatto questi passi:",
        *(f"- {s}" for s in shown),
    ]
    if len(steps) > len(shown):
        lines.insert(1, f"(ultimi {len(shown)} di {len(steps)})")
    lines.append(
        "Non serve rifare le letture solo per orientarti se ti ricordi cosa contenevano; le "
        "modifiche proposte nel tentativo interrotto sono state scartate: se servono, rifalle."
    )
    return "\n".join(lines)
