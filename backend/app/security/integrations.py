"""Integrazioni con programmi esterni (VS Code, Claude Code): il server MCP è spento finché
non lo si abilita dalle impostazioni, e si usa solo con un token.

Il token generato qui si vede una volta sola: se ne conserva l'impronta. Il token statico
(AIORCH_API_TOKEN), se impostato, continua a valere."""

import hashlib
import secrets
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import AppSetting

SETTING_KEY = "integrations"
TOKEN_PREFIX = "aiorch_"


@dataclass
class McpAccess:
    enabled: bool = False
    token_hash: str | None = None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def load(session: AsyncSession) -> McpAccess:
    setting = await session.get(AppSetting, SETTING_KEY)
    value = setting.value if setting else {}
    return McpAccess(bool(value.get("mcp_enabled")), value.get("mcp_token_hash"))


async def save(session: AsyncSession, access: McpAccess) -> None:
    value = {"mcp_enabled": access.enabled, "mcp_token_hash": access.token_hash}
    setting = await session.get(AppSetting, SETTING_KEY)
    if setting is None:
        session.add(AppSetting(key=SETTING_KEY, value=value))
    else:
        setting.value = value
    await session.commit()


def new_token(access: McpAccess) -> str:
    """Genera un token e sostituisce il precedente (che smette di valere)."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    access.token_hash = _digest(token)
    return token


def accepts(access: McpAccess, authorization: str) -> bool:
    scheme, _, token = authorization.partition(" ")
    if scheme != "Bearer" or not token:
        return False
    static = get_settings().api_token
    if static and secrets.compare_digest(token.encode(), static.encode()):
        return True
    return access.token_hash is not None and secrets.compare_digest(
        _digest(token), access.token_hash
    )
