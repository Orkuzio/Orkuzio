import json
import subprocess
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.workspace import forge, git
from tests.conftest import FakeProvider, parse_sse, tool_turn


def sh(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "progetto"
    root.mkdir()
    sh(root, "init", "-q", "-b", "main")
    sh(root, "config", "user.name", "Test")
    sh(root, "config", "user.email", "test@example.com")
    (root / "budget.ts").write_text("export const total = (a: number, b: number) => a - b;\n")
    sh(root, "add", ".")
    sh(root, "commit", "-q", "-m", "Primo calcolo del budget")
    (root / "rate.ts").write_text("export const rate = 3;\n")
    sh(root, "add", ".")
    sh(
        root,
        "commit",
        "-q",
        "-m",
        "Tasso di conversione in minuti",
        "-m",
        "Serve per il salvadanaio",
    )
    # Origin «sembra» GitHub, ma il push va in un repository locale.
    bare = tmp_path / "remoto.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    sh(root, "remote", "add", "origin", "https://github.com/me/progetto.git")
    sh(root, "remote", "set-url", "--push", "origin", str(bare))
    settings.workspace_roots = [str(tmp_path)]
    return root


def test_git_helpers(repo: Path) -> None:
    commits = git.log(repo, 10)
    assert [c.subject for c in commits] == [
        "Tasso di conversione in minuti",
        "Primo calcolo del budget",
    ]
    assert commits[0].files == ("rate.ts",) and commits[0].body == "Serve per il salvadanaio"
    assert [c.subject for c in git.log(repo, 10, since=commits[1].hash)] == [commits[0].subject]
    assert "a - b" in git.show(repo, commits[1].hash)
    assert git.current_branch(repo) == "main" and git.is_repo(repo)
    with pytest.raises(git.GitError):
        git.show(repo, "--output=/tmp/x")


def test_parse_remote() -> None:
    assert forge.parse_remote("git@github.com:me/app.git") == forge.Remote(
        "github", "github.com", "me/app"
    )
    assert forge.parse_remote("https://gitlab.com/gruppo/sotto/app.git") == forge.Remote(
        "gitlab", "gitlab.com", "gruppo/sotto/app"
    )
    assert forge.parse_remote("https://example.com/me/app.git") is None
    assert forge.Remote("gitlab", "git.ditta.it", "a/b").api_base() == "https://git.ditta.it/api/v4"


async def _workspace(client: httpx.AsyncClient, root: Path) -> str:
    response = await client.post("/workspaces", json={"name": root.name, "root_path": str(root)})
    return response.json()["id"]


async def test_history_is_indexed_and_searchable(
    client: httpx.AsyncClient, provider: FakeProvider, repo: Path
) -> None:
    ws = await _workspace(client, repo)
    status = (await client.post(f"/workspaces/{ws}/index?wait=true")).json()
    assert status["commits"] == 2
    (repo / "rate.ts").write_text("export const rate = 4;\n")
    sh(repo, "commit", "-q", "-am", "Tasso aggiornato a 4 minuti")
    status = (await client.post(f"/workspaces/{ws}/index?wait=true")).json()
    assert status["commits"] == 3  # solo il commit nuovo in più

    provider.turns = [tool_turn("search_history", query="tasso conversione minuti"),
                      tool_turn("git_log", path="rate.ts"),
                      [TextDelta("Fatto."), Usage(1, 1, 1)]]  # fmt: skip
    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={
                    "workspace_id": ws,
                    "model": "qwen3:8b",
                    "content": "quando è cambiato il tasso?",
                },
            )
        ).text
    )
    results = [d for n, d in events if n == "tool_result"]
    assert "Tasso" in results[0]["preview"] and results[0]["ok"]
    assert (
        results[1]["preview"].count("Tasso") == 2 and "Primo calcolo" not in results[1]["preview"]
    )


async def test_pull_request_flow(client: httpx.AsyncClient, repo: Path) -> None:
    seen: dict[str, object] = {}

    def github(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            201, json={"html_url": "https://github.com/me/progetto/pull/7", "number": 7}
        )

    forge.transport = httpx.MockTransport(github)
    try:
        ws = await _workspace(client, repo)
        (repo / "budget.ts").write_text("export const total = (a: number, b: number) => a + b;\n")
        (repo / "appunti.txt").write_text("da non inviare\n")
        status = (await client.get(f"/workspaces/{ws}/git")).json()
        assert status["is_repo"] and status["forge"] == "github" and status["branch"] == "main"
        assert set(status["changed"]) == {"budget.ts", "appunti.txt"}

        body = {
            "title": "Correggi il totale",
            "branch": "fix/totale",
            "files": ["budget.ts"],
            "body": "Il totale sommava male.",
        }
        assert (await client.post(f"/workspaces/{ws}/pull-request", json=body)).status_code == 409
        await client.put(f"/workspaces/{ws}/forge", json={"token": "ghp_test"})
        created = await client.post(f"/workspaces/{ws}/pull-request", json=body)
        assert created.status_code == 200, created.text
        pr = created.json()
        assert (
            pr["url"].endswith("/pull/7") and pr["base"] == "main" and pr["branch"] == "fix/totale"
        )
        assert seen["url"] == "https://api.github.com/repos/me/progetto/pulls"
        assert seen["auth"] == "Bearer ghp_test"
        assert seen["body"] == {
            "title": "Correggi il totale",
            "head": "fix/totale",
            "base": "main",
            "body": "Il totale sommava male.",
        }
        # Il commit contiene solo il file scelto ed è arrivato sul remoto.
        assert sh(repo, "show", "--name-only", "--format=", "HEAD").split() == ["budget.ts"]
        remote = repo.parent / "remoto.git"
        assert "fix/totale" in sh(remote, "branch")
        assert git.changed_files(repo) == ["appunti.txt"]

        again = await client.post(f"/workspaces/{ws}/pull-request", json={**body, "branch": "x"})
        assert again.status_code == 422 and "Nessuno dei file" in again.json()["detail"]
    finally:
        forge.transport = None


def test_changed_files_are_relative_to_a_workspace_in_a_subfolder(repo: Path) -> None:
    sub = repo / "app"
    sub.mkdir()
    (sub / "main.py").write_text("x = 1\n")
    (repo / "fuori.txt").write_text("fuori dal workspace\n")
    assert git.changed_files(sub) == ["main.py"]
    assert set(git.changed_files(repo)) == {"app/main.py", "fuori.txt"}
