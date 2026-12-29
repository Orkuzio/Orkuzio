import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.api.deps import ProviderDep, SessionDep, SessionmakerDep, SettingsDep
from app.api.schemas import ChatRequest, SummaryRequest
from app.services.chat import PreparedChat, prepare_chat, stream_reply
from app.services.chat.summary import SummaryPlan, prepare_summary, stream_summary
from app.system import gpu

router = APIRouter(tags=["chat"])


async def _prepared(
    body: ChatRequest, session: SessionDep, settings: SettingsDep, provider: ProviderDep
) -> PreparedChat:
    # Come dipendenza gira prima che lo stream inizi: un 404 resta un vero 404.
    return await prepare_chat(session, body, settings.default_model, provider)


@router.post("/chat", response_class=EventSourceResponse)
async def chat(
    prepared: Annotated[PreparedChat, Depends(_prepared)],
    sessionmaker: SessionmakerDep,
    provider: ProviderDep,
    settings: SettingsDep,
) -> AsyncIterator[ServerSentEvent]:
    # La chat ha la precedenza sulla GPU: i lavori in background aspettano o si interrompono.
    async with gpu.activity.busy("chat"):
        async for event in stream_reply(
            provider,
            sessionmaker,
            prepared,
            num_ctx=settings.agent_num_ctx,
            max_steps=settings.agent_max_steps,
            max_tokens=settings.agent_max_execution_tokens,
            max_minutes=settings.agent_max_execution_minutes,
        ):
            yield event


async def _summary_plan(
    conversation_id: uuid.UUID, body: SummaryRequest, session: SessionDep, provider: ProviderDep
) -> SummaryPlan:
    return await prepare_summary(session, conversation_id, body.model, provider)


@router.post("/conversations/{conversation_id}/summary", response_class=EventSourceResponse)
async def summarize(
    plan: Annotated[SummaryPlan, Depends(_summary_plan)],
    sessionmaker: SessionmakerDep,
    provider: ProviderDep,
    settings: SettingsDep,
) -> AsyncIterator[ServerSentEvent]:
    """Riassume la chat: i messaggi restano, il modello riparte dal riassunto."""
    async with gpu.activity.busy("chat"):
        async for event in stream_summary(
            provider, sessionmaker, plan, num_ctx=settings.agent_num_ctx
        ):
            yield event
