"""Memoria a lungo termine e knowledge graph (piano, fase 3).

- Fatti strutturati (tipo, soggetto, contenuto, fonte, confidenza) con vettore in Qdrant.
- Un fatto nuovo che contraddice uno vecchio lo sostituisce: il vecchio resta come storico.
- Duplicati quasi identici non vengono salvati due volte.
- Entità e relazioni in Postgres; i fatti citano le entità che riguardano.
- L'estrazione parte quando una conversazione resta ferma per un po' (o su richiesta), con un
  modello locale; nei workspace solo locali un modello remoto non legge mai le conversazioni.

Ambito (privacy): i fatti di un workspace tornano solo in quel workspace; quelli senza
workspace (profilo, preferenze) ovunque.
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from qdrant_client import models as qm
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    Conversation,
    Entity,
    ExtractionState,
    Fact,
    FactEntity,
    Message,
    Relation,
    Workspace,
    utcnow,
)
from app.indexer.service import Indexer, _match
from app.llm.base import ChatMessage, ProviderError, TextDelta
from app.memory.extraction import (
    Extraction,
    KnownFact,
    entity_key,
    extraction_messages,
    parse_extraction,
    transcript,
)

log = logging.getLogger(__name__)

DUPLICATE_SCORE = 0.92
RECALL_MIN_SCORE = 0.45
EXTRACTION_DELAY_S = 90.0
KNOWN_FACTS_FOR_EXTRACTION = 12
PROFILE_LIMIT = 12


# Tipi di ricordo che valgono in ogni workspace (chi è l'utente, come preferisce lavorare).
GLOBAL_KINDS = ("profile", "preference")


def visible(fact: Fact, workspace_id: uuid.UUID | None) -> bool:
    """La stessa regola di `_scope`, per i ricordi già caricati (ricerca per somiglianza)."""
    if workspace_id is None:
        return fact.workspace_id is None
    return fact.workspace_id == workspace_id or (fact.workspace_id is None and fact.is_global)


@dataclass(frozen=True)
class Recalled:
    fact: Fact
    score: float


@dataclass(frozen=True)
class GraphLine:
    source: str
    kind: str
    target: str


class Memory:
    def __init__(self, indexer: Indexer, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self.indexer = indexer
        self.provider = indexer.provider
        self.sessionmaker = sessionmaker
        self._timers: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._extracting: set[uuid.UUID] = set()
        self._lock = asyncio.Lock()
        self.delay_s = EXTRACTION_DELAY_S
        # Nei test si spegne: ogni estrazione è una chiamata in più al modello.
        self.auto_extract = True

    # --- fatti ----------------------------------------------------------------------------

    async def _model(self) -> str:
        return (await self.indexer.settings()).embedding_model

    async def _collection(self) -> str:
        return await self.indexer._collection("facts", await self._model())  # noqa: SLF001

    async def _vector(self, text: str) -> list[float]:
        return (await self.indexer.embed(await self._model(), [text]))[0]

    async def _upsert_vector(self, fact: Fact) -> None:
        vector = await self._vector(
            f"{fact.subject}: {fact.content}" if fact.subject else fact.content
        )
        await self.indexer.qdrant.upsert(
            await self._collection(),
            points=[
                qm.PointStruct(
                    id=str(fact.id),
                    vector=vector,
                    payload={"workspace_id": str(fact.workspace_id or ""), "kind": fact.kind},
                )
            ],
        )

    async def _drop_vector(self, fact_id: uuid.UUID) -> None:
        with contextlib.suppress(Exception):
            await self.indexer.qdrant.delete(
                await self._collection(), points_selector=qm.PointIdsList(points=[str(fact_id)])
            )

    async def _similar(
        self, text: str, workspace_id: uuid.UUID | None, k: int, *, exact_scope: bool = False
    ) -> list[tuple[str, float]]:
        scopes = (
            [str(workspace_id or "")]
            if exact_scope
            else ([""] + ([str(workspace_id)] if workspace_id else []))
        )
        found = await self.indexer.qdrant.query_points(
            await self._collection(),
            query=await self._vector(text),
            limit=k,
            query_filter=qm.Filter(
                must=[qm.FieldCondition(key="workspace_id", match=qm.MatchAny(any=scopes))]
            ),
        )
        return [(str(p.id), p.score) for p in found.points]

    async def add_fact(
        self,
        content: str,
        *,
        kind: str = "fact",
        subject: str = "",
        workspace_id: uuid.UUID | None = None,
        conversation_id: uuid.UUID | None = None,
        source: str = "conversation",
        confidence: float = 0.7,
        replaces: uuid.UUID | None = None,
        pinned: bool = False,
        entities: Sequence[str] = (),
        review: bool | None = None,
        details: dict[str, Any] | None = None,
        is_global: bool | None = None,
    ) -> Fact | None:
        """Salva un fatto. None se era già noto (in quel caso il vecchio si rafforza).

        `review` (None = secondo le impostazioni): i ricordi non scritti dall'utente entrano
        da confermare (non usati) o in revisione (usati); confermati, sostituiscono `replaces`."""
        if review is None:
            review = source != "user"
        mode = (await self.indexer.settings()).review_mode if review else "off"
        pending = mode == "confirm"
        async with self._lock:
            if replaces is None:
                for fact_id, score in await self._similar(
                    content, workspace_id, 1, exact_scope=True
                ):
                    if score >= DUPLICATE_SCORE:
                        async with self.sessionmaker() as session:
                            old = await session.get(Fact, uuid.UUID(fact_id))
                            if old is not None and old.status in ("active", "pending"):
                                old.confidence = max(old.confidence, confidence)
                                old.updated_at = utcnow()
                                await session.commit()
                                return None
            # Niente altre sessioni mentre questa scrive: i vettori si toccano dopo il commit.
            await self._collection()
            superseded: uuid.UUID | None = None
            async with self.sessionmaker() as session:
                fact = Fact(
                    kind=kind,
                    subject=subject[:200],
                    content=content.strip(),
                    workspace_id=workspace_id,
                    conversation_id=conversation_id,
                    source=source,
                    confidence=confidence,
                    pinned=pinned or kind in ("profile", "preference"),
                    # Profilo e preferenze valgono ovunque; il resto è globale solo per scelta.
                    is_global=(
                        workspace_id is None
                        and (is_global if is_global is not None else kind in GLOBAL_KINDS)
                    ),
                    status="pending" if pending else "active",
                    review="new" if mode in ("confirm", "use") else "",
                    details=details if kind == "decision" and details else None,
                )
                session.add(fact)
                await session.flush()
                if replaces is not None and pending:
                    # Il vecchio resta valido finché il nuovo non viene confermato.
                    fact.replaces_id = replaces
                elif replaces is not None:
                    old = await session.get(Fact, replaces)
                    if old is not None and old.status == "active":
                        old.status, old.superseded_by = "superseded", fact.id
                        fact.pinned = fact.pinned or old.pinned
                        superseded = old.id
                        _mark_superseded(old)
                for name in entities:
                    entity = await self._entity(session, name, "concept", "", workspace_id)
                    session.add(FactEntity(fact_id=fact.id, entity_id=entity.id))
                await session.commit()
            if superseded is not None:
                await self._drop_vector(superseded)
            await self._upsert_vector(fact)
            return fact

    async def update_fact(self, fact_id: uuid.UUID, **changes: Any) -> Fact | None:
        """Modifica dall'utente. Se cambia il contenuto nasce una nuova versione (storico)."""
        async with self.sessionmaker() as session:
            fact = await session.get(Fact, fact_id)
            if fact is None or fact.status != "active":
                return None
            content = changes.get("content")
            values: dict[str, Any] = {}
            if content is not None and content.strip() != fact.content:
                values = {
                    "kind": fact.kind,
                    "subject": fact.subject,
                    "pinned": fact.pinned,
                    "workspace_id": fact.workspace_id,
                    "details": fact.details,
                    "is_global": fact.is_global,
                } | {k: v for k, v in changes.items() if k != "content" and v is not None}
        if content is not None and content.strip() != fact.content:
            return await self.add_fact(
                content, source="user", confidence=1.0, replaces=fact_id, **values
            )
        async with self.sessionmaker() as session:
            fact = await session.get(Fact, fact_id)
            assert fact is not None
            for key in ("kind", "subject", "pinned", "details"):
                if changes.get(key) is not None:
                    setattr(fact, key, changes[key])
            if changes.get("is_global") is not None:
                # Solo un ricordo senza workspace può valere ovunque.
                fact.is_global = bool(changes["is_global"]) and fact.workspace_id is None
            await session.commit()
        await self._upsert_vector(fact)
        return fact

    async def confirm_fact(self, fact_id: uuid.UUID) -> Fact | None:
        """Ricordo in revisione confermato: entra nel contesto (e sostituisce il vecchio)."""
        superseded: uuid.UUID | None = None
        async with self.sessionmaker() as session:
            fact = await session.get(Fact, fact_id)
            if fact is None or fact.status not in ("active", "pending", "archived"):
                return None
            fact.status, fact.review, fact.review_note = "active", "", ""
            if fact.kind == "decision" and (fact.details or {}).get("state") == "revisit":
                # Rivista e confermata: torna attiva, senza la vecchia scadenza.
                kept = {k: v for k, v in (fact.details or {}).items() if k != "revisit_on"}
                fact.details = {**kept, "state": "active"}
            fact.confidence = max(fact.confidence, 0.9)
            if fact.replaces_id is not None:
                old = await session.get(Fact, fact.replaces_id)
                if old is not None and old.status == "active":
                    old.status, old.superseded_by = "superseded", fact.id
                    fact.pinned = fact.pinned or old.pinned
                    superseded = old.id
                    _mark_superseded(old)
                fact.replaces_id = None
            await session.commit()
        if superseded is not None:
            await self._drop_vector(superseded)
        return fact

    async def mark_used(self, fact_ids: Sequence[uuid.UUID]) -> None:
        """Questi ricordi sono entrati nel contesto: contano per il controllo periodico."""
        if not fact_ids:
            return
        with contextlib.suppress(Exception):
            async with self.sessionmaker() as session:
                await session.execute(
                    update(Fact)
                    .where(Fact.id.in_(list(fact_ids)))
                    .values(use_count=Fact.use_count + 1, last_used_at=utcnow())
                )
                await session.commit()

    async def delete_fact(self, fact_id: uuid.UUID) -> bool:
        async with self.sessionmaker() as session:
            fact = await session.get(Fact, fact_id)
            if fact is None or fact.status == "deleted":
                return False
            fact.status = "deleted"
            await session.commit()
        await self._drop_vector(fact_id)
        return True

    async def history(self, fact_id: uuid.UUID) -> list[Fact]:
        """Versioni precedenti di un fatto, dalla più recente."""
        chain: list[Fact] = []
        async with self.sessionmaker() as session:
            current = fact_id
            for _ in range(50):
                previous = await session.scalar(select(Fact).where(Fact.superseded_by == current))
                if previous is None:
                    break
                chain.append(previous)
                current = previous.id
        return chain

    # --- entità e relazioni ------------------------------------------------------------------

    async def _entity(
        self,
        session: AsyncSession,
        name: str,
        kind: str,
        description: str,
        workspace_id: uuid.UUID | None,
    ) -> Entity:
        key = entity_key(name)
        found = await session.scalar(
            select(Entity).where(
                Entity.key == key,
                Entity.workspace_id == workspace_id
                if workspace_id
                else Entity.workspace_id.is_(None),
            )
        )
        if found is not None:
            if kind != "concept" and found.kind == "concept":
                found.kind = kind
            if description and not found.description:
                found.description = description
            return found
        entity = Entity(
            name=name.strip(),
            key=key,
            kind=kind,
            description=description,
            workspace_id=workspace_id,
        )
        session.add(entity)
        await session.flush()
        return entity

    async def save_extraction(
        self,
        extraction: Extraction,
        *,
        workspace_id: uuid.UUID | None,
        conversation_id: uuid.UUID | None,
    ) -> list[Fact]:
        async with self.sessionmaker() as session:
            ids: dict[str, uuid.UUID] = {}
            for e in extraction.entities:
                entity = await self._entity(session, e.name, e.kind, e.description, workspace_id)
                ids[entity_key(e.name)] = entity.id
            for r in extraction.relations:
                source, target = ids.get(entity_key(r.source)), ids.get(entity_key(r.target))
                if source is None or target is None:
                    continue
                exists = await session.scalar(
                    select(Relation).where(
                        Relation.source_id == source,
                        Relation.target_id == target,
                        Relation.kind == r.kind,
                    )
                )
                if exists is None:
                    session.add(Relation(source_id=source, target_id=target, kind=r.kind))
            await session.commit()
        saved = []
        for f in extraction.facts:
            fact = await self.add_fact(
                f.content,
                kind=f.kind,
                subject=f.subject,
                # Profilo e preferenze valgono ovunque; il resto resta nel workspace.
                workspace_id=None if f.kind in ("profile", "preference") else workspace_id,
                conversation_id=conversation_id,
                confidence=f.confidence,
                replaces=uuid.UUID(f.replaces) if f.replaces else None,
                entities=f.entities,
                details=f.details,
            )
            if fact is not None:
                saved.append(fact)
        return saved

    # --- estrazione -------------------------------------------------------------------------

    def schedule_extraction(self, conversation_id: uuid.UUID) -> None:
        """Estrae quando la conversazione resta ferma per `delay_s` (ogni turno sposta l'attesa)."""
        if not self.auto_extract:
            return
        from app.services.jobs import get_jobs

        if (jobs := get_jobs()) is not None:
            # In coda con la stessa chiave: ogni turno sposta l'orario (attesa dall'ultimo).
            jobs.schedule("extract_memory", {"conversation_id": str(conversation_id)},
                          key=str(conversation_id), delay_s=self.delay_s)  # fmt: skip
            return
        previous = self._timers.pop(conversation_id, None)
        if previous is not None and not previous.done():
            previous.cancel()

        async def later() -> None:
            await asyncio.sleep(self.delay_s)
            with contextlib.suppress(Exception):
                await self.extract_conversation(conversation_id)

        self._timers[conversation_id] = asyncio.create_task(later())

    async def extract_conversation(self, conversation_id: uuid.UUID) -> list[Fact]:
        """Legge la parte nuova della conversazione e salva i ricordi trovati."""
        if conversation_id in self._extracting:
            return []
        settings = await self.indexer.settings()
        if not settings.long_term_memory:
            return []
        self._extracting.add(conversation_id)
        try:
            async with self.sessionmaker() as session:
                conversation = await session.get(Conversation, conversation_id)
                if conversation is None or conversation.kind != "chat":
                    return []
                state = await session.get(ExtractionState, conversation_id)
                messages = list(
                    await session.scalars(
                        select(Message)
                        .where(
                            Message.conversation_id == conversation_id,
                            Message.role.in_(("user", "assistant")),
                        )
                        .order_by(Message.created_at)
                    )
                )
                workspace = (
                    await session.get(Workspace, conversation.workspace_id)
                    if conversation.workspace_id
                    else None
                )
            new = [
                m
                for m in messages
                if state is None or _aware(m.created_at) > _aware(state.last_message_at)
            ]
            turns = [(m.role, m.content) for m in new if m.content.strip() and not m.tool_calls]
            if not any(role == "assistant" for role, _ in turns):
                return []
            model = getattr(self.provider, "normalize", lambda r: r)(settings.extraction_model)
            remote = getattr(self.provider, "is_remote", lambda r: False)(model)
            if remote and workspace is not None and workspace.privacy_policy == "local_only":
                log.info("Estrazione saltata: %s è remoto e il workspace è solo locale", model)
                return []
            text = transcript(turns)
            known: list[KnownFact] = []
            with contextlib.suppress(Exception):
                for fact_id, _ in await self._similar(
                    text[-3000:], conversation.workspace_id, KNOWN_FACTS_FOR_EXTRACTION
                ):
                    async with self.sessionmaker() as session:
                        fact = await session.get(Fact, uuid.UUID(fact_id))
                    if fact is not None and fact.status == "active":
                        known.append(KnownFact(str(fact.id), fact.content))
            context = f"Workspace: {workspace.name}" if workspace else ""
            prompt = [
                ChatMessage(role, content)  # type: ignore[arg-type]
                for role, content in extraction_messages(text, known, context)
            ]
            parts: list[str] = []
            async for event in self.provider.chat_stream(model, prompt, think=False):
                if isinstance(event, TextDelta):
                    parts.append(event.text)
            extraction = parse_extraction("".join(parts), {k.id for k in known})
            saved = await self.save_extraction(
                extraction, workspace_id=conversation.workspace_id, conversation_id=conversation_id
            )
            async with self.sessionmaker() as session:
                state = await session.get(ExtractionState, conversation_id)
                last = new[-1].created_at
                if state is None:
                    session.add(
                        ExtractionState(conversation_id=conversation_id, last_message_at=last)
                    )
                else:
                    state.last_message_at, state.extracted_at = last, utcnow()
                await session.commit()
            return saved
        finally:
            self._extracting.discard(conversation_id)

    async def backfill(self, limit: int = 50) -> int:
        """Estrae dalle conversazioni non ancora lette (le più recenti per prime)."""
        async with self.sessionmaker() as session:
            done = select(ExtractionState.conversation_id)
            ids = list(
                await session.scalars(
                    select(Conversation.id)
                    .where(Conversation.kind == "chat", Conversation.id.not_in(done))
                    .order_by(Conversation.updated_at.desc())
                    .limit(limit)
                )
            )
        total = 0
        for conversation_id in ids:
            try:
                total += len(await self.extract_conversation(conversation_id))
            except ProviderError as exc:
                log.info("Estrazione non riuscita per %s: %s", conversation_id, exc)
        return total

    @property
    def busy(self) -> bool:
        return bool(self._extracting)

    # --- richiamo ---------------------------------------------------------------------------

    def _scope(self, workspace_id: uuid.UUID | None) -> Any:
        """Ricordi visibili da un contesto: nel workspace A quelli di A e quelli **classificati
        globali**; fuori dai workspace quelli senza workspace. Mai quelli di un altro workspace,
        né quelli senza workspace non classificati globali dentro un progetto."""
        return (
            or_(Fact.workspace_id == workspace_id,
                and_(Fact.workspace_id.is_(None), Fact.is_global.is_(True)))
            if workspace_id
            else Fact.workspace_id.is_(None)
        )  # fmt: skip

    async def profile(self, workspace_id: uuid.UUID | None) -> list[Fact]:
        async with self.sessionmaker() as session:
            return list(
                await session.scalars(
                    select(Fact)
                    .where(
                        Fact.status == "active",
                        Fact.review != "flagged",  # smentito dal codice: fuori finché non decidi
                        Fact.pinned,
                        self._scope(workspace_id),
                    )
                    .order_by(Fact.updated_at.desc())
                    .limit(PROFILE_LIMIT)
                )
            )

    async def recall(
        self,
        query: str,
        workspace_id: uuid.UUID | None,
        k: int = 6,
        min_score: float = RECALL_MIN_SCORE,
    ) -> list[Recalled]:
        if not query.strip():
            return []
        found = await self._similar(query, workspace_id, k * 2)
        out: list[Recalled] = []
        async with self.sessionmaker() as session:
            for fact_id, score in found:
                if score < min_score:
                    continue
                fact = await session.get(Fact, uuid.UUID(fact_id))
                if (
                    fact is not None
                    and fact.status == "active"
                    and fact.review != "flagged"
                    and visible(fact, workspace_id)
                ):
                    out.append(Recalled(fact, round(score, 4)))
        return out[:k]

    async def graph_lines(self, fact_ids: Sequence[uuid.UUID], limit: int = 12) -> list[GraphLine]:
        """Relazioni delle entità citate da questi fatti (un passo nel grafo)."""
        if not fact_ids:
            return []
        async with self.sessionmaker() as session:
            entity_ids = list(
                await session.scalars(
                    select(FactEntity.entity_id).where(FactEntity.fact_id.in_(list(fact_ids)))
                )
            )
            if not entity_ids:
                return []
            relations = list(
                await session.scalars(
                    select(Relation)
                    .where(
                        or_(Relation.source_id.in_(entity_ids), Relation.target_id.in_(entity_ids))
                    )
                    .limit(limit)
                )
            )
            names = {
                e.id: e.name
                for e in await session.scalars(
                    select(Entity).where(
                        Entity.id.in_(
                            {r.source_id for r in relations} | {r.target_id for r in relations}
                        )
                    )
                )
            }
        return [
            GraphLine(names.get(r.source_id, "?"), r.kind, names.get(r.target_id, "?"))
            for r in relations
        ]

    async def graph(self, workspace_id: uuid.UUID | None) -> dict[str, Any]:
        """Entità e relazioni per l'esploratore (di un workspace, o tutte se None)."""
        async with self.sessionmaker() as session:
            query = select(Entity)
            if workspace_id is not None:
                query = query.where(
                    or_(Entity.workspace_id == workspace_id, Entity.workspace_id.is_(None))
                )
            entities = list(await session.scalars(query.limit(400)))
            ids = {e.id for e in entities}
            relations = list(
                await session.scalars(
                    select(Relation).where(Relation.source_id.in_(ids), Relation.target_id.in_(ids))
                )
            )
            counts: dict[uuid.UUID, int] = {}
            for link in await session.scalars(
                select(FactEntity).where(FactEntity.entity_id.in_(ids))
            ):
                counts[link.entity_id] = counts.get(link.entity_id, 0) + 1
        return {
            "nodes": [
                {
                    "id": str(e.id),
                    "name": e.name,
                    "kind": e.kind,
                    "description": e.description,
                    "facts": counts.get(e.id, 0),
                    "workspace_id": str(e.workspace_id) if e.workspace_id else None,
                }
                for e in entities
            ],
            "edges": [
                {
                    "id": str(r.id),
                    "source": str(r.source_id),
                    "target": str(r.target_id),
                    "kind": r.kind,
                }
                for r in relations
            ],
        }

    async def entity_facts(self, entity_id: uuid.UUID) -> list[Fact]:
        async with self.sessionmaker() as session:
            return list(
                await session.scalars(
                    select(Fact)
                    .join(FactEntity, FactEntity.fact_id == Fact.id)
                    .where(FactEntity.entity_id == entity_id, Fact.status == "active")
                    .order_by(Fact.updated_at.desc())
                )
            )


def _mark_superseded(old: Fact) -> None:
    """Una decisione sostituita resta nello storico come «superata»."""
    if old.kind == "decision":
        old.details = {**(old.details or {}), "state": "superseded"}


def _aware(value: datetime) -> datetime:
    """SQLite restituisce date senza fuso: le si tratta come UTC."""
    from datetime import UTC

    return value if value.tzinfo else value.replace(tzinfo=UTC)


_current: Memory | None = None


def set_memory(memory: Memory | None) -> None:
    global _current  # noqa: PLW0603
    _current = memory


def get_memory() -> Memory | None:
    return _current


__all__ = ["Memory", "Recalled", "get_memory", "set_memory", "_match"]
