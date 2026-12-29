"""Q3 — Limiti e registro dei consumi: una gerarchia, motivi uniformi, consumi visibili."""

import json
import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.db.models import Conversation, Message
from app.llm.base import TextDelta, Usage
from app.runtime.limits import (
    Exceeded,
    RunUsage,
    attempts_used,
    check_execution,
    check_run,
    check_task,
)
from tests.conftest import FakeProvider, parse_sse, tool_turn


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "p"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.ts").write_text("export const a = 1;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


def test_levels_and_uniform_reasons() -> None:
    assert (
        Exceeded("Task", "tentativi", 3, 3).reason
        == "Budget esaurito: livello Task — tentativi 3/3"
    )
    assert (
        Exceeded("Run", "costo", 2.5, 2).reason
        == "Budget esaurito: livello Run — costo $2.50/$2.00"
    )
    # Le riprese tecniche dopo un riavvio continuano lo stesso tentativo: non contano.
    attempts = [{"status": "error"}, {"status": "interrupted"}, {"status": "interrupted"},
                {"status": "done"}]  # fmt: skip
    assert attempts_used(attempts) == 2 and check_task(attempts, 3) is None
    assert check_task([*attempts, {"status": "stopped"}], 3) is not None
    limits = {"tokens": 1000, "minutes": 90, "cost_usd": 2.0}
    assert check_run(RunUsage(tokens=999), limits) is None
    hit = check_run(RunUsage(tokens=10, minutes=91), limits)
    assert hit is not None and (hit.level, hit.what) == ("Run", "tempo")
    over = check_execution(steps=0, max_steps=0, tokens=151, max_tokens=150, minutes=0,
                           max_minutes=20)  # fmt: skip
    assert over is not None and over.reason == "Budget esaurito: livello Execution — token 151/150"
    # Nessun limite impostato: nessun blocco (ma il registro resta aggiornato).
    assert check_execution(steps=9, max_steps=0, tokens=10**9, max_tokens=0, minutes=999,
                           max_minutes=0) is None  # fmt: skip


async def test_execution_budget_stops_the_agent_with_the_level(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, settings: Settings
) -> None:
    settings.agent_max_execution_tokens = 10
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    await client.patch(f"/workspaces/{ws['id']}", json={"privacy_policy": "cloud_allowed"})
    provider.turns = [tool_turn("list_dir", path=".")]  # 15 token al primo passo
    events = parse_sse((await client.post("/chat", json={
        "workspace_id": ws["id"], "model": "kimi:cloud", "content": "guarda il progetto",
    })).text)  # fmt: skip
    data = dict(events)
    assert data["budget"]["level"] == "Execution" and data["budget"]["what"] == "token"
    assert data["error"]["message"] == "Budget esaurito: livello Execution — token 15/10"
    assert len(provider.calls) == 1  # il secondo passo non parte
    # Un modello locale non costa: il budget in token non lo ferma (restano tempo e passi).
    # Visto dal vivo: 180.000 token in 12 passi, perché ogni passo rimanda la conversazione.
    provider.turns = [tool_turn("list_dir", path="."), [TextDelta("Fatto."), Usage(5, 2, 10)]]
    events = parse_sse((await client.post("/chat", json={
        "workspace_id": ws["id"], "model": "qwen3:8b", "content": "guarda il progetto",
    })).text)  # fmt: skip
    assert "budget" not in dict(events) and [n for n, _ in events][-1] == "done"


async def test_e2e_3_failed_task_retries_at_most_three_times_with_ledger_per_provider(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker,  # noqa: ANN001
) -> None:
    """E2E-3: compito fallito ripreso fino al budget del Task (3 tentativi), consumi registrati
    su più provider, soglia per provider configurabile."""
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    leo = next(a for a in team["agents"] if a["name"] == "Leo")
    await client.patch(f"/teams/{team['id']}/agents/{leo['id']}",
                       json={"model": "llama3.2-vision:latest"})  # fmt: skip
    provider.fail_models["llama3.2-vision:latest"] = "servizio non raggiungibile"
    plan = {"tasks": [{"agent": "Leo", "instruction": "Analizza il progetto", "after": []}]}
    provider.turns = [[TextDelta(json.dumps(plan)), Usage(5, 5, 1)]]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Analizza"})).text
    )
    run_id = dict(events)["run"]["run_id"]
    assert "usage" in [n for n, _ in events]  # registro aggiornato a ogni compito finito
    manager = client._transport.app.state.team_runs  # type: ignore[attr-defined]  # noqa: SLF001

    async def resume() -> list:
        assert (await client.post(f"/teams/{team['id']}/runs/{run_id}/resume")).status_code == 202
        return [(e.event, e.data) async for e in manager.subscribe(uuid.UUID(run_id))]

    for _ in range(2):  # secondo e terzo tentativo: falliscono ancora
        await resume()
    provider.calls.clear()
    last = await resume()  # quarto: il budget del compito lo ferma prima di chiamare il modello
    budget = next(d for n, d in last if n == "budget")
    assert budget["reason"] == "Budget esaurito: livello Task — tentativi 3/3"
    assert not [c for c in provider.calls if c["model"] == "llama3.2-vision:latest"]
    detail = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    [task] = detail["tasks"]
    assert len(task["attempts"]) == 3 and task["output"].startswith("Budget esaurito")
    assert detail["usage"]["limits"]["attempts"] == 3

    # Registro per provider: sempre aggiornato; soglia facoltativa che blocca un provider.
    async with sessionmaker() as session:
        chat = Conversation(title="c", model="m")
        session.add(chat)
        await session.flush()
        session.add_all([
            Message(conversation_id=chat.id, role="assistant", content="a",
                    model="@or/claude", tokens_in=1000, tokens_out=100, cost_usd=0.5),
            Message(conversation_id=chat.id, role="assistant", content="b",
                    model="@ollama/qwen3:8b", tokens_in=300, tokens_out=30),
        ])  # fmt: skip
        await session.commit()
    report = (await client.get("/limits")).json()
    by_slug = {p["slug"]: p for p in report["providers"]}
    assert by_slug["or"]["cost_usd"] == pytest.approx(0.5) and by_slug["or"]["tokens"] == 1100
    assert by_slug["ollama"]["tokens"] >= 330 and by_slug["or"]["limits"] == {}
    assert report["task"]["attempts"] == 3 and report["run"]["tokens"] > 0
    saved = await client.put("/limits/providers", json={"or": {"monthly_usd": 0.4}})
    assert saved.json() == {"or": {"monthly_usd": 0.4}}
    refused = await client.post("/chat", json={"model": "@or/claude", "content": "ciao"})
    assert refused.status_code == 422
    assert "Budget esaurito: livello Provider — costo $0.50/$0.40" in refused.json()["detail"]
    # Togliendo la soglia il provider torna disponibile per il controllo dei limiti.
    assert (await client.put("/limits/providers", json={"or": {}})).json() == {}
