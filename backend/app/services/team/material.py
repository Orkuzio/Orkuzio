"""Materiale del tavolo: documenti, budget di contesto e memoria degli ultimi lavori."""

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import Rung
from app.agents.routing import CHARS_PER_TOKEN
from app.db.models import (
    Attachment,
    EditProposal,
    Team,
    TeamRun,
    TeamTask,
)
from app.services import retrieval

# --- materiale del tavolo -------------------------------------------------------------------

# Testo dei documenti per agente: se il materiale non ci sta tutto si prendono i passi
# pertinenti al compito. Per il coordinatore solo un estratto per documento.
MAX_CONTEXT_CHARS = 40_000
LOCAL_CONTEXT_CHARS = 20_000
PLANNING_EXCERPT_CHARS = 1_500
# Quota del contesto di un modello che i documenti possono occupare.
MATERIAL_CONTEXT_SHARE = 0.35


@dataclass(frozen=True)
class TableMaterial:
    """Documenti del tavolo e allegati della richiesta, pronti per i prompt."""

    items: list[tuple[str, Attachment]]  # (etichetta, allegato)

    @property
    def images(self) -> list[Attachment]:
        return [a for _, a in self.items if a.kind == "image"]

    @property
    def total_chars(self) -> int:
        return sum(len(a.extracted_text or "") for _, a in self.items if a.kind != "image")

    def text(self, limit: int = MAX_CONTEXT_CHARS, excerpt: int | None = None) -> str:
        if not self.items:
            return ""
        blocks, budget = [], limit
        for label, a in self.items:
            if a.kind == "image":
                blocks.append(f"[{label}: {a.filename} (immagine)]")
                continue
            body = a.extracted_text or ""
            cap = min(budget, excerpt) if excerpt else budget
            if cap <= 0:
                blocks.append(f"[{label}: {a.filename} — omesso per spazio]")
                continue
            if len(body) > cap:
                body = body[:cap] + "\n[… troncato]"
            budget -= len(body)
            blocks.append(f"[{label}: {a.filename}]\n```\n{body}\n```")
        return "\n\n".join(blocks)

    def for_task(self, query: str, budget: int) -> str:
        """Tutto il materiale se ci sta; altrimenti i passi più pertinenti al compito."""
        if self.total_chars <= budget:
            return self.text(limit=budget)
        chunks = [
            chunk
            for i, (_, a) in enumerate(self.items)
            if a.kind != "image"
            for chunk in retrieval.chunk_text(str(i), a.extracted_text or "")
        ]
        by_source: dict[str, list[retrieval.Chunk]] = defaultdict(list)
        for chunk in retrieval.select(chunks, query, budget):
            by_source[chunk.source].append(chunk)
        blocks = []
        for i, (label, a) in enumerate(self.items):
            if a.kind == "image":
                blocks.append(f"[{label}: {a.filename} (immagine)]")
            elif picked := by_source.get(str(i)):
                body = "\n[…]\n".join(c.text for c in picked)
                blocks.append(f"[{label}: {a.filename} — passi pertinenti al tuo compito]\n"
                              f"```\n{body}\n```")  # fmt: skip
            else:
                blocks.append(f"[{label}: {a.filename} — nessun passo pertinente al compito]")
        return "\n\n".join(blocks)


def material_budget(rung: Rung) -> int:
    """Caratteri di materiale per un modello: in proporzione al suo contesto, se noto."""
    if rung.context:
        return min(MAX_CONTEXT_CHARS, int(rung.context * CHARS_PER_TOKEN * MATERIAL_CONTEXT_SHARE))
    return MAX_CONTEXT_CHARS if rung.remote else LOCAL_CONTEXT_CHARS


async def load_material(
    session: AsyncSession, team: Team, attachment_ids: list[str]
) -> TableMaterial:
    items = [("Documento del tavolo", a) for a in team.documents]
    if attachment_ids:
        rows = await session.scalars(
            select(Attachment).where(Attachment.id.in_([uuid.UUID(i) for i in attachment_ids]))
        )
        by_id = {str(a.id): a for a in rows}
        items += [("Allegato alla richiesta", by_id[i]) for i in attachment_ids if i in by_id]
    return TableMaterial(items)


MEMORY_RUNS = 3
MEMORY_SUMMARY_CHARS = 700


NOT_APPLIED = (
    "\n  ATTENZIONE: le modifiche proposte in quel lavoro NON sono state applicate ai file "
    "(rifiutate o mai approvate): il lavoro va rifatto, non darlo per fatto."
)
SUPERSEDED = (
    "\n  Tentativo scartato, superato da un lavoro successivo che è stato applicato: ignoralo."
)
APPLIED = (
    "\n  STATO ATTUALE: le modifiche di quel lavoro SONO state applicate ai file ({done} su "
    "{total}). Il lavoro è fatto: parti dai file come sono ora."
)
# La riga del riepilogo con le modifiche «da approvare»: dice com'era alla fine del lavoro, non
# com'è adesso, quindi nella memoria non entra.
_PROPOSED_LINE = re.compile(r"^> Modifiche proposte:.*\n?", re.M)


async def _statuses(session: AsyncSession, run_id: uuid.UUID) -> list[str]:
    return list(await session.scalars(
        select(EditProposal.status)
        .join(TeamTask, TeamTask.conversation_id == EditProposal.conversation_id)
        .where(TeamTask.run_id == run_id)
    ))  # fmt: skip


def _applied_note(statuses: list[str], later_applied: bool) -> str:
    """Cosa è successo davvero alle modifiche: il riepilogo da solo non basta (visto dal vivo:
    il coordinatore ha risposto «già completato» dopo che l'utente aveva rifiutato tutto, e
    «non applicato, riprendo da zero» dopo che l'aveva applicato)."""
    if not statuses:
        return ""
    if done := statuses.count("applied"):
        return APPLIED.format(done=done, total=len(statuses))
    return SUPERSEDED if later_applied else NOT_APPLIED


async def team_memory(session: AsyncSession, team_id: uuid.UUID) -> str:
    """Sintesi delle ultime esecuzioni concluse: il coordinatore sa cosa è già stato fatto."""
    runs = await session.scalars(
        select(TeamRun)
        .where(TeamRun.team_id == team_id, TeamRun.status == "done", TeamRun.summary != "")
        .order_by(TeamRun.created_at.desc())
        .limit(MEMORY_RUNS)
    )
    lines = []
    later_applied = False
    for run in runs:  # dal più recente
        summary = _PROPOSED_LINE.sub("", run.summary).strip()
        if len(summary) > MEMORY_SUMMARY_CHARS:
            summary = summary[:MEMORY_SUMMARY_CHARS] + " […]"
        statuses = await _statuses(session, run.id)
        lines.append(
            f"- Richiesta: {run.request[:200]}\n  Esito: {summary}"
            + _applied_note(statuses, later_applied)
        )
        later_applied = later_applied or "applied" in statuses
    return "\n".join(reversed(lines))
