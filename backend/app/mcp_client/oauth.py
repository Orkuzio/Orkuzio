"""Login OAuth per i server MCP remoti (Notion, Atlassian, Slack, …).

Il flusso è quello della specifica MCP, fatto dall'SDK (`OAuthClientProvider`): scoperta dei
metadati, registrazione dinamica del client, PKCE, scambio del codice e rinnovo dei token.
Qui c'è solo il raccordo con l'interfaccia web:

1. `start` apre la connessione con un provider «interattivo»: quando l'SDK vuole mandare
   l'utente al login, l'indirizzo arriva all'interfaccia, che lo apre in una finestra;
2. il servizio rimanda il browser a `/api/mcp-oauth/callback?code=…&state=…`; `finish`
   consegna il codice al flusso in attesa, che ottiene i token e legge gli strumenti;
3. token e client registrato restano cifrati nel database (`DbTokenStorage`); le connessioni
   successive li usano e li rinnovano senza chiedere niente.
"""

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)

from app.db.models import McpServer

if TYPE_CHECKING:
    from app.mcp_client.manager import McpManager

log = logging.getLogger(__name__)

LOGIN_TIMEOUT_S = 600
START_WAIT_S = 30


class DbTokenStorage:
    """Token e registrazione del client, cifrati nei segreti del server."""

    def __init__(self, manager: "McpManager", server_id: uuid.UUID) -> None:
        self.manager, self.server_id = manager, server_id

    async def _read(self) -> dict[str, Any]:
        from app.mcp_client.manager import read_secrets

        async with self.manager.sessionmaker() as session:
            row = await session.get(McpServer, self.server_id)
            return (read_secrets(row).get("oauth") or {}) if row else {}

    async def _write(self, key: str, value: dict[str, Any]) -> None:
        from app.mcp_client.manager import read_secrets, write_secrets

        async with self.manager.sessionmaker() as session:
            row = await session.get(McpServer, self.server_id)
            if row is None:
                return
            values = read_secrets(row)
            oauth = dict(values.get("oauth") or {})
            oauth[key] = value
            values["oauth"] = oauth
            write_secrets(row, values)
            await session.commit()

    async def get_tokens(self) -> OAuthToken | None:
        data = (await self._read()).get("tokens")
        return OAuthToken.model_validate(data) if data else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self._write("tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        data = (await self._read()).get("client")
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._write("client", client_info.model_dump(mode="json", exclude_none=True))


@dataclass
class Flow:
    server_id: uuid.UUID
    url: asyncio.Future[str] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    code: asyncio.Future[AuthorizationCodeResult] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    done: asyncio.Future[int] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    state: str | None = None
    task: asyncio.Task[None] | None = None


class OAuthFlows:
    def __init__(self, manager: "McpManager") -> None:
        self.manager = manager
        self._by_state: dict[str, Flow] = {}
        self._by_server: dict[uuid.UUID, Flow] = {}

    def provider(
        self, row: McpServer, *, interactive: bool, flow: Flow | None = None
    ) -> OAuthClientProvider:
        from app.mcp_client.manager import AuthRequired, read_secrets

        redirect = (read_secrets(row).get("oauth") or {}).get("redirect_uri") or (
            "http://localhost:3010/api/mcp-oauth/callback"
        )
        metadata = OAuthClientMetadata(
            client_name="ORKUZIO",
            redirect_uris=[redirect],  # type: ignore[list-item]
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        )

        async def on_redirect(url: str) -> None:
            if not interactive or flow is None:
                raise AuthRequired("Sessione scaduta: rifai il login dalle impostazioni")
            state = (parse_qs(urlparse(url).query).get("state") or [""])[0]
            flow.state = state
            self._by_state[state] = flow
            if not flow.url.done():
                flow.url.set_result(url)

        async def on_callback() -> AuthorizationCodeResult:
            if flow is None:
                raise AuthRequired("Login non avviato")
            return await asyncio.wait_for(asyncio.shield(flow.code), LOGIN_TIMEOUT_S)

        return OAuthClientProvider(
            server_url=row.url,
            client_metadata=metadata,
            storage=DbTokenStorage(self.manager, row.id),
            redirect_handler=on_redirect,
            callback_handler=on_callback,
        )

    async def start(self, server_id: uuid.UUID, redirect_uri: str) -> dict[str, Any]:
        """Avvia il login. {"authorization_url": …} da aprire, oppure {"connected": n strumenti}
        se i token salvati bastano."""
        from app.mcp_client.manager import McpError, read_secrets, tool_entries, write_secrets

        self.cancel(server_id)
        await self.manager.disconnect(server_id)
        async with self.manager.sessionmaker() as session:
            row = await session.get(McpServer, server_id)
            if row is None or row.auth != "oauth":
                raise McpError("Questo server non usa OAuth")
            values = read_secrets(row)
            oauth = dict(values.get("oauth") or {})
            if oauth.get("redirect_uri") != redirect_uri:
                # Indirizzo di ritorno diverso (es. da un altro dispositivo): nuovo client.
                oauth = {"redirect_uri": redirect_uri}
            # I token validi restano: se bastano, il collegamento riesce senza login; se il
            # login parte e viene annullato, il servizio non resta scollegato.
            values["oauth"] = oauth
            write_secrets(row, values)
            await session.commit()
            session.expunge(row)

        flow = Flow(server_id)
        self._by_server[server_id] = flow
        manager = self.manager

        async def run() -> None:
            try:
                conn = await manager._open(row, self.provider(row, interactive=True, flow=flow))  # noqa: SLF001
                manager.connections[server_id] = conn
                tools = tool_entries(await conn.client.list_tools())
                await manager._set_status(server_id, "ok", "", tools=tools)  # noqa: SLF001
                if not flow.done.done():
                    flow.done.set_result(len(tools))
            except Exception as exc:  # noqa: BLE001
                message = str(exc.args[0]) if exc.args else type(exc).__name__
                await manager._set_status(server_id, "auth_required", message)  # noqa: SLF001
                for future in (flow.url, flow.done):
                    if not future.done():
                        future.set_exception(McpError(message))
            finally:
                if flow.state:
                    self._by_state.pop(flow.state, None)
                if self._by_server.get(server_id) is flow:
                    self._by_server.pop(server_id, None)

        flow.task = asyncio.create_task(run())
        finished, _ = await asyncio.wait({flow.url, flow.done}, timeout=START_WAIT_S,
                                         return_when=asyncio.FIRST_COMPLETED)  # fmt: skip
        if not finished:
            self.cancel(server_id)
            raise McpError(f"Il server non ha risposto entro {START_WAIT_S} s")
        if flow.done in finished:
            return {"connected": flow.done.result()}
        return {"authorization_url": flow.url.result()}

    def finish(
        self, state: str, code: str | None, error: str | None = None, iss: str | None = None
    ) -> bool:
        flow = self._by_state.get(state)
        if flow is None or flow.code.done():
            return False
        if error or not code:
            flow.code.set_exception(RuntimeError(f"Login rifiutato: {error or 'nessun codice'}"))
        else:
            flow.code.set_result(AuthorizationCodeResult(code=code, state=state, iss=iss))
        return True

    async def wait(self, server_id: uuid.UUID, wait_s: float) -> int | None:
        """Strumenti trovati quando il login finisce (None se scade l'attesa)."""
        flow = self._by_server.get(server_id)
        if flow is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(flow.done), wait_s)
        except TimeoutError:
            return None

    def cancel(self, server_id: uuid.UUID) -> None:
        flow = self._by_server.pop(server_id, None)
        if flow and flow.task and not flow.task.done():
            flow.task.cancel()
        if flow and flow.state:
            self._by_state.pop(flow.state, None)

    def cancel_all(self) -> None:
        for server_id in list(self._by_server):
            self.cancel(server_id)
        with contextlib.suppress(Exception):
            self._by_state.clear()
