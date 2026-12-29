"""Server MCP per VS Code: delega al tavolo con il contesto dell'editor, stato del lavoro,
modifiche proposte da applicare o rifiutare (stesse regole del pannello Modifiche, stessa
privacy degli altri strumenti MCP)."""

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import TeamRun, TeamTask, Workspace
from app.orchestration.editor import Diagnostic, Selection, editor_request
from app.services.team.manager import TeamRunManager
from app.services.team.planning import mentioned_files
from app.workspace.sandbox import WorkspacePathError
from tests.conftest import FakeProvider
from tests.test_team import plan


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "energy"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = (a, b) => a - b;\n")
    (tmp_path / "segreto").mkdir()
    (tmp_path / "altro").mkdir()
    settings.workspace_roots = [str(tmp_path)]
    return root


def test_editor_context_names_file_and_lines(project: Path) -> None:
    text = editor_request(
        "Correggi il totale",
        str(project),
        file=str(project / "src" / "budget.ts"),  # assoluto, come lo manda l'editor
        selection=Selection(start_line=1, end_line=1, text="export const total = (a, b) => a - b;"),
        diagnostics=[
            Diagnostic(line=1, message="Parameter 'a'\n implicitly has an 'any' type.",
                       source="tsc"),
            Diagnostic(message="Avviso generico", severity="warning"),
        ],
    )  # fmt: skip
    assert text.startswith("Correggi il totale\n\nContesto dall'editor (VS Code):")
    assert "- File aperto: src/budget.ts:1" in text
    assert "```\nexport const total = (a, b) => a - b;\n```" in text
    assert "src/budget.ts:1 errore [tsc]: Parameter 'a' implicitly has an 'any' type." in text
    assert "src/budget.ts avviso: Avviso generico" in text
    # La richiesta nomina file e righe: il piano prende il percorso rapido.
    assert mentioned_files(text, project) == ["src/budget.ts"]

    only_errors = editor_request("", str(project), file="src/budget.ts",
                                 diagnostics=[Diagnostic(line=1, message="x")])  # fmt: skip
    assert only_errors.startswith("Correggi le diagnostiche segnalate dall'editor.")
    assert editor_request("Solo testo", str(project)) == "Solo testo"
    with pytest.raises(WorkspacePathError):
        editor_request("x", str(project), file=str(project.parent / "segreto" / "a.py"))


async def _call(name: str, arguments: dict[str, Any]) -> Any:  # noqa: ANN401
    from mcp.types import CallToolResult

    from app import mcp_server

    result = await mcp_server.mcp.call_tool(name, arguments)
    assert isinstance(result, CallToolResult)
    content = result.structured_content
    if content is None:
        return result
    return content["result"] if list(content) == ["result"] else content


