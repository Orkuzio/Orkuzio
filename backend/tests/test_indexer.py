import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.indexer.chunking import chunk_file, is_indexable
from app.indexer.service import get_indexer
from app.llm.base import TextDelta, Usage
from tests.conftest import FakeProvider, parse_sse, tool_turn

PY = '''import math

RATE = 3


def euro_to_minutes(cents: int, rate: int = RATE) -> int:
    """Converte centesimi in minuti di vita."""
    return math.ceil(cents * rate / 100)


class Wallet:
    def __init__(self) -> None:
        self.items = []

    def total(self) -> int:
        return sum(self.items)
'''
TS = """import { roundCents } from "../shared/money";

export function totalWithVat(subtotal: number, vat: number): number {
  return roundCents(subtotal - vat);
}

export const meterReading = (kwh: number) => kwh * 0.25;
"""
MD = "# Progetto\n\nIntro.\n\n## Installazione\n\nUsa uv sync.\n\n## Uso\n\nAvvia con make.\n"


def test_chunk_python_by_definition() -> None:
    chunks = chunk_file("a/rates.py", PY)
    symbols = [c.symbol for c in chunks]
    assert "euro_to_minutes" in symbols and "Wallet" in symbols
    fn = next(c for c in chunks if c.symbol == "euro_to_minutes")
    assert fn.text.startswith("def euro_to_minutes") and fn.start_line == 6
    assert PY.splitlines()[fn.end_line - 1].strip().startswith("return math.ceil")


def test_chunk_typescript_and_markdown_and_fallback() -> None:
    ts = chunk_file("src/budget.service.ts", TS)
    assert {"totalWithVat", "meterReading"} <= {c.symbol for c in ts}
    md = chunk_file("README.md", MD)
    assert [c.symbol for c in md] == ["Progetto", "Installazione", "Uso"] or len(md) <= 3
    assert all(c.kind == "section" for c in md)
    text = chunk_file("notes.txt", "\n".join(f"riga {i}" for i in range(150)))
    assert len(text) >= 3 and text[0].start_line == 1 and text[1].start_line == 51


