from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import CommandRun, Conversation, Message, Workspace, utcnow
from app.services.trace import build_trace


async def test_waits_are_shown_apart_from_the_work(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """Le conferme contano solo se qualcuno ha davvero aspettato."""
    now = utcnow()
    async with sessionmaker() as session:
        workspace = Workspace(name="p", root_path="/tmp/p")
        conversation = Conversation(title="t", model="qwen3:8b")
        session.add_all([workspace, conversation])
        await session.flush()
        session.add(Message(conversation_id=conversation.id, role="user", content="prova",
                            request_id="r1", created_at=now))  # fmt: skip
        for seconds in (30, 0):  # uno confermato a mano, uno partito da solo
            session.add(CommandRun(workspace_id=workspace.id, conversation_id=conversation.id,
                                   command="npm test", status="done", created_at=now,
                                   decided_at=now + timedelta(seconds=seconds)))  # fmt: skip
        await session.commit()
        trace = await build_trace(session, "r1")
    assert trace is not None
    waits = [e for e in trace["events"] if e["kind"] == "wait"]
    assert [(w["wait"], w["duration_ms"]) for w in waits] == [("approval", 30_000)]
    assert trace["totals"]["wait_user_ms"] == 30_000 and trace["totals"]["wait_gpu_ms"] == 0
