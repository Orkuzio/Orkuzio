"""Model Monitor (piano, fase 4): risorse della macchina, modelli caricati, velocità e costi.

- GPU via NVML (nvidia-ml-py): utilizzo, VRAM, temperatura, potenza; niente se non c'è.
- CPU e RAM via psutil.
- Modelli in memoria per ogni server Ollama (/api/ps): quota in VRAM e scadenza.
- Velocità (tok/s) e costi dai messaggi registrati.
"""

import asyncio
import contextlib
import functools
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psutil
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Message


@dataclass(frozen=True)
class GpuState:
    index: int
    name: str
    utilization: int  # %
    memory_used_mb: int
    memory_total_mb: int
    temperature_c: int | None
    power_w: float | None


@functools.lru_cache
def _nvml() -> Any:
    try:
        import pynvml

        pynvml.nvmlInit()
        return pynvml
    except Exception:  # noqa: BLE001 — niente driver NVIDIA: il monitor mostra solo CPU e RAM
        return None


def gpus() -> list[GpuState]:
    nvml = _nvml()
    if nvml is None:
        return []
    states = []
    with contextlib.suppress(Exception):
        for i in range(nvml.nvmlDeviceGetCount()):
            h = nvml.nvmlDeviceGetHandleByIndex(i)
            memory = nvml.nvmlDeviceGetMemoryInfo(h)
            temperature = power = None
            with contextlib.suppress(Exception):
                temperature = int(nvml.nvmlDeviceGetTemperature(h, nvml.NVML_TEMPERATURE_GPU))
            with contextlib.suppress(Exception):
                power = round(nvml.nvmlDeviceGetPowerUsage(h) / 1000, 1)
            name = nvml.nvmlDeviceGetName(h)
            states.append(GpuState(
                i, (name.decode() if isinstance(name, bytes) else name).removeprefix("NVIDIA "),
                int(nvml.nvmlDeviceGetUtilizationRates(h).gpu), memory.used // 2**20,
                memory.total // 2**20, temperature, power,
            ))  # fmt: skip
    return states


def system() -> dict[str, Any]:
    memory = psutil.virtual_memory()
    return {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "cpu_count": psutil.cpu_count(),
        "ram_used_mb": (memory.total - memory.available) // 2**20,
        "ram_total_mb": memory.total // 2**20,
        "gpus": [asdict(g) for g in gpus()],
    }


async def loaded_models(
    base_url: str, headers: dict[str, str] | None = None
) -> list[dict[str, Any]] | None:
    """Modelli che un server Ollama tiene in memoria in questo momento; None se non risponde."""
    try:
        async with httpx.AsyncClient(timeout=5, headers=headers) as client:
            response = await client.get(f"{base_url.rstrip('/')}/api/ps")
            response.raise_for_status()
    except httpx.HTTPError:
        return None
    out = []
    for m in response.json().get("models", []):
        size, vram = m.get("size") or 0, m.get("size_vram") or 0
        out.append({
            "name": m.get("name") or m.get("model"),
            "size_mb": size // 2**20,
            "vram_mb": vram // 2**20,
            "gpu_percent": round(vram * 100 / size) if size else None,
            "context_length": m.get("context_length"),
            "expires_at": m.get("expires_at"),
        })  # fmt: skip
    return out


async def performance(
    session: AsyncSession, days: int = 7, normalize: Any = lambda ref: ref
) -> list[dict[str, Any]]:
    """Per modello negli ultimi giorni: risposte, token, velocità media e costo. I nomi vecchi
    senza provider (es. `qwen3:8b`) si uniscono a quelli nuovi (`@ollama/qwen3:8b`)."""
    since = datetime.now(UTC) - timedelta(days=days)
    rows = await session.execute(
        select(
            Message.model,
            func.count(),
            func.sum(Message.tokens_in),
            func.sum(Message.tokens_out),
            func.sum(Message.gen_ms),
            func.sum(Message.duration_ms),
            func.sum(Message.cost_usd),
            func.sum(Message.load_ms),
        )
        .where(Message.role == "assistant", Message.model.is_not(None), Message.created_at >= since)
        .group_by(Message.model)
    )
    merged: dict[str, list[float]] = {}
    for model, count, t_in, t_out, gen_ms, duration, cost, load in rows:
        acc = merged.setdefault(normalize(model), [0.0] * 7)
        for i, value in enumerate((count, t_in, t_out, gen_ms, duration, cost, load)):
            acc[i] += float(value or 0)
    out = []
    for model, (count, t_in, t_out, gen_ms, duration, cost, load) in merged.items():
        out.append({
            "model": model, "answers": int(count), "tokens_in": int(t_in),
            "tokens_out": int(t_out),
            # tok/s solo dove si conosce il tempo di generazione (Ollama, OpenAI-compatibili).
            "tokens_per_s": round(t_out * 1000 / gen_ms, 1) if gen_ms else None,
            "avg_duration_ms": int(duration / count) if count else None,
            "load_ms": int(load), "cost_usd": round(cost, 6),
        })  # fmt: skip
    return sorted(out, key=lambda r: -r["answers"])


async def daily_costs(session: AsyncSession, days: int = 30) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = await session.execute(
        select(Message.created_at, Message.cost_usd).where(
            Message.created_at >= since, Message.cost_usd > 0
        )
    )
    totals: dict[str, float] = {}
    for created, cost in rows:
        day = created.date().isoformat()
        totals[day] = totals.get(day, 0) + float(cost or 0)
    today = datetime.now(UTC).date()
    return [
        {
            "day": (d := (today - timedelta(days=i)).isoformat()),
            "cost_usd": round(totals.get(d, 0), 6),
        }
        for i in range(days - 1, -1, -1)
    ]


async def gather_loaded(servers: list[tuple[str, str, dict[str, str]]]) -> list[dict[str, Any]]:
    """[(slug, base_url, headers)] → modelli caricati per server, in parallelo."""
    results = await asyncio.gather(*(loaded_models(url, h) for _, url, h in servers))
    return [{"provider": slug, "base_url": url, "models": models or [],
             "reachable": models is not None}
            for (slug, url, _), models in zip(servers, results, strict=True)]  # fmt: skip
