import logging
import uuid

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import SessionDep
from app.api.schemas import (
    AttachmentOut,
    ConversationOut,
    ConversationPatch,
    ConversationSummary,
)
from app.db.models import Attachment, Conversation
from app.indexer.service import get_indexer

log = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.get("", response_model=list[ConversationSummary])
async def list_conversations(
    session: SessionDep,
    workspace_id: uuid.UUID | None = None,
    no_workspace: bool = False,
    limit: int = 100,
) -> list[Conversation]:
    query = (
        select(Conversation)
        .where(Conversation.kind == "chat")  # il lavoro interno del tavolo non compare qui
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    )
    if workspace_id is not None:
        query = query.where(Conversation.workspace_id == workspace_id)
    elif no_workspace:
        query = query.where(Conversation.workspace_id.is_(None))
    return list((await session.scalars(query)).all())


async def _get_or_404(session: SessionDep, conversation_id: uuid.UUID) -> Conversation:
    conversation = await session.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id)
        .options(selectinload(Conversation.messages))
    )
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversazione non trovata")
    return conversation


@router.get("/{conversation_id}", response_model=ConversationOut)
async def get_conversation(session: SessionDep, conversation_id: uuid.UUID) -> ConversationOut:
    conversation = await _get_or_404(session, conversation_id)
    attachments = await session.scalars(
        select(Attachment)
        .where(Attachment.conversation_id == conversation_id)
        .order_by(Attachment.created_at)
    )
    out = ConversationOut.model_validate(conversation, from_attributes=True)
    out.attachments = [AttachmentOut.model_validate(a) for a in attachments]
    return out


@router.patch("/{conversation_id}", response_model=ConversationSummary)
async def rename_conversation(
    session: SessionDep, conversation_id: uuid.UUID, body: ConversationPatch
) -> Conversation:
    conversation = await _get_or_404(session, conversation_id)
    conversation.title = body.title.strip()
    await session.commit()
    return conversation


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(session: SessionDep, conversation_id: uuid.UUID) -> Response:
    conversation = await _get_or_404(session, conversation_id)
    await session.delete(conversation)
    await session.commit()
    # Anche dalla memoria delle conversazioni: «eliminata» vuol dire che non torna più.
    if (indexer := get_indexer()) is not None:
        try:
            await indexer.forget_conversation(conversation_id)
        except Exception:  # noqa: BLE001 — il controllo quotidiano toglie gli orfani rimasti
            log.warning("Vettori della chat %s non tolti", conversation_id, exc_info=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
