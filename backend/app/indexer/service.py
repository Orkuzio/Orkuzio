"""Indice dei workspace e memoria delle conversazioni passate (piano, fase 2).

- Indice: i file di un workspace (rispettando .gitignore) divisi in pezzi; il vettore di ogni
  pezzo (bge-m3 su Ollama, di default) va in Qdrant, il testo in Postgres. Si aggiorna solo
  ciò che è cambiato (dimensione, data e hash) e un watcher lo tiene al passo con i file.
- Ricerca ibrida: vettori + parole (BM25), fuse con Reciprocal Rank Fusion.
- Memoria delle conversazioni: ogni risposta finale (con la sua domanda) diventa un punto
  cercabile, per richiamare ciò che si è già discusso.

Privacy: con un workspace «solo locale» l'indice usa solo un modello di embedding locale.
"""

import asyncio
import contextlib
import hashlib
import logging
import re
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from qdrant_client import AsyncQdrantClient
from qdrant_client import models as qm
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    AppSetting,
    Conversation,
    IndexChunk,
    IndexedFile,
    IndexedTurn,
    Message,
    Workspace,
)
from app.indexer.chunking import chunk_file, is_indexable
from app.llm.base import ProviderError
from app.services.retrieval import LexicalIndex
from app.workspace import files, git

log = logging.getLogger(__name__)

EMBED_BATCH = 32
RRF_K = 60
CANDIDATES = 24
SETTINGS_KEY = "memory_settings"


@dataclass(frozen=True)
class MemorySettings:
    embedding_model: str = "bge-m3"
    # Indicizza da solo i workspace (all'apertura e quando i file cambiano).
    auto_index: bool = True
    # Mette nel prompt i pezzi del progetto pertinenti alla domanda.
    project_context: bool = True
    # Richiama le conversazioni passate pertinenti.
    conversation_memory: bool = True
    # Estrae fatti, entità e relazioni dalle conversazioni (memoria a lungo termine).
    long_term_memory: bool = True
    # Modello che legge le conversazioni per estrarre i ricordi (locale di default).
    extraction_model: str = "qwen3:8b"
    # Ricordi nuovi estratti dalle conversazioni: confirm (da confermare, non usati finché non
    # li confermi) | use (usati subito, ma in revisione) | off (nessuna revisione).
    review_mode: str = "confirm"


async def load_memory_settings(session: AsyncSession, default_model: str) -> MemorySettings:
    setting = await session.get(AppSetting, SETTINGS_KEY)
    value = setting.value if setting and isinstance(setting.value, dict) else {}
    base = MemorySettings(embedding_model=default_model)
    return MemorySettings(**{**asdict(base), **{k: v for k, v in value.items()
                                                 if k in asdict(base)}})  # fmt: skip


async def save_memory_settings(session: AsyncSession, settings: MemorySettings) -> None:
    setting = await session.get(AppSetting, SETTINGS_KEY)
    if setting is None:
        session.add(AppSetting(key=SETTINGS_KEY, value=asdict(settings)))
    else:
        setting.value = asdict(settings)
    await session.commit()


@dataclass
class IndexStatus:
    state: str = "idle"  # idle | queued | indexing | error
    files: int = 0
    chunks: int = 0
    done: int = 0  # file elaborati nell'aggiornamento in corso
    todo: int = 0
    model: str | None = None
    error: str | None = None
    updated_at: float | None = None
    commits: int = 0  # commit della storia git nell'indice
    # File indicizzabili rimasti fuori perché la cartella supera il limite, e in quali cartelle.
    skipped: int = 0
    skipped_in: list[str] = field(default_factory=list)


HISTORY_FIRST = 500  # al primo giro: gli ultimi 500 commit
HISTORY_NEXT = 300


@dataclass(frozen=True)
class CommitHit:
    hash: str
    subject: str
    date: str
    author: str
    files: list[str]
    score: float


# Peso per tipo di file nella ricerca: documenti e test parlano del codice con più parole del
# codice stesso e tendono a superarlo. Si abbassano, salvo che la domanda li riguardi.
DOC_WEIGHT = 0.75
TEST_WEIGHT = 0.85
DOC_WORDS = re.compile(r"\b(doc\w*|readme|piano|guida|spec(ifica)?|note|changelog|md)\b", re.I)
TEST_WORDS = re.compile(r"\b(test\w*|spec|prova\w*|jest|pytest|vitest)\b", re.I)
DOC_PATH = re.compile(r"(^|/)docs?/|\.(md|mdx|txt|rst|adoc)$", re.I)
TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|[._-](test|spec)\.[a-z]+$|_test\.(py|go)$", re.I
)


