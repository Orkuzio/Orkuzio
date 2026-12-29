"""Profilo del nodo: server (condivide i suoi modelli) o host (usa quelli di un server)."""

import socket
from typing import Any
from urllib.parse import urlparse

import httpx
import psutil
from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from app.api.deps import RegistryDep, SessionDep
from app.api.schemas import (
    CloudModelOut,
    HostCloudIn,
    NodeConnectIn,
    NodeHostIn,
    NodeOut,
    SharedHostOut,
    SharingIn,
)
from app.config import get_settings
from app.db.models import Provider
from app.llm.base import ProviderError
from app.llm.registry import discover
from app.mcp_client.manager import is_remote_url
from app.security.secrets import decrypt, encrypt
from app.sharing import cloud, store

router = APIRouter(prefix="/node", tags=["node"])


# Reti interne di Docker e delle macchine virtuali: da un altro computer non si raggiungono.
VIRTUAL = ("lo", "docker", "br-", "veth", "virbr", "vEthernet", "VMware", "VirtualBox")


def _addresses(port: int) -> list[str]:
    """Indirizzi da dare all'host: IPv4 delle schede di rete vere (e delle VPN)."""
    found = {
        a.address
        for name, entries in psutil.net_if_addrs().items()
        if not name.startswith(VIRTUAL)
        for a in entries
        if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254."))
    }
    return [f"http://{a}:{port}" for a in sorted(found)]


async def _host_out(session: SessionDep, host: store.Host) -> SharedHostOut:
    usd, tokens = await cloud.used(session, host.id)
    return SharedHostOut(
        id=host.id, name=host.name, created_at=host.created_at, cloud_models=host.cloud_models,
        monthly_usd=host.monthly_usd, monthly_tokens=host.monthly_tokens,
        used_usd=round(usd, 4), used_tokens=tokens,
    )  # fmt: skip


async def _out(session: SessionDep, registry: RegistryDep, token: str | None = None) -> NodeOut:
    sharing = await store.load_sharing(session)
    link = await store.load_link(session)
    port = get_settings().share_port
    return NodeOut(
        role="host" if link else "server",
        sharing=sharing.enabled,
        port=port,
        addresses=_addresses(port),
        hosts=[await _host_out(session, h) for h in sharing.hosts],
        cloud_models=[]
        if link
        else [
            CloudModelOut(
                name=m.name, priced=cloud.has_price(m), price_in=m.price_in, price_out=m.price_out
            )
            for m in await cloud.shareable(registry)
        ],
        server_url=link.url if link else None,
        token=token,
    )


@router.get("", response_model=NodeOut)
async def get_node(session: SessionDep, registry: RegistryDep) -> NodeOut:
    return await _out(session, registry)


@router.put("/sharing", response_model=NodeOut)
async def put_sharing(
    session: SessionDep, registry: RegistryDep, request: Request, body: SharingIn
) -> NodeOut:
    if body.enabled and await store.load_link(session):
        raise HTTPException(status.HTTP_409_CONFLICT, "Un nodo host non condivide modelli")
    server = getattr(request.app.state, "sharing", None)
    if server is not None:
        if body.enabled:
            try:
                await server.start()
            except OSError as exc:
                detail = f"La porta {server.port} è occupata da un altro programma"
                raise HTTPException(status.HTTP_409_CONFLICT, detail) from exc
        else:
            await server.stop()
    sharing = await store.load_sharing(session)
    sharing.enabled = body.enabled
    await store.save_sharing(session, sharing)
    return await _out(session, registry)


@router.post("/hosts", response_model=NodeOut, status_code=status.HTTP_201_CREATED)
async def add_host(session: SessionDep, registry: RegistryDep, body: NodeHostIn) -> NodeOut:
    """Nuovo host: il token si vede solo in questa risposta."""
    sharing = await store.load_sharing(session)
    _, token = sharing.add_host(body.name.strip())
    await store.save_sharing(session, sharing)
    return await _out(session, registry, token)


@router.delete("/hosts/{host_id}", response_model=NodeOut)
async def remove_host(session: SessionDep, registry: RegistryDep, host_id: str) -> NodeOut:
    sharing = await store.load_sharing(session)
    sharing.hosts = [h for h in sharing.hosts if h.id != host_id]
    await store.save_sharing(session, sharing)
    return await _out(session, registry)


@router.put("/hosts/{host_id}/cloud", response_model=NodeOut)
async def set_host_cloud(
    session: SessionDep, registry: RegistryDep, host_id: str, body: HostCloudIn
) -> NodeOut:
    """Quali modelli cloud di questo server può usare l'host, e fino a quanto al mese."""
    sharing = await store.load_sharing(session)
    host = next((h for h in sharing.hosts if h.id == host_id), None)
    if host is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Host non trovato")
    known = {m.name for m in await cloud.shareable(registry)}
    if unknown := set(body.cloud_models) - known - set(host.cloud_models):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Modelli che non si possono condividere: {', '.join(sorted(unknown))}",
        )
    host.cloud_models = sorted(set(body.cloud_models) & known)
    host.monthly_usd, host.monthly_tokens = body.monthly_usd, body.monthly_tokens
    await store.save_sharing(session, sharing)
    return await _out(session, registry)


def _server_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Indirizzo non valido: http(s)://nome:porta"
        )
    # Fuori dalla rete di casa il token e i testi viaggerebbero in chiaro. 100.64/10: VPN.
    vpn = parsed.hostname.startswith("100.") or parsed.hostname.endswith(".ts.net")
    if parsed.scheme == "http" and is_remote_url(url) and not vpn:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Da internet serve un indirizzo https://"
        )
    return url


