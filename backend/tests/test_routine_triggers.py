"""Routine avviate da un nuovo commit o da file cambiati."""

import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Routine
from app.services import routines
from app.services.routine_triggers import QUIET, check_once, evaluate

T0 = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def test_commit_trigger_fires_on_new_head_only() -> None:
    state, reason = evaluate("commit", {}, ("aaa", "aaa1 primo"), T0)
    assert reason is None and state == {"head": "aaa"}  # primo giro: solo lo stato
    state, reason = evaluate("commit", state, ("aaa", "aaa1 primo"), T0)
    assert reason is None
    state, reason = evaluate("commit", state, ("bbb", "bbb2 fix del totale"), T0)
    assert reason == "nuovo commit bbb2 fix del totale" and state["head"] == "bbb"
    assert evaluate("commit", state, (None, ""), T0) == (state, None)  # git non risponde


def test_changes_trigger_waits_for_quiet_and_fires_once() -> None:
    state, reason = evaluate("changes", {}, ("h0", ""), T0)
    assert reason is None  # stato iniziale: niente avvii arretrati
    state, reason = evaluate("changes", state, ("h1", ""), T0 + timedelta(minutes=1))
    assert reason is None  # appena cambiato
    state, reason = evaluate("changes", state, ("h2", ""), T0 + timedelta(minutes=5))
    assert reason is None  # cambia ancora: il conto riparte
    state, reason = evaluate("changes", state, ("h2", ""), T0 + timedelta(minutes=5) + QUIET / 2)
    assert reason is None
    state, reason = evaluate("changes", state, ("h2", ""), T0 + timedelta(minutes=5) + QUIET)
    assert reason == "file del workspace cambiati"
    _, reason = evaluate("changes", state, ("h2", ""), T0 + timedelta(hours=2))
    assert reason is None  # stesse modifiche: una volta sola


class FakeJobs:
    def __init__(self) -> None:
        self.queued: list[dict[str, Any]] = []

    async def enqueue(self, kind: str, payload: dict[str, Any], **_: Any) -> uuid.UUID:
        self.queued.append({"kind": kind, **payload})
        return uuid.uuid4()


GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}  # fmt: skip


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=GIT_ENV)


async def test_check_once_on_a_real_repository(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    settings: Settings,
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("uno\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "primo")
    ws = (await client.post("/workspaces", json={"name": "r", "root_path": str(repo)})).json()
    body = {"prompt": "Riassumi l'ultimo commit e i rischi.", "workspace_id": ws["id"]}
    on_commit = await client.post("/routines", json={**body, "name": "c", "schedule": "commit"})
    on_change = await client.post("/routines", json={**body, "name": "f", "schedule": "changes"})
    assert on_commit.json()["next_run_at"] is None  # niente orario
    no_ws = await client.post("/routines", json={"prompt": body["prompt"], "name": "x",
                                                 "schedule": "commit"})  # fmt: skip
    assert no_ws.status_code == 422

    jobs = FakeJobs()
    assert await check_once(sessionmaker, jobs, T0) == []  # primo giro: stato attuale
    (repo / "a.txt").write_text("due\n")
    _git(repo, "commit", "-qam", "fix del totale")
    (repo / "b.txt").write_text("nuovo\n")  # modifica non committata
    fired = await check_once(sessionmaker, jobs, T0 + timedelta(minutes=1))
    assert [reason for _, reason in fired] == [f"nuovo commit {_short(repo)} fix del totale"]
    fired = await check_once(sessionmaker, jobs, T0 + timedelta(minutes=1) + QUIET)
    assert [reason for _, reason in fired] == ["file del workspace cambiati"]
    assert [j["routine_id"] for j in jobs.queued] == [
        on_commit.json()["id"],
        on_change.json()["id"],
    ]
    async with sessionmaker() as session:
        routine = await session.get(Routine, uuid.UUID(on_commit.json()["id"]))
        assert routine is not None and routine.last_status == "queued"
    assert routines.next_run(routine) is None


def _short(repo: Path) -> str:
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True, check=True)  # fmt: skip
    return out.stdout.strip()
