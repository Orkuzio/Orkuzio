"""Comandi da approvare, attività aperte e impostazioni di comandi e ricerca web (fase 5)."""

import asyncio
import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.api.deps import SessionDep, SessionmakerDep
from app.config import REPO_ROOT
from app.db.models import AppSetting, CommandRun, Task, Workspace, utcnow
from app.evals import judge_answers, load_all_cases, run_cases
from app.security.secrets import encrypt
from app.services import task_order
from app.tools import commands
from app.tools.extra_tools import WEB_KEY, web_settings

router = APIRouter(tags=["work"])


# --- comandi -------------------------------------------------------------------------------


class Decision(BaseModel):
    approve: bool


@router.post("/commands/{command_id}/decide", status_code=status.HTTP_204_NO_CONTENT)
async def decide(command_id: uuid.UUID, body: Decision, sessionmaker: SessionmakerDep) -> Response:
    """Approva o rifiuta un comando in attesa (l'agente riprende subito)."""
    if not commands.broker.decide(command_id, body.approve):
        raise HTTPException(status.HTTP_409_CONFLICT, "Nessun comando in attesa con questo id")
    from app.security import audit

    await audit.record(
        sessionmaker,
        kind="approval",
        name=str(command_id),
        actor="utente",
        outcome="approved" if body.approve else "rejected",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class CommandOut(BaseModel):
    id: uuid.UUID
    command: str
    reason: str
    status: str
    exit_code: int | None
    output: str
    duration_ms: int | None

    model_config = {"from_attributes": True}


@router.get("/commands", response_model=list[CommandOut])
async def list_commands(
    session: SessionDep, workspace_id: uuid.UUID | None = None, limit: int = 50
) -> list[CommandRun]:
    query = select(CommandRun).order_by(CommandRun.created_at.desc()).limit(min(limit, 200))
    if workspace_id:
        query = query.where(CommandRun.workspace_id == workspace_id)
    return list(await session.scalars(query))


class CommandSettingsIO(BaseModel):
    allowlist: list[str] = Field(max_length=200)
    auto_approve: bool = False
    sandbox: bool = True
    # Nella sandbox tutti i comandi senza chiedere (copia isolata, senza rete).
    sandbox_all: bool = True
    # Nella sandbox anche una shell: pipe, `&&`, redirezioni.
    sandbox_shell: bool = False
    # Solo in lettura: Docker risponde?
    sandbox_available: bool = False


@router.get("/settings/commands", response_model=CommandSettingsIO)
async def get_command_settings(session: SessionDep) -> CommandSettingsIO:
    s = await commands.load_command_settings(session)
    return CommandSettingsIO(
        allowlist=s.allowlist,
        auto_approve=s.auto_approve,
        sandbox=s.sandbox,
        sandbox_all=s.sandbox_all,
        sandbox_shell=s.sandbox_shell,
        sandbox_available=await asyncio.to_thread(commands.sandbox_ready),
    )


@router.put("/settings/commands", response_model=CommandSettingsIO)
async def put_command_settings(session: SessionDep, body: CommandSettingsIO) -> CommandSettingsIO:
    allowlist = [" ".join(e.split()) for e in body.allowlist if e.strip()]
    await commands.save_command_settings(
        session,
        commands.CommandSettings(
            allowlist, body.auto_approve, body.sandbox, body.sandbox_all, body.sandbox_shell
        ),
    )
    return await get_command_settings(session)


# --- ricerca web ---------------------------------------------------------------------------


class WebSettingsIn(BaseModel):
    provider: Literal["none", "searxng", "brave", "tavily"] = "none"
    url: str = Field(default="", max_length=300)
    # None = invariata, "" = rimuove la chiave.
    api_key: str | None = None


class WebSettingsOut(BaseModel):
    provider: str
    url: str
    has_key: bool


def _web_out(value: dict[str, object]) -> WebSettingsOut:
    return WebSettingsOut(
        provider=str(value.get("provider") or "none"),
        url=str(value.get("url") or ""),
        has_key=bool(value.get("api_key_encrypted")),
    )


@router.get("/settings/web", response_model=WebSettingsOut)
async def get_web(session: SessionDep) -> WebSettingsOut:
    return _web_out(await web_settings(session))


@router.put("/settings/web", response_model=WebSettingsOut)
async def put_web(session: SessionDep, body: WebSettingsIn) -> WebSettingsOut:
    if body.provider == "searxng" and not body.url.startswith(("http://", "https://")):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Indirizzo di SearXNG mancante")
    value = await web_settings(session)
    value.update(provider=body.provider, url=body.url.strip())
    if body.api_key is not None:
        value["api_key_encrypted"] = encrypt(body.api_key) if body.api_key else None
    setting = await session.get(AppSetting, WEB_KEY)
    if setting is None:
        session.add(AppSetting(key=WEB_KEY, value=value))
    else:
        setting.value = value
    await session.commit()
    return _web_out(value)


# --- attività ------------------------------------------------------------------------------


Priority = Literal["critical", "high", "normal", "low"]


class TaskIn(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    detail: str = Field(default="", max_length=2000)
    workspace_id: uuid.UUID | None = None
    priority: Priority = "normal"
    due_on: date | None = None


class TaskPatch(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=300)
    detail: str | None = Field(default=None, max_length=2000)
    status: Literal["open", "done", "cancelled"] | None = None
    priority: Priority | None = None
    # Assente = non cambia; null = toglie la scadenza.
    due_on: date | None = None


class TaskOut(BaseModel):
    id: uuid.UUID
    title: str
    detail: str
    status: str
    source: str
    workspace_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    priority: str
    due_on: date | None
    # La scadenza a parole («scade domani»), vuota se non c'è.
    due_label: str = ""

    model_config = {"from_attributes": True}


def _task_out(task: Task) -> TaskOut:
    return TaskOut.model_validate(task).model_copy(update={"due_label": task_order.due_label(task)})


@router.get("/tasks", response_model=list[TaskOut])
async def list_tasks(
    session: SessionDep, workspace_id: uuid.UUID | None = None, status_filter: str = "open"
) -> list[TaskOut]:
    """Attività del workspace e quelle generali (senza workspace), nell'ordine in cui farle."""
    scope = (
        or_(Task.workspace_id == workspace_id, Task.workspace_id.is_(None))
        if workspace_id
        else Task.workspace_id.is_(None)
    )
    query = select(Task).where(scope, Task.status == status_filter)
    return [_task_out(t) for t in task_order.in_order(list(await session.scalars(query)))]


@router.post("/tasks", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
async def create_task(session: SessionDep, body: TaskIn) -> TaskOut:
    if body.workspace_id and await session.get(Workspace, body.workspace_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
    task = Task(
        title=body.title.strip(),
        detail=body.detail.strip(),
        workspace_id=body.workspace_id,
        source="user",
        priority=body.priority,
        due_on=body.due_on,
    )
    session.add(task)
    await session.commit()
    return _task_out(task)


async def _task(session: SessionDep, task_id: uuid.UUID) -> Task:
    task = await session.get(Task, task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attività non trovata")
    return task


@router.patch("/tasks/{task_id}", response_model=TaskOut)
async def update_task(session: SessionDep, task_id: uuid.UUID, body: TaskPatch) -> TaskOut:
    task = await _task(session, task_id)
    if body.title is not None:
        task.title = body.title.strip()
    if body.detail is not None:
        task.detail = body.detail.strip()
    if body.status is not None:
        task.status = body.status
        task.done_at = utcnow() if body.status != "open" else None
    if body.priority is not None:
        task.priority = body.priority
    if "due_on" in body.model_fields_set:
        task.due_on = body.due_on
    await session.commit()
    return _task_out(task)


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task(session: SessionDep, task_id: uuid.UUID) -> Response:
    await session.delete(await _task(session, task_id))
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- valutazione del context engine ------------------------------------------------------


@router.post("/evals/run")
async def run_evals(
    request: Request, sessionmaker: SessionmakerDep, answers: bool = False
) -> dict[str, object]:
    """Domande di evals/cases.json: il file atteso o il ricordo atteso tra i primi risultati?"""
    path = REPO_ROOT / "evals" / "cases.json"
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Manca evals/cases.json")
    indexer = getattr(request.app.state, "indexer", None)
    memory = getattr(request.app.state, "memory", None)
    if indexer is None or memory is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Indice o memoria non disponibili")
    try:
        cases = load_all_cases(path)
    except (ValueError, OSError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    report = await run_cases(cases, sessionmaker, indexer, memory)
    model = None
    if answers:
        # Con lo stesso modello locale che estrae i ricordi: confrontabile nel tempo.
        model = indexer.provider.normalize((await indexer.settings()).extraction_model)
        report = await judge_answers(report, indexer.provider, model)
    # Soglie e regressioni: confronto con l'ultima esecuzione superata, storico condiviso con
    # `make eval` (data/evals-history.jsonl).
    from app.evals import append_history, gate, history_path, load_thresholds, read_history
    from app.evals.__main__ import _entry, _metrics

    base = path.parent
    history = read_history(history_path())
    thresholds = load_thresholds(base / "thresholds.json")
    passed, failures = gate(_metrics(report), thresholds, history)
    append_history(history_path(), _entry(report, passed, failures, "interfaccia"))
    return {
        **report.as_dict(),
        "file": str(path.relative_to(REPO_ROOT)),
        "model": model,
        "gate": {"passed": passed, "failures": failures, "thresholds": thresholds},
        "history": read_history(history_path(), 10),
    }
