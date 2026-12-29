import asyncio
import os
import sys
from pathlib import Path

import pytest

from app.sandbox import runner
from app.tools.process import CUT, run_limited

FOREVER = "import time; time.sleep(60)"


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        return False


async def test_output_keeps_only_the_end() -> None:
    code, text = await run_limited(
        [sys.executable, "-c", "print('a' * 3_000_000 + 'FINE')"], 30, 100
    )
    assert code == 0 and text.startswith(CUT) and text.endswith("FINE\n")
    assert len(text) == len(CUT) + 100


async def test_a_timeout_stops_the_children_too(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    script = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', {FOREVER!r}])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "print('partito', flush=True)\n"
        "time.sleep(60)\n"
    )
    cleaned: list[bool] = []

    async def cleanup() -> None:
        cleaned.append(True)

    code, text = await run_limited(
        [sys.executable, "-c", script], 2, 1000, env=dict(os.environ), cleanup=cleanup
    )
    assert code is None and "partito" in text and cleaned == [True]
    await asyncio.sleep(0.1)
    assert not _alive(int(pidfile.read_text()))


async def test_stopping_the_job_runs_the_cleanup() -> None:
    cleaned: list[bool] = []

    async def cleanup() -> None:
        cleaned.append(True)

    task = asyncio.create_task(
        run_limited([sys.executable, "-c", FOREVER], 60, 100, cleanup=cleanup)
    )
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned == [True]


async def test_containers_get_a_name_to_be_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    async def fake(argv: list[str], limit_s: float, max_chars: int, **kwargs: object):
        seen.append(argv)
        return 0, ""

    monkeypatch.setattr(runner, "run_limited", fake)
    await runner._run(["docker", "run", "--rm", "img"], 5)
    await runner._run(["docker", "run", "-d", "--name", "db", "img"], 5)
    assert seen[0][2] == "--name" and "none" in seen[0]
    assert seen[1].count("--name") == 1
