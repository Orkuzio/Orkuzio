"""Strumenti MCP come strumenti degli agenti (`<slug>__<nome>`), con conferma e privacy."""

import asyncio
import functools
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import McpServer, Workspace
from app.mcp_client.manager import SEP, AuthRequired, McpError, McpUncertain, get_mcp, tool_name
from app.tools import commands
from app.tools.base import Tool, ToolContext, ToolResult

APPROVAL_TIMEOUT_S = commands.APPROVAL_TIMEOUT_S
MAX_TOOLS = 60  # i modelli locali si confondono con troppi strumenti


def _schema(raw: dict[str, Any]) -> dict[str, Any]:
    schema = dict(raw or {})
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def _needs_approval(policy: str, read_only: bool) -> bool:
    return policy == "always" or (policy == "writes" and not read_only)


async def mcp_tools(session: AsyncSession, workspace: Workspace | None) -> list[Tool]:
    """Strumenti dei server MCP attivi per una conversazione (esclusi i remoti nei workspace
    solo locali)."""
    manager = get_mcp()
    if manager is None:
        return []
    local_only = workspace is not None and workspace.privacy_policy == "local_only"
    tools: list[Tool] = []
    for row, info in await manager.available(session, local_only=local_only):
        description = (info.description or info.name).strip()
        name = tool_name(row.slug, info.name)
        tools.append(
            Tool(
                name,
                f"[{row.name}, server MCP] {description}"[:1200],
                _schema(info.schema),
                functools.partial(run_mcp_tool, name=name),
                writes=not info.read_only,
            )
        )
    return tools[:MAX_TOOLS]


async def _resolve(session: AsyncSession, name: str) -> tuple[McpServer, dict[str, Any]] | None:
    slug = name.split(SEP, 1)[0]
    row = await session.scalar(select(McpServer).where(McpServer.slug == slug))
    if row is None:
        return None
    for tool in row.tools or []:
        if tool_name(row.slug, tool["name"]) == name:
            return row, tool
    return None


async def run_mcp_tool(ctx: ToolContext, args: dict[str, Any], *, name: str = "") -> ToolResult:
    manager = get_mcp()
    found = await _resolve(ctx.session, name) if manager is not None else None
    if manager is None or found is None:
        return ToolResult(f"Strumento MCP sconosciuto: {name}", is_error=True)
    row, tool = found
    display: dict[str, Any] = {"mcp": True, "server": row.name, "tool": tool["name"]}
    if not row.enabled or tool["name"] in (row.disabled_tools or []):
        return ToolResult(f"{row.name}: strumento disattivato dall'utente", display, is_error=True)
    if ctx.workspace is not None and ctx.workspace.privacy_policy == "local_only":
        from app.mcp_client.manager import server_is_remote

        if server_is_remote(row):
            return ToolResult(
                f"{row.name} è un servizio remoto e il workspace è solo locale",
                display,
                is_error=True,
            )

    # Con contenuti esterni nella conversazione ogni chiamata MCP si conferma (policy).
    if ctx.force_approval or _needs_approval(row.approval, bool(tool.get("read_only"))):
        if ctx.unattended:
            return ToolResult(
                f"{row.name} · {tool['name']} va confermato dall'utente: in una routine non c'è "
                "nessuno, non eseguito.",
                display | {"status": "rejected"},
                is_error=True,
            )
        request_id = uuid.uuid4()
        future = commands.broker.wait_for(request_id)
        if ctx.emit is not None:
            preview = json.dumps(args, ensure_ascii=False)
            if ctx.approval_reason:
                preview = f"{ctx.approval_reason}\n{preview}"
            await ctx.emit(
                "command_request",
                {
                    "id": str(request_id),
                    "kind": "mcp",
                    "command": f"{row.name} · {tool['name']}",
                    "reason": preview if len(preview) < 600 else preview[:600] + "…",
                    "cwd": "",
                    "allowed_by": "",
                    "sandbox": False,
                },
            )
        else:
            commands.broker.forget(request_id)
            return ToolResult(
                f"{row.name} · {tool['name']} va confermato dall'utente, qui non si può",
                display,
                is_error=True,
            )
        try:
            approved = await asyncio.wait_for(future, APPROVAL_TIMEOUT_S)
        except TimeoutError:
            commands.broker.forget(request_id)
            return ToolResult("Nessuna risposta dall'utente: non eseguito.", display, is_error=True)
        if not approved:
            display["status"] = "rejected"
            return ToolResult("L'utente ha rifiutato questa azione.", display, is_error=True)
        if ctx.emit is not None:
            await ctx.emit("command_started", {"id": str(request_id), "command": tool["name"]})

    try:
        text, is_error = await manager.call(row.id, tool["name"], args)
    except AuthRequired as exc:
        return ToolResult(f"{row.name}: {exc}", display | {"status": "auth"}, is_error=True)
    except McpUncertain as exc:
        return ToolResult(
            f"{row.name}: {exc}. La richiesta è partita ma la risposta non è arrivata: l'azione "
            "potrebbe essere avvenuta. Verifica prima di ripeterla.",
            display | {"status": "uncertain"},
            is_error=True,
        )
    except McpError as exc:
        return ToolResult(f"{row.name}: {exc}", display | {"status": "error"}, is_error=True)
    display["status"] = "error" if is_error else "done"
    return ToolResult(text, display, is_error=is_error)


async def is_read_only(session: AsyncSession, name: str) -> bool:
    """Lo strumento MCP dichiara di solo lettura (annotazione del server)? Sconosciuto: no."""
    found = await _resolve(session, name) if get_mcp() is not None else None
    return bool(found and found[1].get("read_only"))