def file_weights(query: str) -> Callable[[str], float]:
    docs_ok, tests_ok = bool(DOC_WORDS.search(query)), bool(TEST_WORDS.search(query))

    def weight(path: str) -> float:
        if not tests_ok and TEST_PATH.search(path):
            return TEST_WEIGHT
        if not docs_ok and DOC_PATH.search(path):
            return DOC_WEIGHT
        return 1.0

    return weight


@dataclass(frozen=True)
class Hit:
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    text: str
    score: float
    via: tuple[str, ...] = ()  # "vector", "words"


@dataclass(frozen=True)
class TurnHit:
    conversation_id: str
    title: str
    question: str
    answer: str
    score: float


def _slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", model.lower()).strip("_")


@dataclass
class _Lexical:
    index: LexicalIndex
    chunks: dict[str, IndexChunk] = field(default_factory=dict)


class Indexer:
    def __init__(
        self,
        provider: Any,
        sessionmaker: async_sessionmaker[AsyncSession],
        qdrant: AsyncQdrantClient,
        default_model: str = "bge-m3",
    ) -> None:
        self.provider = provider
        self.sessionmaker = sessionmaker
        self.qdrant = qdrant
        self.default_model = default_model
        self.status: dict[uuid.UUID, IndexStatus] = {}
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._dims: dict[str, int] = {}
        self._collections: set[str] = set()
        self._lexical: dict[uuid.UUID, _Lexical] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._turn_lock = asyncio.Lock()
        # Nei test (SQLite con una sola connessione) la memoria si aggiorna prima di chiudere
        # la risposta invece che in background.
        self.inline_turns = False

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await self.qdrant.close()

    # --- impostazioni e modello ------------------------------------------------------------

    async def settings(self, session: AsyncSession | None = None) -> MemorySettings:
        if session is not None:
            return await load_memory_settings(session, self.default_model)
        async with self.sessionmaker() as s:
            return await load_memory_settings(s, self.default_model)

    def _model_ref(self, model: str) -> str:
        normalize = getattr(self.provider, "normalize", lambda ref: ref)
        return normalize(model)

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for i in range(0, len(texts), EMBED_BATCH):
            vectors += await self.provider.embed(self._model_ref(model), texts[i : i + EMBED_BATCH])
        if vectors:
            self._dims[model] = len(vectors[0])
        return vectors

    async def _collection(self, kind: str, model: str) -> str:
        """Una collezione per tipo e modello: cambiare modello cambia la dimensione dei vettori."""
        name = f"{kind}_{_slug(model)}"
        if name in self._collections:
            return name
        if not await self.qdrant.collection_exists(name):
            dim = self._dims.get(model) or len((await self.embed(model, ["dimensione"]))[0])
            await self.qdrant.create_collection(
                name, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE)
            )
            for key in ("workspace_id", "path", "conversation_id"):
                await self.qdrant.create_payload_index(name, key, qm.PayloadSchemaType.KEYWORD)
        self._collections.add(name)
        return name

    def _check_privacy(self, workspace: Workspace, model: str) -> None:
        remote = getattr(self.provider, "is_remote", lambda ref: False)(self._model_ref(model))
        if remote and workspace.privacy_policy == "local_only":
            raise ProviderError(
                f"Il workspace «{workspace.name}» è solo locale: il modello di embedding "
                f"{model} è remoto. Scegline uno locale nelle impostazioni."
            )

    # --- indicizzazione ----------------------------------------------------------------------

    def schedule(self, workspace_id: uuid.UUID) -> None:
        """Aggiorna l'indice in background (una sola volta anche se richiesto più volte)."""
        from app.services.jobs import get_jobs

        if (jobs := get_jobs()) is not None:  # coda persistente, con le priorità sulla GPU
            self.status.setdefault(workspace_id, IndexStatus()).state = "queued"
            jobs.schedule("index_workspace", {"workspace_id": str(workspace_id)},
                          key=str(workspace_id))  # fmt: skip
            return
        lock = self._locks.setdefault(workspace_id, asyncio.Lock())
        if lock.locked() and self.status.get(workspace_id, IndexStatus()).state == "indexing":
            return
        task = asyncio.create_task(self._safe_index(workspace_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _safe_index(self, workspace_id: uuid.UUID) -> None:
        with contextlib.suppress(Exception):
            await self.index_workspace(workspace_id)

    async def index_workspace(self, workspace_id: uuid.UUID) -> IndexStatus:
        lock = self._locks.setdefault(workspace_id, asyncio.Lock())
        async with lock:
            status = self.status.setdefault(workspace_id, IndexStatus())
            try:
                await self._index(workspace_id, status)
                status.state, status.error = "idle", None
            except Exception as exc:
                status.state, status.error = "error", str(exc)[:500]
                log.warning("Indice del workspace %s non aggiornato: %s", workspace_id, exc)
                raise
            finally:
                status.updated_at = time.time()
            return status

    async def _index(self, workspace_id: uuid.UUID, status: IndexStatus) -> None:
        async with self.sessionmaker() as session:
            workspace = await session.get(Workspace, workspace_id)
            if workspace is None:
                raise ProviderError("Workspace non trovato")
            settings = await self.settings(session)
            model = settings.embedding_model
            self._check_privacy(workspace, model)
            root = Path(workspace.root_path)
            stored_model = (workspace.settings or {}).get("index_model")
            if stored_model and stored_model != model:
                await self._clear(session, workspace_id, stored_model)  # nuovo modello: da capo
            known = {
                f.path: f
                for f in await session.scalars(
                    select(IndexedFile).where(IndexedFile.workspace_id == workspace_id)
                )
            }
        status.state, status.model, status.error = "indexing", model, None

        current: dict[str, tuple[int, int]] = {}
        listed = await asyncio.to_thread(files.list_files, root)
        over = [
            rel
            for rel in await asyncio.to_thread(files.files_over_limit, root, listed)
            if is_indexable(rel, 0)
        ]
        status.skipped = len(over)
        status.skipped_in = list(dict.fromkeys(rel.split("/", 1)[0] for rel in over))[:20]
        for rel in listed:
            try:
                stat = (root / rel).stat()
            except OSError:
                continue
            if is_indexable(rel, stat.st_size):
                current[rel] = (stat.st_size, stat.st_mtime_ns)
        changed = [
            rel
            for rel, (size, mtime) in current.items()
            if rel not in known or (known[rel].size, known[rel].mtime_ns) != (size, mtime)
        ]
        removed = [rel for rel in known if rel not in current]
        status.todo, status.done = len(changed) + len(removed), 0
        collection = await self._collection("chunks", model) if changed or removed else None

        for rel in removed:
            await self._drop_file(workspace_id, rel, collection)
            status.done += 1
        for rel in changed:
            size, mtime = current[rel]
            await self._index_file(workspace_id, root, rel, size, mtime, known.get(rel), model)
            status.done += 1

        async with self.sessionmaker() as session:
            workspace = await session.get(Workspace, workspace_id)
            if workspace is not None and (workspace.settings or {}).get("index_model") != model:
                workspace.settings = {**(workspace.settings or {}), "index_model": model}
            status.files = (
                await session.scalar(
                    select(func.count()).where(IndexedFile.workspace_id == workspace_id)
                )
                or 0
            )
            status.chunks = (
                await session.scalar(
                    select(func.count()).where(IndexChunk.workspace_id == workspace_id)
                )
                or 0
            )
            await session.commit()
        if changed or removed:
            self._lexical.pop(workspace_id, None)
        # Storia git: i commit nuovi entrano nell'indice (non blocca i file se fallisce).
        try:
            status.commits = await self._index_history(workspace_id, root, model)
        except Exception as exc:  # noqa: BLE001
            log.info("Storia git non indicizzata: %s", exc)

    async def _index_file(
        self,
        workspace_id: uuid.UUID,
        root: Path,
        rel: str,
        size: int,
        mtime: int,
        previous: IndexedFile | None,
        model: str,
    ) -> None:
        try:
            data = await asyncio.to_thread((root / rel).read_bytes)
        except OSError:
            return
        sha = hashlib.sha256(data).hexdigest()
        if previous is not None and previous.sha256 == sha:
            # Solo la data è cambiata: niente da ricalcolare.
            async with self.sessionmaker() as session:
                row = await session.get(IndexedFile, (workspace_id, rel))
                if row is not None:
                    row.size, row.mtime_ns = size, mtime
                    await session.commit()
            return
        if files.is_probably_binary(data):
            chunks = []
        else:
            chunks = chunk_file(rel, data.decode("utf-8", errors="replace"))
        collection = await self._collection("chunks", model)
        vectors = await self.embed(
            model, [f"{rel}{' · ' + c.symbol if c.symbol else ''}\n{c.text}" for c in chunks]
        )
        rows = [
            IndexChunk(id=uuid.uuid4(), workspace_id=workspace_id, path=rel,
                       start_line=c.start_line, end_line=c.end_line, symbol=c.symbol,
                       kind=c.kind, text=c.text)
            for c in chunks
        ]  # fmt: skip
        await self._drop_file(workspace_id, rel, collection, keep_record=True)
        if rows:
            await self.qdrant.upsert(collection, points=[
                qm.PointStruct(id=str(r.id), vector=v, payload={
                    "workspace_id": str(workspace_id), "path": rel, "symbol": r.symbol,
                    "start_line": r.start_line, "end_line": r.end_line})
                for r, v in zip(rows, vectors, strict=True)
            ])  # fmt: skip
        async with self.sessionmaker() as session:
            session.add_all(rows)
            record = await session.get(IndexedFile, (workspace_id, rel))
            if record is None:
                session.add(IndexedFile(workspace_id=workspace_id, path=rel, sha256=sha,
                                        size=size, mtime_ns=mtime, chunks=len(rows)))  # fmt: skip
            else:
                record.sha256, record.size, record.mtime_ns = sha, size, mtime
                record.chunks = len(rows)
            await session.commit()

    async def _drop_file(
        self,
        workspace_id: uuid.UUID,
        rel: str,
        collection: str | None,
        *,
        keep_record: bool = False,
    ) -> None:
        if collection:
            await self.qdrant.delete(collection, points_selector=qm.FilterSelector(filter=qm.Filter(
                must=[_match("workspace_id", str(workspace_id)), _match("path", rel)]
            )))  # fmt: skip
        async with self.sessionmaker() as session:
            await session.execute(
                delete(IndexChunk).where(
                    IndexChunk.workspace_id == workspace_id, IndexChunk.path == rel
                )
            )
            if not keep_record:
                await session.execute(
                    delete(IndexedFile).where(
                        IndexedFile.workspace_id == workspace_id, IndexedFile.path == rel
                    )
                )
            await session.commit()

    async def _clear(self, session: AsyncSession, workspace_id: uuid.UUID, model: str) -> None:
        name = f"chunks_{_slug(model)}"
        if await self.qdrant.collection_exists(name):
            await self.qdrant.delete(name, points_selector=qm.FilterSelector(filter=qm.Filter(
                must=[_match("workspace_id", str(workspace_id))]
            )))  # fmt: skip
        await session.execute(delete(IndexChunk).where(IndexChunk.workspace_id == workspace_id))
        await session.execute(delete(IndexedFile).where(IndexedFile.workspace_id == workspace_id))
        await session.commit()
        self._lexical.pop(workspace_id, None)

    async def _collections_of(self, kind: str) -> list[str]:
        found = await self.qdrant.get_collections()
        return [c.name for c in found.collections if c.name.startswith(f"{kind}_")]

    async def forget_conversation(self, conversation_id: uuid.UUID) -> None:
        """Toglie dalla memoria delle conversazioni le risposte di una chat eliminata: i vettori
        contengono anche il testo, che altrimenti tornerebbe nel contesto di altre risposte."""
        selector = qm.FilterSelector(
            filter=qm.Filter(must=[_match("conversation_id", str(conversation_id))])
        )
        for name in await self._collections_of("turns"):
            await self.qdrant.delete(name, points_selector=selector)

    async def prune_orphans(self) -> dict[str, int]:
        """Vettori senza più una riga in Postgres (fonte di verità): risposte di chat eliminate e
        ricordi non più attivi. Restituisce quanti ne ha tolti per tipo."""
        from app.db.models import Fact

        async with self.sessionmaker() as session:
            turns = {str(i) for i in await session.scalars(select(IndexedTurn.message_id))}
            alive = Fact.status.in_(("active", "pending", "archived"))
            facts = {str(i) for i in await session.scalars(select(Fact.id).where(alive))}
        removed: dict[str, int] = {}
        for kind, keep in (("turns", turns), ("facts", facts)):
            count = 0
            for name in await self._collections_of(kind):
                offset = None
                while True:
                    points, offset = await self.qdrant.scroll(
                        name, limit=512, offset=offset, with_payload=False, with_vectors=False
                    )
                    stale = [p.id for p in points if str(p.id) not in keep]
                    if stale:
                        await self.qdrant.delete(
                            name, points_selector=qm.PointIdsList(points=stale)
                        )
                        count += len(stale)
                    if offset is None:
                        break
            removed[kind] = count
        return removed

    async def clear(self, workspace_id: uuid.UUID) -> None:
        async with self._locks.setdefault(workspace_id, asyncio.Lock()), self.sessionmaker() as s:
            workspace = await s.get(Workspace, workspace_id)
            model = (workspace.settings or {}).get("index_model") if workspace else None
            await self._clear(s, workspace_id, model or (await self.settings(s)).embedding_model)
            if workspace is not None:
                workspace.settings = {
                    k: v for k, v in (workspace.settings or {}).items() if k != "index_model"
                }
                await s.commit()
        self.status[workspace_id] = IndexStatus(updated_at=time.time())

    async def read_status(self, workspace_id: uuid.UUID) -> IndexStatus:
        status = self.status.get(workspace_id)
        if status is not None and status.state == "indexing":
            return status
        async with self.sessionmaker() as session:
            files_count = await session.scalar(
                select(func.count()).where(IndexedFile.workspace_id == workspace_id)
            )
            chunks = await session.scalar(
                select(func.count()).where(IndexChunk.workspace_id == workspace_id)
            )
            last = await session.scalar(
                select(func.max(IndexedFile.indexed_at)).where(
                    IndexedFile.workspace_id == workspace_id
                )
            )
            workspace = await session.get(Workspace, workspace_id)
        base = status or IndexStatus()
        base.files, base.chunks = files_count or 0, chunks or 0
        base.commits = int(
            ((workspace.settings or {}) if workspace else {}).get("history_commits") or 0
        )
        base.model = (workspace.settings or {}).get("index_model") if workspace else None
        if base.updated_at is None and last is not None:
            base.updated_at = last.timestamp()
        return base

    # --- storia git -------------------------------------------------------------------------

    async def _index_history(self, workspace_id: uuid.UUID, root: Path, model: str) -> int:
        if not await asyncio.to_thread(git.is_repo, root):
            return 0
        async with self.sessionmaker() as session:
            workspace = await session.get(Workspace, workspace_id)
            settings = dict(workspace.settings or {}) if workspace else {}
        last = settings.get("history_head") if settings.get("history_model") == model else None
        current = await asyncio.to_thread(git.head, root)
        if current is None:
            return int(settings.get("history_commits") or 0)
        if last == current:
            return int(settings.get("history_commits") or 0)
        try:
            commits = await asyncio.to_thread(
                git.log, root, HISTORY_NEXT if last else HISTORY_FIRST, since=last
            )
        except git.GitError:
            # Storia riscritta (rebase, reset): si riparte da capo.
            last = None
            commits = await asyncio.to_thread(git.log, root, HISTORY_FIRST)
        collection = await self._collection("commits", model)
        if commits:
            texts = await asyncio.to_thread(
                lambda: [git.commit_text(c, root=root) for c in commits]
            )
            vectors = await self.embed(model, texts)
            await self.qdrant.upsert(collection, points=[
                qm.PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{workspace_id}:{c.hash}")),
                    vector=v,
                    payload={"workspace_id": str(workspace_id), "hash": c.hash,
                             "subject": c.subject, "date": c.date, "author": c.author,
                             "files": list(c.files[:50])},
                )
                for c, v in zip(commits, vectors, strict=True)
            ])  # fmt: skip
        total = (int(settings.get("history_commits") or 0) if last else 0) + len(commits)
        async with self.sessionmaker() as session:
            workspace = await session.get(Workspace, workspace_id)
            if workspace is not None:
                workspace.settings = {**(workspace.settings or {}), "history_head": current,
                                      "history_model": model, "history_commits": total}  # fmt: skip
                await session.commit()
        return total

    async def search_history(
        self, workspace_id: uuid.UUID, query: str, k: int = 8
    ) -> list[CommitHit]:
        """Commit pertinenti a una domanda («quando abbiamo cambiato il calcolo dell'IVA?»)."""
        async with self.sessionmaker() as session:
            workspace = await session.get(Workspace, workspace_id)
        model = (workspace.settings or {}).get("history_model") if workspace else None
        if not model or not query.strip():
            return []
        found = await self.qdrant.query_points(
            await self._collection("commits", model),
            query=(await self.embed(model, [query]))[0],
            limit=k,
            query_filter=qm.Filter(must=[_match("workspace_id", str(workspace_id))]),
        )
        return [
            CommitHit(str(p.payload.get("hash")), str(p.payload.get("subject")),
                      str(p.payload.get("date")), str(p.payload.get("author")),
                      list(p.payload.get("files") or []), round(p.score, 4))
            for p in found.points
            if p.payload
        ]  # fmt: skip

    # --- ricerca ---------------------------------------------------------------------------

    async def _lexical_index(self, workspace_id: uuid.UUID) -> _Lexical:
        cached = self._lexical.get(workspace_id)
        if cached is not None:
            return cached
        async with self.sessionmaker() as session:
            rows = list(
                await session.scalars(
                    select(IndexChunk).where(IndexChunk.workspace_id == workspace_id)
                )
            )
        docs = [(str(r.id), f"{r.path} {r.symbol or ''}\n{r.text}") for r in rows]
        lexical = _Lexical(await asyncio.to_thread(LexicalIndex, docs),
                           {str(r.id): r for r in rows})  # fmt: skip
        self._lexical[workspace_id] = lexical
        return lexical

    async def search(self, workspace_id: uuid.UUID, query: str, k: int = 8) -> list[Hit]:
        """Ricerca ibrida: per significato (vettori) e per parole esatte (BM25)."""
        if not query.strip():
            return []
        lexical = await self._lexical_index(workspace_id)
        if not lexical.chunks:
            return []
        async with self.sessionmaker() as session:
            workspace = await session.get(Workspace, workspace_id)
        model = (workspace.settings or {}).get("index_model") if workspace else None
        ranks: dict[str, dict[str, int]] = {}
        if model:
            try:
                vector = (await self.embed(model, [query]))[0]
                found = await self.qdrant.query_points(
                    await self._collection("chunks", model), query=vector, limit=CANDIDATES,
                    query_filter=qm.Filter(must=[_match("workspace_id", str(workspace_id))]),
                )  # fmt: skip
                for rank, point in enumerate(found.points):
                    ranks.setdefault(str(point.id), {})["vector"] = rank
            except ProviderError as exc:
                log.info("Ricerca solo per parole (embedding non disponibile): %s", exc)
        for rank, (_, doc_id) in enumerate(lexical.index.search(query, CANDIDATES)):
            ranks.setdefault(doc_id, {})["words"] = rank
        weights = file_weights(query)
        fused = sorted(
            ((sum(1 / (RRF_K + r + 1) for r in by.values())
              * weights(lexical.chunks[doc_id].path), doc_id, tuple(sorted(by)))
             for doc_id, by in ranks.items() if doc_id in lexical.chunks),
            reverse=True,
        )[:k]  # fmt: skip
        return [
            Hit(c.path, c.start_line, c.end_line, c.symbol, c.text, round(score, 4), via)
            for score, doc_id, via in fused
            for c in [lexical.chunks[doc_id]]
        ]

    # --- conversazioni passate ---------------------------------------------------------------

    async def index_turn(self, message_id: uuid.UUID) -> bool:
        """Mette una risposta finale (e la sua domanda) nella memoria delle conversazioni."""
        async with self._turn_lock, self.sessionmaker() as session:
            if await session.get(IndexedTurn, message_id) is not None:
                return False
            answer = await session.get(Message, message_id)
            if answer is None or answer.role != "assistant" or not answer.content.strip():
                return False
            conversation = await session.get(Conversation, answer.conversation_id)
            if conversation is None or conversation.kind != "chat":
                return False
            question = await session.scalar(
                select(Message)
                .where(
                    Message.conversation_id == answer.conversation_id,
                    Message.role == "user",
                    Message.created_at <= answer.created_at,
                )
                .order_by(Message.created_at.desc())
                .limit(1)
            )
            settings = await self.settings(session)
            model = settings.embedding_model
            if conversation.workspace_id:
                workspace = await session.get(Workspace, conversation.workspace_id)
                if workspace is not None:
                    self._check_privacy(workspace, model)
            q = (question.content if question else "")[:2000]
            text = f"Domanda: {q}\nRisposta: {answer.content[:4000]}"
            vector = (await self.embed(model, [text]))[0]
            await self.qdrant.upsert(await self._collection("turns", model), points=[
                qm.PointStruct(id=str(message_id), vector=vector, payload={
                    "conversation_id": str(conversation.id), "title": conversation.title,
                    "workspace_id": str(conversation.workspace_id or ""),
                    "question": q, "answer": answer.content[:4000]})
            ])  # fmt: skip
            session.add(IndexedTurn(message_id=message_id, conversation_id=conversation.id))
            await session.commit()
            return True

    async def remember_turn(self, message_id: uuid.UUID) -> None:
        with contextlib.suppress(Exception):
            if (await self.settings()).conversation_memory:
                await self.index_turn(message_id)

    def schedule_turn(self, message_id: uuid.UUID) -> None:
        from app.services.jobs import get_jobs

        if (jobs := get_jobs()) is not None:
            jobs.schedule("index_turn", {"message_id": str(message_id)}, key=str(message_id))
            return
        task = asyncio.create_task(self.remember_turn(message_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def backfill_turns(self, limit: int = 2_000) -> int:
        """Indicizza le risposte delle conversazioni non ancora in memoria (all'avvio)."""
        async with self.sessionmaker() as session:
            indexed = select(IndexedTurn.message_id)
            rows = await session.execute(
                select(Message.id, Message.tool_calls)
                .join(Conversation, Conversation.id == Message.conversation_id)
                .where(
                    Message.role == "assistant",
                    Message.content != "",
                    Conversation.kind == "chat",
                    Message.id.not_in(indexed),
                )
                .order_by(Message.created_at.desc())
                .limit(limit)
            )
            # tool_calls vuoto può essere NULL o il JSON null: si filtra qui.
            ids = [message_id for message_id, calls in rows if not calls]
        done = 0
        for message_id in ids:
            try:
                done += await self.index_turn(message_id)
            except ProviderError:
                continue
        return done

    async def search_turns(
        self,
        query: str,
        *,
        workspace_id: uuid.UUID | None,
        exclude_conversation: uuid.UUID | None = None,
        k: int = 3,
        min_score: float = 0.0,
    ) -> list[TurnHit]:
        """Conversazioni passate pertinenti: solo dello stesso workspace o senza workspace (così
        il codice di un workspace «solo locale» non finisce in una chat che usa il cloud)."""
        if not query.strip():
            return []
        model = (await self.settings()).embedding_model
        name = f"turns_{_slug(model)}"
        if not await self.qdrant.collection_exists(name):
            return []
        vector = (await self.embed(model, [query]))[0]
        scopes = [""] + ([str(workspace_id)] if workspace_id else [])
        must_not: list[qm.Condition] = (
            [_match("conversation_id", str(exclude_conversation))] if exclude_conversation else []
        )
        found = await self.qdrant.query_points(
            name, query=vector, limit=k, score_threshold=min_score or None,
            query_filter=qm.Filter(
                must=[qm.FieldCondition(key="workspace_id", match=qm.MatchAny(any=scopes))],
                must_not=must_not,
            ),
        )  # fmt: skip
        return [
            TurnHit(str(p.payload.get("conversation_id")), str(p.payload.get("title") or ""),
                    str(p.payload.get("question") or ""), str(p.payload.get("answer") or ""),
                    round(p.score, 4))
            for p in found.points
            if p.payload
        ]  # fmt: skip

    async def workspaces_to_watch(self) -> list[Workspace]:
        async with self.sessionmaker() as session:
            if not (await self.settings(session)).auto_index:
                return []
            return list(await session.scalars(select(Workspace)))


def _match(key: str, value: str) -> qm.FieldCondition:
    return qm.FieldCondition(key=key, match=qm.MatchValue(value=value))


# Indice corrente (impostato all'avvio): lo usano gli strumenti degli agenti e la chat.
_current: Indexer | None = None


def set_indexer(indexer: Indexer | None) -> None:
    global _current  # noqa: PLW0603
    _current = indexer


def get_indexer() -> Indexer | None:
    return _current


def format_hits(hits: Sequence[Hit], budget: int) -> str:
    """Pezzi del progetto per un prompt, con file e righe, entro un budget di caratteri."""
    blocks, used = [], 0
    for hit in hits:
        header = f"--- {hit.path}:{hit.start_line}-{hit.end_line}"
        if hit.symbol:
            header += f" ({hit.symbol})"
        block = f"{header}\n{hit.text}"
        if used + len(block) > budget:
            continue
        blocks.append(block)
        used += len(block)
    return "\n".join(blocks)
