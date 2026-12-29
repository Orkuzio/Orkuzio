"""Nomi scritti male nei comandi: visto dal vivo «bollettes» per «bollette» in 14 lavori su 64."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.sandbox import runner
from app.tools.command_names import misnamed, rename
from app.tools.extra_tools import _in_sandbox

NO_MODULE = "ModuleNotFoundError: No module named '{}'"


@pytest.fixture
def bills(tmp_path: Path) -> Path:
    for name in ("bollette/__init__.py", "bollette/rapporti.py", "files/a.txt", "request/a.py"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x = 1\n")
    return tmp_path


@pytest.mark.parametrize(
    ("output", "names"),
    [
        (NO_MODULE.format("bollettes"), {"bollettes": "bollette"}),
        (NO_MODULE.format("bollette.rapportis"), {"bollette.rapportis": "bollette.rapporti"}),
        ("ls: cannot access 'bollettes/': No such file or directory", {"bollettes": "bollette"}),
        (
            "cat: /work/bollettes/rapporti.py: No such file or directory",
            {"bollettes/rapporti.py": "bollette/rapporti.py"},
        ),
        ("ERROR: file or directory not found: bollettes", {"bollettes": "bollette"}),
        (
            "FileNotFoundError: [Errno 2] No such file or directory: 'bollettes/rapporti.py'",
            {"bollettes/rapporti.py": "bollette/rapporti.py"},
        ),
        (NO_MODULE.format("numpy"), {}),
        (NO_MODULE.format("bollette.calcolo"), {}),
        ("bollettes", {}),  # nominato, ma non è un errore
        ("cat: /etc/bollettes: No such file or directory", {}),
        ("cat: ../bollettes: No such file or directory", {}),
        ("file: x: No such file or directory", {}),  # «file» è il programma, non `files/`
    ],
)
def test_only_what_was_not_found(bills: Path, output: str, names: dict[str, str]) -> None:
    assert misnamed(output, str(bills)) == names


def test_a_declared_library_is_not_a_typo(bills: Path) -> None:
    (bills / "requirements.txt").write_text("requests>=2\n")
    assert misnamed(NO_MODULE.format("requests"), str(bills)) == {}


def test_whole_words_only() -> None:
    command = "python -c 'import bollettes.rapporti, bollettes_vecchie' /work/bollettes/x"
    assert rename(command, {"bollettes": "bollette"}) == (
        "python -c 'import bollette.rapporti, bollettes_vecchie' /work/bollette/x"
    )


@pytest.mark.parametrize("may_rename", [True, False])
async def test_runs_again_only_if_nobody_had_to_approve(
    bills: Path, monkeypatch: pytest.MonkeyPatch, may_rename: bool
) -> None:
    seen: list[str] = []

    async def run(_ws, _root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        seen.append(argv[-1])
        for wrong in ("bollettes", "bollette.rapportis"):
            if wrong in argv[-1]:
                return runner.SandboxResult(1, NO_MODULE.format(wrong), 5)
        return runner.SandboxResult(0, "ok", 5)

    monkeypatch.setattr(runner, "run", run)
    ctx = cast(Any, SimpleNamespace(ws=SimpleNamespace(id="w", root_path=str(bills)), overlay={}))
    asked = "python -c 'import bollettes.rapportis'"
    command, result, warning = await _in_sandbox(ctx, asked, shell=False, may_rename=may_rename)
    assert "bollette e non bollettes" in warning
    if may_rename:
        assert command == "python -c 'import bollette.rapporti'" and len(seen) == 3
        assert result.exit_code == 0 and result.duration_ms == 15
        assert "Ho corretto il comando" in warning
    else:
        assert command == asked and len(seen) == 1 and result.exit_code == 1
        assert "Correggilo" in warning


async def test_a_wrong_name_in_a_file_is_only_reported(
    bills: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def run(*_: object, **__: object) -> runner.SandboxResult:
        nonlocal calls
        calls += 1
        return runner.SandboxResult(2, NO_MODULE.format("bollettes"), 5)

    monkeypatch.setattr(runner, "run", run)
    ctx = cast(Any, SimpleNamespace(ws=SimpleNamespace(id="w", root_path=str(bills)), overlay={}))
    command, _, warning = await _in_sandbox(ctx, "pytest -q", shell=False, may_rename=True)
    assert command == "pytest -q" and calls == 1 and "Correggilo" in warning
