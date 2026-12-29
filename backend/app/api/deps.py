import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db.session import get_session, get_sessionmaker
from app.indexer.service import Indexer
from app.llm.base import ModelProvider
from app.llm.registry import ModelRegistry
from app.security import auth

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionmakerDep = Annotated[async_sessionmaker[AsyncSession], Depends(get_sessionmaker)]


def get_provider(request: Request) -> ModelProvider:
    return request.app.state.provider


ProviderDep = Annotated[ModelProvider, Depends(get_provider)]


def get_registry(request: Request) -> ModelRegistry:
    registry = request.app.state.provider
    if not isinstance(registry, ModelRegistry):
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Registro modelli non attivo")
    return registry


RegistryDep = Annotated[ModelRegistry, Depends(get_registry)]


def get_indexer_dep(request: Request) -> Indexer:
    indexer = getattr(request.app.state, "indexer", None)
    if indexer is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Indice non disponibile")
    return indexer


IndexerDep = Annotated[Indexer, Depends(get_indexer_dep)]


def reload_watcher(request: Request) -> None:
    watcher = getattr(request.app.state, "watcher", None)
    if watcher is not None:
        watcher.reload()


async def require_token(
    request: Request,
    settings: SettingsDep,
    sessionmaker: SessionmakerDep,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Accesso all'API.

    1. Token statico (AIORCH_API_TOKEN), se impostato: lo aggiunge il proxy di Next.js e lo
       usano i client locali (MCP, script).
    2. Con la password impostata, il browser (le richieste che passano dal proxy) deve avere
       una sessione valida; anche le richieste dirette senza token statico configurato.
    Le route /auth/* (stato e login) restano raggiungibili per poter accedere."""
    if settings.api_token:
        expected = f"Bearer {settings.api_token}"
        if authorization is None or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token mancante o non valido")
    if request.url.path.startswith("/auth/"):
        return
    async with sessionmaker() as session:
        state = await auth.load_state(session)
    if not state.enabled:
        return
    via_proxy = request.headers.get(auth.PROXY_HEADER) == "1"
    if (via_proxy or not settings.api_token) and auth.valid_token(
        request.cookies.get(auth.COOKIE), state
    ) is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Accesso richiesto")
