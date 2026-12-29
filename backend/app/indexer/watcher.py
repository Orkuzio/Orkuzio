"""Tiene l'indice al passo con i file: quando qualcosa cambia in un workspace, aggiorna solo
quel workspace (l'indicizzazione rilegge solo i file con dimensione o data cambiate)."""

import asyncio
import logging
import uuid
from pathlib import Path

from watchfiles import Change, awatch

from app.indexer.chunking import is_indexable
from app.indexer.service import Indexer

log = logging.getLogger(__name__)

IGNORED_PARTS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build",
                 ".turbo", ".cache", ".idea", ".gradle", "target", ".expo", "coverage"}  # fmt: skip
DEBOUNCE_MS = 2_000


def _relevant(change: Change, path: str) -> bool:
    """Solo ciò che può cambiare l'indice. Visto dal vivo: il database di un'app dentro un
    workspace (`*.db-wal`) faceva ricontrollare tutto fino a 380 volte all'ora."""
    changed = Path(path)
    if IGNORED_PARTS.intersection(changed.parts):
        return False
    if is_indexable(path, 0) or changed.name == ".gitignore":
        return True
    # Una cartella intera aggiunta, spostata o tolta: arriva solo l'evento della cartella.
    if change == Change.deleted:
        return not changed.suffix
    return changed.is_dir()


def _roots(items: list[tuple[str, uuid.UUID]]) -> dict[Path, uuid.UUID]:
    return {Path(root).resolve(): wid for root, wid in items if Path(root).is_dir()}


class Watcher:
    def __init__(self, indexer: Indexer, debounce_ms: int = DEBOUNCE_MS) -> None:
        self.indexer = indexer
        self.debounce_ms = debounce_ms
        self._reload = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def reload(self) -> None:
        """Workspace aggiunti o tolti, o impostazioni cambiate: si riparte con le nuove root."""
        self._reload.set()

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        while True:
            self._reload.clear()
            try:
                workspaces = await self.indexer.workspaces_to_watch()
            except Exception as exc:  # noqa: BLE001 — database non pronto: si riprova
                log.warning("Watcher: %s", exc)
                await asyncio.sleep(10)
                continue
            roots = await asyncio.to_thread(_roots, [(w.root_path, w.id) for w in workspaces])
            if not roots:
                await self._reload.wait()
                continue
            for workspace_id in roots.values():
                self.indexer.schedule(workspace_id)  # all'avvio: recupera i cambiamenti persi
            try:
                async for changes in awatch(
                    *roots, watch_filter=_relevant, debounce=self.debounce_ms,
                    stop_event=self._reload, recursive=True,
                ):  # fmt: skip
                    touched = set()
                    for _, raw in changes:
                        path = Path(raw)
                        for root, workspace_id in roots.items():
                            if path == root or root in path.parents:
                                touched.add(workspace_id)
                    for workspace_id in touched:
                        self.indexer.schedule(workspace_id)
            except Exception as exc:  # noqa: BLE001 — es. cartella sparita: si riparte
                log.warning("Watcher fermo: %s", exc)
                await asyncio.sleep(5)
