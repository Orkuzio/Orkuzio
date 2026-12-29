"""Piano da approvare: rivedi con un commento, correggi o togli un compito, scarta, approva."""

import json
from pathlib import Path

import httpx

from tests.conftest import FakeProvider, parse_sse
from tests.test_team import project, text_turn  # noqa: F401 — project è una fixture


def _plan(*tasks: tuple[str, str, list[int]]) -> list:
    return text_turn(json.dumps({"notes": "piano", "tasks": [
        {"agent": a, "instruction": i, "after": after} for a, i, after in tasks
    ]}))  # fmt: skip


async def _planned(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
) -> tuple:
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": "qwen3:8b"})
    provider.turns = [_plan(("Leo", "Analizza", []), ("Max", "Correggi", [1]),
                            ("Vera", "Rivedi", [2]))]  # fmt: skip
    body = {"request": "Sistema", "simulate": True}
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json=body)).text)
    assert [n for n, _ in events][-1] == "planned"
    return team, dict(events)["run"]["run_id"]


async def test_revise_the_plan_with_a_comment(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
) -> None:
    team, run_id = await _planned(client, provider, project)
    base = f"/teams/{team['id']}/runs/{run_id}"
    provider.turns = [_plan(("Max", "Correggi tutto", []), ("Vera", "Rivedi", [1]))]
    body = {"feedback": "Niente analisi, parti da Max"}
    events = parse_sse((await client.post(f"{base}/revise", json=body)).text)
    assert [n for n, _ in events][-1] == "planned"
    prompt = provider.calls[-1]["messages"][-1].content
    assert "Commento dell'utente sul piano 1: Niente analisi, parti da Max" in prompt
    assert "1. Leo: Analizza" in prompt
    stored = (await client.get(base)).json()
    assert stored["status"] == "planned"
    assert [t["agent_name"] for t in stored["tasks"]] == ["Max", "Vera"]
    assert [t["agent"] for t in stored["simulation"]] == ["Max", "Vera"]


async def test_edit_and_remove_tasks_then_approve(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
) -> None:
    team, run_id = await _planned(client, provider, project)
    base = f"/teams/{team['id']}/runs/{run_id}"
    tasks = (await client.get(base)).json()["tasks"]
    leo, max_, vera = tasks
    body = {"instruction": "Correggi il totale in budget.ts"}
    edited = await client.patch(f"{base}/tasks/{max_['id']}", json=body)
    assert edited.status_code == 200
    removed = (await client.delete(f"{base}/tasks/{leo['id']}")).json()
    assert [t["agent"] for t in removed["simulation"]] == ["Max", "Vera"]
    assert [t["depends_on"] for t in removed["simulation"]] == [[], [0]]
    stored = (await client.get(base)).json()["tasks"]
    assert [(t["position"], t["depends_on"]) for t in stored] == [(0, []), (1, [0])]
    provider.turns = [text_turn("Corretto."), text_turn("ESITO: OK"), text_turn("Sintesi.")]
    events = parse_sse((await client.post(f"{base}/execute")).text)
    assert [n for n, _ in events][-1] == "done"
    assert "Correggi il totale in budget.ts" in provider.calls[-3]["messages"][-1].content
    assert [n for n, _ in events].count("task_start") == 2  # Leo non lavora


async def test_discard_the_plan(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
) -> None:
    team, run_id = await _planned(client, provider, project)
    base = f"/teams/{team['id']}/runs/{run_id}"
    assert (await client.post(f"{base}/discard")).status_code == 204
    assert (await client.get(base)).json()["status"] == "stopped"
    assert (await client.post(f"{base}/execute")).status_code == 409
    assert (await client.post(f"{base}/revise", json={"feedback": "rifai"})).status_code == 409


async def test_a_reopened_run_shows_the_commands_waiting_for_approval(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
    sessionmaker,  # noqa: ANN001
) -> None:
    """Visto dal vivo: un compito fermo un'ora ad aspettare l'approvazione di un comando, senza
    che l'interfaccia lo mostrasse dopo aver riaperto il lavoro."""
    import uuid

    from app.db.models import CommandRun, TeamTask

    team, run_id = await _planned(client, provider, project)
    provider.turns = [text_turn("Analisi."), text_turn("Fatto."), text_turn("ESITO: OK"),
                      text_turn("Sintesi.")]  # fmt: skip
    parse_sse((await client.post(f"/teams/{team['id']}/runs/{run_id}/execute")).text)
    async with sessionmaker() as session:
        task = await session.get(TeamTask, uuid.UUID(
            (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()["tasks"][1]["id"]
        ))  # fmt: skip
        assert task is not None and task.conversation_id is not None
        session.add(CommandRun(workspace_id=uuid.UUID(team["workspace_id"]),
                               conversation_id=task.conversation_id, command="php -l a.php",
                               reason="controllo", status="pending"))  # fmt: skip
        await session.commit()
        task_id = str(task.id)
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    [waiting] = stored["pending_commands"]
    assert waiting["command"] == "php -l a.php" and waiting["task_id"] == task_id
