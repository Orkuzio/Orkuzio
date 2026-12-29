"""Contesto di progetto (workspace) e memoria dello specialista.

**Progetto** = workspace più, in `workspace.settings["project"]`:
- `stack`: confermato dall'utente (altrimenti quello rilevato da `project_summary`);
- `default_specialist`: slug dello specialista proposto per le chat del workspace;
- `conventions`: convenzioni del progetto, sempre nel contesto (testo breve).
I **documenti del progetto** sono allegati con `workspace_id`: entrano nel contesto solo i passi
pertinenti alla richiesta (BM25, come i documenti del tavolo).

**Memoria dello specialista** = `notes` dello specialista più i suoi documenti (`specialist_id`),
scelti a mano dall'utente: non viene mai scritta dai progetti, così due progetti con lo stesso
specialista non si passano informazioni (l'isolamento dei ricordi resta quello del workspace).
"""

import asyncio
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.specialists import (
    SpecialistInfo,
    candidates_for_stack,
    for_request,
    for_stack,
    get_specialist,
)
from app.db.models import Attachment, Workspace
from app.services import retrieval
from app.workspace import files

CONVENTIONS_CHARS = 3_000
DOCS_BUDGET_CHARS = 4_000
NOTES_CHARS = 4_000


def project_settings(workspace: Workspace) -> dict[str, Any]:
    return dict((workspace.settings or {}).get("project") or {})


async def detected_stack(workspace: Workspace) -> list[str]:
    try:
        summary = await asyncio.to_thread(files.project_summary, workspace.root_path)
    except OSError:
        return []
    return list(summary.stack)


async def project_info(workspace: Workspace) -> dict[str, Any]:
    settings = project_settings(workspace)
    detected = await detected_stack(workspace)
    stack = settings.get("stack") or detected
    default = settings.get("default_specialist") or ""
    suggested = for_stack(stack)
    candidates = candidates_for_stack(stack)
    return {
        "stack_detected": detected,
        "stack": stack,
        "stack_confirmed": bool(settings.get("stack")),
        "default_specialist": default,
        # Proposto dallo stack se l'utente non ne ha scelto uno.
        "suggested_specialist": suggested.slug if suggested else "",
        # Più specialisti adatti allo stack (es. React e Java): conviene sceglierne uno.
        "candidates": [c.slug for c in candidates] if len(candidates) > 1 else [],
        "conventions": settings.get("conventions") or "",
    }


def choose_specialist(
    requested: str | None, workspace: Workspace | None, stack: list[str], request: str = ""
) -> tuple[SpecialistInfo | None, str, list[SpecialistInfo]]:
    """(specialista, motivo, candidati): scelto dall'utente, predefinito del progetto, adatto allo
    stack. Se allo stack si adattano più specialisti decide la richiesta; se nemmeno lei basta
    non se ne sceglie nessuno e i candidati tornano indietro, per chiedere all'utente."""
    if requested:
        spec = get_specialist(requested)
        if spec is not None and spec.enabled:
            return spec, "scelto per questa chat", []
    if workspace is not None:
        default = project_settings(workspace).get("default_specialist")
        spec = get_specialist(default) if default else None
        if spec is not None and spec.enabled:
            return spec, "predefinito del progetto", []
        candidates = candidates_for_stack(stack)
        if len(candidates) == 1:
            return candidates[0], f"adatto allo stack ({', '.join(stack)})", []
        if len(candidates) > 1:
            spec = for_request(candidates, request)
            if spec is not None:
                return spec, f"lo stack ne ammette più d'uno; la richiesta parla di {spec.name}", []
            return None, "", candidates
    return None, "", []


async def _passages(session: AsyncSession, where: Any, query: str, budget: int) -> list[str]:
    rows = list(await session.scalars(select(Attachment).where(where)))
    chunks: list[retrieval.Chunk] = []
    for a in rows:
        if a.extracted_text:
            chunks += retrieval.chunk_text(a.filename, a.extracted_text)
    if not chunks:
        return []
    return [f"[{c.source}] {c.text}" for c in retrieval.select(chunks, query, budget)]


async def project_block(session: AsyncSession, workspace: Workspace, query: str) -> str:
    """Convenzioni (sempre) e passi pertinenti dei documenti del progetto."""
    settings = project_settings(workspace)
    parts = []
    if conventions := (settings.get("conventions") or "").strip():
        parts.append("Convenzioni del progetto (seguile):\n" + conventions[:CONVENTIONS_CHARS])
    if settings.get("stack"):
        parts.append("Stack confermato dall'utente: " + ", ".join(settings["stack"]))
    passages = await _passages(
        session, Attachment.workspace_id == workspace.id, query, DOCS_BUDGET_CHARS
    )
    if passages:
        parts.append("Dai documenti del progetto:\n" + "\n\n".join(passages))
    return "\n\n".join(parts)


async def specialist_block(session: AsyncSession, spec: SpecialistInfo, query: str) -> str:
    """Note curate e documenti dello specialista: conoscenze generali, mai dati di progetto."""
    parts = []
    if spec.notes.strip():
        parts.append(f"Note dello specialista {spec.name}:\n" + spec.notes.strip()[:NOTES_CHARS])
    if spec.id:
        import uuid

        passages = await _passages(
            session, Attachment.specialist_id == uuid.UUID(spec.id), query, DOCS_BUDGET_CHARS
        )
        if passages:
            parts.append(f"Dai documenti di riferimento di {spec.name}:\n" + "\n\n".join(passages))
    return "\n\n".join(parts)
