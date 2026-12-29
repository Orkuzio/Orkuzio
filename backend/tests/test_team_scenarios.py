"""Scenari multi-agente del tavolo: budget del lavoro (token e compiti).

Gli altri scenari stanno vicino al codice che provano: dipendenze e parallelo, cloud negato,
agente che fallisce e ripianificazione, revisione con giri di correzione (test_team.py);
interruzione e ripresa, Stop (test_team_resume.py); azioni MCP non ripetute
(test_tool_receipts.py); contenuti esterni e conferme (test_policy.py).
"""

import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from tests.conftest import FakeProvider, parse_sse
from tests.test_team import _workspace_team, text_turn


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "energy"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = (a, b) => a - b;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


def heavy(text: str, tokens: int) -> list:
    return [TextDelta(text), Usage(tokens, tokens, 10)]


def chain(*agents: str) -> list:
    """Piano in fila: ogni compito dopo il precedente."""
    tasks = [
        {"agent": a, "instruction": f"passo {i + 1}", "after": [i] if i else []}
        for i, a in enumerate(agents)
    ]
    return text_turn(json.dumps({"notes": "in fila", "tasks": tasks}))


async def _cloud_leo(client: httpx.AsyncClient, team: dict) -> None:
    """Il budget in token del lavoro conta i modelli che costano: Leo lavora con un modello
    cloud (budget cloud del giorno ampio: nessuna domanda sul consenso)."""
    await client.patch(f"/workspaces/{team['workspace_id']}",
                       json={"privacy_policy": "cloud_allowed"})  # fmt: skip
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b"],
                                             "cloud_budget_tokens": 10_000_000,
                                             "monthly_limit_usd": 50})  # fmt: skip
    leo = next(a for a in team["agents"] if a["name"] == "Leo")
    await client.patch(f"/teams/{team['id']}/agents/{leo['id']}", json={"model": "kimi:cloud"})


