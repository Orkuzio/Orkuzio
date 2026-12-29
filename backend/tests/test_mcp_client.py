import asyncio
import shutil
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import REPO_ROOT
from app.db.models import McpServer
from app.llm.base import TextDelta, Usage
from app.mcp_client.manager import McpManager, is_remote_url, result_text, set_mcp, tool_name
from app.tools import commands
from tests.conftest import FakeProvider, parse_sse, tool_turn

DEMO = REPO_ROOT / "examples" / "mcp-demo" / "server.py"


@pytest.fixture
async def demo(tmp_path: Path) -> Path:
    """Copia del server di prova (l'agenda si scrive nella cartella temporanea)."""
    target = tmp_path / "mcp-demo"
    target.mkdir()
    shutil.copy(DEMO, target / "server.py")
    shutil.copy(DEMO.with_name("agenda.example.json"), target / "agenda.example.json")
    return target / "server.py"


@pytest.fixture
async def manager(sessionmaker: async_sessionmaker[AsyncSession]) -> AsyncIterator[McpManager]:
    m = McpManager(sessionmaker)
    set_mcp(m)
    yield m
    set_mcp(None)
    await m.aclose()


def test_names_and_privacy() -> None:
    assert tool_name("notion", "search.pages") == "notion__search_pages"
    assert len(tool_name("x" * 24, "y" * 80)) == 64
    assert is_remote_url("https://mcp.notion.com/mcp")
    assert not is_remote_url("http://127.0.0.1:8010/mcp/")
    assert not is_remote_url("http://192.168.1.20:9000/mcp")
    assert not is_remote_url("http://nas.local/mcp")


def test_result_text() -> None:
    from mcp_types import CallToolResult, TextContent

    text, error = result_text(CallToolResult(content=[TextContent(type="text", text="ciao")]))
    assert (text, error) == ("ciao", False)


