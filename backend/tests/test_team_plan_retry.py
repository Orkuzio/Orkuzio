"""Piano del coordinatore che non riesce: limite di lunghezza e un secondo tentativo."""

import httpx
import pytest

from app.agents.auto import Rung
from app.llm.base import ChatMessage, ProviderError, TextDelta, ThinkingDelta
from app.services.team.planning import PLAN_MAX_CHARS, collect_text, second_coordinator, write_plan
from tests.conftest import FakeProvider, parse_sse
from tests.test_team import plan, text_turn

QWEN = Rung("qwen3:8b", None, False)
LLAMA = Rung("llama3:latest", None, False)
CLOUD = Rung("kimi:cloud", None, True)
ASK = [ChatMessage("user", "piano")]
LOOP = "ancora " * 100


def endless(chunks: int = 1_000) -> list:
    return [TextDelta(LOOP) for _ in range(chunks)]


async def test_collect_text_stops_a_model_going_in_circles() -> None:
    provider = FakeProvider()
    provider.turns = [endless(), [ThinkingDelta(LOOP) for _ in range(100)], text_turn("breve")]
    for _ in range(2):  # anche quando gira a vuoto nel ragionamento
        with pytest.raises(ProviderError, match="troppo lunga"):
            await collect_text(provider, "m", ASK, None, max_chars=1_000)
    assert await collect_text(provider, "m", ASK, None, max_chars=1_000) == "breve"


def test_second_coordinator_is_another_local_model() -> None:
    assert second_coordinator([QWEN, LLAMA, CLOUD], LLAMA, None) == QWEN
    assert second_coordinator([QWEN, CLOUD], QWEN, None) == QWEN  # mai il cloud senza consenso


async def test_write_plan_retries_once_and_only_caps_local_models() -> None:
    provider = FakeProvider()
    provider.turns = [endless(), text_turn("{}")]
    text, rung, note = await write_plan(provider, ASK, LLAMA, lambda: QWEN)
    assert (text, rung) == ("{}", QWEN)
    assert "llama3:latest non riuscito" in note and "da qwen3:8b" in note
    provider.turns = [endless(), endless(), text_turn("mai chiesto")]
    with pytest.raises(ProviderError):
        await write_plan(provider, ASK, LLAMA, lambda: QWEN)
    assert len(provider.turns) == 1
    provider.turns = [endless(30)]
    text, _, note = await write_plan(provider, ASK, CLOUD, lambda: CLOUD)
    assert len(text) > PLAN_MAX_CHARS and note == ""


async def _team(client: httpx.AsyncClient) -> dict:
    ladder = ["qwen3:8b", "llama3:latest"]
    await client.put(
        "/settings/auto",
        json={"ladder": ladder, "cloud_budget_tokens": 10_000, "monthly_limit_usd": 50},
    )
    return (await client.post("/teams", json={"name": "Squadra"})).json()


async def test_run_survives_a_blocked_plan(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = await _team(client)
    provider.turns = [endless(), plan(("Leo", "Ragiona")), text_turn("Fatto."), text_turn("Fine.")]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    assert events[-1][0] == "done" and "error" not in [n for n, _ in events]
    first, second = (c["model"] for c in provider.calls[:2])
    assert first != second
    planned = dict(events)["plan"]
    assert planned["coordinator"].endswith(second)
    assert "non riuscito" in planned["notes"]


async def test_failed_replanning_keeps_the_work_done(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = await _team(client)
    ada = next(a for a in team["agents"] if a["name"] == "Ada")
    await client.patch(f"/teams/{team['id']}/agents/{ada['id']}", json={"model": "kimi:cloud"})
    provider.fail_models = {"kimi:cloud": "401 Unauthorized"}
    provider.turns = [
        plan(("Ada", "Disegna"), ("Leo", "Ragiona")),
        text_turn("Ragionamento fatto."),
        endless(),
        endless(),
        text_turn("Sintesi."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    names = [n for n, _ in events]
    assert names[-1] == "done" and "error" not in names and "replan" not in names


def test_the_readme_is_only_read_unless_the_request_is_about_it() -> None:
    from types import SimpleNamespace
    from typing import Any

    from app.services.team import planning

    team: Any = SimpleNamespace(name="T", sections=[], agents=[])

    def asked(request: str, readme: str = "Regole") -> str:
        return planning.planning_messages(team, request, None, readme=readme)[-1].content

    assert "nessun compito per aggiornarlo" in asked("Il report è vuoto")
    assert "nessun compito" not in asked("Il report è vuoto: correggi e aggiorna il README")
    assert "Regole" in asked("Aggiorna il README")
    assert asked("Il report è vuoto", readme="") == "Il report è vuoto"
    # Per una funzione nuova le regole non servono: farebbero solo dividere di più il lavoro.
    assert asked("Aggiungi il report") == "Aggiungi il report"
    assert "Regole" in asked("Se aggiungo un prodotto compare due volte")
