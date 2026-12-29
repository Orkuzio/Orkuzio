"""Server MCP esterni: elenco, aggiunta, verifica, login OAuth."""

import contextlib
import html
import re
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from app.api.deps import SessionDep
from app.db.models import McpServer
from app.mcp_client.manager import (
    AuthRequired,
    McpError,
    McpManager,
    get_mcp,
    read_secrets,
    server_is_remote,
    slugify,
    write_secrets,
)

router = APIRouter(tags=["mcp"])

Transport = Literal["http", "stdio"]
Auth = Literal["none", "bearer", "oauth"]
Approval = Literal["always", "writes", "never"]


class McpServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    transport: Transport = "http"
    url: str = Field(default="", max_length=2000)
    command: str = Field(default="", max_length=500)
    args: list[str] = Field(default_factory=list, max_length=50)
    auth: Auth = "none"
    # Segreti: None = lascia com'è (in modifica), "" = togli.
    token: str | None = Field(default=None, max_length=8000)
    env: dict[str, str] | None = None
    headers: dict[str, str] | None = None
    approval: Approval = "writes"
    enabled: bool = True
    disabled_tools: list[str] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _check(self) -> "McpServerIn":
        if self.transport == "http":
            if not re.match(r"^https?://", self.url.strip()):
                raise ValueError("Per un server HTTP serve un indirizzo http(s)://…")
        elif not self.command.strip():
            raise ValueError("Per un server locale serve il comando da avviare")
        if self.transport == "stdio" and self.auth == "oauth":
            raise ValueError("OAuth vale solo per i server HTTP")
        return self


class McpToolOut(BaseModel):
    name: str
    title: str = ""
    description: str = ""
    read_only: bool = False


class McpServerOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    transport: str
    url: str
    command: str
    args: list[str]
    auth: str
    approval: str
    enabled: bool
    remote: bool
    status: str
    last_error: str
    has_token: bool
    env_keys: list[str]
    header_keys: list[str]
    tools: list[McpToolOut]
    disabled_tools: list[str]
    checked_at: datetime | None


def _tool(t: dict[str, Any]) -> McpToolOut:
    return McpToolOut(
        name=str(t.get("name", "")),
        title=str(t.get("title") or ""),
        description=str(t.get("description") or ""),
        read_only=bool(t.get("read_only")),
    )


def _out(row: McpServer) -> McpServerOut:
    values = read_secrets(row)
    has_token = bool(values.get("token")) or bool((values.get("oauth") or {}).get("tokens"))
    return McpServerOut(
        id=row.id, name=row.name, slug=row.slug, transport=row.transport, url=row.url,
        command=row.command, args=list(row.args or []), auth=row.auth, approval=row.approval,
        enabled=row.enabled, remote=server_is_remote(row), status=row.status,
        last_error=row.last_error, has_token=has_token,
        env_keys=sorted((values.get("env") or {}).keys()),
        header_keys=sorted((values.get("headers") or {}).keys()),
        tools=[_tool(t) for t in row.tools or []],
        disabled_tools=list(row.disabled_tools or []), checked_at=row.checked_at,
    )  # fmt: skip


def _manager() -> McpManager:
    manager = get_mcp()
    if manager is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Client MCP non attivo")
    return manager


