"""Q4 — Revisione indipendente: modello diverso dall'autore quando è possibile (privacy,
capacità, budget prima), dichiarato quando no; il revisore riceve solo fatti; decidono le prove."""

import json
from pathlib import Path

import httpx
import pytest

from app.agents.auto import Rung
from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.orchestration.review_model import AGENT, choose_reviewer, family
from tests.conftest import FakeProvider, parse_sse, tool_turn

QWEN = Rung("@ollama/qwen3:8b", None, False)
VISION = Rung("@ollama/llama3.2-vision:latest", None, False)
CLAUDE = Rung("@or/claude-sonnet", None, True)


def test_reviewer_rules() -> None:
    assert family("@ollama/qwen3:8b") == "qwen" and family("@or/claude-sonnet") == "claude"
    # Diverso dall'autore, preferendo un'altra famiglia e un altro provider.
    choice = choose_reviewer([QWEN, VISION, CLAUDE], ["@ollama/qwen3:8b"])
    assert choice.reviewer_model == CLAUDE.model and not choice.same_as_author
    choice = choose_reviewer([QWEN, VISION], ["@ollama/qwen3:8b"])
    assert choice.reviewer_model == VISION.model and "famiglia" in choice.reason
    # Autore al gradino più alto (visto dal vivo: Claude rivisto da qwen3:8b, che ha inventato
    # verifiche): il più capace tra quelli diversi, non il più leggero.
    strong = choose_reviewer([QWEN, VISION, CLAUDE], ["@or/claude-sonnet"])
    assert strong.reviewer_model == VISION.model and "il più capace" in strong.reason
    # Se il revisore non ce la fa, la riserva non scende al più leggero per primo e non contiene
    # mai l'autore (visto dal vivo: Claude che rivedeva le modifiche di Claude).
    assert strong.ladder == [VISION, QWEN]
    # Un modello in errore poco fa non si sceglie, se c'è un'alternativa.
    skipping = choose_reviewer([QWEN, VISION, CLAUDE], ["@or/claude-sonnet"],
                               unavailable=lambda r: r is VISION)  # fmt: skip
    assert skipping.reviewer_model == QWEN.model and skipping.ladder[0] == QWEN
    # Nessuna alternativa ammessa: lo stesso modello, dichiarato.
    same = choose_reviewer([QWEN], ["@ollama/qwen3:8b"])
    assert same.same_as_author and same.reviewer_model == QWEN.model
    assert "stesso modello dell'autore" in same.reason
    # Impostazione «quello dell'agente»: come prima, ma l'uguaglianza resta registrata.
    agent = choose_reviewer([QWEN, VISION], ["qwen3:8b"], AGENT)
    assert agent.reviewer_model == QWEN.model and agent.same_as_author
    assert agent.as_dict()["author_models"] == ["qwen3:8b"]


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "p"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = (a, b) => a - b;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def _team(client: httpx.AsyncClient, project: Path, *, local_only: bool = False) -> dict:
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    if local_only:
        await client.patch(f"/workspaces/{ws['id']}", json={"privacy_policy": "local_only"})
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        model = "qwen3:8b" if agent["name"] == "Max" else "auto"
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": model})
    return team


PLAN = {"tasks": [
    {"agent": "Max", "instruction": "Correggi il totale", "criteria": "il totale somma a e b",
     "after": []},
    {"agent": "Vera", "instruction": "Rivedi la correzione", "after": [1]},
]}  # fmt: skip
STORY = "Ho fatto un lavoro impeccabile e tutto funziona."


