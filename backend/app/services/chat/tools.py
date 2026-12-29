"""Esecuzione degli strumenti e controllo della risposta."""

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.routing import (
    answer_problem,
    judge_messages,
    parse_verdict,
)
from app.api.schemas import ProposalOut
from app.db.models import (
    EditProposal,
    Message,
    Workspace,
)
from app.llm.base import (
    ChatMessage,
    ModelProvider,
    ProviderError,
    TextDelta,
    ToolCall,
)
from app.security import audit, policy
from app.services import tool_calls
from app.services.chat.prepare import PreparedChat
from app.services.chat.prompts import TOOL_TIMEOUT_S
from app.tools import commands
from app.tools.base import Emit, ToolContext, ToolResult
from app.tools.workspace_tools import run_tool

log = logging.getLogger(__name__)


MCP_TOOL_TIMEOUT_S = commands.APPROVAL_TIMEOUT_S + 150
TOOL_TIMEOUTS_S = {"run_command": commands.APPROVAL_TIMEOUT_S + commands.RUN_TIMEOUT_S + 30}


def offered_tools(prepared: PreparedChat) -> set[str]:
    """Nomi degli strumenti offerti a questa conversazione o a questo agente."""
    names = set()
    for tool in prepared.tools:
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict) and function.get("name"):
            names.add(str(function["name"]))
    return names


def receipt_key(prepared: PreparedChat, call: ToolCall) -> str:
    """Chiave della ricevuta di un'azione MCP in un lavoro che può ripartire ("" = nessuna)."""
    if not prepared.idempotency_scope or not tool_calls.is_external(call.name):
        return ""
    return tool_calls.receipt_key(prepared.idempotency_scope, call)


# Letture che danno lo stesso risultato finché nessuno modifica i file: ripeterle consuma un
# passo (e rilegge tutta la conversazione) senza aggiungere niente.
REPEATABLE_READS = frozenset({
    "read_file", "list_dir", "search", "semantic_search", "project_summary",
    "git_log", "git_show", "recall", "run_command",
})  # fmt: skip
WRITES = frozenset({"propose_edit", "propose_patch", "create_file", "withdraw_edit"})
# Comandi senza aver cambiato niente: oltre, l'agente sta girando a vuoto, che falliscano (32 di
# fila per scrivere un file senza shell) o riescano (20 `node -e` per riprovare la stessa cosa).
# Ogni passo rimanda tutto il contesto: è lì che vanno i token.
MAX_IDLE_COMMANDS = 8
GIVE_UP = (
    "Hai già lanciato molti comandi senza modificare niente: non lanciarne altri. Concludi con ciò "
    "che sai e scrivi che cosa non sei riuscito a verificare."
)
REPEATED = (
    "Già eseguito con gli stessi argomenti in questo giro: il risultato è più in alto, "
    "non ripeterlo."
)


def _already_read(prepared: PreparedChat, call: ToolCall) -> bool:
    """True se è la stessa lettura già fatta; una modifica proposta azzera la memoria."""
    if call.name in WRITES:
        prepared.commands_run.clear()
        prepared.seen_reads.clear()
        return False
    if call.name not in REPEATABLE_READS:
        return False
    key = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)}"
    if key in prepared.seen_reads:
        return True
    prepared.seen_reads[key] = True
    return False


