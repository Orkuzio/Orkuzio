"""Q1 — Capacità e strumenti: un solo resolver, la stessa regola per chat, tavolo e routine.

La matrice qui sotto è anche la documentazione delle capacità: modalità × profilo × workspace ×
ricerca web → capacità effettive. Gli strumenti si ricavano solo dalle capacità.
"""

import ast
from pathlib import Path

import httpx
import pytest

from app.runtime import capabilities
from app.runtime.capabilities import CAPABILITY_TOOLS, resolve, tools_for
from tests.conftest import FakeProvider, parse_sse

ALL = {"read", "edit", "commands", "web", "tasks", "memory", "mcp"}
ON_WORKSPACE = {"read", "edit", "commands", "tasks", "memory"}

# Capacità con workspace e ricerca web accesa: il profilo decide, il contesto toglie.
EXPECTED = {
    ("chat", None): ALL,
    ("agent", "general"): {"read", "tasks", "memory", "mcp"},
    ("agent", "coding"): {"read", "edit", "commands", "tasks", "memory"},
    ("agent", "debug"): {"read", "commands", "tasks", "memory"},
    ("agent", "research"): {"read", "web", "tasks", "memory", "mcp"},
    ("agent", "devops"): {"read", "commands", "tasks", "memory", "mcp"},
    # Uno specialista vale come il suo profilo di base: competenze, non privilegi.
    ("agent", "angular"): {"read", "edit", "commands", "tasks", "memory"},
}


@pytest.fixture(autouse=True)
async def specialists(sessionmaker) -> None:  # noqa: ANN001
    from app.agents.specialists import load_registry, seed_specialists

    async with sessionmaker() as session:
        await seed_specialists(session)
        await load_registry(session)


@pytest.mark.parametrize("workspace", [True, False])
@pytest.mark.parametrize("web", [True, False])
@pytest.mark.parametrize(("mode", "profile"), list(EXPECTED))
def test_capability_matrix(mode: str, profile: str | None, workspace: bool, web: bool) -> None:
    expected = set(EXPECTED[(mode, profile)])
    if not workspace:
        expected -= ON_WORKSPACE
    if not web:
        expected.discard("web")
    got = resolve(mode=mode, profile=profile, workspace=workspace, web_enabled=web)  # type: ignore[arg-type]
    assert set(got.granted) == expected
    assert set(got.reasons) == ALL  # ogni sì e ogni no ha il suo motivo
    names = {t.name for t in tools_for(got)}
    assert names == {n for c in expected for n in CAPABILITY_TOOLS[c]}  # solo dalle capacità


def test_chat_specialist_never_changes_capabilities_and_can_edit_grants_only_edit() -> None:
    # In chat il profilo non conta (Q1-a): lo specialista aggiunge conoscenza, non toglie.
    for profile in ("general", "debug", "research", "angular"):
        assert resolve(mode="chat", profile=profile, workspace=True, web_enabled=True).granted == (
            resolve(mode="chat", workspace=True, web_enabled=True).granted
        )
    general = resolve(mode="agent", profile="general", can_edit=True, workspace=True,
                      web_enabled=False)  # fmt: skip
    assert "edit" in general and "commands" not in general
    assert general.reasons["edit"] == "sì: permesso «può proporre modifiche»"
    assert resolve(mode="chat", workspace=True, web_enabled=True, image=True).granted == frozenset()
    research = resolve(mode="agent", profile="research", workspace=False, web_enabled=False)
    assert research.reasons["web"] == "no: ricerca web spenta nelle impostazioni"
    assert research.reasons["read"] == "no: serve un workspace"
    assert resolve(mode="agent", profile="coding", workspace=True, web_enabled=True).reasons[
        "mcp"] == "no: non nel profilo Coding"  # fmt: skip