async def _get(session: SessionDep, server_id: uuid.UUID) -> McpServer:
    row = await session.get(McpServer, server_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Server MCP non trovato")
    return row


async def _unique_slug(session: SessionDep, name: str, own: uuid.UUID | None = None) -> str:
    base = slugify(name)
    slug, n = base, 2
    while (other := await session.scalar(select(McpServer).where(McpServer.slug == slug))) and (
        other.id != own
    ):
        slug, n = f"{base[:21]}_{n}", n + 1
    return slug


def _apply(row: McpServer, body: McpServerIn) -> None:
    row.name, row.transport, row.auth = body.name.strip(), body.transport, body.auth
    row.url = body.url.strip() if body.transport == "http" else ""
    row.command = body.command.strip() if body.transport == "stdio" else ""
    row.args = [a for a in body.args if a.strip()] if body.transport == "stdio" else []
    row.approval, row.enabled = body.approval, body.enabled
    row.disabled_tools = body.disabled_tools
    values = read_secrets(row)
    if body.token is not None:
        values["token"] = body.token.strip()
    if body.env is not None:
        values["env"] = {k.strip(): v for k, v in body.env.items() if k.strip()}
    if body.headers is not None:
        values["headers"] = {k.strip(): v for k, v in body.headers.items() if k.strip()}
    if body.auth != "oauth":
        values.pop("oauth", None)
    write_secrets(row, {k: v for k, v in values.items() if v})


@router.get("/mcp-servers", response_model=list[McpServerOut])
async def list_servers(session: SessionDep) -> list[McpServerOut]:
    rows = await session.scalars(select(McpServer).order_by(McpServer.name))
    return [_out(r) for r in rows]


@router.post("/mcp-servers", response_model=McpServerOut, status_code=status.HTTP_201_CREATED)
async def create_server(session: SessionDep, body: McpServerIn) -> McpServerOut:
    row = McpServer(slug=await _unique_slug(session, body.name), transport=body.transport)
    _apply(row, body)
    row.status = "auth_required" if body.auth == "oauth" else "unknown"
    session.add(row)
    await session.commit()
    if body.auth != "oauth" and body.enabled:
        await _try_refresh(row.id)
        await session.refresh(row)
    return _out(row)


@router.put("/mcp-servers/{server_id}", response_model=McpServerOut)
async def update_server(
    session: SessionDep, server_id: uuid.UUID, body: McpServerIn
) -> McpServerOut:
    row = await _get(session, server_id)
    changed = (
        (row.transport, row.url, row.command, list(row.args or []), row.auth)
        != (body.transport, body.url.strip(), body.command.strip(), body.args, body.auth)
        or body.token is not None
        or body.env is not None
        or body.headers is not None
    )
    if body.name.strip() != row.name:
        row.slug = await _unique_slug(session, body.name, row.id)
    _apply(row, body)
    await session.commit()
    if changed:
        await _manager().disconnect(row.id)
        if body.enabled and (body.auth != "oauth" or _out(row).has_token):
            await _try_refresh(row.id)
            await session.refresh(row)
    return _out(row)


@router.delete("/mcp-servers/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_server(session: SessionDep, server_id: uuid.UUID) -> Response:
    row = await _get(session, server_id)
    manager = get_mcp()
    if manager is not None:
        manager.oauth.cancel(row.id)
        await manager.disconnect(row.id)
    await session.delete(row)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _try_refresh(server_id: uuid.UUID) -> None:
    with contextlib.suppress(McpError):  # lo stato del server racconta l'errore
        await _manager().refresh(server_id)


@router.post("/mcp-servers/{server_id}/refresh", response_model=McpServerOut)
async def refresh_server(session: SessionDep, server_id: uuid.UUID) -> McpServerOut:
    await _get(session, server_id)
    await _try_refresh(server_id)
    row = await _get(session, server_id)
    await session.refresh(row)
    return _out(row)


class OAuthStartIn(BaseModel):
    # Origine della pagina (es. http://localhost:3010): il servizio rimanda lì dopo il login.
    origin: str = Field(pattern=r"^https?://[^/\s]+$", max_length=300)


@router.post("/mcp-servers/{server_id}/oauth/start")
async def oauth_start(
    session: SessionDep, server_id: uuid.UUID, body: OAuthStartIn
) -> dict[str, Any]:
    await _get(session, server_id)
    try:
        return await _manager().oauth.start(server_id, f"{body.origin}/api/mcp-oauth/callback")
    except (McpError, AuthRequired) as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


@router.get("/mcp-servers/{server_id}/oauth/wait", response_model=McpServerOut)
async def oauth_wait(session: SessionDep, server_id: uuid.UUID) -> McpServerOut:
    """Aspetta (fino a 25 s) che il login nella finestra finisca, poi lo stato del server."""
    await _manager().oauth.wait(server_id, 25)
    row = await _get(session, server_id)
    await session.refresh(row)
    return _out(row)


PAGE = """<!doctype html><meta charset="utf-8"><title>ORKUZIO</title>
<body style="font:15px system-ui;background:#16171d;color:#eee;display:grid;place-items:center;
height:100vh;margin:0"><div style="text-align:center"><p style="font-size:2rem;margin:0">{icon}</p>
<p>{text}</p><p style="color:#999;font-size:13px">Puoi chiudere questa finestra.</p></div>
<script>try{{window.opener&&window.opener.postMessage({{type:"mcp-oauth",ok:{ok}}},location.origin)}}catch(e){{}}
setTimeout(function(){{window.close()}},{delay})</script></body>"""


@router.get("/mcp-oauth/callback", response_class=HTMLResponse)
async def oauth_callback(request: Request) -> HTMLResponse:
    params = request.query_params
    state = params.get("state") or ""
    manager = get_mcp()
    ok = manager is not None and manager.oauth.finish(
        state, params.get("code"), params.get("error"), params.get("iss")
    )
    if ok and not params.get("error"):
        text, icon = "Accesso autorizzato: sto leggendo gli strumenti del servizio…", "✓"
    elif params.get("error"):
        text = f"Accesso negato: {html.escape(params.get('error_description') or params['error'])}"
        icon = "✕"
    else:
        text, icon = "Questo login non è più in attesa: riprova dalle impostazioni.", "!"
    page = PAGE.format(
        icon=icon, text=text, ok="true" if ok else "false", delay=1500 if ok else 8000
    )
    return HTMLResponse(page)
