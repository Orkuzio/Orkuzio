"""Accesso con password per l'uso da altri dispositivi (piano, fase 6).

Senza password l'app resta com'è (solo il token statico opzionale). Con la password impostata,
le richieste del browser (arrivano dal proxy di Next.js) richiedono una sessione: un JWT firmato
in un cookie httpOnly, valido 30 giorni. Cambiare la password chiude tutte le sessioni.
Il token statico resta per i client locali (MCP, script).
"""

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import AppSetting

SETTING_KEY = "auth"
COOKIE = "aiorch_session"
SESSION_DAYS = 30
PBKDF2_ROUNDS = 390_000
# Tentativi di accesso falliti tollerati per minuto (contro chi prova password a caso).
MAX_FAILURES_PER_MINUTE = 5
PROXY_HEADER = "x-aiorch-proxy"


def _key_path() -> Path:
    return Path(get_settings().data_dir).expanduser() / "session.key"


def signing_key() -> bytes:
    path = _key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(secrets.token_bytes(48))
    return path.read_bytes()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    except ValueError:
        return False
    return hmac.compare_digest(check.hex(), digest)


@dataclass(frozen=True)
class AuthState:
    enabled: bool = False
    password_hash: str = ""
    # Cresce a ogni cambio di password: i JWT con una versione vecchia non valgono più.
    version: int = 0


# Cache dello stato: si rilegge solo quando cambia (evita una query a ogni richiesta).
_state: AuthState | None = None


async def load_state(session: AsyncSession) -> AuthState:
    global _state  # noqa: PLW0603
    if _state is None:
        setting = await session.get(AppSetting, SETTING_KEY)
        value = setting.value if setting and isinstance(setting.value, dict) else {}
        _state = AuthState(
            bool(value.get("password_hash")),
            str(value.get("password_hash") or ""),
            int(value.get("version") or 0),
        )
    return _state


async def save_state(session: AsyncSession, state: AuthState) -> None:
    global _state  # noqa: PLW0603
    value = {"password_hash": state.password_hash, "version": state.version}
    setting = await session.get(AppSetting, SETTING_KEY)
    if setting is None:
        session.add(AppSetting(key=SETTING_KEY, value=value))
    else:
        setting.value = value
    await session.commit()
    _state = state


def reset_cache() -> None:
    global _state  # noqa: PLW0603
    _state = None


def issue_token(state: AuthState) -> tuple[str, int]:
    expires = int(time.time()) + SESSION_DAYS * 86_400
    token = jwt.encode(
        {
            "sub": "owner",
            "role": "admin",
            "ver": state.version,
            "exp": expires,
            "iat": int(time.time()),
            "jti": secrets.token_hex(8),
        },
        signing_key(),
        algorithm="HS256",
    )
    return token, expires


def valid_token(token: str | None, state: AuthState) -> dict[str, Any] | None:
    if not token:
        return None
    try:
        claims = jwt.decode(token, signing_key(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return claims if claims.get("ver") == state.version else None


class LoginThrottle:
    def __init__(self) -> None:
        self.failures: list[float] = []

    def allowed(self) -> bool:
        now = time.monotonic()
        self.failures = [t for t in self.failures if now - t < 60]
        return len(self.failures) < MAX_FAILURES_PER_MINUTE

    def failed(self) -> None:
        self.failures.append(time.monotonic())


throttle = LoginThrottle()