async def _run(client: httpx.AsyncClient, provider: FakeProvider, team: dict) -> tuple[dict, list]:
    provider.calls.clear()
    provider.turns = [
        [TextDelta(json.dumps(PLAN)), Usage(1, 1, 1)],
        tool_turn(
            "propose_edit",
            path="src/budget.ts",
            old_text="a - b",
            new_text="a + b",
            explanation="somma",
        ),  # fmt: skip
        [
            TextDelta(
                f"{STORY}\n\n## Consegna\n- Fatto: somma invece di sottrazione\n"
                "- File: src/budget.ts\n- Verifiche: nessuna\n- Da fare: niente"
            ),
            Usage(1, 1, 1),
        ],  # fmt: skip
        [TextDelta("Il diff somma a e b.\nESITO: OK"), Usage(1, 1, 1)],
        [TextDelta("Sintesi."), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    [checked] = [d for n, d in events if n == "verification"]
    return checked, events


async def test_e2e_4_independent_review_and_declared_same_model_fallback(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """E2E-4: revisione con un modello diverso, input limitato, prove che decidono; poi ripiego
    sullo stesso modello, dichiarato."""
    team = await _team(client, project)
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest"]})
    checked, _ = await _run(client, provider, team)
    vera = next(c for c in provider.calls if "Da rivedere (solo fatti" in c["messages"][-1].content)
    assert vera["model"] == "llama3.2-vision:latest"  # diverso dall'autore (qwen3:8b)
    prompt = vera["messages"][-1].content
    assert STORY not in prompt  # Q4-a: niente racconto dell'autore
    assert "Criteri di accettazione:\nil totale somma a e b" in prompt
    assert "- Fatto: somma invece di sottrazione" in prompt  # la consegna strutturata
    assert (
        "--- src/budget.ts (modifica, pending)" in prompt
        and "+export const total = (a, b) => a + b;" in prompt
    )
    assert "Comandi eseguiti davvero: nessuno" in prompt
    review = checked["review"]
    assert review["author_models"] == ["@ollama/qwen3:8b"]
    assert review["reviewer_model"] == "@ollama/llama3.2-vision:latest" and not review["same_model"]
    assert checked["status"] == "approved"  # le prove decidono: OK senza comandi = senza prove

    # Ripiego: nella scala c'è solo il modello dell'autore → stesso modello, dichiarato.
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b"]})
    checked, _ = await _run(client, provider, team)
    assert checked["review"]["same_model"] is True
    assert "stesso modello dell'autore" in checked["review"]["reason"]
    assert "stesso modello dell'autore" in provider.calls[-1]["messages"][-1].content  # sintesi


async def test_privacy_keeps_the_reviewer_local_even_if_the_only_different_model_is_cloud(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    team = await _team(client, project, local_only=True)
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "kimi:cloud"],
                                             "cloud_budget_tokens": 10_000_000,
                                             "monthly_limit_usd": 50})  # fmt: skip
    checked, _ = await _run(client, provider, team)
    assert not any(c["model"] == "kimi:cloud" for c in provider.calls)
    assert checked["review"]["same_model"] is True  # meglio lo stesso che il cloud
    # Con «quello dell'agente» il comportamento è quello di prima.
    await client.patch(f"/teams/{team['id']}", json={"review_model": "agent"})
    checked, _ = await _run(client, provider, team)
    assert checked["review"]["reason"] == "modello dell'agente che rivede"


async def test_without_a_different_reviewer_the_review_is_not_done_by_the_author(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Visto dal vivo: il revisore scelto non parte e rivedeva lo stesso modello dell'autore,
    con messaggi doppi e token sprecati. Ora la revisione non si fa e l'esito lo dice."""
    team = await _team(client, project)
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest"]})
    provider.fail_models["llama3.2-vision:latest"] = "unknown model architecture: 'mllama'"
    provider.calls.clear()
    provider.turns = [
        [TextDelta(json.dumps(PLAN)), Usage(1, 1, 1)],
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b",
                  explanation="somma"),
        [TextDelta(f"{STORY}\n\n## Consegna\n- Fatto: somma\n- File: src/budget.ts\n"
                   "- Verifiche: nessuna\n- Da fare: niente"), Usage(1, 1, 1)],
        [TextDelta("Sintesi."), Usage(1, 1, 1)],
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    statuses = [d["status"] for n, d in events if n == "task_done"]
    assert statuses == ["done", "error"]  # Max fatto, revisione non fatta
    reviews = [c["model"] for c in provider.calls
               if "Stai rivedendo il lavoro dei colleghi" in c["messages"][-1].content]  # fmt: skip
    assert reviews == ["llama3.2-vision:latest"]  # l'autore (qwen3:8b) non rivede sé stesso
