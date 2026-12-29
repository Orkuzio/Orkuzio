"""Specialisti (configurabili, versionati) e skill (file in skills/)."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents import specialists as registry
from app.api.deps import SessionDep
from app.db.models import Conversation, Specialist, TeamAgent

router = APIRouter(tags=["specialists"])

BaseProfile = Literal["general", "coding", "debug", "research", "devops"]


class SkillOut(BaseModel):
    id: str
    name: str
    version: str
    description: str
    tools: list[str]
    stacks: list[str]
    path: str
    commit: str


class SpecialistIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=600)
    base_profile: BaseProfile = "coding"
    instructions: str = Field(default="", max_length=12_000)
    model: str = Field(default="auto", min_length=1, max_length=200)
    stacks: list[str] = Field(default_factory=list, max_length=12)
    skills: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=20_000)
    enabled: bool = True


class SpecialistOut(SpecialistIn):
    id: uuid.UUID
    slug: str
    builtin: bool
    version: int
    history: list[dict[str, object]]
    updated_at: datetime
    agents: int = 0  # agenti del tavolo che lo usano
    conversations: int = 0


async def _out(session: SessionDep, row: Specialist) -> SpecialistOut:
    agents = await session.scalar(select(func.count()).where(TeamAgent.profile == row.slug))
    chats = await session.scalar(select(func.count()).where(Conversation.specialist == row.slug))
    return SpecialistOut(
        id=row.id,
        slug=row.slug,
        name=row.name,
        description=row.description,
        base_profile=row.base_profile,  # pyright: ignore[reportArgumentType]
        instructions=row.instructions,
        model=row.model,
        stacks=list(row.stacks or []),
        skills=list(row.skills or []),
        notes=row.notes,
        enabled=row.enabled,
        builtin=row.builtin,
        version=row.version,
        history=list(row.history or []),
        updated_at=row.updated_at,
        agents=agents or 0,
        conversations=chats or 0,
    )


async def _get(session: SessionDep, specialist_id: uuid.UUID) -> Specialist:
    row = await session.get(Specialist, specialist_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Specialista non trovato")
    return row


def _check_skills(skills: list[str]) -> None:
    known = registry.load_skills()
    unknown = [s for s in skills if s not in known]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Skill sconosciute: {', '.join(unknown)}"
        )


async def _slug(session: SessionDep, name: str) -> str:
    import re

    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32] or "specialista"
    slug, n = base, 2
    while await session.scalar(select(Specialist).where(Specialist.slug == slug)) is not None:
        slug, n = f"{base[:29]}-{n}", n + 1
    return slug


async def _reload(session: SessionDep) -> None:
    await registry.load_registry(session)


@router.get("/skills", response_model=list[SkillOut])
async def list_skills() -> list[SkillOut]:
    return [
        SkillOut(**{**s.__dict__, "tools": list(s.tools), "stacks": list(s.stacks)})
        for s in registry.load_skills().values()
    ]


@router.get("/specialists", response_model=list[SpecialistOut])
async def list_specialists(session: SessionDep) -> list[SpecialistOut]:
    rows = await session.scalars(
        select(Specialist).order_by(Specialist.builtin.desc(), Specialist.name)
    )
    return [await _out(session, r) for r in rows]


@router.post("/specialists", response_model=SpecialistOut, status_code=status.HTTP_201_CREATED)
async def create_specialist(
    session: SessionDep, body: SpecialistIn, clone_of: uuid.UUID | None = None
) -> SpecialistOut:
    """Nuovo specialista, oppure copia di uno esistente (`clone_of`) con i campi dati."""
    _check_skills(body.skills)
    row = Specialist(slug=await _slug(session, body.name), **body.model_dump())
    if clone_of is not None:
        source = await _get(session, clone_of)
        row.history = [{"cloned_from": f"{source.slug}@{source.version}"}]
    session.add(row)
    await session.commit()
    await _reload(session)
    return await _out(session, row)


@router.put("/specialists/{specialist_id}", response_model=SpecialistOut)
async def update_specialist(
    session: SessionDep, specialist_id: uuid.UUID, body: SpecialistIn
) -> SpecialistOut:
    row = await _get(session, specialist_id)
    _check_skills(body.skills)
    try:
        registry.apply_changes(row, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    await session.commit()
    await _reload(session)
    return await _out(session, row)


@router.post("/specialists/{specialist_id}/restore/{version}", response_model=SpecialistOut)
async def restore_version(
    session: SessionDep, specialist_id: uuid.UUID, version: int
) -> SpecialistOut:
    """Torna a una versione precedente (diventa una nuova versione: lo storico resta)."""
    row = await _get(session, specialist_id)
    old = next((h for h in row.history or [] if h.get("version") == version), None)
    if old is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Versione {version} non trovata")
    registry.apply_changes(row, {k: v for k, v in old.items() if k in registry.VERSIONED})
    await session.commit()
    await _reload(session)
    return await _out(session, row)


@router.delete("/specialists/{specialist_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_specialist(session: SessionDep, specialist_id: uuid.UUID) -> Response:
    row = await _get(session, specialist_id)
    if row.builtin:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Gli specialisti predefiniti si disattivano, non si eliminano"
        )
    used = await session.scalar(select(func.count()).where(TeamAgent.profile == row.slug))
    if used:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Lo usano {used} agenti del tavolo: assegnali a un altro prima",
        )
    await session.delete(row)
    await session.commit()
    await _reload(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- documenti di riferimento (memoria curata dello specialista) ------------------------------


@router.get("/specialists/{specialist_id}/documents")
async def list_documents(session: SessionDep, specialist_id: uuid.UUID) -> list[dict[str, object]]:
    from app.db.models import Attachment

    await _get(session, specialist_id)
    rows = await session.scalars(
        select(Attachment).where(Attachment.specialist_id == specialist_id)
    )
    return [{"id": str(a.id), "filename": a.filename, "size": a.size, "kind": a.kind} for a in rows]


@router.put("/specialists/{specialist_id}/documents/{attachment_id}", status_code=204)
async def attach_document(
    session: SessionDep, specialist_id: uuid.UUID, attachment_id: uuid.UUID
) -> Response:
    """Documento di riferimento dello specialista: solo conoscenze generali, scelto a mano."""
    from app.db.models import Attachment

    await _get(session, specialist_id)
    attachment = await session.get(Attachment, attachment_id)
    if attachment is None or not attachment.extracted_text:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Serve un documento di testo o PDF"
        )
    if attachment.workspace_id or attachment.conversation_id or attachment.team_id:
        # Un documento di un progetto o di una chat non diventa memoria generale.
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Il documento appartiene già a un progetto o a una chat"
        )
    attachment.specialist_id = specialist_id
    await session.commit()
    return Response(status_code=204)


@router.delete("/specialists/{specialist_id}/documents/{attachment_id}", status_code=204)
async def detach_document(
    session: SessionDep, specialist_id: uuid.UUID, attachment_id: uuid.UUID
) -> Response:
    from app.db.models import Attachment

    attachment = await session.get(Attachment, attachment_id)
    if attachment is None or attachment.specialist_id != specialist_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Documento non trovato")
    await session.delete(attachment)
    await session.commit()
    return Response(status_code=204)
