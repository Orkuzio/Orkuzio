"""Server MCP: spento finché non lo si abilita, poi solo con il token."""

import httpx

from app import mcp_server


async def _ok(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def test_mcp_needs_to_be_enabled_and_a_token(client, sessionmaker, monkeypatch):
    monkeypatch.setattr(mcp_server, "get_sessionmaker", lambda: sessionmaker)
    guard = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_server.AccessGuard(_ok)), base_url="http://mcp"
    )

    async def call(token: str | None) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return (await guard.post("/", headers=headers)).status_code

    assert await call(None) == 403

    enabled = (await client.put("/settings/integrations/mcp", json={"enabled": True})).json()
    token = enabled["token"]
    assert token and enabled["url"].endswith("/mcp/")
    assert await call(None) == 401
    assert await call("sbagliato") == 401
    assert await call(token) == 200

    # Il token non si rilegge; uno nuovo annulla il precedente.
    assert (await client.get("/settings/integrations/mcp")).json()["token"] is None
    fresh = (await client.post("/settings/integrations/mcp/token")).json()["token"]
    assert await call(token) == 401
    assert await call(fresh) == 200

    await client.put("/settings/integrations/mcp", json={"enabled": False})
    assert await call(fresh) == 403
