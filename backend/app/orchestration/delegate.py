"""Una chat affida una richiesta al tavolo: piano con dipendenze, agenti, revisione, sintesi.

Il tavolo è quello scelto, oppure il primo dello stesso workspace della chat, oppure uno nuovo con
gli agenti predefiniti. Privacy: una chat in un workspace si affida solo a un tavolo dello stesso
workspace (il contenuto della chat non passa a un altro progetto). La richiesta porta con sé
l'ultima risposta della chat come contesto; quando il lavoro finisce, la sintesi torna nella chat
(`runner.report_to_chat`).
"""

import uuid
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation, Message, Team, Workspace

CONTEXT_CHARS = 1500


@dataclass(frozen=True)
class Delegation:
    team_id: uuid.UUID
    team_name: str
    request: str
    created_team: bool


async def prepare(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    team_id: uuid.UUID | None,
    request: str,
) -> Delegation:
    from app.services.team.setup import team_for_workspace

    conversation = await session.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversazione non trovata")
    messages = list(
        await session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id, Message.role.in_(("user", "assistant"))
            )
            .order_by(Message.created_at)
        )
    )
    last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
    text = request.strip() or last_user.strip()
    if not text:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Niente da affidare al tavolo")
    answer = next((m.content for m in reversed(messages) if m.role == "assistant"), "").strip()
    if answer:
        clipped = answer[:CONTEXT_CHARS] + ("…" if len(answer) > CONTEXT_CHARS else "")
        text += f"\n\nContesto dalla chat (ultima risposta):\n{clipped}"

    created = False
    if team_id is not None:
        team = await session.get(Team, team_id)
        if team is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Tavolo non trovato")
        if conversation.workspace_id and team.workspace_id != conversation.workspace_id:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "La chat è in un workspace: scegli un tavolo dello stesso workspace",
            )
    else:
        team = await session.scalar(
            select(Team)
            .where(
                Team.workspace_id == conversation.workspace_id
                if conversation.workspace_id
                else Team.workspace_id.is_(None)
            )
            .order_by(Team.created_at)
            .limit(1)
        )
        if team is None:
            workspace = (
                await session.get(Workspace, conversation.workspace_id)
                if conversation.workspace_id
                else None
            )
            team = await team_for_workspace(
                session,
                f"Tavolo · {workspace.name}" if workspace else "Tavolo",
                conversation.workspace_id,
            )
            session.add(team)
            created = True
    await session.commit()
    return Delegation(team.id, team.name, text, created)
