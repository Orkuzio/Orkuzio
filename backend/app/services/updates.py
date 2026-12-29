"""Aggiornamenti: c'è una versione più nuova di questa?

Le versioni pubblicate sono le «Releases» del repository pubblico su GitHub: un solo posto per
app desktop e installazione con Docker. Qui si guarda e basta: installa l'app desktop
(electron-updater) o il comando `orkuzio update`. A GitHub non si manda niente
dell'utente, e il controllo si spegne."""

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import REPO_ROOT, get_settings
from app.db.models import AppSetting

KEY = "updates"
FRESH_S = 12 * 3600
# Senza rete o oltre il limite di richieste di GitHub: si riprova prima, non a ogni pagina.
RETRY_S = 15 * 60
MAX_NOTES = 8_000


@dataclass
class Latest:
    version: str | None = None
    notes: str = ""
    url: str | None = None
    error: str | None = None
    checked_at: float = 0.0


_latest: Latest | None = None
_lock = asyncio.Lock()


def current_version() -> str | None:
    """La dice chi avvia il backend; dal repository si legge in `desktop/package.json`."""
    if version := get_settings().app_version:
        return version
    try:
        return str(json.loads((REPO_ROOT / "desktop" / "package.json").read_text())["version"])
    except (OSError, ValueError, KeyError):
        return None


def parse(version: str | None) -> tuple[int, int, int] | None:
    """Solo le versioni stabili (1.2.3): le prove (1.2.3-beta) non si propongono."""
    found = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (version or "").strip())
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def newer(latest: str | None, current: str | None) -> bool:
    a, b = parse(latest), parse(current)
    return bool(a and b and a > b)


async def _ask(transport: httpx.AsyncBaseTransport | None = None) -> Latest:
    settings = get_settings()
    now = time.monotonic()
    try:
        async with httpx.AsyncClient(
            base_url=settings.update_api, timeout=10, transport=transport, follow_redirects=True,
            headers={"User-Agent": "ORKUZIO", "Accept": "application/vnd.github+json"},
        ) as http:  # fmt: skip
            response = await http.get(f"/repos/{settings.update_repo}/releases/latest")
        if response.status_code == 404:  # nessuna versione pubblicata
            return Latest(checked_at=now)
        response.raise_for_status()
        data = response.json()
        version = parse(data.get("tag_name"))
        if version is None:
            return Latest(checked_at=now)
        url = str(data.get("html_url") or "")
        return Latest(
            ".".join(map(str, version)),
            str(data.get("body") or "")[:MAX_NOTES],
            url if url.startswith("https://") else None,
            checked_at=now,
        )
    except (httpx.HTTPError, ValueError, AttributeError):
        return Latest(error="GitHub non risponde: riprova più tardi.", checked_at=now)


async def latest(force: bool = False, transport: httpx.AsyncBaseTransport | None = None) -> Latest:
    global _latest
    async with _lock:
        age = time.monotonic() - _latest.checked_at if _latest else None
        limit = RETRY_S if _latest and _latest.error else FRESH_S
        if _latest is None or force or age is None or age > limit:
            _latest = await _ask(transport)
        return _latest


async def enabled(session: AsyncSession) -> bool:
    setting = await session.get(AppSetting, KEY)
    value: Any = setting.value if setting else {}
    return bool(value.get("check", True)) if isinstance(value, dict) else True


async def set_enabled(session: AsyncSession, check: bool) -> None:
    setting = await session.get(AppSetting, KEY)
    if setting is None:
        session.add(AppSetting(key=KEY, value={"check": check}))
    else:
        setting.value = {"check": check}
    await session.commit()