async def _ollama(session: SessionDep) -> Provider:
    provider = await session.scalar(select(Provider).where(Provider.slug == "ollama"))
    if provider is None:
        provider = Provider(
            slug="ollama", name="Ollama", kind="ollama",
            base_url=get_settings().ollama_url, remote=False, enabled=True, models=[],
        )  # fmt: skip
        session.add(provider)
    return provider


def _stored(found: list[Any]) -> list[dict[str, Any]]:
    return [
        {"id": m.id, "capabilities": m.capabilities, "context_length": m.context_length,
         "remote": m.remote, "price_in": m.price_in, "price_out": m.price_out}
        for m in found
        if "completion" in m.capabilities
    ]  # fmt: skip


async def _check_version(url: str, token: str) -> None:
    """Versioni che non si capiscono: meglio dirlo qui che con un errore strano in chat. Chi non
    risponde a questa domanda è una versione vecchia che parla ancora la 1."""
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            response = await http.get(
                f"{url}/orkuzio/version", headers={"Authorization": f"Bearer {token}"}
            )
        protocol = int(response.json()["protocol"]) if response.status_code == 200 else 1
    except httpx.HTTPError as exc:  # spento: inutile aspettare anche la ricerca dei modelli
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Server non raggiunto: {exc}") from exc
    except (ValueError, KeyError, TypeError):
        return
    if protocol != store.PROTOCOL:
        on_server = "Versioni di ORKUZIO non compatibili: aggiorna ORKUZIO sul server"
        here = "Versioni di ORKUZIO non compatibili: aggiorna ORKUZIO su questo computer"
        detail = on_server if protocol < store.PROTOCOL else here
        raise HTTPException(status.HTTP_409_CONFLICT, detail)


async def _discover_cloud(url: str, token: str) -> list[Any]:
    """I modelli cloud che il server concede a questo computer (nessuno se è una versione che
    non li conosce)."""
    try:
        return await discover("ollama", "Server", url + store.CLOUD_PATH, token)
    except ProviderError as exc:
        if "404" in str(exc):
            return []
        raise


async def _save_cloud(session: SessionDep, url: str, token: str, found: list[Any]) -> None:
    """Un provider a parte, remoto: per privacy, conferme e Auto quei modelli sono cloud."""
    provider = await session.scalar(select(Provider).where(Provider.slug == store.CLOUD_SLUG))
    if provider is not None and not provider.base_url.endswith(store.CLOUD_PATH):
        # Uno dell'utente con lo stesso nome: non si tocca.
        if found:
            detail = f"Esiste già un provider «{store.CLOUD_SLUG}»: cambiagli nome"
            raise HTTPException(status.HTTP_409_CONFLICT, detail)
        return
    if not found:
        if provider is not None:
            await session.delete(provider)
        return
    if provider is None:
        provider = Provider(slug=store.CLOUD_SLUG, name="Cloud del server", kind="ollama")
        session.add(provider)
    provider.base_url, provider.api_key_encrypted = url + store.CLOUD_PATH, encrypt(token)
    provider.models, provider.enabled, provider.remote = _stored(found), True, True


@router.put("/connect", response_model=NodeOut)
async def connect(session: SessionDep, registry: RegistryDep, body: NodeConnectIn) -> NodeOut:
    """Diventa host: l'Ollama di questa app punta al server, con il suo token."""
    url = _server_url(body.url)
    token = body.token.strip()
    if not token.startswith(store.NODE_PREFIX):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Il token non è quello di un nodo server (inizia con «aiorch_node_»)",
        )
    if (await store.load_sharing(session)).enabled:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Spegni prima la condivisione dei modelli di questo computer"
        )
    await _check_version(url, token)
    try:  # si prova prima di cambiare qualcosa
        found = await discover("ollama", "Ollama", url, token)
        cloud_found = await _discover_cloud(url, token)
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Server non raggiunto: {exc}") from exc
    provider = await _ollama(session)
    link = await store.load_link(session)
    previous = link.previous_base_url if link else provider.base_url
    provider.base_url, provider.api_key_encrypted = url, encrypt(token)
    provider.models, provider.enabled, provider.remote = _stored(found), True, False
    await _save_cloud(session, url, token, cloud_found)
    await store.save_link(session, store.Link(url, previous))
    await session.commit()
    await registry.reload(session)
    return await _out(session, registry)


@router.post("/refresh", response_model=NodeOut)
async def refresh(session: SessionDep, registry: RegistryDep) -> NodeOut:
    """Rilegge dal server i modelli che concede: li può cambiare in ogni momento."""
    link = await store.load_link(session)
    provider = await _ollama(session)
    if link is None or not provider.api_key_encrypted:
        raise HTTPException(status.HTTP_409_CONFLICT, "Questo computer non è collegato a un server")
    token = decrypt(provider.api_key_encrypted)
    await _check_version(link.url, token)
    try:
        found = await discover("ollama", "Ollama", link.url, token)
        cloud_found = await _discover_cloud(link.url, token)
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Server non raggiunto: {exc}") from exc
    provider.models = _stored(found)
    await _save_cloud(session, link.url, token, cloud_found)
    await session.commit()
    await registry.reload(session)
    return await _out(session, registry)


@router.delete("/connect", response_model=NodeOut)
async def disconnect(session: SessionDep, registry: RegistryDep) -> NodeOut:
    """Torna autonomo: l'Ollama di prima."""
    link = await store.load_link(session)
    if link is None:
        return await _out(session, registry)
    provider = await _ollama(session)
    provider.base_url = link.previous_base_url or get_settings().ollama_url
    provider.api_key_encrypted = None
    try:
        provider.models = _stored(await discover("ollama", "Ollama", provider.base_url, None))
    except ProviderError:
        provider.models = []
    await _save_cloud(session, "", "", [])
    await store.save_link(session, None)
    await session.commit()
    await registry.reload(session)
    return await _out(session, registry)
