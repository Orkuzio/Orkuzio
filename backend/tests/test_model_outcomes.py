"""Esito dei modelli: ha scritto, approvato dalla revisione, applicato dall'utente."""

import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    Conversation,
    EditProposal,
    Message,
    Team,
    TeamAgent,
    TeamRun,
    TeamSection,
    TeamTask,
    Workspace,
)

LOCAL = "@ollama/qwen3:8b"
OTHER_LOCAL = "@ollama/llama3:latest"


async def test_success_means_written_approved_and_applied(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession], tmp_path
) -> None:
    async with sessionmaker() as session:
        workspace = Workspace(name="W", root_path=str(tmp_path))
        session.add(workspace)
        await session.flush()
        team = Team(name="Squadra", workspace_id=workspace.id)
        session.add(team)
        await session.flush()
        section = TeamSection(team_id=team.id, name="Codice")
        session.add(section)
        await session.flush()
        max_ = TeamAgent(team_id=team.id, section_id=section.id, name="Max", can_edit=True)
        session.add(max_)
        await session.flush()

        async def work(model: str, *, verdict: str, writes: bool, state: str = "applied",
                       skipped: str | None = None) -> None:  # fmt: skip
            run = TeamRun(team_id=team.id, request="x", status="done")
            conversation = Conversation(title="t", model=model, kind="team")
            session.add_all([run, conversation])
            await session.flush()
            session.add(Message(conversation_id=conversation.id, role="assistant", content="ok",
                                model=model, duration_ms=60_000, cost_usd=0.01))  # fmt: skip
            await session.flush()
            if writes:
                proposal = EditProposal(
                    id=uuid.uuid4(), workspace_id=workspace.id, conversation_id=conversation.id,
                    path="a.php", kind="edit", new_content="", diff="", status=state,
                )  # fmt: skip
                session.add(proposal)
                session.add(Message(conversation_id=conversation.id, role="tool",
                                    content=f"Proposta {proposal.id} creata."))  # fmt: skip
            escalations = [{"from": skipped, "to": model, "reason": "errore del modello: 429"}]
            session.add_all([
                TeamTask(run_id=run.id, agent_id=max_.id, agent_name="Max", section_name="Codice",
                         position=0, instruction="Scrivi", status="done",
                         conversation_id=conversation.id,
                         attempts=[{"escalations": escalations if skipped else []}]),
                TeamTask(run_id=run.id, agent_name="Vera", section_name="Codice", position=1,
                         instruction="Rivedi", status="done", depends_on=[0],
                         verification={"status": verdict}),
            ])  # fmt: skip

        await work(LOCAL, verdict="approved", writes=True)
        await work(LOCAL, verdict="rejected", writes=True, state="rejected")
        await work(LOCAL, verdict="rejected", writes=False)
        await work(OTHER_LOCAL, verdict="rejected", writes=False, skipped="@ollama/gemma3:12b")
        await session.commit()

    data = (await client.get("/monitor/outcomes")).json()
    [group] = data["types"]
    assert group["tasks"] == 4 and group["best_local"] == LOCAL
    models = {m["model"]: m for m in group["models"]}
    assert models[LOCAL] == {
        "model": LOCAL, "remote": False, "tasks": 3, "wrote": 2, "reviewed": 2, "approved": 1,
        "applied": 1, "unavailable": 0, "seconds": 180.0, "cost_usd": 0.03,
        # Tre tentativi, un successo: li paga tutti lui.
        "seconds_per_success": 180.0, "cost_per_success_usd": 0.03,
    }  # fmt: skip
    assert models[OTHER_LOCAL]["seconds_per_success"] is None
    assert models[OTHER_LOCAL]["tasks"] == 1 and models[OTHER_LOCAL]["wrote"] == 0
    # Non è partito: non conta come un fallimento.
    skipped = models["@ollama/gemma3:12b"]
    assert (skipped["tasks"], skipped["unavailable"]) == (0, 1)


async def test_without_work_there_is_nothing_to_show(client: httpx.AsyncClient) -> None:
    assert (await client.get("/monitor/outcomes")).json() == {"days": 30, "types": []}