async def test_token_budget_stops_new_tasks_and_says_so(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    settings: Settings,
) -> None:
    settings.team_run_max_tokens = 1_000
    team = await _workspace_team(client, project)
    await _cloud_leo(client, team)
    provider.turns = [
        chain("Leo", "Max", "Vera"),
        heavy("Analisi lunghissima.", 600),  # Leo: 1.200 token, oltre il budget
        text_turn("Sintesi parziale."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    names = [n for n, _ in events]
    budget = dict(events)["budget"]
    assert budget["used"] == 1_200 and budget["max_tokens"] == 1_000
    done = {d["task_id"]: d for n, d in events if n == "task_done"}
    statuses = [d["status"] for d in done.values()]
    assert statuses == ["done", "error", "error"]  # Max e Vera non partono
    assert all("Budget esaurito: livello Run — token 1.200/1.000" in d["output"]
               for d in list(done.values())[1:])  # fmt: skip
    assert names.count("task_start") == 1 and "replan" not in names  # niente ripianificazione
    assert "fermato dal budget" in provider.calls[-1]["messages"][-1].content  # sintesi
    assert names[-1] == "done"


async def test_task_budget_caps_plan_and_review_rounds(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    settings: Settings,
) -> None:
    settings.team_run_max_tasks = 2
    team = await _workspace_team(client, project)
    never = "No.\nESITO: DA CORREGGERE — ancora sbagliato"
    provider.turns = [
        chain("Max", "Vera", "Leo", "Ada"),  # 4 compiti: ne restano 2
        text_turn("fatto"),
        text_turn(never),  # la revisione chiede un giro, ma non c'è posto per altri compiti
        text_turn("Sintesi."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    assert [t["agent"] for t in dict(events)["plan"]["tasks"]] == ["Max", "Vera"]
    assert "task_added" not in [n for n, _ in events]
    assert events[-1][0] == "done"


async def test_simulation_shows_the_plan_and_then_runs_it_as_is(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    team = await _workspace_team(client, project)
    provider.turns = [chain("Leo", "Max")]
    events = parse_sse((await client.post(
        f"/teams/{team['id']}/runs", json={"request": "Sistema il totale", "simulate": True}
    )).text)  # fmt: skip
    names = [n for n, _ in events]
    assert names[-2:] == ["simulation", "planned"] and "task_start" not in names
    preview = dict(events)["simulation"]["tasks"]
    leo, max_, vera = preview
    assert vera["agent"] == "Vera" and vera["depends_on"] == [1]  # la revisione aggiunta
    assert leo["agent"] == "Leo" and not leo["edits"] and "read_file" in leo["tools"]
    assert max_["edits"] and max_["depends_on"] == [0]
    assert max_["models"] and max_["models"][0]["remote"] is False
    assert len(provider.calls) == 1  # solo il coordinatore ha lavorato

    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert stored["status"] == "planned" and [t["status"] for t in stored["tasks"]] == [
        "pending", "pending", "pending",
    ]  # fmt: skip

    # Esegui: stesso piano, nessuna nuova pianificazione.
    provider.turns = [
        text_turn("Analisi."), text_turn("Corretto."), text_turn("Va bene.\nESITO: OK"),
        text_turn("Sintesi."),
    ]  # fmt: skip
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs/{run_id}/execute")).text)
    assert [n for n, _ in events].count("task_start") == 3 and events[-1][0] == "done"
    assert "Sintesi." in (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()["summary"]
    assert len(provider.calls) == 5  # pianificazione + 3 agenti + sintesi: il piano non si rifà
    again = await client.post(f"/teams/{team['id']}/runs/{run_id}/execute")
    assert again.status_code == 409


async def _answer_budget(prefix: str, allow: bool) -> str:
    """Risponde alla prima richiesta di budget con quella chiave, come il pulsante."""
    import asyncio

    from app.services.team.consent import _budget_requests, give_budget

    for _ in range(500):
        for run_id, key in list(_budget_requests):
            if key.startswith(prefix):
                assert give_budget(run_id, key, allow)
                return key
        await asyncio.sleep(0.01)
    raise AssertionError(f"nessuna richiesta di budget «{prefix}»")


@pytest.fixture
def answered(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("AIORCH_TEAM_BUDGET_WAIT_S", "10")
    get_settings.cache_clear()


async def test_when_the_run_budget_ends_the_user_can_continue(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    settings: Settings,
    answered: None,
) -> None:
    import asyncio

    settings.team_run_max_tokens = 1_000
    team = await _workspace_team(client, project)
    await _cloud_leo(client, team)
    provider.turns = [
        chain("Leo", "Max", "Vera"),
        heavy("Analisi lunghissima.", 600),  # Leo: 1.200 token, oltre il budget
        text_turn("Max ha finito."),
        text_turn("Vera ha finito."),
        text_turn("Sintesi completa."),
    ]
    answer = asyncio.create_task(_answer_budget("run", True))
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    assert await answer == "run"
    names = [n for n, _ in events]
    request = dict(events)["budget_request"]
    assert request["reason"] == "Budget esaurito: livello Run — token 1.200/1.000"
    assert request["new_limit"] == 2_000
    assert dict(events)["budget_extended"]["limit"] == 2_000 and "budget" not in names
    assert [d["status"] for n, d in events if n == "task_done"] == ["done", "done", "done"]
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert stored["usage"]["limits"]["tokens"] == 2_000


async def test_when_an_agent_turn_runs_out_of_budget_it_continues_in_the_same_conversation(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    answered: None,
) -> None:
    import asyncio

    from app.config import get_settings
    from tests.conftest import tool_turn

    monkeypatch.setenv("AIORCH_AGENT_MAX_EXECUTION_TOKENS", "10")  # i giri del tavolo lo leggono
    get_settings.cache_clear()
    team = await _workspace_team(client, project)
    # Il budget in token vale per i modelli che costano: Leo lavora con un modello cloud
    # (budget cloud del giorno ampio: nessuna domanda sul consenso).
    await client.patch(f"/workspaces/{team['workspace_id']}",
                       json={"privacy_policy": "cloud_allowed"})  # fmt: skip
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b"],
                                             "cloud_budget_tokens": 10_000_000,
                                             "monthly_limit_usd": 50})  # fmt: skip
    leo = next(a for a in team["agents"] if a["name"] == "Leo")
    await client.patch(f"/teams/{team['id']}/agents/{leo['id']}", json={"model": "kimi:cloud"})
    provider.turns = [
        chain("Leo"),
        tool_turn("list_dir", path="."),  # 15 token: il giro esaurisce il budget
        text_turn("Analisi finita."),  # dopo «Continua», nella stessa conversazione
        text_turn("Sintesi."),
    ]
    answer = asyncio.create_task(_answer_budget("execution:", True))
    events = parse_sse(
        (
            await client.post(
                f"/teams/{team['id']}/runs", json={"request": "Come funziona il totale?"}
            )
        ).text
    )
    await answer
    [done] = [d for n, d in events if n == "task_done"]
    assert done["status"] == "done" and done["output"] == "Analisi finita."
    resumed = provider.calls[2]["messages"]
    assert "budget di questo giro è stato allargato" in resumed[-1].content
    assert any(m.role == "tool" for m in resumed)  # il lavoro fatto prima resta


async def test_with_unlimited_cloud_the_run_token_budget_does_not_stop_the_work(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    settings: Settings,
) -> None:
    """Visto dal vivo: «token 450.406/400.000» e revisione mai partita, con il cloud senza
    limite impostato dall'utente."""
    settings.team_run_max_tokens = 1_000
    team = await _workspace_team(client, project)
    await _cloud_leo(client, team)
    await client.put(
        "/settings/auto",
        json={"ladder": ["qwen3:8b"], "cloud_unlimited": True, "monthly_limit_usd": 50},
    )
    provider.turns = [
        chain("Leo", "Max", "Vera"),
        heavy("Analisi lunghissima.", 600),  # 1.200 token, oltre il budget
        text_turn("Max ha finito."),
        text_turn("Vera ha finito."),
        text_turn("Sintesi completa."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    names = [n for n, _ in events]
    assert "budget" not in names and "budget_request" not in names
    assert names.count("task_start") == 3 and names[-1] == "done"
