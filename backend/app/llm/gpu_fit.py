"""Quanto contesto sta nella GPU per un modello locale di Ollama.

Oltre, Ollama sposta parte del modello sulla CPU: funziona ma è lento (visto dal vivo:
bonsai-2:27b con 131.072 token, 33,7 GB previsti su una GPU da 16 GB, un minuto e mezzo per un
prompt). Meglio accorciare la conversazione (`routing.compact_for_context`).

Memoria della cache KV per token, come la prevede Ollama: livelli × teste KV × (lunghezza
chiave + valore) × 2 byte (f16), su tutti i livelli (anche nei modelli ibridi, dove in realtà
ne hanno meno: così si resta dalla parte sicura)."""

import shutil
import subprocess
from functools import lru_cache
from typing import Any

from app.agents.routing import CTX_BUCKETS

OVERHEAD_GB = 1.5  # grafo di calcolo, buffer e un piccolo modello di embedding accanto
MIN_CONTEXT = 8_192
KV_BYTES = 2  # f16, il predefinito di Ollama
# Byte per elemento della cache KV secondo OLLAMA_KV_CACHE_TYPE (vale solo con la flash
# attention: senza, Ollama resta a f16).
KV_TYPE_BYTES = {"f16": 2.0, "q8_0": 1.0, "q4_0": 0.5}


def parse_environment(text: str) -> dict[str, str]:
    """`systemctl show -p Environment --value` → variabili (VAR=valore separate da spazi)."""
    env: dict[str, str] = {}
    for item in text.split():
        name, sep, value = item.strip('"').partition("=")
        if sep:
            env[name] = value
    return env


def kv_bytes_from_env(env: dict[str, str]) -> float:
    flash = env.get("OLLAMA_FLASH_ATTENTION", "").lower() in ("1", "true", "yes", "on")
    kind = env.get("OLLAMA_KV_CACHE_TYPE", "f16").lower()
    return KV_TYPE_BYTES.get(kind, 2.0) if flash else 2.0


@lru_cache(maxsize=1)
def local_kv_bytes() -> float:
    """Byte per elemento della cache KV dell'Ollama di questa macchina (dal servizio systemd,
    senza sudo); f16 se non si legge. Si ricalcola al riavvio dell'app."""
    if not shutil.which("systemctl"):
        return 2.0
    try:
        out = subprocess.run(
            ["systemctl", "show", "ollama", "-p", "Environment", "--value"],
            capture_output=True, text=True, timeout=5, check=False,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return 2.0
    return kv_bytes_from_env(parse_environment(out))


def kv_bytes_per_token(model_info: dict[str, Any], element_bytes: float = KV_BYTES) -> int | None:
    """Byte di cache KV per token dai metadati del modello (`/api/show` → model_info)."""

    def value(suffix: str) -> int | None:
        found = [v for k, v in model_info.items() if k.endswith(suffix) and isinstance(v, int)]
        return found[0] if found else None

    layers = value(".block_count")
    heads = value(".attention.head_count_kv") or value(".attention.head_count")
    key = value(".attention.key_length")
    val = value(".attention.value_length")
    if not (layers and heads):
        return None
    if not (key and val):
        embedding, total_heads = value(".embedding_length"), value(".attention.head_count")
        if not (embedding and total_heads):
            return None
        key = val = embedding // total_heads
    return int(layers * heads * (key + val) * element_bytes)


def trained_context(model_info: dict[str, Any]) -> int | None:
    found = [
        v for k, v in model_info.items() if k.endswith(".context_length") and isinstance(v, int)
    ]
    return found[0] if found else None


def context_that_fits(
    model_info: dict[str, Any],
    weights_bytes: int,
    vram_gb: float,
    element_bytes: float = KV_BYTES,
) -> int | None:
    """Il contesto più grande (a scaglioni) che sta nella GPU con i pesi del modello; None se
    i metadati non bastano. Mai sotto MIN_CONTEXT, mai oltre il contesto del modello."""
    per_token = kv_bytes_per_token(model_info, element_bytes)
    if not per_token or vram_gb <= 0:
        return None
    free = vram_gb * 1e9 - weights_bytes - OVERHEAD_GB * 1e9
    tokens = int(free // per_token) if free > 0 else 0
    fitting = [b for b in CTX_BUCKETS if b <= tokens]
    limit = fitting[-1] if fitting else MIN_CONTEXT
    if (trained := trained_context(model_info)) is not None:
        limit = min(limit, max(MIN_CONTEXT, trained))
    return max(MIN_CONTEXT, limit)
