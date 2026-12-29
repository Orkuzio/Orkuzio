"""Condivisione dei modelli con altri computer (nodo server).

Un secondo ascolto, separato dall'API, che espone solo l'uso dei modelli di Ollama con la sua
stessa API: l'elenco, le informazioni, la chat e gli embedding. Niente file, conversazioni,
impostazioni, né scarico o cancellazione di modelli. I modelli cloud del server stanno sotto
`/cloud` (vedi `cloud.py`): solo quelli scelti per quell'host, entro il suo tetto. Ogni host ha il
suo token."""

import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Provider
from app.llm.registry import ModelRegistry, model_ref
from app.services.updates import current_version
from app.sharing import cloud, store

log = logging.getLogger(__name__)

# Le richieste possono portare immagini in base64; oltre questo si rifiuta.
MAX_BODY = 32 * 1024 * 1024
TIMEOUT = httpx.Timeout(10.0, read=600.0)


def _is_cloud(model: dict[str, Any]) -> bool:
    name = str(model.get("name") or model.get("model") or "")
    return bool(model.get("remote_host")) or name.endswith((":cloud", "-cloud"))


async def _upstream(session: AsyncSession) -> Provider:
    """L'Ollama di questo computer: un provider locale, senza chiave (non si ricondivide)."""
    rows = list(
        await session.scalars(
            select(Provider)
            .where(Provider.kind == "ollama", Provider.enabled, Provider.remote.is_(False))
            .order_by(Provider.created_at)
        )
    )
    local = [p for p in rows if not p.api_key_encrypted]
    if not local:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Nessun Ollama da condividere")
    return next((p for p in local if p.slug == "ollama"), local[0])


