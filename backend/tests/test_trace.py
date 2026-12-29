"""Traccia di una richiesta: chat (modello, strumenti, registro) e lavoro del tavolo."""

from pathlib import Path

import httpx

from app.config import Settings
from tests.conftest import FakeProvider, parse_sse, tool_turn
from tests.test_team import _workspace_team, plan, text_turn


async def test_chat_trace_links_steps_tools_and_audit(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path: Path, settings: Settings
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    root = tmp_path / "p"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.ts").write_text("export const segreto_del_file = 1;\n")
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(root)})).json()
    provider.turns = [tool_turn("read_file", path="src/a.ts"), text_turn("Il file esporta 1.")]
    body = {"workspace_id": ws["id"], "model": "qwen3:8b", "content": "cosa esporta a.ts?"}
    events = parse_sse((await client.post("/chat", json=body)).text)
    request_id = dict(events)["meta"]["request_id"]
    assert len(request_id) == 16

    trace = (await client.get(f"/trace/{request_id}")).json()
    assert trace["kind"] == "chat" and trace["request"] == "cosa esporta a.ts?"
    kinds = [e["kind"] for e in trace["events"]]
    assert kinds[0] == "request" and kinds.count("model") == 2 and "audit:tool" in kinds
    tool = next(e for e in trace["events"] if e["kind"] == "audit:tool")
    assert tool["label"] == "read_file" and tool["outcome"] == "ok"
    assert trace["totals"]["steps"] == 2 and trace["totals"]["tools"] == 1
    assert trace["totals"]["tokens_in"] > 0 and trace["models"] == {"@ollama/qwen3:8b": 2}
    # Niente contenuti: né i risultati degli strumenti né le risposte.
    assert "segreto_del_file" not in str(trace) and "esporta 1" not in str(trace)

    recent = (await client.get("/trace")).json()
    assert recent[0]["request_id"] == request_id and recent[0]["kind"] == "chat"
    assert (await client.get("/trace/inesistente")).status_code == 404


async def test_team_trace_has_every_agent(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path: Path, settings: Settings
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    root = tmp_path / "e"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("a - b\n")
    team = await _workspace_team(client, root)
    provider.turns = [
        plan(("Leo", "Analizza"), ("Max", "Correggi")),
        text_turn("Analisi."),
        text_turn("Corretto."),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Sintesi."),
    ]
    body = {"request": "Sistema il totale"}
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json=body)).text)
    run_id = dict(events)["run"]["run_id"]
    trace = (await client.get(f"/trace/{run_id.replace('-', '')[:16]}")).json()
    assert trace["kind"] == "team" and trace["request"] == "Sistema il totale"
    assert [t["agent"] for t in trace["team_run"]["tasks"]] == ["Leo", "Max", "Vera"]
    who = {e["who"] for e in trace["events"] if e["kind"] == "model"}
    assert who == {"Leo", "Max", "Vera"}