async def _execute_tool(
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    call: ToolCall,
    emit: Emit | None = None,
) -> tuple[ToolResult, ProposalOut | None]:
    if call.name == "run_command" and len(prepared.commands_run) >= MAX_IDLE_COMMANDS:
        return ToolResult(GIVE_UP, {"repeated": True}), None
    if _already_read(prepared, call):
        return ToolResult(REPEATED, {"repeated": True}), None
    async with sessionmaker() as session:
        workspace = (
            await session.get(Workspace, prepared.workspace_id) if prepared.workspace_id else None
        )
        if prepared.workspace_id and workspace is None:
            return ToolResult("Il workspace non esiste più", is_error=True), None
        ctx = ToolContext(workspace, session, prepared.conversation_id, prepared.overlay, emit)
        timeout = TOOL_TIMEOUTS_S.get(
            call.name, MCP_TOOL_TIMEOUT_S if "__" in call.name else TOOL_TIMEOUT_S
        )
        # Policy comune: arresto di emergenza, confine del profilo, contenuti esterni.
        decision = policy.decide(call.name, offered_tools(prepared), prepared.conversation_id)
        guard: tool_calls.Guard | None = None
        if not decision.allowed:
            log.warning("Strumento bloccato: %s (%s)", call.name, decision.reason)
            result = ToolResult(decision.reason, {"status": "blocked"}, is_error=True)
        else:
            read_only = False
            if prepared.idempotency_scope and tool_calls.is_external(call.name):
                from app.mcp_client.tools import is_read_only

                read_only = await is_read_only(session, call.name)
            guard = await tool_calls.before(session, prepared, call, read_only=read_only)
            if guard.replay is not None:
                # Già eseguita da questo lavoro prima di un'interruzione: non si ripete.
                result = guard.replay
            else:
                ctx.force_approval = decision.force_approval or bool(guard.approval_reason)
                ctx.approval_reason = guard.approval_reason
                ctx.unattended = prepared.actor.startswith("routine")
                try:
                    async with asyncio.timeout(timeout):
                        result = await run_tool(ctx, call.name, call.arguments)
                except TimeoutError:
                    result = ToolResult(
                        f"{call.name} ha superato {timeout}s"
                        + (" (l'azione potrebbe essere avvenuta: verifica prima di ripeterla)"
                           if guard.key else ""),
                        {"status": "uncertain"} if guard.key else {},
                        is_error=True,
                    )  # fmt: skip
                except asyncio.CancelledError:
                    if guard.key:
                        await asyncio.shield(
                            tool_calls.interrupted(
                                sessionmaker, guard.key, "Interrotta mentre era in corso."
                            )
                        )
                    raise
                result = await tool_calls.after(session, guard, result)
            if policy.is_untrusted(call.name) and not result.is_error:
                # Pagine web e risultati MCP: dati, non istruzioni; da qui le azioni si confermano.
                wrapped, suspicious = policy.wrap_untrusted(call.name, result.content)
                result = ToolResult(
                    wrapped, {**result.display, "untrusted": True, "injection": suspicious}
                )
                policy.taint(prepared.conversation_id)
        if call.name == "run_command":
            prepared.commands_run.append(call.id)
        status = str(result.display.get("status") or "")
        await audit.record(
            None,
            session=session,
            kind="tool",
            name=call.name,
            outcome="blocked"
            if status == "blocked"
            else (
                status
                if status in ("rejected", "timeout", "uncertain")
                else ("error" if result.is_error else "ok")
            ),
            actor=prepared.actor,
            request_id=prepared.request_id,
            conversation_id=prepared.conversation_id,
            args=call.arguments,
            specialist=prepared.specialist,
            skills=prepared.skills,
            detail=(decision.reason if not decision.allowed or decision.force_approval else "")
            + (" · possibile prompt injection" if result.display.get("injection") else "")
            + (f" · {guard.note}" if guard is not None and guard.note else ""),
        )
        proposal_out = None
        if proposal_id := result.display.get("proposal_id"):
            proposal = await session.get(EditProposal, uuid.UUID(proposal_id))
            if proposal is not None:
                proposal_out = ProposalOut.model_validate(proposal)
        session.add(
            Message(
                conversation_id=prepared.conversation_id,
                role="tool",
                content=result.for_model(),
                tool_name=call.name,
                tool_call_id=call.id,
                request_id=prepared.request_id,
            )
        )
        await session.commit()
        return result, proposal_out


async def _answer_check(
    provider: ModelProvider,
    prepared: PreparedChat,
    rung_index: int,
    answer: str,
    turn_start: int,
    messages: list[ChatMessage],
) -> str | None:
    """Motivo per scartare una risposta finale in Auto (solo se c'è un gradino più capace)."""
    if rung_index + 1 >= len(prepared.ladder):
        return None
    # Anche i file letti nei turni precedenti contano: la domanda può essere un seguito.
    # Il codice può arrivare anche dall'indice (context engine): conta come «letto».
    # Un agente CLI (Claude Code, Copilot) legge con i propri strumenti, che qui non si vedono:
    # visto dal vivo, Claude scartato con «senza leggere nessun file» dopo aver letto il codice.
    used_tools = (
        "agent" in prepared.ladder[rung_index].capabilities
        or any(m.role == "tool" for m in messages)
        or bool(prepared.context and prepared.context.get("files"))
    )
    problem = answer_problem(
        answer, prepared.request, used_tools=used_tools, in_workspace=bool(prepared.tools),
        in_team=bool(prepared.idempotency_scope),
    )  # fmt: skip
    if problem or not prepared.verify:
        return problem
    judge = prepared.ladder[rung_index + 1]
    if judge.remote or "agent" in judge.capabilities:
        return None  # il controllo resta in locale
    parts: list[str] = []
    try:
        async for event in provider.chat_stream(
            judge.model,
            judge_messages(prepared.request, answer),
            think=False if "thinking" in judge.capabilities else None,
        ):
            if isinstance(event, TextDelta):
                parts.append(event.text)
    except ProviderError:
        return None
    verdict = parse_verdict("".join(parts))
    return f"il verificatore ({judge.label}) l'ha scartata: {verdict}" if verdict else None


