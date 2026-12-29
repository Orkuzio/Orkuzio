"""Consiglio sui modelli del tavolo: dai fatti di un lavoro scadente, cambi motivati da numeri."""

import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.orchestration.advice import ModelUse, RunFacts, TaskFacts, advise, warning_signs
from tests.conftest import FakeProvider, parse_sse, tool_turn
from tests.test_team import text_turn

QWEN, MISTRAL, GEMMA = "@ollama/qwen3:8b", "@ollama/mistral-small:24b", "@ollama/gemma3:12b"
KIMI = "@ollama/kimi-code:cloud"
TOOLS = {"remote": False, "capabilities": ["completion", "tools"]}
AVAILABLE = {QWEN: TOOLS, MISTRAL: TOOLS, GEMMA: TOOLS,
             KIMI: {"remote": True, "capabilities": ["completion", "tools"]}}  # fmt: skip


def max_task(*uses: ModelUse, proposals: int = 0, claims: bool = True) -> TaskFacts:
    return TaskFacts(agent_id="max", agent="Max", agent_model="auto", auto_start=None,
                     edits=True, status="done", models=list(uses), proposals=proposals,
                     claims_files=claims, nudged=False, tokens=60_000)  # fmt: skip


def facts(*tasks: TaskFacts, **kw: object) -> RunFacts:
    values: dict = dict(tasks=list(tasks), ladder=[QWEN, MISTRAL], available=AVAILABLE,
                        review_setting="auto-diverso", cloud_allowed=True, consent=None,
                        cloud_budget=0, verification="rejected")  # fmt: skip
    values.update(kw)
    return RunFacts(**values)


def test_a_good_run_gets_no_advice() -> None:
    ok = max_task(ModelUse(QWEN, 3, 0, 1, 0), proposals=1)
    assert warning_signs(facts(ok, verification="verified")) == []
    assert advise(facts(ok, verification="verified")) == []


def test_an_editor_who_had_to_climb_starts_where_it_arrived() -> None:
    """Il caso visto dal vivo: qwen3:8b sbaglia le modifiche, Auto sale a mistral-small."""
    run = facts(
        max_task(ModelUse(QWEN, 9, 8, 9, 8), ModelUse(MISTRAL, 2, 0, 1, 0), proposals=1),
        history={QWEN: (20, 15)},
    )
    assert "Max: 8/10 modifiche fallite" in warning_signs(run)
    [advice] = [a for a in advise(run) if a.kind == "agent_start"]
    assert advice.change == {"agent_id": "max", "auto_start": MISTRAL}
    assert advice.title == "Max: in Auto parti da mistral-small:24b"
    assert "qwen3:8b: 8/9 modifiche fallite in questo lavoro" in advice.reasons
    assert "storico: qwen3:8b ha 15/20 modifiche fallite al tavolo" in advice.reasons


def test_models_that_cannot_run_leave_the_ladder() -> None:
    gone = "@ollama/llama3.2-vision:latest"
    vera = TaskFacts(agent_id="vera", agent="Vera", agent_model="auto", auto_start=None,
                     edits=False, status="done", models=[ModelUse(QWEN)], proposals=0,
                     claims_files=False, nudged=False,
                     review={"chosen_model": gone, "reviewer_model": QWEN, "same_model": True,
                             "author_models": [QWEN], "reason": "x"})  # fmt: skip
    run = facts(max_task(ModelUse(QWEN, 1, 0, 1, 0), proposals=1), vera,
                ladder=[QWEN, gone, GEMMA], available={**AVAILABLE, gone: TOOLS})  # fmt: skip
    kinds = {a.kind: a for a in advise(run)}
    assert kinds["ladder_remove"].change == {"model": gone}
    assert "non è partito" in kinds["ladder_remove"].reasons[0]
    assert "review_model" not in kinds  # gemma3 è già nella scala: «auto-diverso» basta


