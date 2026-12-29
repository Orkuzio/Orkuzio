"""`python -m app.evals evals/cases.json`: valuta il context engine sui dati reali."""

import asyncio
import sys
from pathlib import Path
from typing import Any

from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.evals import (
    K,
    append_history,
    gate,
    history_path,
    judge_answers,
    load_all_cases,
    load_thresholds,
    read_history,
    run_cases,
)
from app.indexer.service import Indexer
from app.llm.registry import ModelRegistry
from app.memory.service import Memory


async def main(path: str) -> int:
    settings = get_settings()
    registry = ModelRegistry()
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        await registry.reload(session)
    indexer = Indexer(
        registry, sessionmaker, AsyncQdrantClient(url=settings.qdrant_url), settings.embedding_model
    )
    try:
        report = await run_cases(
            load_all_cases(path), sessionmaker, indexer, Memory(indexer, sessionmaker)
        )
        if "--answers" in sys.argv:
            async with sessionmaker() as session:
                from app.indexer.service import load_memory_settings

                model = registry.normalize(
                    (await load_memory_settings(session, settings.embedding_model)).extraction_model
                )
            report = await judge_answers(report, registry, model)
    finally:
        await indexer.aclose()
        await registry.aclose()
    for c in report.cases:
        mark = "ERRORE" if c.error else ("ok " if c.hit else "NO ")
        where = f" [{c.workspace}]" if c.workspace else ""
        print(
            f"{mark} {c.question}{where}  → posizione {c.rank or '-'}"
            + (f"  ({c.error})" if c.error else "")
        )
        if not c.hit and not c.error:
            print(f"     attesi: {c.expected}\n     trovati: {c.found}")
    print(f"\nhit@{K}: {report.hit_rate:.0%}  MRR: {report.mrr:.2f}  ({len(report.cases)} domande)")
    if report.answer_rate is not None:
        print(f"risposte giuste: {report.answer_rate:.0%}")
    base = Path(path).parent
    passed, failures = gate(
        _metrics(report),
        load_thresholds(base / "thresholds.json"),
        read_history(history_path()),
    )
    append_history(history_path(), _entry(report, passed, failures, "make eval"))
    if passed:
        print("Soglie rispettate.")
        return 0
    print("VALUTAZIONE NON SUPERATA:\n  " + "\n  ".join(failures))
    return 1


def _metrics(report: Any) -> dict[str, float | None]:
    return {
        "hit_rate": round(report.hit_rate, 3),
        "mrr": round(report.mrr, 3),
        "answer_rate": report.answer_rate,
    }


def _entry(report: Any, passed: bool, failures: list[str], source: str) -> dict[str, Any]:
    import datetime
    import subprocess

    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    return {
        "at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "commit": commit,
        "source": source,
        "cases": len(report.cases),
        "metrics": _metrics(report),
        "passed": passed,
        "failures": failures,
    }


if __name__ == "__main__":
    files = [a for a in sys.argv[1:] if not a.startswith("--")]
    sys.exit(asyncio.run(main(files[0] if files else "../evals/cases.json")))
