"""Azioni MCP dei compiti del tavolo: con una ricevuta non si ripetono quando il compito riparte."""

import asyncio
import dataclasses
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuditEvent, Conversation, ToolReceipt
from app.llm.base import ToolCall
from app.services.chat import tools as chat_tools
from app.services.chat.prepare import PreparedChat
from app.tools.base import ToolResult

TOOL = "notion__create_page"


def _prepared(conversation_id: uuid.UUID, scope: str) -> PreparedChat:
    schema = {"type": "function", "function": {"name": TOOL, "parameters": {}}}
    return PreparedChat(conversation_id, [], False, [], tools=[schema], idempotency_scope=scope,
                        actor="agente Ada")  # fmt: skip


async def _conversation(sessionmaker: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with sessionmaker() as session:
        conversation = Conversation(title="t", model="m", kind="team")
        session.add(conversation)
        await session.commit()
        return conversation.id


async def test_same_mcp_action_in_the_same_task_runs_once(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    executed: list[dict] = []

    async def fake_run_tool(ctx, name, args):  # noqa: ANN001, ANN202
        executed.append(args)
        return ToolResult(f"Pagina creata: {args['title']}", {"server": "notion"})

    monkeypatch.setattr(chat_tools, "run_tool", fake_run_tool)
    scope = f"{uuid.uuid4()}:{uuid.uuid4()}"
    call = ToolCall("c1", TOOL, {"title": "Verbale", "body": "…"})

    # Primo tentativo del compito: l'azione parte e lascia la ricevuta.
    first, _ = await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
    )
    # Il compito riparte dopo un riavvio (altra conversazione, stesso compito): nessun nuovo invio.
    again, _ = await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope),
        ToolCall("c9", TOOL, {"body": "…", "title": "Verbale"}),  # stessi argomenti, altro ordine
    )  # fmt: skip
    assert len(executed) == 1
    assert "Pagina creata: Verbale" in again.content and "non ripetuta" in again.content
    assert again.display["replayed"] is True

    # Argomenti diversi: è un'altra azione e parte.
    await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope),
        ToolCall("c2", TOOL, {"title": "Altro"}),
    )  # fmt: skip
    assert len(executed) == 2
    async with sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(ToolReceipt)) == 2
        details = list(await session.scalars(select(AuditEvent.detail)))
    assert sum("non ripetuta" in d for d in details) == 1


async def test_chat_and_failed_actions_get_no_receipt(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def failing(ctx, name, args):  # noqa: ANN001, ANN202
        nonlocal calls
        calls += 1
        return ToolResult("servizio non raggiungibile", is_error=True)

    monkeypatch.setattr(chat_tools, "run_tool", failing)
    call = ToolCall("c1", TOOL, {"title": "x"})
    scope = f"{uuid.uuid4()}:{uuid.uuid4()}"
    for _ in range(2):  # un'azione fallita si può riprovare
        await chat_tools._execute_tool(  # noqa: SLF001
            sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
        )
    for _ in range(2):  # in chat (nessun compito) niente ricevute
        await chat_tools._execute_tool(  # noqa: SLF001
            sessionmaker, _prepared(await _conversation(sessionmaker), ""), call
        )
    assert calls == 4
    async with sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(ToolReceipt)) == 0


# --- Ciclo di vita: esito incerto, doppioni riformulati, riconciliazione ---------------------


class Recorder:
    """Finto run_tool che ricorda con quali permessi è stato chiamato."""

    def __init__(self, result: ToolResult | None = None) -> None:
        self.calls: list[dict] = []
        self.result = result

    async def __call__(self, ctx, name, args):  # noqa: ANN001, ANN204
        self.calls.append(
            {"args": args, "force": ctx.force_approval, "reason": ctx.approval_reason,
             "unattended": ctx.unattended}
        )  # fmt: skip
        return self.result or ToolResult(f"fatto: {args}", {"server": "notion", "status": "done"})


async def _receipts(sessionmaker: async_sessionmaker[AsyncSession]) -> list[ToolReceipt]:
    async with sessionmaker() as session:
        return list(await session.scalars(select(ToolReceipt)))