def test_when_the_top_local_model_is_not_enough_a_cloud_rung_is_proposed() -> None:
    stuck = max_task(ModelUse(QWEN, 3, 3, 3, 3), ModelUse(MISTRAL, 2, 2, 2, 2))
    [cloud] = [a for a in advise(facts(stuck)) if a.kind == "ladder_add"]
    assert cloud.change == {"model": KIMI, "position": 2}
    assert "mistral-small:24b, il locale più capace" in cloud.reasons[0]
    # Con il cloud già nella scala ma non permesso: il budget del giorno, mai acceso da solo.
    [budget] = [a for a in advise(facts(stuck, ladder=[QWEN, MISTRAL, KIMI]))
                if a.kind == "cloud_budget"]  # fmt: skip
    assert budget.change == {"cloud_budget_tokens": 100_000}
    # Workspace solo locale: niente consigli sul cloud.
    assert not [a for a in advise(facts(stuck, cloud_allowed=False)) if "cloud" in a.id]


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "p"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = (a, b) => a - b;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def test_the_advice_reaches_the_run_and_applies_with_one_command(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    max_id = next(a["id"] for a in team["agents"] if a["name"] == "Max")
    for agent in team["agents"]:
        model = "auto" if agent["name"] == "Max" else "qwen3:8b"
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": model})
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest"]})
    plan = {"tasks": [{"agent": "Max", "instruction": "Correggi il totale", "after": []}]}
    bad = [tool_turn("propose_edit", path="src/budget.ts", old_text=f"no {n}", new_text="x")
           for n in range(3)]  # fmt: skip
    good = tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b")
    provider.turns = [
        text_turn(json.dumps(plan)),
        *bad, good,
        text_turn("Corretto."),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    [advice] = [d for n, d in events if n == "advice"]
    item = next(i for i in advice["items"] if i["kind"] == "agent_start")
    assert item["change"]["auto_start"] == "@ollama/llama3.2-vision:latest"
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert stored["advice"]["items"][0]["applied"] is False

    applied = await client.post(f"/teams/{team['id']}/runs/{run_id}/advice/{item['id']}/apply")
    assert applied.status_code == 200, applied.text
    assert next(i for i in applied.json()["items"] if i["id"] == item["id"])["applied"]
    agent = next(a for a in (await client.get(f"/teams/{team['id']}")).json()["agents"]
                 if a["id"] == max_id)  # fmt: skip
    assert agent["model"] == "auto" and agent["auto_start"] == "@ollama/llama3.2-vision:latest"

    # Il lavoro dopo: Max parte da lì, senza ripassare dal gradino che sbagliava.
    provider.calls.clear()
    provider.turns = [
        text_turn(json.dumps(plan)),
        good,
        text_turn("Corretto."),
        text_turn("Riepilogo."),
    ]
    await client.post(f"/teams/{team['id']}/runs", json={"request": "Ancora"})
    assert provider.calls[1]["model"] == "llama3.2-vision:latest"
    missing = await client.post(f"/teams/{team['id']}/runs/{run_id}/advice/nessuno/apply")
    assert missing.status_code == 409


def test_a_model_that_fails_for_its_account_says_how_to_fix_it() -> None:
    claude = "@claude-code/claude-opus-5-5"
    failure = ("errore del modello: Claude Code: Credit balance is too low — esegui «claude auth "
               "login»")  # fmt: skip
    vera = TaskFacts(agent_id="vera", agent="Vera", agent_model="auto", auto_start=None,
                     edits=False, status="done", models=[ModelUse(QWEN)], proposals=0,
                     claims_files=False, nudged=False,
                     review={"chosen_model": claude, "reviewer_model": QWEN,
                             "same_model": False, "author_models": [MISTRAL], "reason": "x",
                             "failure": failure})  # fmt: skip
    cli = {"remote": True, "capabilities": ["agent"]}
    run = facts(vera, ladder=[QWEN, MISTRAL, claude], available={**AVAILABLE, claude: cli})
    [item] = [a for a in advise(run) if a.kind == "ladder_remove"]
    assert item.title == "claude-opus-5-5 non può partire: sistema l'accesso o toglilo dalla scala"
    assert "claude auth login" in item.reasons[0] and "sistema l'accesso" in item.reasons[1]


def test_the_start_is_local_and_a_model_that_worked_is_not_removed() -> None:
    """Visto dal vivo: «togli claude-opus» e «Max parti da claude-opus» nello stesso consiglio."""
    claude = "@claude-code/claude-opus-5-5"
    cli = {"remote": True, "capabilities": ["agent"]}
    run = facts(
        max_task(ModelUse(QWEN, 3, 3, 3, 3), ModelUse(MISTRAL, 2, 1, 2, 1), ModelUse(claude),
                 proposals=1),
        TaskFacts(agent_id="vera", agent="Vera", agent_model="auto", auto_start=None,
                  edits=False, status="done", models=[ModelUse(QWEN)], proposals=0,
                  claims_files=False, nudged=False,
                  review={"chosen_model": claude, "reviewer_model": QWEN, "same_model": False,
                          "author_models": [MISTRAL], "reason": "x", "failure": "boh"}),
        ladder=[QWEN, MISTRAL, claude], available={**AVAILABLE, claude: cli},
    )  # fmt: skip
    kinds = {a.kind: a for a in advise(run)}
    assert "ladder_remove" not in kinds  # Claude ha lavorato per Max
    assert kinds["agent_start"].change["auto_start"] == MISTRAL  # il più alto dei locali


def test_an_author_rejected_in_every_round_on_the_same_model_starts_higher() -> None:
    rounds = [max_task(ModelUse(QWEN, 3, 1, 2, 1), proposals=1) for _ in range(3)]
    [item] = [a for a in advise(facts(*rounds)) if a.kind == "agent_start"]
    assert item.change["auto_start"] == MISTRAL
    assert "bocciato tutti i 3 giri di Max, sempre con qwen3:8b" in item.reasons[0]
    # Un solo giro, o un lavoro approvato: niente consiglio.
    assert not [a for a in advise(facts(rounds[0])) if a.kind == "agent_start"]
    assert not advise(facts(*rounds, verification="verified"))


async def test_the_cloud_budget_advice_needs_a_monthly_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from typing import Any, cast
    from unittest.mock import AsyncMock

    from app.agents.auto import AutoOptions
    from app.services.team import advice

    saved = AsyncMock()
    monkeypatch.setattr(advice, "save_options", saved)
    item = {
        "id": "cloud_budget",
        "kind": "cloud_budget",
        "change": {"cloud_budget_tokens": 100_000},
    }
    run = cast(Any, SimpleNamespace(state={"advice": {"items": [item]}}))
    monkeypatch.setattr(advice, "load_options", AsyncMock(return_value=AutoOptions()))
    with pytest.raises(advice.AdviceError, match="tetto di spesa"):
        await advice.apply(AsyncMock(), run, "cloud_budget")
    saved.assert_not_awaited()
    capped = AutoOptions(monthly_limit_usd=5)
    monkeypatch.setattr(advice, "load_options", AsyncMock(return_value=capped))
    assert (await advice.apply(AsyncMock(), run, "cloud_budget"))["items"][0]["applied"]
    saved.assert_awaited_once()
