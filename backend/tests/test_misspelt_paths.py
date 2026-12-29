"""Percorsi scritti quasi giusti: visto dal vivo «bollettes/» per «bollette/» in 14 lavori su 24."""

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Conversation, Workspace
from app.tools.base import ToolContext
from app.tools.workspace_tools import run_tool
from app.workspace.files import intended_path


@pytest.fixture
def bills(tmp_path: Path) -> Path:
    root = tmp_path / "progetto"
    for name in ("bollette/fatture.py", "bollette/modelli.py", "tests/test_bollette.py",
                 "pagine/page1/index.ts", "src/get_user.py"):  # fmt: skip
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("uno = 1\n")
    return root


@pytest.mark.parametrize(
    ("asked", "right"),
    [
        ("bollettes/fatture.py", "bollette/fatture.py"),
        ("bolletes/fatture.py", "bollette/fatture.py"),
        ("./Bollettes/fattures.py", "bollette/fatture.py"),
        ("bollettes", "bollette"),
        ("tests/test_bollettes.py", "tests/test_bollette.py"),
        ("bollette/fatture.py", None),
        ("bollette/models.py", None),  # troppo diverso: si elencano i file vicini
        ("bollette/fatture.ts", None),
        ("pagine/page2/index.ts", None),
        ("src/set_user.py", None),
        ("altro/fatture.py", None),
    ],
)
def test_intended_path(bills: Path, asked: str, right: str | None) -> None:
    assert intended_path(bills, asked) == right


def test_a_new_file_only_checks_the_folders(bills: Path) -> None:
    assert intended_path(bills, "bollettes/calcolo.py", new=True) == "bollette/calcolo.py"
    assert intended_path(bills, "bollette/fattura.py", new=True) is None
    assert intended_path(bills, "pagine/page2/index.ts", new=True) is None
    assert intended_path(bills, "calcoli/iva.py", new=True) is None
    # Una cartella che esiste solo nelle proposte in attesa vale come le altre.
    assert intended_path(bills, "calcoli/iva.py", {"calcolo/a.py": ""}, new=True) is not None
    assert intended_path(bills, "calcolo/iva.py", {"calcolo/a.py": ""}, new=True) is None


def test_two_similar_folders_are_not_guessed(bills: Path) -> None:
    (bills / "bolletta").mkdir()
    (bills / "bolletta" / "fatture.py").write_text("due = 2\n")
    assert intended_path(bills, "bollett/fatture.py") is None


async def test_the_tools_fix_or_refuse(
    sessionmaker: async_sessionmaker[AsyncSession], bills: Path
) -> None:
    async with sessionmaker() as session:
        workspace = Workspace(name="p", root_path=str(bills))
        session.add(workspace)
        await session.flush()
        conversation = Conversation(workspace_id=workspace.id, model="finto")
        session.add(conversation)
        await session.flush()
        ctx = ToolContext(workspace, session, conversation.id, overlay={})

        read = await run_tool(ctx, "read_file", {"path": "bollettes/fatture.py"})
        assert not read.is_error and read.display["path"] == "bollette/fatture.py"
        assert "scrivi bollette/fatture.py" in read.content and "uno = 1" in read.content
        listed = await run_tool(ctx, "list_dir", {"path": "bollettes"})
        assert "bollette/modelli.py" in listed.content

        edit = await run_tool(
            ctx,
            "propose_edit",
            {"path": "bollettes/fatture.py", "old_text": "uno = 1", "new_text": "uno = 2"},
        )
        assert not edit.is_error and edit.display["path"] == "bollette/fatture.py"
        assert ctx.overlay == {"bollette/fatture.py": "uno = 2\n"}
        withdrawn = await run_tool(ctx, "withdraw_edit", {"path": "bollettes/fatture.py"})
        assert not withdrawn.is_error and ctx.overlay == {}

        new = {"path": "bollettes/calcolo.py", "content": "x = 1\n"}
        refused = await run_tool(ctx, "create_file", new)
        assert refused.is_error and "path bollette/calcolo.py" in refused.content
        assert ctx.overlay == {}
        made = await run_tool(ctx, "create_file", {**new, "path": "bollette/calcolo.py"})
        assert not made.is_error
        # Se la cartella nuova è voluta, si può.
        wanted = await run_tool(ctx, "create_file", {**new, "new_folder": True})
        assert not wanted.is_error and "bollettes/calcolo.py" in (ctx.overlay or {})