async def test_receipt_is_saved_before_the_call_and_restart_makes_it_uncertain(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import tool_calls

    seen: list[str] = []

    async def crash_after_sending(ctx, name, args):  # noqa: ANN001, ANN202
        async with sessionmaker() as session:  # la ricevuta c'è già, prima dell'invio
            seen.extend(r.status for r in await session.scalars(select(ToolReceipt)))
        raise asyncio.CancelledError  # il processo si ferma durante la chiamata

    monkeypatch.setattr(chat_tools, "run_tool", crash_after_sending)
    scope = f"{uuid.uuid4()}:{uuid.uuid4()}"
    call = ToolCall("c1", TOOL, {"title": "Verbale"})
    with pytest.raises(asyncio.CancelledError):
        await chat_tools._execute_tool(  # noqa: SLF001
            sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
        )
    assert seen == ["started"]
    assert [r.status for r in await _receipts(sessionmaker)] == ["uncertain"]

    # Al riavvio (qui: una ricevuta rimasta «started») diventa incerta.
    async with sessionmaker() as session:
        row = await session.scalar(select(ToolReceipt))
        assert row is not None
        row.status = "started"
        await session.commit()
    assert await tool_calls.mark_interrupted_at_startup(sessionmaker) == 1

    # Il compito riparte e rifà la stessa chiamata: non parte da sola, chiede conferma.
    recorder = Recorder()
    monkeypatch.setattr(chat_tools, "run_tool", recorder)
    result, _ = await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
    )
    assert recorder.calls[0]["force"] is True
    assert "Esito incerto" in recorder.calls[0]["reason"]
    assert [r.status for r in await _receipts(sessionmaker)] == ["done"]  # confermata e riuscita
    assert not result.is_error


async def test_uncertain_answer_stays_uncertain_and_a_refused_retry_keeps_it(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = f"{uuid.uuid4()}:{uuid.uuid4()}"
    call = ToolCall("c1", TOOL, {"title": "Verbale"})
    lost = Recorder(ToolResult("non ha risposto", {"status": "uncertain"}, is_error=True))
    monkeypatch.setattr(chat_tools, "run_tool", lost)
    await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
    )
    assert [r.status for r in await _receipts(sessionmaker)] == ["uncertain"]

    # Nuovo tentativo, l'utente rifiuta: niente è stato eseguito, resta incerta.
    refused = Recorder(ToolResult("rifiutata", {"status": "rejected"}, is_error=True))
    monkeypatch.setattr(chat_tools, "run_tool", refused)
    await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
    )
    assert refused.calls[0]["force"] is True
    assert [r.status for r in await _receipts(sessionmaker)] == ["uncertain"]
    async with sessionmaker() as session:
        events = list(await session.scalars(select(AuditEvent).order_by(AuditEvent.at)))
    assert [e.outcome for e in events] == ["uncertain", "rejected"]
    assert "esito incerto" in events[1].detail


async def test_same_tool_with_new_arguments_after_an_interruption_asks_first(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder()
    monkeypatch.setattr(chat_tools, "run_tool", recorder)
    scope = f"{uuid.uuid4()}:{uuid.uuid4()}"
    first = _prepared(await _conversation(sessionmaker), scope)
    # Nello stesso giro due azioni diverse sono normali: nessun sospetto di doppione (la seconda
    # si conferma comunque per la policy: c'è già un risultato esterno nella conversazione).
    for title in ("Verbale", "Ordine del giorno"):
        call = ToolCall("c", TOOL, {"title": title})
        await chat_tools._execute_tool(sessionmaker, first, call)  # noqa: SLF001
    assert [c["reason"] for c in recorder.calls] == ["", ""]
    # Il compito riparte e il modello riformula: potrebbe essere un doppione, si chiede.
    again = _prepared(await _conversation(sessionmaker), scope)
    await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, again, ToolCall("c", TOOL, {"title": "Verbale della riunione"})
    )
    assert recorder.calls[-1]["force"] is True
    assert "doppione" in recorder.calls[-1]["reason"]


