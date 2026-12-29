from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, ToolCall, ToolCallDelta, Usage
from tests.conftest import FakeProvider, parse_sse, tool_turn


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "energy"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.service.ts").write_text(
        "export function total(a: number, b: number) {\n  return a - b;\n}\n"
    )
    settings.workspace_roots = [str(tmp_path)]
    return root


async def _create_workspace(client: httpx.AsyncClient, root: Path, **extra: object) -> str:
    response = await client.post(
        "/workspaces", json={"name": "Energy", "root_path": str(root), **extra}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _chat(client: httpx.AsyncClient, **payload: object) -> list[tuple[str, dict]]:
    response = await client.post("/chat", json=payload)
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def test_workspace_crud_and_root_restriction(
    client: httpx.AsyncClient, project: Path, tmp_path: Path, settings: Settings
) -> None:
    ws_id = await _create_workspace(client, project)
    listed = (await client.get("/workspaces")).json()
    assert [(w["name"], w["privacy_policy"]) for w in listed] == [("Energy", "local_only")]
    assert (await client.post("/workspaces", json={"name": "Energy", "root_path": str(project)})
            ).status_code == 409  # fmt: skip

    settings.workspace_roots = [str(project / "src")]
    outside = await client.post("/workspaces", json={"name": "X", "root_path": str(tmp_path)})
    assert outside.status_code == 422 and "radice ammessa" in outside.json()["detail"]

    patched = await client.patch(f"/workspaces/{ws_id}", json={"privacy_policy": "cloud_allowed"})
    assert patched.json()["privacy_policy"] == "cloud_allowed"
    assert (await client.delete(f"/workspaces/{ws_id}")).status_code == 204
    assert project.exists()  # rimuove solo la registrazione


async def test_tree_and_file_endpoints(client: httpx.AsyncClient, project: Path) -> None:
    ws_id = await _create_workspace(client, project)
    tree = (await client.get(f"/workspaces/{ws_id}/tree", params={"depth": 2})).json()
    assert [e["path"] for e in tree] == ["src", "src/budget.service.ts"]

    file = (await client.get(f"/workspaces/{ws_id}/file",
                             params={"path": "src/budget.service.ts"})).json()  # fmt: skip
    assert file["total_lines"] == 3 and "a - b" in file["text"]

    escape = await client.get(f"/workspaces/{ws_id}/file", params={"path": "../x"})
    assert escape.status_code == 400


async def test_agent_loop_reads_proposes_and_answers(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    provider.turns = [
        tool_turn("search", query="total"),
        tool_turn(
            "propose_edit",
            path="src/budget.service.ts",
            old_text="return a - b;",
            new_text="return a + b;",
            explanation="Il totale deve sommare",
        ),
        [TextDelta("Ho proposto la correzione in src/budget.service.ts:2."), Usage(30, 12, 200)],
    ]

    events = await _chat(client, workspace_id=ws_id, content="Correggi il totale del budget")

    names = [name for name, _ in events]
    assert names == [
        "meta",
        "tool_call", "tool_result",
        "step",
        "tool_call", "tool_result", "proposal",
        "step",
        "token",
        "notice",  # il controllo sull'obiettivo
        "done",
    ]  # fmt: skip
    data = dict(events)
    assert data["meta"]["tools"] is True and data["meta"]["workspace_id"] == ws_id
    # Senza tempo di generazione non si sa la velocità; con il tempo, la UI stima l'avanzamento.
    assert "speed" not in data["step"]
    search_result = events[2][1]
    assert search_result["ok"] and "src/budget.service.ts:1" in search_result["preview"]
    proposal = data["proposal"]
    assert proposal["status"] == "pending" and "+  return a + b;" in proposal["diff"]
    # 3 token in uscita sono del controllo sull'obiettivo.
    assert data["done"]["steps"] == 3 and data["done"]["tokens_out"] == 25

    # Il modello riceve system prompt, strumenti e contesto ampio.
    first = provider.calls[0]
    assert first["messages"][0].role == "system" and "Energy" in first["messages"][0].content
    assert {t["function"]["name"] for t in first["tools"]} >= {"read_file", "propose_edit"}
    assert first["num_ctx"] == 32768
    # Al secondo passo il modello vede la propria chiamata e il risultato.
    second = provider.calls[1]["messages"]
    assert [m.role for m in second[-2:]] == ["assistant", "tool"]
    assert second[-1].tool_name == "search" and second[-1].tool_call_id == "call_search"

    # Il file non è cambiato finché la proposta non viene applicata.
    target = project / "src" / "budget.service.ts"
    assert "a - b" in target.read_text()
    applied = await client.post(f"/proposals/{proposal['id']}/apply")
    assert applied.status_code == 200 and applied.json()["status"] == "applied"
    assert "a + b" in target.read_text()
    assert (await client.post(f"/proposals/{proposal['id']}/apply")).status_code == 409

    # La conversazione salvata contiene tutti i passi, pronti per essere ripresi.
    conv_id = data["meta"]["conversation_id"]
    conv = (await client.get(f"/conversations/{conv_id}")).json()
    assert [m["role"] for m in conv["messages"]] == [
        "user", "assistant", "tool", "assistant", "tool", "assistant",
    ]  # fmt: skip
    assert conv["messages"][1]["tool_calls"][0]["name"] == "search"
    listed = (await client.get("/proposals", params={"conversation_id": conv_id})).json()
    assert [p["status"] for p in listed] == ["applied"]

    # Turno successivo: la storia include chiamate e risultati.
    await _chat(client, conversation_id=conv_id, content="grazie")
    replay = provider.calls[-1]["messages"]
    assert [m.role for m in replay[1:]] == [
        "user", "assistant", "tool", "assistant", "tool", "assistant", "user",
    ]  # fmt: skip
    assert replay[2].tool_calls[0].arguments == {"query": "total"}


async def test_tool_errors_go_back_to_the_model(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    provider.turns = [
        tool_turn("read_file", path="../../etc/passwd"),
        tool_turn("propose_edit", path="src/budget.service.ts", old_text="nope", new_text="x"),
        tool_turn("unknown_tool"),
    ]
    events = await _chat(client, workspace_id=ws_id, content="prova")
    results = [d for name, d in events if name == "tool_result"]
    assert [r["ok"] for r in results] == [False, False, False]
    assert "fuori dal workspace" in results[0]["preview"]
    assert "non trovato" in results[1]["preview"]
    # Mai offerto: lo ferma il controllo dei permessi, con l'elenco di quelli disponibili.
    assert "non è disponibile" in results[2]["preview"] and "read_file" in results[2]["preview"]
    assert events[-1][0] == "done"  # dopo gli errori il modello risponde normalmente


async def test_step_limit(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, settings: Settings
) -> None:
    ws_id = await _create_workspace(client, project)
    settings.agent_max_steps = 2
    provider.turns = [tool_turn("list_dir"), tool_turn("list_dir"), tool_turn("list_dir")]
    events = await _chat(client, workspace_id=ws_id, content="gira in tondo")
    assert events[-1] == (
        "error",
        {"message": "Raggiunto il limite di 2 passi senza una risposta finale."},
    )


async def test_local_only_blocks_remote_models(client: httpx.AsyncClient, project: Path) -> None:
    ws_id = await _create_workspace(client, project)
    response = await client.post(
        "/chat", json={"workspace_id": ws_id, "model": "kimi:cloud", "content": "ciao"}
    )
    assert response.status_code == 422 and "solo locale" in response.json()["detail"]
    assert (await client.get("/conversations")).json() == []  # niente conversazioni orfane


async def test_workspace_requires_tool_capable_model(
    client: httpx.AsyncClient, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    response = await client.post(
        "/chat", json={"workspace_id": ws_id, "model": "llama3:latest", "content": "ciao"}
    )
    assert response.status_code == 422 and "strumenti" in response.json()["detail"]


async def test_conversation_filter_by_workspace(client: httpx.AsyncClient, project: Path) -> None:
    ws_id = await _create_workspace(client, project)
    await _chat(client, workspace_id=ws_id, content="nel workspace")
    await _chat(client, content="fuori")
    in_ws = (await client.get("/conversations", params={"workspace_id": ws_id})).json()
    loose = (await client.get("/conversations", params={"no_workspace": True})).json()
    assert [c["title"] for c in in_ws] == ["nel workspace"]
    assert [c["title"] for c in loose] == ["fuori"]


async def test_tool_call_written_as_text_is_recovered(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    provider.turns = [
        [TextDelta('{"name": "search", "arguments": {"query": "total"}}'), Usage(5, 5, 5)],
        [TextDelta("Trovato."), Usage(5, 5, 5)],
    ]
    events = await _chat(client, workspace_id=ws_id, content="cerca")
    names = [n for n, _ in events]
    assert names == [
        "meta",
        "token",
        "retract",
        "tool_call",
        "tool_result",
        "step",
        "token",
        "done",
    ]
    conv = (await client.get(f"/conversations/{events[0][1]['conversation_id']}")).json()
    first_reply = conv["messages"][1]
    assert first_reply["content"] == "" and first_reply["tool_calls"][0]["name"] == "search"


async def test_string_booleans_from_models(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    # llama3.1 passa "false" come stringa: non deve diventare una regex.
    # Una regex non valida torna al modello come errore, senza interrompere il ciclo.
    provider.turns = [
        tool_turn("search", query="(a: number", regex="false"),
        tool_turn("search", query="(a: number", regex=True),
    ]
    events = await _chat(client, workspace_id=ws_id, content="cerca")
    literal, invalid = [d for n, d in events if n == "tool_result"]
    assert literal["ok"] and "src/budget.service.ts:1" in literal["preview"]
    assert not invalid["ok"] and "Regex non valida" in invalid["preview"]
    assert events[-1][0] == "done"


async def test_step_carries_the_speed_of_the_previous_step(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Ollama manda una chiamata a uno strumento solo quando è finita: la UI stima quanto ha
    scritto il modello dalla velocità del passo prima."""
    ws_id = await _create_workspace(client, project)
    provider.turns = [
        [*tool_turn("search", query="total")[:1], Usage(10, 50, 3000, gen_ms=1000)],
        [TextDelta("Fatto."), Usage(30, 12, 200)],
    ]
    events = await _chat(client, workspace_id=ws_id, content="Cerca il totale")
    step = dict(events)["step"]
    assert step["speed"] == {"model": "@ollama/qwen3:8b", "tokens_per_s": 50.0}


async def test_a_model_without_progress_is_asked_to_close_then_answers_without_tools(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, settings: Settings
) -> None:
    """Visto dal vivo: bonsai-2:27b rileggeva e cercava per tutti i 12 passi, poi si passava a
    un altro modello che ricominciava. Ora: richiamo a chiudere, poi un passo senza strumenti."""
    settings.agent_max_steps = 40
    ws_id = await _create_workspace(client, project)
    provider.turns = [
        *[tool_turn("list_dir", path=".") for _ in range(7)],  # sempre lo stesso risultato
        [TextDelta("Il totale è in src/budget.service.ts:2."), Usage(30, 12, 200)],
    ]
    events = await _chat(client, workspace_id=ws_id, content="Dov'è il totale?")
    assert events[-1][0] == "done"
    notices = [d["text"] for n, d in events if n == "notice"]
    assert any("chiedo di chiudere" in t for t in notices)
    names = [{t["function"]["name"] for t in c["tools"] or []} for c in provider.calls]
    assert "list_dir" in names[0] and "read_file" in names[0]
    # L'ultimo passo: niente letture né ricerche, solo gli strumenti di modifica.
    assert names[-1] and names[-1] <= {
        "propose_edit",
        "create_file",
        "propose_patch",
        "withdraw_edit",
    }
    assert len(provider.calls) == 8  # niente 40 passi a vuoto
    nudge = [m for m in provider.calls[-1]["messages"] if m.role == "user"][-1]
    assert nudge.content.startswith("Negli ultimi passi non hai trovato niente di nuovo")


def test_progress_and_stuck_reasons() -> None:
    from app.llm.base import ToolCall
    from app.services.chat.stream import is_stuck, progress_key
    from app.tools.base import ToolResult

    read = ToolCall("r", "read_file", {"path": "a.php"})
    first = progress_key(read, ToolResult("…", {"path": "a.php", "start": 1, "end": 40}))
    assert first == "read:a.php:1-40"
    assert progress_key(read, ToolResult("Hai già letto", {"repeated": True})) is None
    assert progress_key(read, ToolResult("ERRORE", is_error=True)) is None
    edit = ToolCall("e", "propose_edit", {"path": "a.php"})
    assert progress_key(edit, ToolResult("ok")) == "edit:e"
    assert is_stuck("6 ricerche di fila senza leggere né modificare")
    assert is_stuck("ripete la stessa chiamata (read_file) senza progressi")
    assert not is_stuck("3 errori di strumento di fila")


def test_a_check_that_keeps_failing_stops_the_edit_loop() -> None:
    """Visto dal vivo: 4 proposte sullo stesso file e «php -l» sempre in errore; ogni proposta
    contava come progresso e il richiamo non scattava mai."""
    from app.llm.base import ToolCall
    from app.services.chat.stream import Progress
    from app.tools.base import ToolResult

    progress = Progress()
    lint = ToolCall("l", "run_command", {"command": "php -l tests/t.php"})
    failed = ToolResult("Errors parsing", {"exit_code": 255})
    nudge = None
    for n in range(3):
        progress.start_step()
        progress.on_result(ToolCall(f"e{n}", "propose_edit", {"path": "tests/t.php"}),
                           ToolResult("Proposta creata"))  # fmt: skip
        progress.on_result(lint, failed)
        nudge = progress.end_step(last_steps=False)
        if n < 2:
            assert nudge is None  # le prime volte la modifica è un passo avanti
    assert nudge is not None and "«php -l tests/t.php» fallisce ancora" in nudge
    assert progress.force  # il passo dopo: solo modifiche o la consegna


def _call(call_id: str, name: str, **arguments: object) -> list:
    return [ToolCallDelta(ToolCall(call_id, name, arguments)), Usage(10, 5, 100)]


async def test_proposals_of_a_model_that_cannot_edit_are_withdrawn(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    path = "src/budget.service.ts"
    provider.turns = [
        _call("r1", "read_file", path=path),
        # Il primo modello propone una modifica sbagliata, poi non ne azzecca più.
        _call("e1", "propose_edit", path=path, old_text="return a - b;", new_text="return 0;"),
        _call("n1", "create_file", path="src/scarto.ts", content="// prova\n"),
        *[
            _call(f"f{i}", "propose_edit", path=path, old_text=f"non c'è {i}", new_text="x")
            for i in range(3)
        ],
        # Il secondo riparte dal file com'era: il suo old_text è quello originale.
        _call("e2", "propose_edit", path=path, old_text="return a - b;", new_text="return a + b;"),
        [TextDelta(f"Ho proposto la correzione in {path}:2."), Usage(30, 12, 200)],
    ]

    events = await _chat(
        client, workspace_id=ws_id, model="auto", content="Correggi il totale del budget"
    )

    names = [name for name, _ in events]
    assert "escalate" in names and names[-1] == "done"
    conv_id = events[0][1]["conversation_id"]
    listed = (await client.get("/proposals", params={"conversation_id": conv_id})).json()
    by_status = {(p["path"], p["status"]) for p in listed}
    assert by_status == {(path, "rejected"), ("src/scarto.ts", "rejected"), (path, "pending")}
    good = next(p for p in listed if p["status"] == "pending")
    assert "+  return a + b;" in good["diff"] and "return 0" not in good["diff"]
    # La UI viene avvisata, e il modello successivo non vede le proposte ritirate né le letture.
    assert [d["status"] for n, d in events if n == "proposal"] == [
        "pending", "pending", "rejected", "rejected", "pending",
    ]  # fmt: skip
    assert any(n == "notice" and "Ritirate" in d["text"] for n, d in events)
    handoff = provider.calls[-2]["messages"]
    assert not any(c.name != "read_file" for m in handoff for c in m.tool_calls)
    assert not any(c.arguments.get("path") == path for m in handoff for c in m.tool_calls)
    assert "withdrawn" in handoff[-1].content


async def test_an_incomplete_edit_call_says_what_is_missing() -> None:
    from app.tools.workspace_tools import run_tool

    result = await run_tool(None, "create_file", {"content": "x = 1"})  # type: ignore[arg-type]
    assert result.is_error and "manca path" in result.content
    result = await run_tool(None, "propose_edit", {"path": "a.py", "old_text": "x"})  # type: ignore[arg-type]
    assert result.is_error and "manca new_text" in result.content


async def test_after_a_withdrawal_the_model_sees_what_is_left(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _create_workspace(client, project)
    provider.turns = [
        tool_turn("create_file", path="a.py", content="uno = 1\n", explanation="x"),
        tool_turn("propose_edit", path="a.py", old_text="uno = 1", new_text="uno = 2",
                  explanation="x"),
        tool_turn("withdraw_edit", path="a.py"),
        tool_turn("withdraw_edit", path="a.py"),
        [TextDelta("Fatto."), Usage(1, 1, 1)],
    ]  # fmt: skip
    await _chat(client, workspace_id=ws_id, content="Prova")
    results = [m.content for m in provider.calls[-1]["messages"] if m.role == "tool"]
    assert "ora le righe 1-1 sono\n    1  uno = 2" in results[1]
    assert "Restano queste modifiche" in results[2] and "+uno = 1" in results[2]
    assert "tornato com'è su disco" in results[3]
    assert "molti dati casuali" in provider.calls[0]["messages"][0].content


def test_who_is_still_working_is_not_told_it_is_going_in_circles() -> None:
    """Visto dal vivo: 7 lavori su 12 richiamati con «non hai trovato niente di nuovo» mentre
    proponevano modifiche, solo perché i passi stavano finendo."""
    from app.services.chat.stream import BUDGET_NUDGE, CLOSE_NUDGE, Progress
    from app.tools.base import ToolResult

    def step(progress: Progress, n: int, last: bool = False) -> str | None:
        progress.start_step()
        progress.on_result(ToolCall(f"e{n}", "propose_edit", {"path": "a.py"}), ToolResult("ok"))
        return progress.end_step(last_steps=last)

    working = Progress()
    assert [step(working, n) for n in range(20)] == [None] * 20
    assert step(working, 21, last=True) == BUDGET_NUDGE and working.force
    idle = Progress()
    nudges = []
    for _ in range(4):
        idle.start_step()
        nudges.append(idle.end_step(last_steps=False))
    assert nudges == [None, None, None, CLOSE_NUDGE]
