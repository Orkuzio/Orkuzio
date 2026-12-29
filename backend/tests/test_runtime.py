"""Shared Agent Runtime: lo stesso contesto, gli stessi strumenti e lo stesso risultato per chat,
tavolo e routine."""

import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import Rung
from app.agents.specialists import get_specialist, load_registry, seed_specialists
from app.db.models import Conversation, Workspace
from app.llm.base import TextDelta, ToolCall, ToolCallDelta, Usage
from app.runtime import capabilities
from app.runtime.context import build_context
from app.runtime.run import Limits, run_agent
from app.services.chat.prepare import PreparedChat
from tests.conftest import FakeProvider


async def test_build_context_puts_the_pieces_in_one_order(
    sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    async with sessionmaker() as session:
        await seed_specialists(session)
        await load_registry(session)
        workspace = Workspace(id=uuid.uuid4(), name="demo", root_path=str(tmp_path))
        session.add(workspace)
        await session.commit()
        spec = get_specialist("angular")
        assert spec is not None
        tools = capabilities.tools_for(capabilities.resolve(
            mode="agent", profile="angular", workspace=True, web_enabled=False
        ))  # fmt: skip
        offered = {t.name for t in tools}
        built = await build_context(
            session, workspace=workspace, request="Fix the change detection in this component",
            tools=tools, header="Sei Ada, del team «Prova».", notes=("Nota del tavolo.",),
            specialist=spec, identity="Lavori come Angular.", offered=offered,
        )  # fmt: skip
    system = built.system
    # Intestazione per prima, poi il workspace, la nota della modalità, la lingua, lo specialista.
    assert system.startswith("Sei Ada, del team «Prova».")
    order = [system.index(p) for p in ("Sei Ada", "«demo»", "Nota del tavolo.", "English",
                                       "Lavori come Angular.")]  # fmt: skip
    assert order == sorted(order)
    assert "Nota del tavolo." not in built.agent_system  # solo per i nostri modelli
    assert built.agent_system.startswith("Sei Ada")
    assert built.specialist == spec.ref
    assert {t["function"]["name"] for t in built.tools} == offered  # type: ignore[index]
    assert not built.tools_optional


async def test_run_agent_returns_the_final_answer_with_tools_and_stats(
    sessionmaker: async_sessionmaker[AsyncSession], provider: FakeProvider
) -> None:
    async with sessionmaker() as session:
        conversation = Conversation(title="t", model="qwen3:8b")
        session.add(conversation)
        await session.commit()
    provider.turns = [
        [TextDelta("Controllo prima… "), ToolCallDelta(ToolCall("c1", "read_file", {"path": "x"})),
         Usage(10, 5, 100)],
        [TextDelta("Fatto: "), TextDelta("tutto a posto."), Usage(20, 4, 120)],
    ]  # fmt: skip
    prepared = PreparedChat(
        conversation.id, [], False, [Rung("qwen3:8b", None, False, frozenset({"tools"}))],
        actor="routine Prova",
    )  # fmt: skip
    events: list[str] = []

    async def collect(event) -> None:  # noqa: ANN001
        events.append(event.event)

    result = await run_agent(provider, sessionmaker, prepared, Limits(max_steps=4), collect)
    assert result.ok and result.text == "Fatto: tutto a posto."
    # read_file non è offerto: la policy lo blocca, ma l'esito resta nelle evidenze.
    assert result.tools == [{"name": "read_file", "ok": False, "status": "blocked"}]
    assert result.model == "qwen3:8b" and result.stats is not None
    assert "tool_result" in events and events[-1] == "done"

    provider.fail = "Ollama non risponde"
    failed = await run_agent(provider, sessionmaker, prepared, Limits())
    assert not failed.ok and "Ollama non risponde" in (failed.error or "")
