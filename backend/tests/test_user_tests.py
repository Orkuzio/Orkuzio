import json
import uuid
from pathlib import Path

from app.db.models import Conversation, EditProposal, Team, TeamRun, TeamTask, Workspace
from app.sandbox import user_tests
from app.services.team.manager import TeamRunManager


def test_the_test_command_follows_the_project(tmp_path: Path) -> None:
    assert user_tests.test_commands(str(tmp_path), {}) == []
    package = tmp_path / "package.json"
    package.write_text(json.dumps({"scripts": {"build": "x"}}))
    assert user_tests.test_commands(str(tmp_path), {}) == []
    # Anche uno script di test solo proposto conta.
    proposed = {"package.json": json.dumps({"scripts": {"test": "node --test"}})}
    assert user_tests.test_commands(str(tmp_path), proposed) == [["npm", "test"]]
    package.unlink()
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert user_tests.test_commands(str(tmp_path), {}) == [["pytest"]]


async def test_no_conversations_means_no_pending_changes() -> None:
    assert await user_tests.overlay_of(None, []) == {}  # type: ignore[arg-type]
    assert await user_tests.overlay_of(None, list[uuid.UUID]()) == {}  # type: ignore[arg-type]


async def test_the_user_can_skip_or_run_the_tests_of_a_finished_run(
    client, sessionmaker, settings, tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
    settings.workspace_roots = [str(tmp_path)]
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(tmp_path)})).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    async with sessionmaker() as session:
        run = TeamRun(team_id=uuid.UUID(team["id"]), request="x", status="running")
        session.add(run)
        await session.commit()
        url = f"/teams/{team['id']}/runs/{run.id}/tests"
    assert (await client.get(url)).status_code == 409  # lavoro non concluso
    async with sessionmaker() as session:
        row = await session.get(TeamRun, run.id)
        row.status = "done"
        await session.commit()

    async def ready() -> None:
        return None

    async def fake(*_args) -> dict[str, object]:
        return {"status": "failed", "command": "npm test", "exit_code": 1, "output": "boom"}

    monkeypatch.setattr(user_tests, "unavailable", ready)
    monkeypatch.setattr(user_tests, "run_tests", fake)
    state = (await client.get(url)).json()
    assert state["commands"] == ["npm test"] and state["result"] is None
    skipped = (await client.post(url, json={"action": "skip"})).json()
    assert skipped["result"] == {"status": "skipped"}
    done = (await client.post(url, json={"action": "run"})).json()
    assert done["result"]["status"] == "failed"
    assert (await client.get(url)).json()["result"]["output"] == "boom"
    # «Fai correggere»: un nuovo lavoro dello stesso tavolo, sopra le modifiche di questo.
    started: dict[str, object] = {}

    async def start(self, team_id, request, *, state=None, **_) -> uuid.UUID:
        started.update(request=request, state=state)
        return uuid.uuid4()

    monkeypatch.setattr(TeamRunManager, "start", start)
    fixed = await client.post(url.removesuffix("/tests") + "/fix")
    assert fixed.status_code == 202 and started["state"] == {"seed_run": str(run.id)}
    assert "npm test" in str(started["request"]) and "boom" in str(started["request"])
    await client.post(url, json={"action": "skip"})
    assert (await client.post(url.removesuffix("/tests") + "/fix")).status_code == 409


async def test_a_fix_starts_from_the_changes_of_the_run_it_corrects(sessionmaker) -> None:
    async with sessionmaker() as session:
        ws = Workspace(name="w", root_path="/tmp/w")
        team = Team(name="T")
        session.add_all([ws, team])
        await session.flush()
        parent = TeamRun(team_id=team.id, request="x", status="done")
        session.add(parent)
        await session.flush()
        conv = Conversation(title="c", model="m")
        session.add(conv)
        await session.flush()
        session.add(
            TeamTask(
                run_id=parent.id,
                position=0,
                agent_name="Max",
                section_name="C",
                instruction="i",
                status="done",
                conversation_id=conv.id,
            )
        )
        session.add(
            EditProposal(
                workspace_id=ws.id,
                conversation_id=conv.id,
                kind="edit",
                path="a.js",
                diff="",
                new_content="nuovo",
            )
        )
        await session.commit()
        seeds = await user_tests.seed_conversations(session, {"seed_run": str(parent.id)})
        assert seeds == [conv.id]
        assert await user_tests.overlay_of(session, seeds) == {"a.js": "nuovo"}
        assert await user_tests.seed_conversations(session, {}) == []


def test_fixing_a_fix_keeps_the_original_request() -> None:
    first = user_tests.fix_request("Correggi lo sconto", {"command": "npm test", "exit_code": 1})
    again = user_tests.fix_request(first, {"command": "npm test", "exit_code": 1})
    assert again.count("Richiesta originale: Correggi lo sconto") == 1
    assert again.count("Correggi il lavoro precedente") == 1
