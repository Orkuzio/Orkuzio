from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Conversation, Message, Routine
from app.llm.base import TextDelta, Usage
from app.services import routines
from tests.conftest import FakeProvider


def test_next_run() -> None:
    friday_evening = datetime(2026, 11, 27, 19, 0).astimezone()  # venerdì
    daily = Routine(name="x", prompt="y", schedule="daily", at_time="18:30", enabled=True)
    assert routines.next_run(daily, friday_evening) == friday_evening.replace(
        day=28, hour=18, minute=30
    )
    weekdays = Routine(name="x", prompt="y", schedule="weekdays", at_time="09:00", enabled=True)
    assert routines.next_run(weekdays, friday_evening).weekday() == 0  # type: ignore[union-attr]
    hourly = Routine(name="x", prompt="y", schedule="hourly", every_hours=6, enabled=True)
    assert (routines.next_run(hourly, friday_evening) - friday_evening).total_seconds() == 6 * 3600  # type: ignore[operator]
    off = Routine(name="x", prompt="y", schedule="daily", at_time="10:00", enabled=False)
    assert routines.next_run(off, friday_evening) is None


async def test_routine_reports_in_its_own_chat(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    assert len((await client.get("/routines/templates")).json()) == 3
    created = await client.post(
        "/routines",
        json={
            "name": "Riepilogo",
            "prompt": "Riassumi cosa è successo oggi.",
            "schedule": "daily",
            "at_time": "18:00",
            "model": "qwen3:8b",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["next_run_at"] is not None
    bad = await client.post(
        "/routines", json={"name": "x", "prompt": "abbastanza lungo", "at_time": "25:00"}
    )
    assert bad.status_code == 422

    import uuid

    for reply in ("Oggi tre commit.", "Oggi nessun commit."):
        provider.turns = [[TextDelta(reply), Usage(1, 1, 1)]]
        text = await routines.run(
            uuid.UUID(body["id"]),
            sessionmaker,
            client._transport.app.state.provider,  # type: ignore[attr-defined]
            default_model="qwen3:8b",
            num_ctx=4096,
            max_steps=4,
        )
        assert text == reply
    async with sessionmaker() as session:
        routine = await session.get(Routine, uuid.UUID(body["id"]))
        assert routine is not None and routine.last_status == "ok"
        conversation = await session.get(Conversation, routine.conversation_id)
        assert conversation is not None and conversation.title == "Routine · Riepilogo"
        messages = list(
            await session.scalars(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at)
            )
        )
    # Una sola chat, un messaggio per esecuzione: istruzione e rapporto.
    assert [m.role for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[0].content.startswith("[Routine «Riepilogo»")
    assert "nessuno è davanti allo schermo" in messages[0].content
    assert messages[-1].content == "Oggi nessun commit."

    queued = await client.post(f"/routines/{body['id']}/run")
    assert queued.status_code == 503  # nei test la coda dei lavori non c'è
    assert (await client.delete(f"/routines/{body['id']}")).status_code == 204
