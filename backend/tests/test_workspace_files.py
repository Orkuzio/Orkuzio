import subprocess
from pathlib import Path

import pytest

from app.workspace import files
from app.workspace.sandbox import (
    WorkspacePathError,
    resolve_in_workspace,
    validate_workspace_root,
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "src" / "budget").mkdir(parents=True)
    (root / "node_modules" / "lib").mkdir(parents=True)
    (root / "src" / "budget" / "budget.service.ts").write_text(
        "export function total(items: number[]) {\n  return items.reduce((a, b) => a + b, 0);\n}\n"
    )
    (root / "src" / "main.ts").write_text("import { total } from './budget/budget.service';\n")
    (root / "node_modules" / "lib" / "index.js").write_text("total = 1\n")
    (root / "logo.png").write_bytes(b"\x89PNG\0\0binary total")
    (root / "package.json").write_text(
        '{"name": "energy", "scripts": {"test": "jest"}, '
        '"dependencies": {"@angular/core": "^19.0.0"}, "devDependencies": {"jest": "^29"}}'
    )
    (root / "README.md").write_text("# Energy 3.0\nGestione budget.\n")
    (root / ".gitignore").write_text("node_modules/\n")
    return root


def git_init(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)


# --- sandbox ---------------------------------------------------------------------------------


def test_resolve_accepts_paths_inside(repo: Path) -> None:
    assert resolve_in_workspace(repo, "src/main.ts") == repo / "src" / "main.ts"
    assert resolve_in_workspace(repo, "./src/../src/main.ts") == repo / "src" / "main.ts"
    assert resolve_in_workspace(repo, str(repo / "README.md")) == repo / "README.md"
    assert resolve_in_workspace(repo, "") == repo


@pytest.mark.parametrize("path", ["../secret.txt", "/etc/passwd", "src/../../x"])
def test_resolve_rejects_escapes(repo: Path, path: str) -> None:
    (repo.parent / "secret.txt").write_text("x")
    with pytest.raises(WorkspacePathError):
        resolve_in_workspace(repo, path)


def test_resolve_rejects_symlink_escape_and_git_dir(repo: Path) -> None:
    (repo.parent / "outside").mkdir()
    (repo / "link").symlink_to(repo.parent / "outside")
    with pytest.raises(WorkspacePathError, match="fuori"):
        resolve_in_workspace(repo, "link")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("")
    with pytest.raises(WorkspacePathError, match="non accessibile"):
        resolve_in_workspace(repo, ".git/config")


def test_resolve_missing_and_new_file(repo: Path) -> None:
    with pytest.raises(WorkspacePathError, match="inesistente"):
        resolve_in_workspace(repo, "nope.ts")
    assert resolve_in_workspace(repo, "new/file.ts", must_exist=False) == repo / "new" / "file.ts"


def test_validate_workspace_root(repo: Path, tmp_path: Path) -> None:
    assert validate_workspace_root(str(repo), [str(tmp_path)]) == repo
    with pytest.raises(WorkspacePathError, match="radice ammessa"):
        validate_workspace_root(str(repo), [str(repo / "src")])
    with pytest.raises(WorkspacePathError, match="inesistente"):
        validate_workspace_root(str(tmp_path / "nope"), [str(tmp_path)])


# --- listing ---------------------------------------------------------------------------------


def test_list_files_without_git_uses_default_ignores(repo: Path) -> None:
    listed = files.list_files(repo)
    assert "src/main.ts" in listed
    assert not any(f.startswith("node_modules/") for f in listed)


def test_list_files_with_git_respects_gitignore(repo: Path) -> None:
    git_init(repo)
    (repo / "dist").mkdir()
    (repo / "dist" / "out.js").write_text("")
    (repo / ".gitignore").write_text("node_modules/\ndist/\n")
    listed = files.list_files(repo)
    assert "src/budget/budget.service.ts" in listed
    assert not any(f.startswith(("node_modules/", "dist/", ".git/")) for f in listed)


def test_list_dir_depth(repo: Path) -> None:
    top = files.list_dir(repo, ".", depth=1)
    assert {"path": "src", "type": "dir"} in top
    assert all("/" not in e["path"] for e in top)
    deep = files.list_dir(repo, "src", depth=2)
    assert [e["path"] for e in deep] == [
        "src/budget",
        "src/main.ts",
        "src/budget/budget.service.ts",
    ]


# --- read / search ---------------------------------------------------------------------------


def test_read_text_with_range(repo: Path) -> None:
    content = files.read_text(repo, "src/budget/budget.service.ts", 2, 2)
    assert content.text == "  return items.reduce((a, b) => a + b, 0);"
    assert (content.start_line, content.end_line, content.total_lines) == (2, 2, 3)


def test_read_text_rejects_binary_and_dirs(repo: Path) -> None:
    with pytest.raises(ValueError, match="binario"):
        files.read_text(repo, "logo.png")
    with pytest.raises(IsADirectoryError):
        files.read_text(repo, "src")


