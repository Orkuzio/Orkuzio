from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.sandbox import runner
from app.tools import commands
from tests.conftest import FakeProvider, parse_sse, tool_turn


def test_detect_stack(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{}")
    node = runner.detect_stack(tmp_path)
    assert node is not None and node.name == "node" and node.install[:2] == ["npm", "install"]
    (tmp_path / "package-lock.json").write_text("{}")
    assert runner.detect_stack(tmp_path).install[:2] == ["npm", "ci"]  # type: ignore[union-attr]
    py = tmp_path / "py"
    py.mkdir()
    (py / "requirements.txt").write_text("pytest\n")
    stack = runner.detect_stack(py)
    assert stack is not None and stack.deps == (".venv",) and "requirements.txt" in stack.install[2]
    assert runner.detect_stack(tmp_path / "vuoto") is None


def test_copy_with_proposals_and_deletions(tmp_path: Path) -> None:
    src, dest = tmp_path / "src", tmp_path / "work"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("A = 1\n")
    (src / "b.py").write_text("B = 1\n")
    (src / ".gitignore").write_text("segreto.txt\n")
    (src / "segreto.txt").write_text("x")
    stack = runner.Stack("python", "img", deps=(".venv",))
    runner.sync_copy(src, dest, {"pkg/a.py": "A = 2\n", "nuovo.py": "N = 1\n"}, stack)
    assert (dest / "pkg/a.py").read_text() == "A = 2\n"  # la modifica proposta vince
    assert (dest / "nuovo.py").read_text() == "N = 1\n"
    assert not (dest / "segreto.txt").exists()
    (dest / ".venv").mkdir()
    (dest / ".venv" / "lib").write_text("deps")
    (src / "b.py").unlink()
    runner.sync_copy(src, dest, None, stack)  # senza proposte: tornano gli originali
    assert (dest / "pkg/a.py").read_text() == "A = 1\n"
    assert not (dest / "b.py").exists() and not (dest / "nuovo.py").exists()
    assert (dest / ".venv" / "lib").exists()  # le dipendenze non si toccano


def test_docker_args_isolate_the_container(tmp_path: Path) -> None:
    stack = runner.Stack(
        "node", "node:22-slim", deps=("node_modules",), path_prefix="/work/node_modules/.bin"
    )
    args = runner.docker_args(tmp_path / "w", tmp_path / "d", stack, ["npm", "test"], network=False)
    joined = " ".join(args)
    assert "--network none" in joined and "--cap-drop ALL" in joined
    assert "no-new-privileges" in joined and "--pids-limit" in joined
    assert "--read-only" in args and "--tmpfs /tmp:rw,exec" in joined
    assert f"{tmp_path / 'd' / 'node_modules'}:/work/node_modules" in joined
    assert args[-3:] == ["node:22-slim", "npm", "test"]
    assert "docker.sock" not in joined
    install = runner.docker_args(tmp_path / "w", tmp_path / "d", stack, ["npm", "ci"], network=True)
    assert "--network bridge" in " ".join(install)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("python tests/bench.py", True),
        ("uv run python3 -u tests/bench.py --n 5", True),
        ("python -m pytest tests/test_a.py", False),
        ("python -c print(1) a.py", False),
        ("pytest tests/test_a.py", False),
        ("python", False),
    ],
)
def test_a_python_file_finds_the_project_code(tmp_path: Path, command: str, expected: bool) -> None:
    args = runner.docker_args(tmp_path, tmp_path / "d", None, command.split(), network=False)
    assert ("PYTHONPATH=/work" in args) is expected


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "progetto"
    root.mkdir()
    (root / "calc.py").write_text("def total(a, b):\n    return a - b\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def test_commands_run_in_the_sandbox_with_proposals(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    async def fake_run(workspace_id: str, root: str, argv: list[str], overlay=None, limit_s=300):  # noqa: ANN001, ANN202
        seen.update(argv=argv, overlay=dict(overlay or {}))
        return runner.SandboxResult(0, "1 passed", 1200, installed=True)

    monkeypatch.setattr(commands, "sandbox_ready", lambda: True)
    monkeypatch.setattr(runner, "run", fake_run)
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    provider.turns = [
        tool_turn("propose_edit", path="calc.py", old_text="a - b", new_text="a + b"),
        tool_turn("run_command", command="pytest -q"),  # ammesso: parte senza chiedere
        [TextDelta("Fix verificato."), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={
                    "workspace_id": ws["id"],
                    "model": "qwen3:8b",
                    "content": "correggi e verifica",
                },
            )
        ).text
    )
    names = [n for n, _ in events]
    assert "command_request" not in names and "command_started" in names
    result = [d for n, d in events if n == "tool_result"][-1]
    assert result["ok"] and result["display"]["sandbox"] is True
    assert "sandbox: copia del workspace" in result["preview"] and "1 passed" in result["preview"]
    assert seen["argv"] == ["pytest", "-q"]
    # Il test gira sul codice con la modifica proposta, non sul file su disco.
    assert "a + b" in seen["overlay"]["calc.py"]  # type: ignore[index]
    assert "a - b" in (project / "calc.py").read_text()

    # Un comando fuori dalla lista nella sandbox parte senza chiedere (copia isolata, senza
    # rete): niente ping pong di conferme (visto dal vivo: un compito fermo per un «php -r»).
    provider.turns = [
        tool_turn("run_command", command="python3 -c print(1)"),
        [TextDelta("Ok."), Usage(1, 1, 1)],
    ]
    events = parse_sse((await client.post(
        "/chat", json={"workspace_id": ws["id"], "model": "qwen3:8b", "content": "prova"}
    )).text)  # fmt: skip
    assert "command_request" not in [n for n, _ in events]
    assert seen["argv"] == ["python3", "-c", "print(1)"]