def test_no_other_module_builds_tool_lists() -> None:
    """Nessun percorso alternativo: solo il resolver compone gli strumenti offerti."""
    tool_lists = {"WORKSPACE_TOOLS", "RUN_COMMAND", "WEB_TOOLS", "TASK_TOOLS", "registry",
                  "_all_tools"}  # fmt: skip
    allowed = {
        "app/runtime/capabilities.py",  # il resolver
        "app/services/chat/prompts.py",  # solo i nomi, per mostrare gli strumenti nella UI
    }
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in (root / "app").rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("app/tools/") or rel in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("app.tools")
            ):
                used = {a.name for a in node.names} & tool_lists
                if used:
                    offenders.append(f"{rel}: {sorted(used)}")
    assert offenders == []


async def _chat(client: httpx.AsyncClient, **body: object) -> tuple[list, dict]:
    events = parse_sse((await client.post("/chat", json={"model": "qwen3:8b", **body})).text)
    return events, dict(events)


async def test_e2e_1_research_chat_without_workspace_gets_web_search(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    """E2E-1: chat con lo specialista Research, senza workspace, ricerca web accesa."""
    off_events, _ = await _chat(client, content="Novità di Expo?", specialist="research")
    assert provider.calls[0]["tools"] in (None, [])  # web spento: niente strumenti
    assert off_events[-1][0] == "done"

    await client.put("/settings/web", json={"provider": "brave", "api_key": "BSA-test"})
    provider.calls.clear()
    events, data = await _chat(client, content="Novità di Expo SDK 56?", specialist="research")
    offered = {t["function"]["name"] for t in provider.calls[0]["tools"] or []}
    assert offered == {"web_search", "fetch_url"}  # niente strumenti del workspace
    system = provider.calls[0]["messages"][0].content
    assert "web_search" in system and "Lavori come Research" in system
    assert data["meta"]["specialist"].startswith("research@")
    assert events[-1][0] == "done"


async def test_policy_boundary_is_exactly_the_offered_tools(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    tmp_path: Path,
    settings,  # noqa: ANN001
) -> None:
    """Il confine della policy è l'insieme offerto: ciò che il resolver non dà è bloccato, anche
    se il modello prova a chiamarlo."""
    from tests.conftest import tool_turn

    settings.workspace_roots = [str(tmp_path)]
    (tmp_path / "p").mkdir()
    body = {"name": "p", "root_path": str(tmp_path / "p")}
    ws = (await client.post("/workspaces", json=body)).json()
    granted = capabilities.resolve(mode="chat", workspace=True, web_enabled=False)
    provider.turns = [tool_turn("web_search", query="x")]
    _, data = await _chat(client, workspace_id=ws["id"], content="cerca sul web")
    offered = {t["function"]["name"] for t in provider.calls[0]["tools"] or []}
    assert offered == {t.name for t in tools_for(granted, git=False)}  # la cartella non è un repo
    assert "web_search" not in offered
    assert data["tool_result"]["display"]["status"] == "blocked"  # web spento: fuori confine


def test_tool_descriptions_and_system_prompt_have_no_project_like_examples() -> None:
    """Visto dal vivo: «chi ha introdotto il rate_id» nella descrizione di search_history è finito
    nell'analisi di un plugin WordPress che non ha niente del genere."""
    from app.services.chat import prompts
    from app.tools.workspace_tools import registry

    texts = [t.description for t in registry().values()]
    texts += [str(getattr(prompts, name)) for name in dir(prompts) if name.isupper()]
    source = (Path(prompts.__file__)).read_text()
    for leak in ("rate_id", "IVA", "minuti", "'minutes'", "denaro"):
        assert not any(leak in t for t in texts), leak
        assert leak not in source, leak


def test_git_tools_are_left_out_when_the_project_is_not_a_repository() -> None:
    granted = resolve(
        mode="agent", profile="general", can_edit=True, workspace=True, web_enabled=False
    )
    assert {"git_log", "git_show"} <= {t.name for t in tools_for(granted)}
    assert not {"git_log", "git_show"} & {t.name for t in tools_for(granted, git=False)}
