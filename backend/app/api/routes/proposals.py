import asyncio
import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.api.deps import SessionDep
from app.api.schemas import ApplyOut, ProposalOut, RevertIn
from app.db.models import EditProposal, Workspace
from app.services.proposals import (
    ProposalConflict,
    apply_with_chain,
    reject_proposal,
    revert_proposals,
)
from app.workspace.sandbox import WorkspacePathError

router = APIRouter(prefix="/proposals", tags=["proposals"])


@router.get("", response_model=list[ProposalOut])
async def list_proposals(
    session: SessionDep,
    conversation_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    status_filter: str | None = None,
) -> list[EditProposal]:
    query = select(EditProposal).order_by(EditProposal.created_at)
    if conversation_id:
        query = query.where(EditProposal.conversation_id == conversation_id)
    if workspace_id:
        query = query.where(EditProposal.workspace_id == workspace_id)
    if status_filter:
        query = query.where(EditProposal.status == status_filter)
    return list((await session.scalars(query)).all())


async def _load(session: SessionDep, proposal_id: uuid.UUID) -> tuple[EditProposal, Workspace]:
    proposal = await session.get(EditProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Proposta non trovata")
    workspace = await session.get(Workspace, proposal.workspace_id)
    assert workspace is not None  # FK con cascade
    return proposal, workspace


@router.post("/{proposal_id}/apply", response_model=ApplyOut)
async def apply(session: SessionDep, proposal_id: uuid.UUID) -> ApplyOut:
    """Applica la modifica; se parte da altre ancora in attesa, applica prima quelle."""
    proposal, workspace = await _load(session, proposal_id)
    try:
        before = await apply_with_chain(session, proposal, workspace)
    except ProposalConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (WorkspacePathError, OSError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    await session.commit()
    return ApplyOut(
        **ProposalOut.model_validate(proposal).model_dump(),
        also_applied=[p.id for p in before],
    )


@router.post("/{proposal_id}/reject", response_model=ProposalOut)
async def reject(session: SessionDep, proposal_id: uuid.UUID) -> EditProposal:
    proposal, _ = await _load(session, proposal_id)
    try:
        reject_proposal(proposal)
    except ProposalConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return proposal


async def _revert(session: SessionDep, proposals: list[EditProposal]) -> list[EditProposal]:
    from app.security import audit

    workspaces = {p.workspace_id for p in proposals}
    if len(workspaces) != 1:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Proposte di workspace diversi")
    workspace = await session.get(Workspace, workspaces.pop())
    assert workspace is not None
    try:
        await asyncio.to_thread(revert_proposals, proposals, workspace)
    except ProposalConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (WorkspacePathError, OSError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    await audit.record(
        None, session=session, kind="proposal", name="annulla modifiche", actor="utente",
        outcome="done", args={"paths": sorted({p.path for p in proposals})},
        detail=f"{len(proposals)} modifiche annullate in {workspace.name}",
    )  # fmt: skip
    await session.commit()
    return proposals


@router.post("/{proposal_id}/revert", response_model=ProposalOut)
async def revert(session: SessionDep, proposal_id: uuid.UUID) -> EditProposal:
    """Annulla una modifica applicata, se il file è ancora come l'ha lasciato."""
    proposal, _ = await _load(session, proposal_id)
    return (await _revert(session, [proposal]))[0]


@router.post("/revert", response_model=list[ProposalOut])
async def revert_many(session: SessionDep, body: RevertIn) -> list[EditProposal]:
    """Annulla più modifiche applicate (es. un lavoro al tavolo), dall'ultima alla prima: o tutte
    o nessuna."""
    rows = list(
        await session.scalars(select(EditProposal).where(EditProposal.id.in_(body.proposal_ids)))
    )
    if len(rows) != len(set(body.proposal_ids)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Proposta non trovata")
    return await _revert(session, rows)
