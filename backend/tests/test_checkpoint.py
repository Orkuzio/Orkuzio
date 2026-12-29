"""Appunti di lavoro: la parte vecchia della conversazione diventa appunti, pezzo per pezzo."""

from collections.abc import AsyncIterator
from typing import Any, cast

from app.agents.routing import clean_handoff
from app.llm.base import ChatMessage, ModelProvider, TextDelta, ToolCall
from app.runtime import checkpoint


def _conversation(reads: int, size: int = 9_000) -> list[ChatMessage]:
    history = [ChatMessage("user", "Sposta il calcolo del prezzo sul server")]
    for i in range(reads):
        call = ToolCall(f"c{i}", "read_file", {"path": f"f{i}.php"})
        history += [ChatMessage("assistant", "", tool_calls=(call,)),
                    ChatMessage("tool", f"riga {i}\n" + "x" * size, tool_name="read_file",
                                tool_call_id=f"c{i}")]  # fmt: skip
    return history


class Notes:
    """Provider finto: scrive appunti e ricorda cosa ha ricevuto."""

    def __init__(self) -> None:
        self.calls: list[list[ChatMessage]] = []

    async def chat_stream(
        self, model: str, messages: list[ChatMessage], **_: Any
    ) -> AsyncIterator[Any]:
        self.calls.append(messages)
        yield TextDelta(f"- appunti dopo {len(self.calls)} parti")


def test_split_keeps_the_request_and_the_last_steps_paired() -> None:
    history = _conversation(10)
    head, old, recent = checkpoint.split(history, 1)  # type: ignore[misc]
    assert head == history[:1]
    assert recent[0].role == "assistant" and recent[1].role == "tool"
    assert len(recent) <= checkpoint.KEEP_RECENT and old + recent == history[1:]
    assert checkpoint.split(_conversation(3), 1) is None  # troppo poco: niente appunti


async def test_notes_are_written_piece_by_piece_and_the_conversation_restarts() -> None:
    history = _conversation(12)
    head, old, recent = checkpoint.split(history, 1)  # type: ignore[misc]
    provider = Notes()
    notes, parts = await checkpoint.write_notes(
        cast(ModelProvider, provider),
        "m",
        None,
        checkpoint.request_of(head),
        old,
        8_192,  # type: ignore[arg-type]
    )
    assert parts > 1 and len(provider.calls) == parts
    second = provider.calls[1][-1].content
    assert "Sposta il calcolo del prezzo sul server" in second
    assert "Contenuto annotato finora:\n- appunti dopo 1 parti" in second  # a catena
    assert "## Letto (dalle chiamate)\n- f0.php (righe tutto)" in notes
    assert "## Modifiche proposte finora (dalle chiamate riuscite)\n- nessuna" in notes
    assert all(len(c[-1].content) < 8_192 * 3 for c in provider.calls)  # ogni pezzo sta
    rebuilt = checkpoint.rebuild(head, notes, recent)
    assert rebuilt[0] == history[0]
    assert rebuilt[1].content.startswith(checkpoint.NOTES_HEADER) and rebuilt[1].tool_calls
    assert rebuilt[2:] == recent[1:]
    # Passando a un altro modello gli appunti restano (il racconto no).
    handed = clean_handoff(rebuilt, 1, "m", "errore")
    assert handed[1].content.startswith(checkpoint.NOTES_HEADER)