@pytest.fixture
def manager(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> TeamRunManager:
    from app import mcp_server

    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    team_runs = TeamRunManager(registry, sessionmaker)
    monkeypatch.setattr(mcp_server, "get_sessionmaker", lambda: sessionmaker)
    monkeypatch.setattr(mcp_server, "get_manager", lambda: team_runs)
    return team_runs


async def _finish(manager: TeamRunManager, run_id: str) -> list[str]:
    return [e.event or "" async for e in manager.subscribe(uuid.UUID(run_id))]


async def test_vscode_delegates_follows_and_decides_the_edits(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    manager: TeamRunManager,
) -> None:
    from app.services.proposals import propose_edit

    shared = (await client.post("/workspaces", json={
        "name": "Energy", "root_path": str(project), "privacy_policy": "cloud_allowed",
    })).json()  # fmt: skip
    provider.turns = [plan(("Leo", "Correggi il totale in src/budget.ts"))]
    # Il workspace si riconosce anche dalla cartella aperta nell'editor; senza tavolo se ne crea
    # uno con gli agenti predefiniti.
    started = await _call("delegate_to_team", {
        "request": "Il totale deve sommare", "workspace": str(project),
        "file": "src/budget.ts", "selection": {"start_line": 1, "end_line": 1},
        "diagnostics": [{"line": 1, "message": "Expected a + b", "source": "eslint"}],
    })  # fmt: skip
    run_id = started["run_id"]
    assert started["created_team"] is True and started["workspace"] == "Energy"
    assert started["links"]["table"].endswith(f"/team?team={started['team_id']}&run={run_id}")
    assert started["links"]["trace"].endswith(f"/trace?r={uuid.UUID(run_id).hex[:16]}")
    assert (await _finish(manager, run_id))[-1] == "done"

    async with sessionmaker() as session:
        run = await session.get(TeamRun, uuid.UUID(run_id))
        task = await session.scalar(select(TeamTask).where(TeamTask.run_id == run.id))  # type: ignore[union-attr]
        workspace = await session.get(Workspace, uuid.UUID(shared["id"]))
        assert run is not None and task is not None and workspace is not None
        assert "- File aperto: src/budget.ts:1" in run.request
        assert "src/budget.ts:1 errore [eslint]: Expected a + b" in run.request
        # Esito della verifica (l'evento «verification» del runner lo salva nello stato).
        run.state = {**(run.state or {}), "verification": {
            "status": "verified", "label": "verificato: le prove passano",
            "evidence": ["npm test: ok"],
        }}  # fmt: skip
        first = await propose_edit(session, workspace, task.conversation_id, "src/budget.ts",
                                   "a - b", "a + b", "Somma invece di sottrarre")  # fmt: skip
        second = await propose_edit(session, workspace, task.conversation_id, "src/budget.ts",
                                    "a - b", "b + a", "Alternativa")  # fmt: skip
        await session.commit()
        first_id, second_id = str(first.id), str(second.id)

    status = await _call("run_status", {"run_id": run_id})
    assert status["status"] == "done" and status["summary"] and status["phase"] is None
    assert status["verification"]["status"] == "verified"
    assert status["verification"]["evidence"] == ["npm test: ok"]
    assert status["proposals"] == {"pending": 2}
    assert status["needs_you"] == ["2 modifiche da approvare (list_proposals)"]
    assert status["tasks"][0]["agent"] == "Leo"

    proposals = await _call("list_proposals", {"run_id": run_id})
    assert [p["id"] for p in proposals] == [first_id, second_id]
    assert "-export const total = (a, b) => a - b;" in proposals[0]["diff"]
    assert "+export const total = (a, b) => a + b;" in proposals[0]["diff"]
    assert "diff" not in (await _call("list_proposals", {"run_id": run_id, "with_diff": False}))[0]

    applied = await _call("apply_proposal", {"proposal_id": first_id})
    assert applied["status"] == "applied" and applied["also_applied"] == []
    assert "a + b" in (project / "src" / "budget.ts").read_text()
    # Stesse regole del pannello: l'altra partiva dal file di prima e non si applica più.
    with pytest.raises(ToolError, match="cambiato dopo la proposta"):
        await _call("apply_proposal", {"proposal_id": second_id})
    rejected = await _call("reject_proposal", {"proposal_id": second_id})
    assert rejected["status"] == "rejected"
    with pytest.raises(ToolError, match="già rejected"):
        await _call("reject_proposal", {"proposal_id": second_id})
    assert await _call("list_proposals", {"run_id": run_id}) == []
    every = await _call("list_proposals", {"run_id": run_id, "status": ""})
    assert [p["status"] for p in every] == ["applied", "rejected"]


async def test_local_only_workspaces_stay_out_of_the_table_tools(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    manager: TeamRunManager,
) -> None:
    from app.security import policy

    shared = (await client.post("/workspaces", json={
        "name": "Energy", "root_path": str(project), "privacy_policy": "cloud_allowed",
    })).json()  # fmt: skip
    secret = (await client.post("/workspaces", json={
        "name": "Segreto", "root_path": str(project.parent / "segreto"),
    })).json()  # fmt: skip
    secret_team = (await client.post("/teams", json={
        "name": "Privato", "workspace_id": secret["id"],
    })).json()  # fmt: skip
    shared_team = (await client.post("/teams", json={
        "name": "Squadra", "workspace_id": shared["id"],
    })).json()  # fmt: skip
    other = (await client.post("/workspaces", json={
        "name": "Altro", "root_path": str(project.parent / "altro"),
        "privacy_policy": "cloud_allowed",
    })).json()  # fmt: skip
    other_team = (await client.post("/teams", json={
        "name": "Altrove", "workspace_id": other["id"],
    })).json()  # fmt: skip

    with pytest.raises(ToolError, match="solo locale"):
        await _call("delegate_to_team", {"request": "Fai qualcosa", "workspace": "Segreto"})
    with pytest.raises(ToolError, match="workspace condiviso"):
        await _call("delegate_to_team", {"request": "Fai qualcosa", "team_id": secret_team["id"]})
    with pytest.raises(ToolError, match="un altro workspace"):
        await _call("delegate_to_team", {
            "request": "Fai qualcosa", "workspace": "Energy", "team_id": other_team["id"],
        })  # fmt: skip
    with pytest.raises(ToolError, match="fuori dal workspace"):
        await _call("delegate_to_team", {
            "request": "Guarda", "workspace": "Energy",
            "file": str(project.parent / "segreto" / "x.py"),
        })  # fmt: skip

    # Un lavoro del tavolo privato non si legge via MCP, nemmeno conoscendone l'id.
    private_run = await manager.start(uuid.UUID(secret_team["id"]), "segreto")
    assert private_run is not None
    await _finish(manager, str(private_run))
    with pytest.raises(ToolError, match="workspace condiviso"):
        await _call("run_status", {"run_id": str(private_run)})
    with pytest.raises(ToolError, match="workspace condiviso"):
        await _call("list_proposals", {"run_id": str(private_run)})
    with pytest.raises(ToolError, match="non valido"):
        await _call("run_status", {"run_id": "nope"})

    async with sessionmaker() as session:
        await policy.set_stop(session, True)  # arresto di emergenza: niente lavori nuovi
    with pytest.raises(ToolError, match="Arresto di emergenza"):
        await _call("delegate_to_team", {"request": "x y z", "team_id": shared_team["id"]})
