"""Client MCP (piano, evoluzione 3): l'orchestratore usa i server MCP che colleghi.

- **Trasporti:** Streamable HTTP (servizi remoti come Notion, Atlassian, Slack, o server in
  rete) e stdio (un comando locale avviato come processo figlio).
- **Autenticazione:** nessuna, header `Authorization: Bearer …`, oppure OAuth con registrazione
  automatica del client e login nel browser (`oauth.py`). Token e segreti cifrati nel database.
- **Connessioni:** una per server, aperta alla prima chiamata e chiusa dopo `IDLE_S` senza uso.
  Il contesto del client vive in un task dedicato (anyio vuole uscita e ingresso nello stesso
  task); le chiamate arrivano da altri task.
- **Strumenti:** ogni strumento diventa `<slug>__<nome>` per i modelli. Quelli che non si
  dichiarano di sola lettura chiedono conferma all'utente (impostabile per server).
- **Privacy:** i server raggiungibili fuori dalla macchina o dalla rete di casa sono «remoti» e
  non compaiono nei workspace solo locali.
"""

import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import McpServer, utcnow
from app.security import secrets as crypto

log = logging.getLogger(__name__)

SEP = "__"
IDLE_S = 600
CONNECT_TIMEOUT_S = 45
CALL_TIMEOUT_S = 120
RESULT_CHARS = 12_000
# Variabili d'ambiente passate ai server stdio (più quelle impostate per il server).
KEPT_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "USER", "TMPDIR", "NVM_DIR", "XDG_RUNTIME_DIR")


class McpError(RuntimeError):
    pass


class AuthRequired(McpError):  # noqa: N818 — stato, non un guasto
    """Il server vuole il login OAuth: si fa dalle impostazioni."""


class McpUncertain(McpError):  # noqa: N818 — stato, non un guasto
    """La chiamata è partita ma la risposta non è arrivata (tempo scaduto, connessione caduta):
    l'azione può essere avvenuta oppure no."""


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return (slug or "mcp")[:24]


def tool_name(slug: str, tool: str) -> str:
    """Nome per i modelli: [a-zA-Z0-9_-], al massimo 64 caratteri."""
    clean = re.sub(r"[^a-zA-Z0-9_-]", "_", tool)
    return f"{slug}{SEP}{clean}"[:64]