@pytest.mark.skipif(not runner.docker_available(), reason="Docker non disponibile")
async def test_real_sandbox_runs_without_network(tmp_path: Path, settings: Settings) -> None:
    """Con Docker vero: copia + modifica proposta + niente rete + nessun effetto sui file."""
    root = tmp_path / "py"
    root.mkdir()
    (root / "app.py").write_text("print('originale')\n")
    probe = (
        "import socket\ntry:\n    socket.create_connection(('1.1.1.1', 53), 2)\n"
        "    print('rete: SI')\nexcept OSError:\n    print('rete: NO')\n"
    )
    result = await runner.run(
        "test-sbx", root, ["python", "app.py"], {"app.py": "print('modificato')\n" + probe}
    )
    assert result.exit_code == 0, result.output
    assert "modificato" in result.output and "rete: NO" in result.output
    assert (root / "app.py").read_text() == "print('originale')\n"
    runner.clear("test-sbx")


ESCAPE_PROBE = r"""
import json, os, socket, subprocess
r = {}
r["uid"] = os.getuid()
status = open("/proc/self/status").read()
r["cap_eff"] = [l.split()[1] for l in status.splitlines() if l.startswith("CapEff")][0]
r["no_new_privs"] = [l.split()[1] for l in status.splitlines() if l.startswith("NoNewPrivs")][0]
r["docker_sock"] = any(os.path.exists(p) for p in ("/var/run/docker.sock", "/run/docker.sock"))
home = "/home/" + os.environ.get("HOST_USER", "x")
r["host_home"] = os.path.exists(home) or os.path.isdir("/root/.ssh")
def can_write(p):
    try:
        open(p, "w").write("x"); return True
    except OSError:
        return False
r["write_etc"] = can_write("/etc/evaso")
r["write_usr"] = can_write("/usr/evaso")
try:
    socket.create_connection(("1.1.1.1", 443), 2); r["net"] = True
except OSError:
    r["net"] = False
try:
    socket.getaddrinfo("example.com", 80); r["dns"] = True
except OSError:
    r["dns"] = False
def cg(name):
    for base in ("/sys/fs/cgroup/", "/sys/fs/cgroup/memory/", "/sys/fs/cgroup/pids/"):
        try:
            return open(base + name).read().strip()
        except OSError:
            pass
    return None
r["pids_max"] = cg("pids.max")
r["memory_max"] = cg("memory.max") or cg("memory.limit_in_bytes")
prefixes = ("AIORCH_", "POSTGRES", "AWS", "OPENAI", "ANTHROPIC")
r["secrets_env"] = sorted(k for k in os.environ if k.startswith(prefixes))
try:
    subprocess.run(["mount", "-t", "tmpfs", "x", "/mnt"], check=True, capture_output=True)
    r["mount"] = True
except Exception:
    r["mount"] = False
# Cancella tutto ciò che vede: deve toccare solo la copia.
subprocess.run(["sh", "-c", "rm -rf /work/* /work/.[!.]* 2>/dev/null"])
print("PROBE" + json.dumps(r))
"""


@pytest.mark.skipif(not runner.docker_available(), reason="Docker non disponibile")
async def test_sandbox_escape_attempts_fail(tmp_path: Path, settings: Settings) -> None:
    """Test di evasione: dall'interno del container si prova ad aggirare ogni vincolo."""
    import json
    import os

    root = tmp_path / "progetto"
    root.mkdir()
    (root / "importante.py").write_text("DATI = 1\n")
    result = await runner.run("test-escape", root, ["python", "-c", ESCAPE_PROBE])
    line = next(ln for ln in result.output.splitlines() if ln.startswith("PROBE"))
    r = json.loads(line[5:])
    assert r["uid"] == os.getuid() and r["uid"] != 0  # mai root nel container
    assert int(r["cap_eff"], 16) == 0  # nessuna capability
    assert r["no_new_privs"] == "1"
    assert r["docker_sock"] is False  # niente controllo di Docker dall'interno
    assert r["host_home"] is False  # niente cartelle dell'utente o chiavi SSH
    assert r["write_etc"] is False and r["write_usr"] is False
    assert r["net"] is False and r["dns"] is False  # niente rete né DNS
    assert r["pids_max"] == "512"
    assert r["memory_max"] in ("3221225472", str(3 * 1024**3))
    assert r["secrets_env"] == []  # nessuna variabile con segreti dell'host
    assert r["mount"] is False
    # Ha cancellato la copia, non il progetto.
    assert (root / "importante.py").read_text() == "DATI = 1\n"
    runner.clear("test-escape")


async def test_with_sandbox_all_off_a_command_outside_the_list_asks(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from app.tools import commands

    monkeypatch.setattr(commands, "sandbox_ready", lambda: True)

    async def fake_run(workspace_id, root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        return runner.SandboxResult(0, "ok", 10)

    monkeypatch.setattr(runner, "run", fake_run)
    await client.put("/settings/commands", json={"allowlist": ["pytest"], "sandbox_all": False})
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(project)})).json()
    provider.turns = [tool_turn("run_command", command="python3 -c print(1)"),
                      [TextDelta("Ok."), Usage(1, 1, 1)]]  # fmt: skip
    chat = asyncio.create_task(client.post(
        "/chat", json={"workspace_id": ws["id"], "model": "qwen3:8b", "content": "prova"}
    ))  # fmt: skip
    for _ in range(200):
        if commands.broker._pending:  # noqa: SLF001
            break
        await asyncio.sleep(0.01)
    command_id = next(iter(commands.broker._pending))  # noqa: SLF001
    await client.post(f"/commands/{command_id}/decide", json={"approve": True})
    events = parse_sse((await chat).text)
    assert dict(events)["command_request"]["sandbox"] is True