def test_search_skips_binary_and_ignored(repo: Path) -> None:
    hits, truncated = files.search(repo, "TOTAL")
    assert {(h.path, h.line) for h in hits} == {
        ("src/budget/budget.service.ts", 1),
        ("src/main.ts", 1),
    }
    assert not truncated


def test_search_glob_regex_and_limit(repo: Path) -> None:
    hits, _ = files.search(repo, r"reduce\(", regex=True, path_glob="*.ts")
    assert [h.path for h in hits] == ["src/budget/budget.service.ts"]
    hits, truncated = files.search(repo, "total", max_results=1)
    assert len(hits) == 1 and truncated
    assert files.search(repo, "total", path_glob="*.md") == ([], False)


def test_project_summary(repo: Path) -> None:
    summary = files.project_summary(repo)
    assert summary.name == "proj"
    assert "Node.js" in summary.stack
    assert summary.packages == {"@angular/core": "^19.0.0", "jest": "^29"}
    assert summary.scripts == {"test": "jest"}
    assert summary.languages["ts"] == 2
    assert "src/" in summary.top_level
    assert summary.readme_excerpt and "Energy 3.0" in summary.readme_excerpt


async def test_read_file_rejects_inverted_ranges_and_reads_short_files_whole(tmp_path) -> None:  # noqa: ANN001
    """Visto dal vivo: «righe 148-142» tre volte, «righe 1-1» quattro volte."""
    from types import SimpleNamespace

    from app.tools.workspace_tools import SHORT_FILE_LINES, read_file

    (tmp_path / "short.js").write_text("\n".join(f"riga {n}" for n in range(1, 101)))
    (tmp_path / "long.js").write_text(
        "\n".join(f"riga {n}" for n in range(1, SHORT_FILE_LINES + 51))
    )
    ctx = SimpleNamespace(ws=SimpleNamespace(root_path=str(tmp_path)), overlay=None)
    bad = await read_file(ctx, {"path": "short.js", "start_line": 148, "end_line": 142})  # type: ignore[arg-type]
    assert bad.is_error and "end_line (142) è prima di start_line (148)" in bad.content
    short = await read_file(ctx, {"path": "short.js", "start_line": 1, "end_line": 1})  # type: ignore[arg-type]
    assert "righe 1-100 di 100" in short.content and "letto intero" in short.content
    long = await read_file(ctx, {"path": "long.js", "start_line": 10, "end_line": 20})  # type: ignore[arg-type]
    assert "righe 10-20 di" in long.content and "letto intero" not in long.content


async def test_search_fixes_a_glob_with_the_project_name_and_says_when_a_glob_matches_nothing(
    tmp_path,  # noqa: ANN001
) -> None:
    """Visto dal vivo: path_glob «italyparking_plugin/*», sei ricerche a vuoto, anche «cart»."""
    from types import SimpleNamespace

    from app.tools.workspace_tools import read_file, search

    root = tmp_path / "italyparking_plugin"
    (root / "views").mkdir(parents=True)
    (root / "action.php").write_text("<?php\n$cart = WC()->cart;\n")
    (root / "views" / "admin-page.php").write_text("<?php echo 1;\n")
    (root / "views" / "admin-page-srv.php").write_text("<?php echo 2;\n")
    ctx = SimpleNamespace(ws=SimpleNamespace(root_path=str(root)), overlay=None)
    found = await search(ctx, {"query": "cart", "path_glob": "italyparking_plugin/*"})  # type: ignore[arg-type]
    assert "action.php:2" in found.content
    empty = await search(ctx, {"query": "cart", "path_glob": "src/*.ts"})  # type: ignore[arg-type]
    assert "non corrisponde a nessun file" in empty.content
    missing = await read_file(ctx, {"path": "views/italyparking-admin.php"})  # type: ignore[arg-type]
    assert missing.is_error and "views/admin-page.php" in missing.content
    assert "Non inventare percorsi" in missing.content


async def test_paths_with_the_project_folder_name_in_front_work(tmp_path) -> None:  # noqa: ANN001
    """Visto dal vivo: «italyparking_plugin/includes/…» da tre modelli di fila, anche dopo
    l'errore che indicava il percorso giusto."""
    from types import SimpleNamespace

    from app.tools.workspace_tools import list_dir, read_file
    from app.workspace.sandbox import strip_root_name

    root = tmp_path / "italyparking_plugin"
    (root / "includes").mkdir(parents=True)
    (root / "includes" / "pricing.php").write_text("<?php\n$prezzo = 1;\n")
    ctx = SimpleNamespace(ws=SimpleNamespace(root_path=str(root)), overlay=None)
    read = await read_file(ctx, {"path": "italyparking_plugin/includes/pricing.php"})  # type: ignore[arg-type]
    assert not read.is_error and "$prezzo" in read.content
    listed = await list_dir(ctx, {"path": "italyparking_plugin"})  # type: ignore[arg-type]
    assert "includes/" in listed.content
    # Una sottocartella con lo stesso nome del progetto esiste davvero: si rispetta.
    (root / "italyparking_plugin").mkdir()
    assert strip_root_name(root, "italyparking_plugin/x") == "italyparking_plugin/x"
    assert strip_root_name(root, "./includes/pricing.php") == "includes/pricing.php"