def test_facts_come_from_the_calls_and_invented_handoffs_are_cut() -> None:
    edit = ToolCall("e1", "propose_edit", {"path": "action.php", "old_text": "a", "new_text": "b"})
    bad = ToolCall("e2", "propose_edit", {"path": "x.php", "old_text": "a", "new_text": "b"})
    read = ToolCall("r1", "read_file", {"path": "js/p.js", "start_line": 18, "end_line": 44})
    old = [
        ChatMessage("assistant", "", tool_calls=(read, edit, bad)),
        ChatMessage("tool", "righe…", tool_name="read_file", tool_call_id="r1"),
        ChatMessage("tool", "Proposta registrata", tool_name="propose_edit", tool_call_id="e1"),
        ChatMessage("tool", "ERRORE: old_text non trovato", tool_name="propose_edit",
                    tool_call_id="e2"),
    ]  # fmt: skip
    reads, _, proposed = checkpoint.facts(old)
    assert reads == ["js/p.js (righe 18-44)"] and proposed == ["propose_edit su action.php"]
    text = "## Contenuto\n- js/p.js:18 — checkprice()\n\n## Consegna\n- Fatto: spostato tutto"
    cut = checkpoint.INVENTED.search(text)
    assert cut is not None and "Fatto" not in text[: cut.start()]
    assert (
        checkpoint.task_of("Richiesta…\nLavoro dei colleghi…\nIl tuo compito:\nSposta") == "Sposta"
    )


def test_a_read_still_in_the_conversation_is_not_repeated() -> None:
    """Visto dal vivo: un file di 381 righe letto intero 5 volte cambiando solo l'intervallo."""
    from app.services.chat.tools import duplicate_read

    def result(call_id: str, header: str) -> ChatMessage:
        return ChatMessage("tool", f"{header}\n    1  function parseDate", tool_name="read_file",
                           tool_call_id=call_id)  # fmt: skip

    whole = ToolCall("r1", "read_file", {"path": "js/p.js"})
    history = [
        ChatMessage("user", "Sposta il calcolo"),
        ChatMessage("assistant", "", tool_calls=(whole,)),
        result("r1", "js/p.js (righe 1-381 di 381)"),
    ]
    part = ToolCall("r2", "read_file", {"path": "js/p.js", "start_line": 100, "end_line": 200})
    prefixed = ToolCall("r3", "read_file", {"path": "italyparking_plugin/js/p.js"})
    assert duplicate_read(history, part) is not None  # file corto già letto intero
    assert duplicate_read(history, prefixed) is not None
    # File lungo: coperto solo se le righe chieste stanno in una lettura precedente.
    big = [
        ChatMessage("user", "x"),
        ChatMessage("assistant", "", tool_calls=(whole,)),
        result("r1", "action.php (righe 1-300 di 900)"),
    ]
    inside = ToolCall("a", "read_file", {"path": "action.php", "start_line": 10, "end_line": 50})
    outside = ToolCall("b", "read_file", {"path": "action.php", "start_line": 280, "end_line": 350})
    assert duplicate_read(big, inside) is not None and duplicate_read(big, outside) is None
    # Il file è cambiato dopo la lettura: si rilegge.
    edit = ToolCall("e1", "propose_edit", {"path": "js/p.js", "old_text": "a", "new_text": "b"})
    changed = [*history, ChatMessage("assistant", "", tool_calls=(edit,)),
               ChatMessage("tool", "Proposta registrata", tool_call_id="e1")]  # fmt: skip
    assert duplicate_read(changed, part) is None
    # Il risultato è stato accorciato (appunti, contesto): si rilegge.
    trimmed = [*history[:2], ChatMessage("tool", "[risultato di read_file omesso…]",
                                         tool_call_id="r1")]  # fmt: skip
    assert duplicate_read(trimmed, part) is None


def test_a_call_that_already_failed_is_not_repeated() -> None:
    from app.services.chat.tools import repeated_failure

    bad = ToolCall("r1", "read_file", {"path": "views/italyparking-admin.php"})
    again = ToolCall("r2", "read_file", {"path": "views/italyparking-admin.php"})
    other = ToolCall("r3", "read_file", {"path": "views/admin-page.php"})
    history = [
        ChatMessage("user", "Rendi configurabile l'id del prodotto"),
        ChatMessage("assistant", "", tool_calls=(bad,)),
        ChatMessage("tool", "ERRORE: Percorso inesistente: views/italyparking-admin.php",
                    tool_call_id="r1"),
    ]  # fmt: skip
    text = repeated_failure(history, again)
    assert text is not None and "Percorso inesistente" in text
    assert repeated_failure(history, other) is None