def is_remote_url(url: str) -> bool:
    """Fuori da questa macchina e dalla rete privata: i dati escono di casa."""
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "") or host.endswith((".local", ".lan", ".home.arpa")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True  # un nome pubblico
    return not (ip.is_private or ip.is_loopback or ip.is_link_local)


def server_is_remote(row: McpServer) -> bool:
    return row.transport == "http" and is_remote_url(row.url)


def read_secrets(row: McpServer) -> dict[str, Any]:
    if not row.secrets:
        return {}
    try:
        return json.loads(crypto.decrypt(row.secrets))
    except ValueError:
        return {}


def write_secrets(row: McpServer, values: dict[str, Any]) -> None:
    row.secrets = crypto.encrypt(json.dumps(values)) if values else ""


@dataclass
class ToolInfo:
    server_id: uuid.UUID
    slug: str
    name: str  # nome originale sul server
    description: str
    schema: dict[str, Any]
    read_only: bool


def tool_entries(listed: Any) -> list[dict[str, Any]]:
    """Strumenti di una risposta tools/list in forma salvabile."""
    out = []
    for tool in listed.tools:
        annotations = getattr(tool, "annotations", None)
        read_only = bool(getattr(annotations, "read_only_hint", None) or
                         getattr(annotations, "readOnlyHint", None))  # fmt: skip
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
        out.append({
            "name": tool.name,
            "title": getattr(tool, "title", None) or "",
            "description": (tool.description or "")[:1500],
            "schema": schema if isinstance(schema, dict) else {},
            "read_only": read_only,
        })  # fmt: skip
    return out


def result_text(result: Any) -> tuple[str, bool]:
    """(testo per il modello, è un errore) da un CallToolResult."""
    parts: list[str] = []
    for item in getattr(result, "content", None) or []:
        kind = getattr(item, "type", "")
        if kind == "text":
            parts.append(item.text)
        elif kind == "image":
            parts.append(f"[immagine {getattr(item, 'mime_type', '') or ''}]")
        elif kind == "resource":
            resource = getattr(item, "resource", None)
            text = getattr(resource, "text", None)
            parts.append(text if text else f"[risorsa {getattr(resource, 'uri', '')}]")
        elif kind == "resource_link":
            parts.append(f"[link {getattr(item, 'uri', '')}]")
    structured = getattr(result, "structured_content", None) or getattr(
        result, "structuredContent", None
    )
    if structured and not parts:
        parts.append(json.dumps(structured, ensure_ascii=False, indent=1))
    text = "\n".join(parts).strip() or "(nessun contenuto)"
    if len(text) > RESULT_CHARS:
        text = text[:RESULT_CHARS] + "\n[… risultato tagliato]"
    is_error = bool(getattr(result, "is_error", None) or getattr(result, "isError", None))
    return text, is_error


# --- connessioni -----------------------------------------------------------------------------


@dataclass
class Connection:
    """Client MCP aperto in un task dedicato."""

    server_id: uuid.UUID
    task: asyncio.Task[None] | None = None
    client: Any = None
    ready: asyncio.Future[Any] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    last_used: float = field(default_factory=time.monotonic)

    @property
    def alive(self) -> bool:
        return self.task is not None and not self.task.done() and self.client is not None


def _build_client(row: McpServer, values: dict[str, Any], auth: Any = None) -> Any:
    from mcp import Client, StdioServerParameters
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    from mcp_types import Implementation

    info = Implementation(name="orkuzio", version="0.1.0")
    if row.transport == "stdio":
        env = {k: v for k, v in os.environ.items() if k in KEPT_ENV}
        env.update({str(k): str(v) for k, v in (values.get("env") or {}).items()})
        params = StdioServerParameters(command=row.command, args=list(row.args or []), env=env)
        return Client(params, client_info=info, read_timeout_seconds=CALL_TIMEOUT_S)
    headers = {str(k): str(v) for k, v in (values.get("headers") or {}).items()}
    if row.auth == "bearer" and values.get("token"):
        headers["Authorization"] = f"Bearer {values['token']}"
    http = create_mcp_http_client(headers=headers or None, auth=auth)
    transport = streamable_http_client(row.url, http_client=http)
    return Client(transport, client_info=info, read_timeout_seconds=CALL_TIMEOUT_S)


class McpManager:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self.sessionmaker = sessionmaker
        self.connections: dict[uuid.UUID, Connection] = {}
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._sweeper: asyncio.Task[None] | None = None
        from app.mcp_client.oauth import OAuthFlows

        self.oauth = OAuthFlows(self)

    # --- ciclo di vita ---------------------------------------------------------------------

    def start(self) -> None:
        self._sweeper = asyncio.create_task(self._sweep())

    async def aclose(self) -> None:
        if self._sweeper:
            self._sweeper.cancel()
        for server_id in list(self.connections):
            await self.disconnect(server_id)
        self.oauth.cancel_all()

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()
            for server_id, conn in list(self.connections.items()):
                if now - conn.last_used > IDLE_S:
                    await self.disconnect(server_id)

    async def disconnect(self, server_id: uuid.UUID) -> None:
        conn = self.connections.pop(server_id, None)
        if conn is None or conn.task is None:
            return
        conn.stop.set()
        with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
            await asyncio.wait_for(asyncio.shield(conn.task), 10)
        if not conn.task.done():
            conn.task.cancel()

    async def _row(self, server_id: uuid.UUID) -> McpServer:
        async with self.sessionmaker() as session:
            row = await session.get(McpServer, server_id)
            if row is None:
                raise McpError("Server MCP non trovato")
            session.expunge(row)
            return row

    async def _set_status(
        self, server_id: uuid.UUID, status: str, error: str = "", **extra: Any
    ) -> None:
        async with self.sessionmaker() as session:
            row = await session.get(McpServer, server_id)
            if row is None:
                return
            row.status, row.last_error, row.checked_at = status, error[:2000], utcnow()
            for key, value in extra.items():
                setattr(row, key, value)
            await session.commit()

    async def _open(self, row: McpServer, auth: Any = None) -> Connection:
        """Apre la connessione in un task dedicato e aspetta che sia pronta."""
        values = read_secrets(row)
        if row.auth == "oauth" and auth is None:
            if not (values.get("oauth") or {}).get("tokens"):
                raise AuthRequired("Serve il login: «Collega» nelle impostazioni dei server MCP")
            auth = self.oauth.provider(row, interactive=False)
        conn = Connection(row.id)

        async def hold() -> None:
            try:
                async with _build_client(row, values, auth) as client:
                    conn.client = client
                    if not conn.ready.done():
                        conn.ready.set_result(client)
                    await conn.stop.wait()
            except BaseException as exc:  # noqa: BLE001 — l'errore va a chi aspetta
                if not conn.ready.done():
                    conn.ready.set_exception(
                        exc if isinstance(exc, Exception) else McpError(str(exc))
                    )
                if not isinstance(exc, Exception):
                    raise
            finally:
                conn.client = None

        conn.task = asyncio.create_task(hold())
        try:
            await asyncio.wait_for(asyncio.shield(conn.ready), CONNECT_TIMEOUT_S)
        except TimeoutError as exc:
            conn.stop.set()
            conn.task.cancel()
            raise McpError(f"Il server non risponde entro {CONNECT_TIMEOUT_S} s") from exc
        except Exception as exc:
            raise McpError(_explain(exc)) from exc
        return conn

    async def client(self, server_id: uuid.UUID) -> Any:
        async with self._locks.setdefault(server_id, asyncio.Lock()):
            conn = self.connections.get(server_id)
            if conn is None or not conn.alive:
                row = await self._row(server_id)
                conn = await self._open(row)
                self.connections[server_id] = conn
            conn.last_used = time.monotonic()
            return conn.client

    # --- strumenti -------------------------------------------------------------------------

    async def refresh(self, server_id: uuid.UUID) -> list[dict[str, Any]]:
        """Si collega, legge gli strumenti e li salva. Lo stato del server riflette l'esito."""
        await self.disconnect(server_id)
        try:
            client = await self.client(server_id)
            tools = tool_entries(await client.list_tools())
        except AuthRequired as exc:
            await self._set_status(server_id, "auth_required", str(exc))
            raise
        except Exception as exc:
            message = exc.args[0] if isinstance(exc, McpError) else _explain(exc)
            await self._set_status(server_id, "error", str(message))
            raise McpError(str(message)) from exc
        await self._set_status(server_id, "ok", "", tools=tools)
        return tools

    async def call(
        self, server_id: uuid.UUID, tool: str, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        from mcp.shared.exceptions import MCPError as ProtocolError

        try:
            client = await self.client(server_id)
        except McpError:
            raise
        except Exception as exc:
            # Connessione non riuscita: la chiamata non è partita.
            await self.disconnect(server_id)
            raise McpError(_explain(exc)) from exc
        try:
            result = await asyncio.wait_for(client.call_tool(tool, arguments), CALL_TIMEOUT_S)
        except TimeoutError as exc:
            raise McpUncertain(f"{tool} non ha risposto entro {CALL_TIMEOUT_S} s") from exc
        except (McpError, ProtocolError) as exc:
            # Il server ha risposto con un errore: l'azione non è avvenuta.
            raise McpError(str(exc)) from exc
        except Exception as exc:
            # Connessione caduta durante la chiamata: la prossima ne apre una nuova; l'esito
            # dell'azione non si conosce.
            await self.disconnect(server_id)
            raise McpUncertain(_explain(exc)) from exc
        return result_text(result)

    async def available(
        self, session: AsyncSession, *, local_only: bool
    ) -> list[tuple[McpServer, ToolInfo]]:
        """Strumenti dei server attivi (dall'elenco salvato), filtrati per privacy."""
        rows = await session.scalars(
            select(McpServer).where(McpServer.enabled.is_(True)).order_by(McpServer.name)
        )
        out = []
        for row in rows:
            if local_only and server_is_remote(row):
                continue
            if row.status == "auth_required":
                continue
            for t in row.tools or []:
                if t["name"] in (row.disabled_tools or []):
                    continue
                info = ToolInfo(
                    row.id,
                    row.slug,
                    t["name"],
                    t.get("description", ""),
                    t.get("schema") or {},
                    bool(t.get("read_only")),
                )
                out.append((row, info))
        return out


def _explain(exc: BaseException) -> str:
    """Messaggio leggibile, anche dai gruppi di eccezioni di anyio."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    text = str(exc) or type(exc).__name__
    if isinstance(exc, FileNotFoundError):
        return f"Comando non trovato: {exc.filename or text}"
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status == 401:
        return "Il server rifiuta l'accesso (401): controlla il token o rifai il login"
    return f"{type(exc).__name__}: {text}"[:500]


_manager: McpManager | None = None


def get_mcp() -> McpManager | None:
    return _manager


def set_mcp(manager: McpManager | None) -> None:
    global _manager  # noqa: PLW0603
    _manager = manager
