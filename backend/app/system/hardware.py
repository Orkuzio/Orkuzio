"""Informazioni sull'hardware locale, per mostrare su cosa gira un modello."""

import functools
import shutil
import socket
import subprocess
from urllib.parse import urlparse

LOOPBACK = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


@functools.lru_cache
def gpu_name() -> str | None:
    """Nome della prima GPU NVIDIA (es. "NVIDIA GeForce RTX 5060 Ti"), se c'è nvidia-smi."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    name = out.strip().splitlines()[0].strip() if out.strip() else ""
    return name.removeprefix("NVIDIA ").removeprefix("GeForce ") or None


@functools.lru_cache
def local_addresses() -> frozenset[str]:
    addresses = set(LOOPBACK)
    try:
        hostname = socket.gethostname()
        addresses.add(hostname)
        addresses.update(str(info[4][0]) for info in socket.getaddrinfo(hostname, None))
    except OSError:
        pass
    try:  # gli IP LAN non sempre risultano dal nome host
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        addresses.update(out.split())
    except (OSError, subprocess.SubprocessError):
        pass
    return frozenset(addresses)


_gpu_memory: list[float] = []  # letta una volta: serve a ogni chiamata a un modello locale


def gpu_memory_gb() -> float | None:
    """Memoria della prima GPU NVIDIA in GB, se c'è nvidia-smi."""
    if _gpu_memory:
        return _gpu_memory[0]
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout  # fmt: skip
        _gpu_memory.append(round(int(out.strip().splitlines()[0]) / 1024, 1))
        return _gpu_memory[0]
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def is_this_machine(url: str) -> bool:
    """Vero se il server (es. Ollama) gira su questa macchina: solo allora la GPU è la nostra."""
    host = urlparse(url).hostname or ""
    return host in local_addresses()
