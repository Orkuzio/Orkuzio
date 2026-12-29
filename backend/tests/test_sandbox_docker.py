"""Le garanzie della sandbox, provate su un container vero. Saltati senza Docker o immagine."""

import subprocess
from pathlib import Path

import pytest

from app.sandbox import runner
from app.tools.process import CUT


def _ready() -> bool:
    return runner.docker_available() and (
        subprocess.run(
            ["docker", "image", "inspect", runner.PYTHON_IMAGE], capture_output=True
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(not _ready(), reason="servono Docker e l'immagine Python")


async def _sandboxed(tmp_path: Path, script: str) -> tuple[int | None, str]:
    work = tmp_path / "w"
    work.mkdir()
    stack = runner.Stack("python", runner.PYTHON_IMAGE)
    args = runner.docker_args(work, tmp_path / "d", stack, ["python", "-c", script], network=False)
    code, out, _ = await runner._run(args, 60)
    return code, out


async def test_only_the_workspace_and_tmp_are_writable(tmp_path: Path) -> None:
    script = """
for path in ("/etc/x", "/usr/x", "/x", "/var/tmp/x", "/work/ok", "/tmp/ok"):
    try:
        open(path, "w").close()
        print("scritto", path)
    except OSError as error:
        print("negato", path, error.errno)
"""
    script += "import os; s = os.statvfs('/tmp'); print('tmp', s.f_blocks * s.f_frsize)"
    code, out = await _sandboxed(tmp_path, script)
    assert code == 0, out
    assert f"tmp {1024**3}" in out
    written = {line.split()[1] for line in out.splitlines() if line.startswith("scritto")}
    assert written == {"/work/ok", "/tmp/ok"}
    # 30 = filesystem in sola lettura: senza --read-only sarebbe un altro errore, o nessuno.
    refused = [line.split()[2] for line in out.splitlines() if line.startswith("negato")]
    assert refused == ["30"] * 4


async def test_output_beyond_the_cap_keeps_only_the_end(tmp_path: Path) -> None:
    code, out = await _sandboxed(tmp_path, "print('a' * 3_000_000); print('FINE')")
    assert code == 0 and out.startswith(CUT) and out.endswith("FINE\n")
    assert len(out) == len(CUT) + runner.OUTPUT_CHARS


async def test_a_script_in_a_subfolder_imports_the_project(tmp_path: Path) -> None:
    work = tmp_path / "w"
    (work / "tests").mkdir(parents=True)
    (work / "calc.py").write_text("TOTALE = 42\n")
    (work / "tests" / "bench.py").write_text("from calc import TOTALE\nprint(TOTALE)\n")
    args = runner.docker_args(
        work, tmp_path / "d", None, ["python", "tests/bench.py"], network=False
    )
    code, out, _ = await runner._run(args, 60)
    assert (code, out.strip()) == (0, "42")


async def test_the_shell_pipes_fails_and_finds_the_project(tmp_path: Path) -> None:
    from app.tools.commands import shell_argv

    work = tmp_path / "w"
    (work / "tests").mkdir(parents=True)
    (work / "calc.py").write_text("TOTALE = 42\n")
    (work / "tests" / "b.py").write_text("from calc import TOTALE\nprint(TOTALE)\n")

    async def sh(command: str) -> tuple[int | None, str]:
        args = runner.docker_args(work, tmp_path / "d", None, shell_argv(command), network=False)
        code, out, _ = await runner._run(args, 60)
        return code, out.strip()

    assert await sh("python tests/b.py | tr 4 5 && echo fine") == (0, "52\nfine")
    assert (await sh("python -c 'raise SystemExit(3)' | cat"))[0] == 3