def test_is_indexable() -> None:
    assert is_indexable("src/a.ts", 100) and is_indexable("README.md", 10)
    assert not is_indexable("package-lock.json", 10)
    assert not is_indexable("logo.png", 10)
    assert not is_indexable("big.py", 10_000_000)


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "salvadanaio"
    (root / "src").mkdir(parents=True)
    (root / "src" / "rates.py").write_text(PY)
    (root / "src" / "budget.service.ts").write_text(TS)
    (root / "README.md").write_text(MD)
    (root / "node_modules" / "lib").mkdir(parents=True)
    (root / "node_modules" / "lib" / "index.js").write_text("module.exports = 1;\n")
    (root / ".gitignore").write_text("secret.txt\n")
    (root / "secret.txt").write_text("password\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def _workspace(client: httpx.AsyncClient, root: Path, privacy: str = "local_only") -> str:
    ws = await client.post("/workspaces", json={"name": root.name, "root_path": str(root),
                                                "privacy_policy": privacy})  # fmt: skip
    return ws.json()["id"]


async def _index(client: httpx.AsyncClient, ws_id: str) -> dict:
    response = await client.post(f"/workspaces/{ws_id}/index?wait=true")
    assert response.status_code == 200, response.text
    return response.json()


async def test_index_search_and_incremental_updates(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _workspace(client, project)
    status = await _index(client, ws_id)
    assert status["state"] == "idle" and status["files"] == 3  # secret.txt e node_modules esclusi
    assert status["model"] == "bge-m3" and status["chunks"] >= 5

    hits = (await client.get(f"/workspaces/{ws_id}/search", params={"q": "euro minutes"})).json()
    assert hits[0]["path"] == "src/rates.py" and hits[0]["symbol"] == "euro_to_minutes"
    assert set(hits[0]["via"]) == {"vector", "words"}
    paths = {
        h["path"]
        for h in (
            await client.get(f"/workspaces/{ws_id}/search", params={"q": "password index"})
        ).json()
    }
    assert "secret.txt" not in paths and not any("node_modules" in p for p in paths)

    # Niente cambia: niente embedding.
    before = provider.embedded
    await _index(client, ws_id)
    assert provider.embedded == before
    # Cambia un file: solo i suoi pezzi vengono ricalcolati.
    (project / "src" / "budget.service.ts").write_text(
        TS.replace("subtotal - vat", "subtotal + vat")
    )
    status = await _index(client, ws_id)
    assert 0 < provider.embedded - before <= len(chunk_file("x.ts", TS)) + 1
    # Un file tolto sparisce dall'indice.
    (project / "README.md").unlink()
    status = await _index(client, ws_id)
    assert status["files"] == 2
    hits = (
        await client.get(f"/workspaces/{ws_id}/search", params={"q": "installazione uv"})
    ).json()
    assert all(h["path"] != "README.md" for h in hits)

    assert (await client.delete(f"/workspaces/{ws_id}/index")).status_code == 204
    assert (await client.get(f"/workspaces/{ws_id}/index")).json()["chunks"] == 0


async def test_local_only_workspace_refuses_remote_embeddings(
    client: httpx.AsyncClient, project: Path
) -> None:
    await client.post("/providers", json={
        "name": "OR", "slug": "or", "base_url": "https://openrouter.ai/api/v1",
        "models": [{"id": "embed", "capabilities": ["embedding"]}],
    })  # fmt: skip
    memory = (await client.get("/settings/memory")).json()
    await client.put("/settings/memory", json={**memory, "embedding_model": "@or/embed"})
    ws_id = await _workspace(client, project)
    response = await client.post(f"/workspaces/{ws_id}/index?wait=true")
    assert response.status_code == 502 and "solo locale" in response.json()["detail"]


async def test_chat_gets_relevant_project_context(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _workspace(client, project)
    await _index(client, ws_id)
    provider.turns = [tool_turn("read_file", path="src/rates.py"),
                      [TextDelta("Sta in src/rates.py:6."), Usage(1, 1, 1)]]  # fmt: skip
    response = await client.post("/chat", json={
        "workspace_id": ws_id, "content": "Dove converte gli euro in minutes?"})  # fmt: skip
    events = parse_sse(response.text)
    context = dict(events)["context"]
    assert context["files"][0]["path"] == "src/rates.py"
    system = provider.calls[0]["messages"][0].content
    assert "Parti del progetto probabilmente pertinenti" in system
    assert "--- src/rates.py:6-8 (euro_to_minutes)" in system

    # Disattivato dalle impostazioni: niente contesto.
    memory = (await client.get("/settings/memory")).json()
    await client.put("/settings/memory", json={**memory, "project_context": False,
                                               "conversation_memory": False})  # fmt: skip
    response = await client.post("/chat", json={"workspace_id": ws_id, "content": "euro minutes?"})
    assert "files" not in dict(parse_sse(response.text)).get("context", {})  # solo il README
    assert "Parti del progetto" not in provider.calls[-1]["messages"][0].content


async def test_semantic_search_tool(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _workspace(client, project)
    await _index(client, ws_id)
    provider.turns = [tool_turn("semantic_search", query="total vat subtotal"),
                      [TextDelta("Trovato."), Usage(1, 1, 1)]]  # fmt: skip
    events = parse_sse((await client.post("/chat", json={
        "workspace_id": ws_id, "model": "qwen3:8b", "content": "cerca"})).text)  # fmt: skip
    result = next(d for n, d in events if n == "tool_result")
    assert result["ok"] and "src/budget.service.ts:1-5 (totalWithVat)" in result["preview"]


async def test_past_conversations_are_remembered_with_scope(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.reply = ["Il salvadanaio converte i centesimi in minuti con il tasso tre."]
    first = parse_sse((await client.post("/chat", json={
        "content": "Come funziona il salvadanaio dei minuti?"})).text)  # fmt: skip
    first_id = first[0][1]["conversation_id"]
    # Una nuova conversazione su un argomento simile ritrova la risposta passata.
    events = parse_sse((await client.post("/chat", json={
        "content": "Ricordi come funziona il salvadanaio dei minuti?"})).text)  # fmt: skip
    remembered = dict(events)["context"]["conversations"]
    assert remembered[0]["id"] == first_id
    assert "Dalle conversazioni passate" in provider.calls[-1]["messages"][0].content
    assert "tasso tre" in provider.calls[-1]["messages"][0].content
    # La conversazione corrente non richiama se stessa.
    events = parse_sse((await client.post("/chat", json={
        "conversation_id": first_id, "content": "salvadanaio dei minuti?"})).text)  # fmt: skip
    ids = [c["id"] for c in (dict(events).get("context") or {}).get("conversations", [])]
    assert first_id not in ids

    # Ciò che si dice in un workspace solo locale non compare nelle chat senza workspace.
    ws_id = await _workspace(client, project)
    provider.reply = ["Nel workspace segreto il codice cifrato è zebra."]
    question = "Qual è il codice cifrato del workspace?"
    await client.post("/chat", json={"workspace_id": ws_id, "model": "qwen3:8b",
                                     "content": question})  # fmt: skip
    events = parse_sse((await client.post("/chat", json={
        "content": "Qual è il codice cifrato del workspace?"})).text)  # fmt: skip
    titles = [c["title"] for c in (dict(events).get("context") or {}).get("conversations", [])]
    assert not any("codice cifrato" in t for t in titles)


async def test_backfill_indexes_old_conversations(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    indexer = get_indexer()
    assert indexer is not None
    indexer.inline_turns = False  # le risposte non entrano subito: le recupera il backfill
    memory = (await client.get("/settings/memory")).json()
    await client.put("/settings/memory", json={**memory, "conversation_memory": False})
    await client.post("/chat", json={"content": "Prima domanda sul meteo"})
    await client.put("/settings/memory", json={**memory, "conversation_memory": True})
    assert await indexer.backfill_turns() == 1
    assert await indexer.backfill_turns() == 0  # già fatto


async def test_watcher_reindexes_changed_files(client: httpx.AsyncClient, project: Path) -> None:
    import asyncio

    from app.indexer.watcher import Watcher

    ws_id = await _workspace(client, project)
    await _index(client, ws_id)
    indexer = get_indexer()
    assert indexer is not None
    watcher = Watcher(indexer, debounce_ms=50)
    watcher.start()
    try:
        await asyncio.sleep(0.5)  # avvio e primo controllo
        (project / "src" / "nuovo.py").write_text("def zebra_stripes() -> int:\n    return 7\n")
        status = None
        for _ in range(100):
            await asyncio.sleep(0.1)
            status = indexer.status.get(uuid.UUID(ws_id))
            if status and status.state == "idle" and status.files == 4:
                break
        assert status is not None and status.files == 4
    finally:
        await watcher.stop()
    hits = (await client.get(f"/workspaces/{ws_id}/search", params={"q": "zebra stripes"})).json()
    assert hits[0]["path"] == "src/nuovo.py"


async def test_changing_embedding_model_rebuilds_the_index(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _workspace(client, project)
    first = await _index(client, ws_id)
    memory = (await client.get("/settings/memory")).json()
    await client.put("/settings/memory", json={**memory, "embedding_model": "nomic-embed-text"})
    before = provider.embedded
    second = await _index(client, ws_id)
    assert second["model"] == "nomic-embed-text" and second["chunks"] == first["chunks"]
    assert provider.embedded - before >= first["chunks"]  # tutto ricalcolato


def test_secret_files_are_never_indexed() -> None:
    for name in (".env", ".env.local", "secrets.yaml", "credentials.json", "server.pem", "id_rsa"):
        assert not is_indexable(name, 10), name
    for name in (".env.example", "tokenizer.py", "auth-token.ts", "README.md"):
        assert is_indexable(name, 10), name


def test_folder_of_projects_respects_nested_gitignore(tmp_path: Path) -> None:
    from app.workspace.files import list_files

    project = tmp_path / "app"
    (project / "data").mkdir(parents=True)
    (project / ".gitignore").write_text("data/\n*.log\n")
    (project / "data" / "private.md").write_text("x")
    (project / "debug.log").write_text("x")
    (project / "main.py").write_text("x")
    (tmp_path / "notes.md").write_text("x")
    assert list_files(tmp_path) == ["app/.gitignore", "app/main.py", "notes.md"]


async def test_answer_based_on_project_context_is_not_rejected(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws_id = await _workspace(client, project)
    await _index(client, ws_id)
    provider.reply = ["La conversione è in src/rates.py:6-8, funzione euro_to_minutes."]
    question = "In quale funzione del codice si converte euro in minutes?"
    events = parse_sse((await client.post("/chat", json={
        "workspace_id": ws_id, "content": question})).text)  # fmt: skip
    assert "escalate" not in [n for n, _ in events] and events[-1][0] == "done"


def test_watcher_ignores_files_that_never_enter_the_index(tmp_path: Path) -> None:
    from watchfiles import Change

    from app.indexer.watcher import _relevant

    (tmp_path / "nuova.cartella").mkdir()
    base = str(tmp_path)
    for name in ("data/app.db-wal", "app.db", "foto.png", "server.log", "node_modules/a.js"):
        assert not _relevant(Change.modified, f"{base}/{name}"), name
    for name in ("src/a.py", "README.md", "Dockerfile", ".gitignore", "nuova.cartella"):
        assert _relevant(Change.modified, f"{base}/{name}"), name
    assert _relevant(Change.deleted, f"{base}/src")  # cartella tolta: i suoi file vanno via
    assert not _relevant(Change.deleted, f"{base}/app.db-shm")


async def test_index_says_what_it_left_out(
    client: httpx.AsyncClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.workspace import files

    ws_id = await _workspace(client, project)
    await _index(client, ws_id)
    status = (await client.get(f"/workspaces/{ws_id}/index")).json()
    assert status["skipped"] == 0 and status["skipped_in"] == []

    (project / "zeta").mkdir()
    (project / "zeta" / "a.py").write_text("x = 1\n")
    (project / "zeta" / "foto.png").write_bytes(b"x")  # non indicizzabile: non conta
    monkeypatch.setattr(files, "MAX_FILES", len(files.list_files(project)) - 2)
    await _index(client, ws_id)
    status = (await client.get(f"/workspaces/{ws_id}/index")).json()
    assert status["skipped"] == 1 and status["skipped_in"] == ["zeta"]
