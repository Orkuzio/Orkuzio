"""Un processo con tempo massimo e output limitato.

L'output si legge man mano e se ne tiene solo la coda: un test che scrive all'infinito non riempie
la memoria. A tempo scaduto (o se il lavoro viene fermato) si chiude tutto il gruppo di processi,
compresi quelli lanciati dal comando.
"""

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
from collections.abc import Awaitable, Callable

CHUNK = 65_536
CUT = "[… inizio tagliato]\n"
WINDOWS = os.name == "nt"
# Caratteri che cmd.exe interpreta anche dentro un argomento passato a un file .cmd/.bat.
CMD_UNSAFE = frozenset('&|<>^%!"\r\n')


def kill_tree(pid: int) -> None:
    """Chiude il processo e tutto ciò che ha lanciato."""
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)
    else:
        os.killpg(pid, signal.SIGKILL)


def resolve_windows(argv: list[str], path: str | None) -> list[str]:
    """Su Windows `npm` è `npm.cmd` e va cercato nel PATH. Un file .cmd passa da cmd.exe: con
    argomenti che cmd interpreterebbe il comando non parte (ValueError)."""
    found = shutil.which(argv[0], path=path)
    if found is None:
        return argv
    batch = found.lower().endswith((".cmd", ".bat"))
    if batch and any(CMD_UNSAFE & set(arg) for arg in argv[1:]):
        raise ValueError(f"Argomenti non ammessi per {argv[0]} su Windows")
    return [found, *argv[1:]]


async def run_limited(
    argv: list[str],
    limit_s: float,
    max_chars: int,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    cleanup: Callable[[], Awaitable[None]] | None = None,
) -> tuple[int | None, str]:
    """(codice d'uscita, ultimi `max_chars` caratteri). Codice None = tempo scaduto.
    `cleanup` ferma ciò che vive fuori dal gruppo (un container)."""
    if WINDOWS:
        argv = resolve_windows(argv, (env or os.environ).get("PATH"))
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    keep = max_chars * 4  # byte: il caso peggiore di UTF-8
    tail = bytearray()
    dropped = False

    async def read() -> None:
        nonlocal dropped
        assert proc.stdout is not None
        while chunk := await proc.stdout.read(CHUNK):
            tail.extend(chunk)
            if len(tail) > keep:
                del tail[:-keep]
                dropped = True

    async def stop() -> None:
        with contextlib.suppress(ProcessLookupError):
            kill_tree(proc.pid)
        if cleanup is not None:
            await cleanup()
        await proc.wait()

    reader = asyncio.create_task(read())
    try:
        async with asyncio.timeout(limit_s):
            await asyncio.shield(reader)
            code: int | None = await proc.wait()
    except TimeoutError:
        await stop()
        # Un processo uscito dal gruppo può tenere aperta la pipe: non lo si aspetta.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(reader, 5)
        code = None
    except asyncio.CancelledError:
        reader.cancel()
        await asyncio.shield(stop())
        raise
    text = tail.decode(errors="replace")
    if dropped or len(text) > max_chars:
        text = CUT + text[-max_chars:]
    return code, text