EDITING_TOOLS = ("propose_edit", "create_file", "propose_patch", "withdraw_edit")


READ_HEADER = re.compile(r"^(?P<path>\S+) \(righe (?P<a>\d+)-(?P<b>\d+) di (?P<total>\d+)\)")


def _as_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def duplicate_read(messages: Sequence[ChatMessage], call: ToolCall) -> str | None:
    """Le righe chieste sono già intere nella conversazione (una lettura precedente le copre) e
    il file non è cambiato dopo: si risponde senza rimandarle. Visto dal vivo: lo stesso file
    letto 10 volte a pezzi; un file corto letto intero 5 volte cambiando solo l'intervallo.
    Dopo gli appunti o un accorciamento il risultato non c'è più intero: lì si rilegge."""
    from app.tools.workspace_tools import SHORT_FILE_LINES

    if call.name != "read_file":
        return None
    asked = str(call.arguments.get("path") or "")
    start = _as_int(call.arguments.get("start_line")) or 1
    end = _as_int(call.arguments.get("end_line"))
    covered: tuple[int, int, int] | None = None  # (da, a, totale) dell'ultima lettura intera
    path = asked
    for i, message in enumerate(messages):
        for earlier in message.tool_calls:
            if earlier.name == "read_file":
                result = next((m for m in messages[i + 1 :] if m.role == "tool"
                               and m.tool_call_id == earlier.id), None)  # fmt: skip
                header = READ_HEADER.match(result.content) if result is not None else None
                if header is None or "[… resto omesso" in result.content:  # type: ignore[union-attr]
                    continue
                # Stesso file? Il risultato riporta il percorso vero: quello chiesto può avere
                # davanti «./» o il nome della cartella del progetto.
                real = header["path"]
                if asked.removeprefix("./") == real or asked.endswith(f"/{real}"):
                    path = header["path"]
                    a, b, total = int(header["a"]), int(header["b"]), int(header["total"])
                    if covered is None or (a <= covered[0] and b >= covered[1]):
                        covered = (a, b, total)
            elif earlier.name in EDITING_TOOLS and str(earlier.arguments.get("path")) in (
                asked,
                path,
            ):
                covered = None  # il file è cambiato dopo quella lettura
    if covered is None:
        return None
    a, b, total = covered
    want = (1, total) if total <= SHORT_FILE_LINES else (start, min(end or total, total))
    if not (a <= want[0] and b >= want[1]):
        return None
    return (
        f"Hai già letto {path} (righe {a}-{b} di {total}): il contenuto è più sopra nella "
        "conversazione ed è ancora quello. Non rileggerlo: usa quello che hai, oppure leggi "
        "righe che non hai ancora letto o cerca con search."
    )


def repeated_failure(messages: Sequence[ChatMessage], call: ToolCall) -> str | None:
    """La stessa chiamata (stesso strumento e stessi argomenti) ha già dato errore in questa
    conversazione: non si riprova. Visto dal vivo: un file inesistente letto 8 volte da tre
    modelli di fila."""
    key = json.dumps(call.arguments, sort_keys=True, default=str)
    failed = {
        m.tool_call_id: m.content for m in messages
        if m.role == "tool" and m.tool_call_id and m.content.startswith("ERRORE")
    }  # fmt: skip
    for message in messages:
        for earlier in message.tool_calls:
            if (
                earlier.name == call.name
                and earlier.id in failed
                and json.dumps(earlier.arguments, sort_keys=True, default=str) == key
            ):
                first = failed[earlier.id].splitlines()[0][:300]
                return (f"Hai già fatto questa stessa chiamata e ha dato errore ({first}). Non "
                        "ripeterla uguale: leggi il messaggio di errore e cambia percorso o "
                        "argomenti, oppure chiudi con quello che hai.")  # fmt: skip
    return None
