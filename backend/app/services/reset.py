"""Reset dei dati dell'app, per ambiti (piano, evoluzione 2).

Ambiti:
- `conversations`: chat, messaggi, allegati delle chat, proposte, comandi eseguiti, storico
  dei lavori al tavolo e memoria delle conversazioni (vettori `turns_*`);
- `memory`: ricordi a lungo termine, entità, relazioni e stato dell'estrazione (`facts_*`);
- `index`: indice dei progetti e della storia git (`chunks_*`, `commits_*`); si rifà da sé;
- `tasks`: attività aperte e chiuse;
- `teams`: tavoli, sezioni, agenti e documenti del tavolo (resta un tavolo predefinito);
- `sandboxes`: copie dei workspace e dipendenze installate per i comandi.

Non si toccano mai: provider e chiavi, impostazioni, password, workspace registrati e i file
dei progetti. Con `backup` si salva tutto prima con scripts/backup.sh.
"""

import asyncio
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Literal

from qdrant_client import AsyncQdrantClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import REPO_ROOT, get_settings
from app.db.models import (
    Attachment,
    CommandRun,
    Conversation,
    EditProposal,
    Entity,
    ExtractionState,
    Fact,
    FactEntity,
    IndexChunk,
    IndexedFile,
    IndexedTurn,
    Job,
    Relation,
    Task,
    Team,
    TeamRun,
    Workspace,
)
from app.services import attachments as attachment_files

log = logging.getLogger(__name__)

Scope = Literal["conversations", "memory", "index", "tasks", "teams", "sandboxes"]
SCOPES: tuple[Scope, ...] = ("conversations", "memory", "index", "tasks", "teams", "sandboxes")
COLLECTIONS: dict[Scope, tuple[str, ...]] = {
    "conversations": ("turns_",),
    "memory": ("facts_",),
    "index": ("chunks_", "commits_"),
}
JOBS: dict[Scope, tuple[str, ...]] = {
    "conversations": ("index_turn", "backfill_turns", "extract_memory"),
    "memory": ("extract_memory",),
    "index": ("index_workspace",),
}
BACKUP_TIMEOUT_S = 900


class ResetError(RuntimeError):
    pass


def run_backup() -> str:
    """Esegue scripts/backup.sh. Restituisce la fine dell'output (dove è stato salvato)."""
    script = REPO_ROOT / "scripts" / "backup.sh"
    try:
        result = subprocess.run(
            [str(script)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=BACKUP_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ResetError(f"Backup non riuscito: {exc}") from exc
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0:
        raise ResetError(f"Backup non riuscito, niente è stato cancellato:\n{output[-1500:]}")
    return output[-500:]


async def _remove_files(session: AsyncSession, where: object) -> int:
    rows = list(await session.scalars(select(Attachment).where(where)))  # type: ignore[arg-type]
    for attachment in rows:
        attachment_files.file_path(attachment).unlink(missing_ok=True)
    return len(rows)


async def _drop_collections(qdrant: AsyncQdrantClient, prefixes: tuple[str, ...]) -> list[str]:
    dropped = []
    for collection in (await qdrant.get_collections()).collections:
        if collection.name.startswith(prefixes):
            await qdrant.delete_collection(collection.name)
            dropped.append(collection.name)
    return dropped


def _clear_sandboxes() -> int:
    base = Path(get_settings().data_dir).expanduser() / "sandboxes"
    found = len(list(base.iterdir())) if base.exists() else 0
    shutil.rmtree(base, ignore_errors=True)
    return found


async def reset(
    sessionmaker: async_sessionmaker[AsyncSession],
    qdrant: AsyncQdrantClient | None,
    scopes: list[Scope],
) -> dict[str, int]:
    """Cancella gli ambiti scelti. Restituisce quante righe/oggetti per voce."""
    from app.indexer.service import get_indexer
    from app.memory.service import get_memory
    from app.services.jobs import get_jobs

    chosen = set(scopes)
    counts: dict[str, int] = {}
    jobs = get_jobs()
    if jobs is not None:
        jobs.paused = True  # niente lavori a metà mentre si cancella
    try:
        async with sessionmaker() as session:
            kinds = {k for s in chosen for k in JOBS.get(s, ())}
            if kinds:
                if jobs is not None:
                    jobs.preempt()
                result = await session.execute(delete(Job).where(Job.kind.in_(kinds)))
                counts["jobs"] = int(getattr(result, "rowcount", 0) or 0)

            if "conversations" in chosen:
                counts["attachments"] = await _remove_files(
                    session, Attachment.conversation_id.is_not(None)
                )
                for model in (EditProposal, CommandRun, IndexedTurn, ExtractionState, TeamRun):
                    await session.execute(delete(model))
                await session.execute(
                    delete(Attachment).where(Attachment.conversation_id.is_not(None))
                )
                result = await session.execute(delete(Conversation))
                counts["conversations"] = int(getattr(result, "rowcount", 0) or 0)

            if "memory" in chosen:
                for model in (FactEntity, Relation, ExtractionState):
                    await session.execute(delete(model))
                # I ricordi si richiamano tra loro (sostituisce): prima si sciolgono i legami.
                await session.execute(update(Fact).values(superseded_by=None))
                result = await session.execute(delete(Fact))
                counts["facts"] = int(getattr(result, "rowcount", 0) or 0)
                await session.execute(delete(Entity))

            if "index" in chosen:
                await session.execute(delete(IndexChunk))
                result = await session.execute(delete(IndexedFile))
                counts["indexed_files"] = int(getattr(result, "rowcount", 0) or 0)
                for workspace in await session.scalars(select(Workspace)):
                    settings = {
                        k: v
                        for k, v in (workspace.settings or {}).items()
                        if not k.startswith("history_")
                    }
                    workspace.settings = settings

            if "tasks" in chosen:
                result = await session.execute(delete(Task))
                counts["tasks"] = int(getattr(result, "rowcount", 0) or 0)

            if "teams" in chosen:
                counts["team_documents"] = await _remove_files(
                    session, Attachment.team_id.is_not(None)
                )
                await session.execute(delete(Attachment).where(Attachment.team_id.is_not(None)))
                result = await session.execute(delete(Team))
                counts["teams"] = int(getattr(result, "rowcount", 0) or 0)
                from app.services.team import default_team

                session.add(default_team("Il mio team", None))

            await session.commit()

        if qdrant is not None:
            prefixes = tuple(p for s in chosen for p in COLLECTIONS.get(s, ()))
            if prefixes:
                dropped = await _drop_collections(qdrant, prefixes)
                counts["collections"] = len(dropped)

        if "sandboxes" in chosen:
            counts["sandboxes"] = await asyncio.to_thread(_clear_sandboxes)

        # Ciò che indice e memoria tengono in memoria (stati, collezioni già create).
        if (indexer := get_indexer()) is not None:
            indexer._collections.clear()  # noqa: SLF001
            if "index" in chosen:
                indexer.status.clear()
        if (memory := get_memory()) is not None and "conversations" in chosen:
            for timer in memory._timers.values():  # noqa: SLF001
                timer.cancel()
            memory._timers.clear()  # noqa: SLF001
    finally:
        if jobs is not None:
            from app.security import policy

            # Con l'arresto di emergenza la coda resta in pausa.
            jobs.paused = policy.stop_active()
    log.warning("Reset eseguito: %s → %s", sorted(chosen), counts)
    return counts