def create_gateway(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ModelRegistry,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def same_protocol(request: Request) -> None:
        given = request.headers.get(store.PROTOCOL_HEADER, "1")
        if given != str(store.PROTOCOL):
            older = not given.isdigit() or int(given) < store.PROTOCOL
            on_host = "Versioni di ORKUZIO non compatibili: aggiorna ORKUZIO sull'host"
            on_server = "Versioni di ORKUZIO non compatibili: aggiorna ORKUZIO sul server"
            raise HTTPException(status.HTTP_426_UPGRADE_REQUIRED, on_host if older else on_server)

    async def known_host(request: Request, any_version: bool = False) -> store.Host:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        async with sessionmaker() as session:
            sharing = await store.load_sharing(session)
        host = sharing.host_for(token) if sharing.enabled and scheme == "Bearer" else None
        if host is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token mancante o non valido")
        if not any_version:
            same_protocol(request)
        return host

    async def authorized(request: Request) -> Provider:
        await known_host(request)
        async with sessionmaker() as session:
            return await _upstream(session)

    def client(provider: Provider) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=provider.base_url, timeout=TIMEOUT, transport=transport)

    async def local_models(provider: Provider, path: str) -> list[dict[str, Any]]:
        async with client(provider) as http:
            response = await http.get(path)
        response.raise_for_status()
        return [m for m in response.json().get("models", []) if not _is_cloud(m)]

    async def body_with_model(request: Request) -> tuple[dict[str, Any], str]:
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Richiesta troppo grande")
        try:
            body = await request.json()
            return body, str(body["model"])
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Richiesta non valida") from exc

    async def body_for_local_model(request: Request, provider: Provider) -> dict[str, Any]:
        body, model = await body_with_model(request)
        names = {m.get("name") for m in await local_models(provider, "/api/tags")}
        if model not in names and f"{model}:latest" not in names:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Modello «{model}» non condiviso")
        return body

    @app.exception_handler(httpx.HTTPError)
    async def unreachable(_: Request, exc: httpx.HTTPError) -> Any:
        log.warning("Ollama non risponde: %s", exc)
        return JSONResponse({"error": "Ollama del server non risponde"}, status_code=502)

    @app.get("/orkuzio/version")
    async def orkuzio_version(request: Request) -> dict[str, Any]:
        """La chiede l'host prima di collegarsi, anche se le versioni non vanno d'accordo."""
        await known_host(request, any_version=True)
        return {"version": current_version(), "protocol": store.PROTOCOL}

    @app.get("/api/version")
    async def version(request: Request) -> Any:
        provider = await authorized(request)
        async with client(provider) as http:
            return (await http.get("/api/version")).json()

    @app.get("/api/tags")
    async def tags(request: Request) -> Any:
        return {"models": await local_models(await authorized(request), "/api/tags")}

    @app.get("/api/ps")
    async def loaded(request: Request) -> Any:
        return {"models": await local_models(await authorized(request), "/api/ps")}

    @app.post("/api/show")
    async def show(request: Request) -> Any:
        provider = await authorized(request)
        body = await body_for_local_model(request, provider)
        async with client(provider) as http:
            response = await http.post("/api/show", json={"model": body["model"]})
        response.raise_for_status()
        # Quanto contesto sta nella GPU del server: l'host non può saperlo da sé.
        limit = await registry.context_limit(model_ref(provider.slug, body["model"]))
        return response.json() | {"aiorch_context_limit": limit}

    @app.post("/api/embed")
    async def embed(request: Request) -> Any:
        provider = await authorized(request)
        body = await body_for_local_model(request, provider)
        async with client(provider) as http:
            response = await http.post("/api/embed", json=body)
        response.raise_for_status()
        return response.json()

    @app.post("/api/chat")
    async def chat(request: Request) -> StreamingResponse:
        provider = await authorized(request)
        body = await body_for_local_model(request, provider)
        http = client(provider)
        try:
            upstream = await http.send(
                http.build_request("POST", "/api/chat", json=body), stream=True
            )
        except httpx.HTTPError:
            await http.aclose()
            raise

        async def relay() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:  # anche se l'host interrompe: Ollama smette di generare
                await upstream.aclose()
                await http.aclose()

        return StreamingResponse(
            relay(),
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "application/x-ndjson"),
        )

    @app.get(f"{store.CLOUD_PATH}/api/tags")
    async def cloud_tags(request: Request) -> Any:
        host = await known_host(request)
        return {"models": [cloud.as_tag(m) for m in await cloud.allowed(registry, host)]}

    @app.post(f"{store.CLOUD_PATH}/api/chat")
    async def cloud_chat(request: Request) -> Any:
        host = await known_host(request)
        body, name = await body_with_model(request)
        models = {cloud.public_name(m.name): m for m in await cloud.allowed(registry, host)}
        if name not in models:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Modello «{name}» non condiviso")
        async with sessionmaker() as session:
            if reason := await cloud.refusal(session, host, models[name]):
                return JSONResponse({"error": reason}, status_code=403)
        try:
            messages = cloud.messages_from(body.get("messages") or [])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Richiesta non valida") from exc
        return StreamingResponse(
            cloud.relay(sessionmaker, registry, host, models[name], messages, body),
            media_type="application/x-ndjson",
        )

    return app


class _Server(uvicorn.Server):
    """Un secondo server nello stesso processo: i segnali restano a quello principale."""

    @contextlib.contextmanager
    def capture_signals(self):  # type: ignore[override]
        yield


class SharingServer:
    def __init__(self, app: FastAPI, host: str, port: int) -> None:
        self.app, self.host, self.port = app, host, port
        self._server: _Server | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """OSError se la porta è occupata."""
        if self.running:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.port))
        except OSError:
            sock.close()
            raise
        config = uvicorn.Config(self.app, lifespan="off", log_level="warning", access_log=False)
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]))

    async def stop(self) -> None:
        if self._server is None or self._task is None:
            return
        self._server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(self._task), 5)
        except TimeoutError:  # una risposta ancora in corso non blocca lo spegnimento
            self._server.force_exit = True
            await self._task
        self._server = self._task = None
