"""La shell nella sandbox: spenta di serie, mai fuori, e senza prove false."""

import os
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.orchestration.verify import Command, verify
from app.sandbox import runner
from app.services.chat.final_check import _covers_everything
from app.tools import commands
from tests.conftest import FakeProvider, parse_sse, tool_turn

PIPE = "ls | wc -l"


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.py").write_text("A = 1\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


@pytest.mark.parametrize(
    ("shell", "docker", "runs"), [(True, True, True), (False, True, False), (True, False, False)]
)
async def test_a_pipe_runs_only_where_the_shell_is_allowed(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path,
    monkeypatch: pytest.MonkeyPatch, shell: bool, docker: bool, runs: bool,
) -> None:  # fmt: skip
    seen: list[list[str]] = []

    async def run(_ws, _root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        seen.append(argv)
        return runner.SandboxResult(0, "1", 5)

    monkeypatch.setattr(commands, "sandbox_ready", lambda: docker)
    monkeypatch.setattr(runner, "run", run)
    assert (await client.get("/settings/commands")).json()["sandbox_shell"] is False
    await client.put(
        "/settings/commands", json={"allowlist": ["ls"], "auto_approve": True,
                                    "sandbox_shell": shell}
    )  # fmt: skip
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    provider.turns = [tool_turn("run_command", command=PIPE), [TextDelta("Ok."), Usage(1, 1, 1)]]
    response = await client.post("/chat", json={"workspace_id": ws["id"], "content": "conta"})
    result = dict(parse_sse(response.text))["tool_result"]
    assert result["ok"] is runs
    assert seen == ([commands.shell_argv(PIPE)] if runs else [])
    # Il modello lo sa dalla descrizione dello strumento.
    tools = {t["function"]["name"]: t["function"] for t in provider.calls[0]["tools"]}
    assert ("C'è una shell" in tools["run_command"]["description"]) is runs


def test_what_needs_a_shell() -> None:
    for command in ("a && b", "ls *.py", "echo $HOME", "cd sub", "X=1 pytest", "a\nb", "`id`"):
        assert commands.needs_shell(command), command
    for command in ("npm test", "python -m pytest -q", "node -e 'if (a > 1) b()'"):
        assert not commands.needs_shell(command), command


def test_the_real_folder_becomes_the_one_of_the_sandbox() -> None:
    root = "/home/io/conti"
    for command, inside, outside in (
        (f"cd {root} && pytest -q", "pytest -q", "pytest -q"),
        (f'cd "{root}/" && pytest', "pytest", "pytest"),
        (f"cd {root}/sub && ls", "cd /work/sub && ls", f"cd {root}/sub && ls"),
        (f"cat {root}/a.py", "cat /work/a.py", f"cat {root}/a.py"),
        (f"ls {root}-vecchio", f"ls {root}-vecchio", f"ls {root}-vecchio"),
        (f"cat /mnt{root}/a.py", f"cat /mnt{root}/a.py", f"cat /mnt{root}/a.py"),
        ("cd /work && ls", "ls", "cd /work && ls"),
        ("cd sub && ls", "cd sub && ls", "cd sub && ls"),
    ):
        assert commands.from_root(command, root, True) == inside, command
        assert commands.from_root(command, root, False) == outside, command


def test_a_hidden_failure_proves_nothing() -> None:
    honest = ("pytest", "cd app && pytest -q", "pytest 2>&1 | tail -5", "pytest > out.txt")
    hidden = ("pytest; echo ok", "pytest || true", "pytest\necho ok", "echo $(pytest)",
              "pytest &", "! pytest")  # fmt: skip
    for command in honest:
        assert commands.exit_code_counts(command) and _covers_everything(command), command
    for command in hidden:
        assert not commands.exit_code_counts(command), command
        assert not _covers_everything(command), command
        assert verify(True, [Command(command, 0, "done")]).status != "verified", command


def test_links_left_in_the_copy_never_lead_outside(tmp_path: Path) -> None:
    source, dest, outside = tmp_path / "s", tmp_path / "d", tmp_path / "fuori"
    for folder in (source / "sub", dest, outside):
        folder.mkdir(parents=True)
    (source / "a.py").write_text("progetto\n")
    (source / "sub" / "b.py").write_text("progetto\n")
    (outside / "a.py").write_text("mio\n")
    (outside / "b.py").write_text("mio\n")
    os.symlink(outside / "a.py", dest / "a.py")
    os.symlink(outside, dest / "sub")
    runner.sync_copy(source, dest, {"sub/c.py": "nuovo\n"}, None)
    assert sorted(p.name for p in outside.iterdir()) == ["a.py", "b.py"]
    assert {p.read_text() for p in outside.iterdir()} == {"mio\n"}
    assert (dest / "sub" / "b.py").read_text() == "progetto\n"
