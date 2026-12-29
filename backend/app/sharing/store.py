"""Impostazioni dei nodi in `app_settings`: cosa condivide il server (e con chi), a quale server è
collegato l'host."""

import hashlib
import secrets
import uuid
from dataclasses import asdict, dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting, utcnow

SHARING_KEY = "sharing"
LINK_KEY = "node_link"
# Riconosce il token di un server dell'utente: i suoi modelli non sono «cloud».
NODE_PREFIX = "aiorch_node_"
# I modelli cloud del server stanno sotto un altro indirizzo e, sull'host, in un altro provider: una
# versione che non li conosce non li vede, invece di prenderli per modelli di casa.
CLOUD_PATH = "/cloud"
CLOUD_SLUG = "server-cloud"
# Come parlano server e host. Si aumenta solo quando una versione non capisce più l'altra;
# chi non lo dice (fino alla 0.3.1) parla la 1.
PROTOCOL = 1
PROTOCOL_HEADER = "X-Orkuzio-Protocol"
DEFAULT_MONTHLY_USD = 5.0
DEFAULT_MONTHLY_TOKENS = 1_000_000


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Host:
    id: str
    name: str
    token_hash: str
    created_at: str
    # Modelli cloud che questo host può usare (riferimenti `@slug/modello`): di serie nessuno.
    cloud_models: list[str] = field(default_factory=list)
    # Tetti del mese: in dollari per i modelli con un prezzo, in token per quelli senza.
    monthly_usd: float = DEFAULT_MONTHLY_USD
    monthly_tokens: int = DEFAULT_MONTHLY_TOKENS


@dataclass
class Sharing:
    enabled: bool = False
    hosts: list[Host] = field(default_factory=list)

    def host_for(self, token: str) -> Host | None:
        given = digest(token)
        return next((h for h in self.hosts if secrets.compare_digest(h.token_hash, given)), None)

    def add_host(self, name: str) -> tuple[Host, str]:
        token = NODE_PREFIX + secrets.token_urlsafe(32)
        host = Host(uuid.uuid4().hex, name, digest(token), utcnow().isoformat())
        self.hosts.append(host)
        return host, token


@dataclass
class Link:
    """Collegamento dell'host: l'indirizzo del server e l'Ollama che c'era prima."""

    url: str
    previous_base_url: str | None


async def _read(session: AsyncSession, key: str) -> dict:
    setting = await session.get(AppSetting, key)
    return setting.value if setting else {}


async def _write(session: AsyncSession, key: str, value: dict) -> None:
    setting = await session.get(AppSetting, key)
    if setting is None:
        session.add(AppSetting(key=key, value=value))
    else:
        setting.value = value


async def load_sharing(session: AsyncSession) -> Sharing:
    value = await _read(session, SHARING_KEY)
    return Sharing(bool(value.get("enabled")), [Host(**h) for h in value.get("hosts", [])])


async def save_sharing(session: AsyncSession, sharing: Sharing) -> None:
    await _write(session, SHARING_KEY, asdict(sharing))
    await session.commit()


async def load_link(session: AsyncSession) -> Link | None:
    value = await _read(session, LINK_KEY)
    return Link(value["url"], value.get("previous_base_url")) if value.get("url") else None


async def save_link(session: AsyncSession, link: Link | None) -> None:
    await _write(session, LINK_KEY, asdict(link) if link else {})
