"""Cifratura delle chiavi API salvate nel database (Fernet, chiave in data/secret.key)."""

import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


def _key_path() -> Path:
    return Path(get_settings().data_dir).expanduser() / "secret.key"


@lru_cache
def _fernet() -> Fernet:
    path = _key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # Creato con permessi 600: leggibile solo dall'utente che esegue il backend.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(Fernet.generate_key())
    return Fernet(path.read_bytes().strip())


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError(
            "Impossibile decifrare la chiave API: data/secret.key è cambiato. "
            "Reinserisci la chiave."
        ) from exc
