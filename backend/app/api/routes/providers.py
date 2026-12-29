import re
import uuid

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import RegistryDep, SessionDep
from app.api.schemas import (
    HTTP_KINDS,
    DiscoveredModel,
    DiscoverIn,
    ProviderIn,
    ProviderModel,
    ProviderOut,
    ProviderPatch,
)
from app.db.models import Provider
from app.llm.base import ProviderError
from app.llm.registry import discover as discover_models
from app.llm.registry import split_base_url
from app.security.secrets import decrypt, encrypt
from app.sharing import store

router = APIRouter(prefix="/providers", tags=["providers"])


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return slug or "provider"


def to_out(p: Provider, from_server: bool = False) -> ProviderOut:
    return ProviderOut(
        id=p.id,
        slug=p.slug,
        name=p.name,
        kind=p.kind,  # type: ignore[arg-type]
        base_url=p.base_url,
        has_key=bool(p.api_key_encrypted),
        remote=p.remote,
        enabled=p.enabled,
        models=[ProviderModel(**m) for m in p.models or []],
        models_url=p.models_url,
        from_server=from_server,
    )


async def _get(session: SessionDep, provider_id: uuid.UUID) -> Provider:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Provider non trovato")
    return provider


async def _is_server_link(session: SessionDep, provider: Provider) -> bool:
    """Sull'host questi due portano il token del server: i suoi modelli e quelli cloud."""
    linked = provider.slug in ("ollama", store.CLOUD_SLUG)
    return linked and await store.load_link(session) is not None


async def _get_own(session: SessionDep, provider_id: uuid.UUID) -> Provider:
    """Un provider che si può cambiare da qui: non il collegamento al server."""
    provider = await _get(session, provider_id)
    if await _is_server_link(session, provider):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Questi modelli arrivano dal server: si cambiano da Impostazioni → Server e host",
        )
    return provider


async def _commit_and_reload(session: SessionDep, registry: RegistryDep) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Esiste già un provider con questo slug"
        ) from exc
    await registry.reload(session)


@router.get("", response_model=list[ProviderOut])
async def list_providers(session: SessionDep) -> list[ProviderOut]:
    rows = await session.scalars(select(Provider).order_by(Provider.name))
    return [to_out(p, await _is_server_link(session, p)) for p in rows]


@router.post("", response_model=ProviderOut, status_code=status.HTTP_201_CREATED)
async def create_provider(
    session: SessionDep, registry: RegistryDep, body: ProviderIn
) -> ProviderOut:
    provider = Provider(
        slug=body.slug or slugify(body.name),
        name=body.name.strip(),
        kind=body.kind,
        base_url=body.base_url.strip(),
        api_key_encrypted=encrypt(body.api_key) if body.api_key else None,
        remote=body.remote,
        enabled=body.enabled,
        models=[m.model_dump() for m in body.models],
        models_url=(body.models_url or "").strip() or None,
    )
    session.add(provider)
    await _commit_and_reload(session, registry)
    return to_out(provider)


@router.patch("/{provider_id}", response_model=ProviderOut)
async def update_provider(
    session: SessionDep, registry: RegistryDep, provider_id: uuid.UUID, body: ProviderPatch
) -> ProviderOut:
    provider = await _get_own(session, provider_id)
    if body.name is not None:
        provider.name = body.name.strip()
    if body.base_url is not None:
        provider.base_url = (
            split_base_url(body.base_url) if provider.kind == "openai" else body.base_url.strip()
        )
    if body.models_url is not None:
        provider.models_url = body.models_url.strip() or None
    if body.api_key is not None:
        provider.api_key_encrypted = encrypt(body.api_key) if body.api_key else None
    if body.remote is not None:
        provider.remote = body.remote
    if body.enabled is not None:
        provider.enabled = body.enabled
    if body.models is not None:
        provider.models = [m.model_dump() for m in body.models]
    if provider.kind in HTTP_KINDS and not provider.base_url.startswith(("http://", "https://")):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "base_url deve iniziare con http(s)://"
        )
    if provider.kind not in HTTP_KINDS:
        provider.remote = True
    await _commit_and_reload(session, registry)
    return to_out(provider)


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    session: SessionDep, registry: RegistryDep, provider_id: uuid.UUID
) -> Response:
    await session.delete(await _get_own(session, provider_id))
    await _commit_and_reload(session, registry)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/discover", response_model=list[DiscoveredModel])
async def discover(session: SessionDep, body: DiscoverIn) -> list[DiscoveredModel]:
    """Prova la connessione e restituisce i modelli disponibili (non salva nulla)."""
    base_url, api_key, kind = body.base_url, body.api_key, body.kind
    models_url = body.models_url
    if body.provider_id:
        saved = await _get_own(session, body.provider_id)
        base_url = base_url or saved.base_url
        models_url = saved.models_url if models_url is None else models_url
        kind = kind or saved.kind  # type: ignore[assignment]
        if api_key is None and saved.api_key_encrypted:
            try:
                api_key = decrypt(saved.api_key_encrypted)
            except ValueError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    kind = kind or "openai"
    if not base_url and kind in HTTP_KINDS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Serve base_url o provider_id")
    try:
        models = await discover_models(
            kind, "Provider", base_url or "", api_key, (models_url or "").strip() or None
        )
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return [DiscoveredModel(**vars(m)) for m in models]
