"""Scelta della cartella di un workspace."""

from pathlib import Path

import httpx

from app.config import Settings


async def test_folder_browser_stays_inside_the_roots(
    client: httpx.AsyncClient, tmp_path: Path, settings: Settings
) -> None:
    root = tmp_path / "progetti"
    (root / "app" / ".git").mkdir(parents=True)
    (root / "app" / "package.json").write_text("{}")
    (root / ".nascosta").mkdir()
    (root / "note").mkdir()
    settings.workspace_roots = [str(root)]
    top = (await client.get("/workspaces/folders")).json()
    assert top["path"] == str(root) and top["parent"] is None
    assert [(f["name"], f["git"], f["project"]) for f in top["folders"]] == [
        ("app", True, "Node.js"),
        ("note", False, None),
    ]
    inside = (await client.get("/workspaces/folders", params={"path": str(root / "app")})).json()
    assert inside["parent"] == str(root)
    outside = await client.get("/workspaces/folders", params={"path": str(tmp_path)})
    assert outside.status_code == 422
