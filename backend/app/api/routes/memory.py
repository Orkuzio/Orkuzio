"""Memory Explorer: fatti, profilo, storico, grafo ed estrazione (piano, fase 3)."""

import asyncio
import json
import uuid

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select

from app.api.deps import SessionDep
from app.api.schemas import (
    EntityOut,
    ExtractIn,
    FactIn,
    FactOut,
    FactPatch,
    GraphOut,
    MemoryStatusOut,
)
from app.db.models import Entity, ExtractionState, Fact, Relation, Workspace, utcnow
from app.llm.base import ProviderError
from app.memory import hygiene
from app.memory.service import Memory

router = APIRouter(prefix="/memory", tags=["memory"])


def _memory(request: Request) -> Memory:
    memory = getattr(request.app.state, "memory", None)
    if memory is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Memoria non disponibile")
    return memory


@router.get("/facts", response_model=list[FactOut])
async def list_facts(
    session: SessionDep,
    request: Request,
    q: str = "",
    kind: str | None = None,
    workspace_id: uuid.UUID | None = None,
    status_filter: str = "active",
    pinned: bool | None = None,
    limit: int = 200,
) -> list[Fact]:
    """Con `q` ordina per somiglianza (ricerca nella memoria), altrimenti per data."""
    if q.strip():
        found = await _memory(request).recall(q, workspace_id, min(limit, 50), min_score=0.2)
        facts = [r.fact for r in found]
        return [f for f in facts if (kind is None or f.kind == kind)]
    query = select(Fact).where(Fact.status == status_filter)
    if kind:
        query = query.where(Fact.kind == kind)
    if pinned is not None:
        query = query.where(Fact.pinned.is_(pinned))
    if workspace_id is not None:
        query = query.where(
            or_(Fact.workspace_id == workspace_id,
                and_(Fact.workspace_id.is_(None), Fact.is_global.is_(True)))
        )  # fmt: skip
    return list(await session.scalars(query.order_by(Fact.updated_at.desc()).limit(limit)))


@router.post("/facts", response_model=FactOut, status_code=status.HTTP_201_CREATED)
async def create_fact(session: SessionDep, request: Request, body: FactIn) -> Fact:
    if body.workspace_id and await session.get(Workspace, body.workspace_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
    if body.workspace_id and body.is_global:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "Un ricordo globale non appartiene a un workspace")  # fmt: skip
    fact = await _memory(request).add_fact(
        body.content, kind=body.kind, subject=body.subject, workspace_id=body.workspace_id,
        source="user", confidence=1.0, pinned=body.pinned, is_global=body.is_global,
    )  # fmt: skip
    if fact is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Questo ricordo c'è già")
    return fact


async def _fact(session: SessionDep, fact_id: uuid.UUID) -> Fact:
    fact = await session.get(Fact, fact_id)
    if fact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ricordo non trovato")
    return fact


@router.get("/review", response_model=list[FactOut])
async def review_queue(session: SessionDep, limit: int = 200) -> list[Fact]:
    """Da rivedere: ricordi nuovi (da confermare o già in uso) e segnalati dal controllo."""
    rows = await session.scalars(
        select(Fact)
        .where(Fact.review != "", Fact.status.in_(("active", "pending")))
        # Prima le segnalazioni, poi i nuovi dal più recente.
        .order_by((Fact.review == "flagged").desc(), Fact.created_at.desc())
        .limit(min(limit, 500))
    )
    return list(rows)


@router.get("/archived", response_model=list[FactOut])
async def archived_facts(session: SessionDep, limit: int = 200) -> list[Fact]:
    rows = await session.scalars(
        select(Fact).where(Fact.status == "archived").order_by(Fact.updated_at.desc()).limit(limit)
    )
    return list(rows)


@router.post("/facts/{fact_id}/confirm", response_model=FactOut)
async def confirm_fact(session: SessionDep, request: Request, fact_id: uuid.UUID) -> Fact:
    """Conferma un ricordo in revisione (o ripristina uno archiviato)."""
    await _fact(session, fact_id)
    fact = await _memory(request).confirm_fact(fact_id)
    if fact is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Questo ricordo non si può confermare")
    return fact