async def test_stdio_server_tools_and_call(
    client: httpx.AsyncClient, manager: McpManager, demo: Path
) -> None:
    created = await client.post(
        "/mcp-servers",
        json={
            "name": "Agenda",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(demo)],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "ok", body["last_error"]
    tools = {t["name"]: t for t in body["tools"]}
    assert tools["list_events"]["read_only"] and not tools["add_event"]["read_only"]
    text, error = await manager.call(uuid.UUID(body["id"]), "list_events", {"day": "2026-12-02"})
    assert not error and "Dentista" in text


async def test_chat_uses_mcp_tools_with_approval_for_writes(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    manager: McpManager,
    demo: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    await client.post(
        "/mcp-servers",
        json={
            "name": "Agenda",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(demo)],
        },
    )
    # Sola lettura: parte senza chiedere, anche in una chat senza workspace.
    provider.turns = [
        tool_turn("agenda__list_events", day="2026-11-30"),
        [TextDelta("Hai la revisione dello sprint."), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (await client.post("/chat", json={"model": "qwen3:8b", "content": "cosa ho lunedì?"})).text
    )
    names = [n for n, _ in events]
    assert "command_request" not in names
    result = dict(events)["tool_result"]
    assert result["ok"] and "Revisione dello sprint" in result["preview"]
    assert result["display"]["mcp"] is True
    sent = provider.calls[0]["tools"]
    assert any(t["function"]["name"] == "agenda__add_event" for t in sent)

    # Scrittura: chiede conferma, poi esegue.
    provider.turns = [
        tool_turn("agenda__add_event", day="2026-12-03", title="Palestra", time="18:00"),
        [TextDelta("Fatto."), Usage(1, 1, 1)],
    ]
    chat = asyncio.create_task(
        client.post(
            "/chat", json={"model": "qwen3:8b", "content": "segna palestra mercoledì alle 18"}
        )
    )
    for _ in range(300):
        if commands.broker._pending:  # noqa: SLF001
            break
        await asyncio.sleep(0.02)
    request_id = next(iter(commands.broker._pending))  # noqa: SLF001
    await client.post(f"/commands/{request_id}/decide", json={"approve": True})
    events = parse_sse((await chat).text)
    request = dict(events)["command_request"]
    assert request["kind"] == "mcp" and "add_event" in request["command"]
    assert "Aggiunto" in dict(events)["tool_result"]["preview"]
    assert "Palestra" in (demo.parent / "agenda.json").read_text()


async def test_local_only_workspace_hides_remote_servers(
    client: httpx.AsyncClient,
    manager: McpManager,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        session.add(
            McpServer(
                name="Notion",
                slug="notion",
                transport="http",
                url="https://mcp.notion.com/mcp",
                status="ok",
                tools=[{"name": "search", "description": "Cerca", "schema": {}}],
            )
        )
        session.add(
            McpServer(
                name="Casa",
                slug="casa",
                transport="http",
                url="http://192.168.1.5:9000/mcp",
                status="ok",
                tools=[{"name": "luci", "description": "Luci", "schema": {}}],
            )
        )
        await session.commit()
        from app.db.models import Workspace
        from app.mcp_client.tools import mcp_tools

        private = Workspace(name="p", root_path="/tmp", privacy_policy="local_only")
        names = [t.name for t in await mcp_tools(session, private)]
        assert names == ["casa__luci"]
        assert len(await mcp_tools(session, None)) == 2


async def test_unknown_or_broken_server_reports_error(
    client: httpx.AsyncClient, manager: McpManager
) -> None:
    body = (
        await client.post(
            "/mcp-servers",
            json={"name": "Rotto", "transport": "stdio", "command": "/non/esiste/server"},
        )
    ).json()
    assert body["status"] == "error" and "non trovato" in body["last_error"].lower()


async def test_oauth_login_end_to_end(client: httpx.AsyncClient, manager: McpManager) -> None:
    """Login OAuth completo contro il server di prova: registrazione, codice, token, strumenti,
    e riconnessione con i token salvati."""
    import importlib.util
    import socket

    import uvicorn

    spec = importlib.util.spec_from_file_location("oauth_demo", DEMO.with_name("oauth_server.py"))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            module.build(port).streamable_http_app(), port=port, log_level="error", lifespan="on"
        )
    )
    serving = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        body = (
            await client.post(
                "/mcp-servers",
                json={"name": "Protetto", "url": f"http://127.0.0.1:{port}/mcp", "auth": "oauth"},
            )
        ).json()
        assert body["status"] == "auth_required"
        start = await client.post(
            f"/mcp-servers/{body['id']}/oauth/start", json={"origin": "http://localhost:3010"}
        )
        url = start.json()["authorization_url"]
        async with httpx.AsyncClient() as browser:  # il «browser»: segue fino al ritorno
            redirect = (await browser.get(url)).headers["location"]
        assert redirect.startswith("http://localhost:3010/api/mcp-oauth/callback?")
        page = await client.get("/mcp-oauth/callback?" + redirect.split("?", 1)[1])
        assert "Accesso autorizzato" in page.text
        done = (await client.get(f"/mcp-servers/{body['id']}/oauth/wait")).json()
        assert done["status"] == "ok" and done["has_token"]
        assert [t["name"] for t in done["tools"]] == ["whoami"]
        # Nuova connessione con i token salvati, senza login.
        await manager.disconnect(uuid.UUID(body["id"]))
        text, error = await manager.call(uuid.UUID(body["id"]), "whoami", {})
        assert not error and "utente-di-prova" in text
        # «Rifai il login» con token ancora validi: collegato subito, senza finestra.
        again = await client.post(
            f"/mcp-servers/{body['id']}/oauth/start", json={"origin": "http://localhost:3010"}
        )
        assert again.json() == {"connected": 1}
        # Un ritorno con uno stato sconosciuto non fa niente.
        stale = await client.get("/mcp-oauth/callback?code=x&state=sconosciuto")
        assert "non è più in attesa" in stale.text
    finally:
        await manager.aclose()
        server.should_exit = True
        await asyncio.wait_for(serving, 5)