async def test_routine_actions_have_a_receipt_per_queue_job_and_need_nobody(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.jobs import current_job

    recorder = Recorder()
    monkeypatch.setattr(chat_tools, "run_tool", recorder)
    job = uuid.uuid4()
    token = current_job.set(job)
    try:
        assert current_job.get() == job
    finally:
        current_job.reset(token)
    scope = f"routine:{uuid.uuid4()}:{job}"
    call = ToolCall("c1", TOOL, {"title": "Rapporto"})
    for _ in range(2):  # la coda riprova la routine: l'azione parte una volta sola
        prepared = dataclasses.replace(
            _prepared(await _conversation(sessionmaker), scope), actor="routine Rapporto"
        )
        await chat_tools._execute_tool(sessionmaker, prepared, call)  # noqa: SLF001
    assert len(recorder.calls) == 1 and recorder.calls[0]["unattended"] is True


async def test_activity_lists_uncertain_actions_and_the_user_resolves_them(
    client,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    scope = f"{uuid.uuid4()}:{uuid.uuid4()}"
    call = ToolCall("c1", TOOL, {"title": "Verbale", "api_key": "segreto"})
    monkeypatch.setattr(
        chat_tools, "run_tool",
        Recorder(ToolResult("connessione caduta", {"status": "uncertain"}, is_error=True)),
    )  # fmt: skip
    await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
    )
    data = (await client.get("/activity")).json()
    [item] = data["uncertain_actions"]
    assert item["tool"] == TOOL and item["args"]["api_key"] == "[oscurato]"
    assert data["counts"]["to_approve"] >= 1

    # «È avvenuta»: rifacendo la stessa chiamata si riceve il risultato, niente nuovo invio.
    response = await client.post(f"/activity/uncertain/{item['key']}", json={"happened": True})
    assert response.status_code == 200
    recorder = Recorder()
    monkeypatch.setattr(chat_tools, "run_tool", recorder)
    result, _ = await chat_tools._execute_tool(  # noqa: SLF001
        sessionmaker, _prepared(await _conversation(sessionmaker), scope), call
    )
    assert recorder.calls == [] and result.display["replayed"] is True
    assert (await client.get("/activity")).json()["uncertain_actions"] == []
    missing = await client.post(f"/activity/uncertain/{item['key']}", json={"happened": False})
    assert missing.status_code == 404


def test_a_repeated_read_is_not_run_again_until_something_is_written() -> None:
    import uuid

    from app.llm.base import ToolCall
    from app.services.chat.tools import _already_read

    prepared = PreparedChat(uuid.uuid4(), [], False, [])
    read = ToolCall(id="1", name="read_file", arguments={"path": "a.js", "start": 1})
    other = ToolCall(id="2", name="read_file", arguments={"path": "b.js"})
    assert not _already_read(prepared, read)
    assert _already_read(prepared, read)
    assert not _already_read(prepared, other)
    # Una modifica proposta cambia i file: la stessa lettura vale di nuovo.
    assert not _already_read(prepared, ToolCall(id="3", name="propose_edit", arguments={}))
    assert not _already_read(prepared, read)


def test_shell_syntax_is_recognised_outside_quotes() -> None:
    from app.tools.commands import uses_shell

    assert uses_shell("cat > /tmp/a.js <<'EOF'\nimport x from 'y';\nEOF")
    assert uses_shell("mkdir -p a && cp x a") and uses_shell("ls -la /tmp;")
    assert uses_shell("find . 2>/dev/null") and uses_shell("npm test | tail")
    assert not uses_shell("npm test")
    assert not uses_shell("node -e 'if (a > 1 && b) console.log(1);'")


def test_the_team_gets_task_and_memory_tools_only_when_asked() -> None:
    from types import SimpleNamespace

    from app.runtime.capabilities import for_request

    tools = [SimpleNamespace(name=n) for n in ("read_file", "add_task", "recall", "search_history")]
    names = lambda text: [t.name for t in for_request(tools, text)]  # type: ignore[arg-type]  # noqa: E731
    assert names("Correggi lo sconto") == ["read_file"]
    assert names("Segna l'attività") == ["read_file", "add_task"]
    assert names("Come l'altra volta") == ["read_file", "recall", "search_history"]


async def test_after_too_many_commands_without_changes_the_agent_is_told_to_stop() -> None:
    from types import SimpleNamespace

    from app.llm.base import ToolCall
    from app.services.chat.tools import GIVE_UP, MAX_IDLE_COMMANDS, _execute_tool

    prepared = SimpleNamespace(
        commands_run=["x"] * MAX_IDLE_COMMANDS, seen_reads={}
    )  # fmt: skip
    call = ToolCall(id="1", name="run_command", arguments={"command": "npm test"})
    result, _ = await _execute_tool(None, prepared, call)  # type: ignore[arg-type]
    assert result.content == GIVE_UP and result.display == {"repeated": True}