class ConfirmAllIn(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


@router.post("/review/confirm", response_model=list[FactOut])
async def confirm_many(request: Request, body: ConfirmAllIn) -> list[Fact]:
    memory = _memory(request)
    done = [await memory.confirm_fact(fact_id) for fact_id in body.ids]
    return [f for f in done if f is not None]


@router.get("/hygiene")
async def hygiene_report(request: Request) -> dict[str, object]:
    return await hygiene.last_report(_memory(request).sessionmaker)


@router.post("/hygiene/run")
async def hygiene_run(request: Request) -> dict[str, object]:
    """Controllo adesso (codice e doppioni; la fiducia cala solo una volta al giorno)."""
    from dataclasses import asdict

    return asdict(await hygiene.run(_memory(request)))


@router.patch("/facts/{fact_id}", response_model=FactOut)
async def update_fact(
    session: SessionDep, request: Request, fact_id: uuid.UUID, body: FactPatch
) -> Fact:
    current = await _fact(session, fact_id)
    if current.status in ("pending", "archived") or current.review:
        # Modificarlo è anche confermarlo: chi lo corregge lo ha guardato.
        await _memory(request).confirm_fact(fact_id)
    updated = await _memory(request).update_fact(fact_id, **body.model_dump(exclude_none=True))
    if updated is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Questo ricordo non è più attivo")
    return updated


@router.delete("/facts/{fact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_fact(session: SessionDep, request: Request, fact_id: uuid.UUID) -> Response:
    await _fact(session, fact_id)
    await _memory(request).delete_fact(fact_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/facts/{fact_id}/history", response_model=list[FactOut])
async def fact_history(session: SessionDep, request: Request, fact_id: uuid.UUID) -> list[Fact]:
    await _fact(session, fact_id)
    return await _memory(request).history(fact_id)


@router.get("/graph", response_model=GraphOut)
async def graph(request: Request, workspace_id: uuid.UUID | None = None) -> dict[str, object]:
    return await _memory(request).graph(workspace_id)


@router.get("/entities/{entity_id}/facts", response_model=list[FactOut])
async def entity_facts(request: Request, entity_id: uuid.UUID) -> list[Fact]:
    return await _memory(request).entity_facts(entity_id)


@router.delete("/entities/{entity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entity(session: SessionDep, entity_id: uuid.UUID) -> Response:
    entity = await session.get(Entity, entity_id)
    if entity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entità non trovata")
    await session.delete(entity)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/entities", response_model=list[EntityOut])
async def list_entities(session: SessionDep, q: str = "", limit: int = 100) -> list[Entity]:
    query = select(Entity)
    if q.strip():
        query = query.where(Entity.key.contains(q.strip().lower()))
    return list(await session.scalars(query.order_by(Entity.name).limit(limit)))


_background: set[asyncio.Task[int]] = set()


@router.post("/extract", response_model=MemoryStatusOut)
async def extract(session: SessionDep, request: Request, body: ExtractIn) -> MemoryStatusOut:
    """Estrae ora: da una conversazione (attende) o da tutte quelle non lette (in background)."""
    memory = _memory(request)
    if body.conversation_id is not None:
        try:
            await memory.extract_conversation(body.conversation_id)
        except ProviderError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    else:
        task = asyncio.create_task(memory.backfill(body.limit))
        _background.add(task)
        task.add_done_callback(_background.discard)
        await asyncio.sleep(0)
    return await memory_status(session, request)


@router.get("/status", response_model=MemoryStatusOut)
async def memory_status(session: SessionDep, request: Request) -> MemoryStatusOut:
    memory = _memory(request)
    counts = dict(
        (await session.execute(select(Fact.status, func.count()).group_by(Fact.status))).all()
    )
    to_review = await session.scalar(
        select(func.count())
        .select_from(Fact)
        .where(Fact.review != "", Fact.status.in_(("active", "pending")))
    )
    return MemoryStatusOut(
        facts=counts.get("active", 0),
        superseded=counts.get("superseded", 0),
        pending=counts.get("pending", 0),
        to_review=to_review or 0,
        archived=counts.get("archived", 0),
        entities=await session.scalar(select(func.count()).select_from(Entity)) or 0,
        conversations_read=await session.scalar(select(func.count()).select_from(ExtractionState))
        or 0,
        extracting=memory.busy or bool(_background),
    )


@router.get("/export")
async def export_memory(session: SessionDep, format: str = "json") -> Response:
    """Tutta la memoria (ricordi anche superati, entità, relazioni) in JSON o in Markdown."""
    facts = list(await session.scalars(select(Fact).order_by(Fact.kind, Fact.created_at)))
    entities = list(await session.scalars(select(Entity).order_by(Entity.name)))
    relations = list(await session.scalars(select(Relation)))
    workspaces = {w.id: w.name for w in await session.scalars(select(Workspace))}
    names = {e.id: e.name for e in entities}
    stamp = utcnow().strftime("%Y-%m-%d")
    if format == "markdown":
        lines = [f"# Memoria di ORKUZIO ({stamp})", ""]
        for kind in ("profile", "preference", "decision", "problem", "solution", "project", "fact"):
            group = [f for f in facts if f.kind == kind and f.status == "active"]
            if not group:
                continue
            lines += [f"## {kind}", ""]
            for f in group:
                scope = workspaces.get(f.workspace_id, "ovunque") if f.workspace_id else "ovunque"
                subject = f"**{f.subject}**: " if f.subject else ""
                lines.append(
                    f"- {subject}{f.content} _({scope}, {f.source}, {f.created_at:%Y-%m-%d})_"
                )
            lines.append("")
        if relations:
            lines += ["## Relazioni", ""]
            lines += [
                f"- {names.get(r.source_id, '?')} —{r.kind}→ {names.get(r.target_id, '?')}"
                for r in relations
            ]
        return Response(
            "\n".join(lines) + "\n",
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="memoria-{stamp}.md"'},
        )
    data = {
        "exported_at": utcnow().isoformat(),
        "facts": [FactOut.model_validate(f).model_dump(mode="json") for f in facts],
        "entities": [EntityOut.model_validate(e).model_dump(mode="json") for e in entities],
        "relations": [
            {"source": names.get(r.source_id), "target": names.get(r.target_id), "kind": r.kind}
            for r in relations
        ],
    }
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="memoria-{stamp}.json"'},
    )
