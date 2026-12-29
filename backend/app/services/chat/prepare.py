"""Preparazione di una richiesta: conversazione, scala dei modelli, allegati, contesto."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.auto import (
    AUTO,
    Rung,
    build_ladder,
    load_ladder,
    load_options,
    requirements_text,
    rung_for,
)
from app.agents.profiles import profile_of
from app.agents.routing import (
    clean_handoff,
)
from app.api.schemas import ChatRequest, ImageOptions
from app.db.models import (
    AppSetting,
    Attachment,
    Conversation,
    EditProposal,
    Message,
    Workspace,
    utcnow,
)
from app.llm.base import (
    ChatMessage,
    ModelInfo,
    ModelProvider,
    ProviderError,
)
from app.llm.images import IMAGE_CAPABILITY, VIDEO_CAPABILITY
from app.runtime import capabilities
from app.runtime.context import MemoryQuery, build_context
from app.runtime.models import choose_models
from app.services.auto_history import (
    paid_models,
    spent_this_month,
    turns_from,
)
from app.services.chat.prompts import (
    PROVE_IT,
    active_messages,
    make_title,
    summary_messages,
    to_chat_message,
)
from app.services.project import choose_specialist
from app.tools.extra_tools import web_settings
from app.workspace import files, git

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreparedChat:
    conversation_id: uuid.UUID
    history: list[ChatMessage]
    created: bool
    # Modelli da provare in ordine: uno solo in modalità manuale.
    ladder: list[Rung]
    auto: bool = False
    workspace_id: uuid.UUID | None = None
    system: str | None = None
    # Letture già fatte in questo giro (strumento + argomenti): una ripetuta non si riesegue.
    seen_reads: dict[str, bool] = field(default_factory=dict)
    commands_run: list[str] = field(default_factory=list)
    tools: list[dict[str, object]] = field(default_factory=list)
    # Solo strumenti MCP fuori da un workspace: i modelli senza strumenti li ignorano.
    tools_optional: bool = False
    # Specialista (slug@versione) e skill attive: per il registro e l'interfaccia.
    specialist: str = ""
    specialist_reason: str = ""
    # Compito del tavolo («run:task») o routine («routine:id:lavoro»): le azioni MCP hanno una
    # ricevuta e non si ripetono se il lavoro riparte dopo un'interruzione.
    idempotency_scope: str = ""
    # Questo giro dell'agente: un tentativo nuovo dello stesso lavoro ne ha un altro.
    execution_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Più specialisti adatti allo stack e la richiesta non sceglie: l'utente può indicarne uno.
    specialist_candidates: list[dict[str, str]] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    # Chi agisce e quale richiesta: per il registro delle azioni.
    actor: str = "chat"
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    # Per gli agenti CLI: cartella in cui lavorano e istruzioni senza i nostri strumenti.
    workspace_root: str | None = None
    agent_system: str | None = None
    # Modalità Immagine: opzioni e descrizione dell'immagine da generare.
    image: ImageOptions | None = None
    # Immagine da modificare (allegata o generata prima nella conversazione).
    image_source_id: uuid.UUID | None = None
    prompt: str = ""
    # Ultima richiesta scritta dall'utente: serve per controllare le risposte in Auto.
    request: str = ""
    # Auto: gradino di partenza (per la memoria della conversazione) e permesso di salire a un
    # modello remoto senza chiedere (budget cloud del giorno, o consenso dato al tavolo).
    auto_start: str | None = None
    remote_ok: bool = False
    verify: bool = False
    # Il lavoro finito passa dal giudice sull'obiettivo (sempre, se le modifiche si applicano da
    # sole: serve il suo sì).
    judge: bool = False
    # Tavolo di lavoro: contenuto dei file con le modifiche già proposte in questa esecuzione.
    overlay: dict[str, str] | None = None
    # Fonti messe nel prompt dal context engine (pezzi del progetto, conversazioni passate).
    context: dict[str, Any] | None = None

    @property
    def model(self) -> str:
        return self.ladder[0].model


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)


async def _safe_models(provider: ModelProvider) -> list[ModelInfo]:
    try:
        return await provider.list_models()
    except ProviderError:
        return []


def _manual_rung(
    model: str,
    info: ModelInfo | None,
    think: bool | None,
    workspace: Workspace | None,
    needs_vision: bool,
) -> Rung:
    """Il modello scelto a mano, con i controlli di privacy e capability."""
    if info is None:
        # Modello sconosciuto (es. Ollama non raggiungibile): sarà il provider a rispondere.
        return Rung(model, think, False)
    if workspace and info.remote and workspace.privacy_policy == "local_only":
        raise _unprocessable(
            f"Il workspace «{workspace.name}» è solo locale: {model} "
            "invierebbe il codice fuori dalla macchina."
        )
    if workspace and not {"tools", "agent"} & set(info.capabilities):
        raise _unprocessable(f"{model} non supporta gli strumenti: scegli un modello con 'tools'.")
    if needs_vision and "vision" not in info.capabilities:
        raise _unprocessable(
            f"{model} non vede le immagini: scegli un modello con 'vision' oppure Auto."
        )
    return rung_for(info, think)


async def resolve_ladder(
    session: AsyncSession,
    requested: str,
    models: list[ModelInfo],
    workspace: Workspace | None,
    think: bool | None = None,
    needs_vision: bool = False,
    normalize: Callable[[str], str] = lambda ref: ref,
    needs_tools: bool | None = None,
) -> list[Rung]:
    """Modelli da usare per una risposta: la scala Auto filtrata, oppure il modello scelto con
    i controlli di privacy e capability. Usata dalla chat e dagli agenti del tavolo."""
    tools_needed = workspace is not None if needs_tools is None else needs_tools
    over_limit = await spending_blocked(session)
    # Soglie per provider (Q3, spente di default): oltre la soglia, i suoi modelli non si usano.
    from app.runtime.limits import provider_blocked, provider_of

    providers_over = await provider_blocked(session)
    if requested == AUTO:
        ladder = build_ladder(
            await load_ladder(session),
            models,
            needs_tools=tools_needed,
            needs_vision=needs_vision,
            allow_remote=workspace is None or workspace.privacy_policy != "local_only",
            normalize=normalize,
        )
        if over_limit is not None:
            ladder = [r for r in ladder if not over_limit(r)]
        ladder = [r for r in ladder if provider_of(r.model) not in providers_over]
        if not ladder:
            raise _unprocessable(
                "Nessun modello della scala Auto è adatto (servono "
                f"{requirements_text(tools_needed, needs_vision)}): "
                "aggiungine uno nelle impostazioni."
            )
        return ladder
    info = next((m for m in models if m.name == requested), None)
    rung = _manual_rung(
        requested, info, think, workspace if tools_needed or workspace else None, needs_vision
    )
    if over_limit is not None and over_limit(rung):
        options = await load_options(session)
        from app.runtime.limits import Exceeded

        spent = Exceeded(
            "Globale", "costo", await spent_this_month(session), options.monthly_limit_usd
        )
        raise _unprocessable(
            f"{spent.reason} (tetto di spesa del mese): {requested} è a pagamento. Alza il limite "
            "nelle impostazioni o usa un modello locale."
        )
    if (blocked := providers_over.get(provider_of(rung.model))) is not None:
        raise _unprocessable(
            f"{blocked.reason} ({provider_of(rung.model)}): scegli un modello di un altro "
            "provider o alza la soglia nelle impostazioni."
        )
    return [rung]


async def spending_blocked(session: AsyncSession) -> Callable[[Rung], bool] | None:
    """Con il tetto di spesa del mese raggiunto, dice quali modelli non si possono usare: quelli
    remoti con un prezzo o che questo mese sono già costati qualcosa. None = nessun blocco."""
    limit = (await load_options(session)).monthly_limit_usd
    if limit <= 0 or await spent_this_month(session) < limit:
        return None
    paid = await paid_models(session)
    return lambda r: r.remote and (bool(r.price_in or r.price_out) or r.model in paid)


async def _image_rung(
    session: AsyncSession,
    requested: str,
    models: list[ModelInfo],
    workspace: Workspace | None,
    normalize: Callable[[str], str],
) -> Rung:
    """Modello per generare immagini: quello scelto, oppure (Auto) il predefinito delle
    impostazioni, oppure il primo disponibile."""
    image_models = [m for m in models if IMAGE_CAPABILITY in m.capabilities]
    if requested == AUTO or requested not in {m.name for m in models}:
        setting = await session.get(AppSetting, "image_defaults")
        preferred = normalize(setting.value.get("model") or "") if setting and setting.value else ""
        info = next((m for m in image_models if m.name in (requested, preferred)), None)
        # Mai un video senza averlo chiesto: ci mette minuti.
        info = info or next(
            (m for m in image_models if VIDEO_CAPABILITY not in m.capabilities), None
        )
    else:
        info = next(m for m in models if m.name == requested)
    if info is None:
        raise _unprocessable(
            "Nessun modello per generare immagini: aggiungi ComfyUI o un provider con un modello "
            "«immagini» nelle impostazioni."
        )
    if IMAGE_CAPABILITY not in info.capabilities:
        raise _unprocessable(f"{info.name} non genera immagini: scegli un modello «immagini».")
    if workspace and info.remote and workspace.privacy_policy == "local_only":
        raise _unprocessable(
            f"Il workspace «{workspace.name}» è solo locale: {info.name} è un servizio remoto."
        )
    return rung_for(info, None)


def _image_source(
    body: ChatRequest,
    new: list[Attachment],
    known: dict[str, Attachment],
    conversation_id: uuid.UUID,
) -> uuid.UUID | None:
    """Immagine da modificare: quella indicata (deve stare nella conversazione) oppure la prima
    immagine allegata al messaggio. None = si genera da zero."""
    assert body.image is not None
    if body.image.source_id is not None:
        source = known.get(str(body.image.source_id))
        if source is None or source.kind != "image" or source.conversation_id != conversation_id:
            raise _unprocessable("L'immagine da modificare non è in questa conversazione")
        return source.id
    return next((a.id for a in new if a.kind == "image"), None)


def _tool_name(tool: dict[str, object]) -> str:
    function = tool.get("function")
    return str(function.get("name", "")) if isinstance(function, dict) else ""


async def _load_attachments(session: AsyncSession, ids: list[str]) -> dict[str, Attachment]:
    if not ids:
        return {}
    rows = await session.scalars(
        select(Attachment).where(
            Attachment.id.in_([uuid.UUID(i) for i in ids]),
            # I documenti di progetto e di specialista restano dove sono.
            Attachment.workspace_id.is_(None),
            Attachment.specialist_id.is_(None),
        )
    )
    return {str(a.id): a for a in rows}


async def prepare_chat(
    session: AsyncSession,
    body: ChatRequest,
    default_model: str,
    provider: ModelProvider,
) -> PreparedChat:
    """Crea o carica la conversazione e salva il messaggio utente prima dello streaming,
    così gli errori (404, 422) arrivano come normali risposte HTTP."""
    created = body.conversation_id is None
    if body.conversation_id is None:
        if body.workspace_id and await session.get(Workspace, body.workspace_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
        conversation = Conversation(
            title=make_title(body.content or "Allegati"),
            model=AUTO if body.image else (body.model or default_model),
            workspace_id=body.workspace_id,
        )
        session.add(conversation)
        await session.flush()
        previous: list[Message] = []
    else:
        found = await session.scalar(
            select(Conversation)
            .where(Conversation.id == body.conversation_id)
            .options(selectinload(Conversation.messages))
        )
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversazione non trovata")
        conversation = found
        previous = list(conversation.messages)
        # Una ripresa usa il modello confermato solo per questo turno, e un'immagine usa il
        # modello di immagini solo per questa richiesta: la conversazione resta com'era.
        if body.model and not body.resume and body.image is None:
            conversation.model = body.model

    # Allegati del nuovo messaggio: devono esistere e non appartenere ad altre conversazioni.
    new_attachments: list[Attachment] = []
    if body.attachment_ids and not body.resume:
        found_attachments = await _load_attachments(session, [str(i) for i in body.attachment_ids])
        for attachment_id in body.attachment_ids:
            attachment = found_attachments.get(str(attachment_id))
            if (
                attachment is None
                or attachment.conversation_id not in (None, conversation.id)
                or attachment.team_id is not None  # documento di un tavolo
            ):
                await session.rollback()
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, f"Allegato {attachment_id} non trovato"
                )
            new_attachments.append(attachment)

    workspace = (
        await session.get(Workspace, conversation.workspace_id)
        if conversation.workspace_id
        else None
    )
    # Le immagini contano per la scelta del modello se arrivano ora o se l'ultimo messaggio
    # utente (che si sta riprendendo) ne aveva.
    last_user = next((m for m in reversed(previous) if m.role == "user"), None)
    resumed_ids = (last_user.attachment_ids or []) if (body.resume and last_user) else []
    history_ids = sorted({i for m in previous for i in (m.attachment_ids or [])})
    known = await _load_attachments(session, history_ids)
    for a in new_attachments:
        known[str(a.id)] = a
    needs_vision = any(a.kind == "image" for a in new_attachments) or any(
        known.get(i) is not None and known[i].kind == "image" for i in resumed_ids
    )

    normalize: Callable[[str], str] = getattr(provider, "normalize", lambda ref: ref)
    requested = normalize(body.model or conversation.model)
    if body.model and not body.resume and body.image is None:
        conversation.model = requested
    models = await _safe_models(provider)
    image_source: uuid.UUID | None = None
    try:
        if body.image is not None:
            ladder = [await _image_rung(session, requested, models, workspace, normalize)]
            image_source = _image_source(body, new_attachments, known, conversation.id)
        else:
            ladder = await resolve_ladder(
                session, requested, models, workspace, body.think, needs_vision, normalize
            )
    except HTTPException:
        # Niente conversazione né messaggio salvati per una richiesta rifiutata.
        await session.rollback()
        raise

    summary = None
    web_enabled = False
    if workspace is not None:
        try:
            summary = await asyncio.to_thread(files.project_summary, workspace.root_path)
        except OSError:
            summary = None
        web_enabled = (await web_settings(session)).get("provider", "none") != "none"
    # Lingua, skill e progetto guardano l'ultimo messaggio scritto dall'utente (in una ripresa,
    # quello precedente).
    last_text = body.content if not body.resume else (last_user.content if last_user else "")

    # Specialista: scelto nell'header, predefinito del progetto, o adatto allo stack. Porta le sue
    # istruzioni e skill, gli strumenti del suo profilo di base e le sue note curate; il progetto
    # porta convenzioni e documenti. I ricordi restano quelli del workspace (isolati).
    if body.specialist is not None:
        conversation.specialist = body.specialist
    stack = list(summary.stack) if summary is not None else []
    spec, spec_reason, candidates = choose_specialist(
        conversation.specialist or None, workspace, stack, last_text
    )
    working = spec if body.image is None else None
    # Capacità della chat: dal suo contesto (workspace, impostazioni). Lo specialista aggiunge
    # conoscenze, istruzioni e skill, non toglie né concede capacità (Q1).
    if workspace is None:
        web_enabled = (await web_settings(session)).get("provider", "none") != "none"
    granted = capabilities.resolve(
        mode="chat", workspace=workspace is not None, web_enabled=web_enabled,
        image=body.image is not None,
    )  # fmt: skip
    repo = workspace is None or await asyncio.to_thread(git.is_repo, workspace.root_path)
    allowed = capabilities.tools_for(granted, git=repo)
    offered = {t.name for t in allowed}
    identity = ""
    if working is not None:
        # Skill per questo incarico: solo quelle che la richiesta chiama e che si possono seguire
        # con gli strumenti dello specialista.
        profile = profile_of(working.slug, last_text, offered)
        identity = f"Lavori come {working.name}." + (
            f"\n{profile.instructions}" if profile.instructions else ""
        )

    conversation.updated_at = utcnow()
    # Lega messaggi, strumenti e registro di questa richiesta (traccia).
    request_id = uuid.uuid4().hex[:16]
    if not body.resume:
        for attachment in new_attachments:
            attachment.conversation_id = conversation.id
        user_message = Message(
            conversation_id=conversation.id,
            role="user",
            content=body.content,
            attachment_ids=[str(a.id) for a in new_attachments] or None,
            request_id=request_id,
        )
        session.add(user_message)
        previous.append(user_message)
    await session.commit()

    # Dopo un riassunto il modello riceve quello, non i messaggi di prima.
    summary_row, active = active_messages(previous)
    if body.resume and last_user is not None and not any(m.role == "user" for m in active):
        active.insert(0, last_user)  # la richiesta da riprendere è finita nel riassunto
    last_user_index = max((i for i, m in enumerate(active) if m.role == "user"), default=-1)
    history = [
        to_chat_message(m, known, with_images=(i == last_user_index)) for i, m in enumerate(active)
    ]
    head = summary_messages(summary_row)
    history = [*head, *history]
    last_user_index += len(head) if last_user_index >= 0 else 0
    if body.resume and last_user_index >= 0:
        # Ripresa dopo la conferma: del tentativo fallito restano solo gli strumenti usati.
        history = clean_handoff(
            history,
            last_user_index + 1,
            "il modello precedente",
            "non è riuscito a completare la richiesta",
        )

    recent = [m.content for m in previous if m.role == "user"][-2:]
    built = await build_context(
        session,
        workspace=workspace,
        request=last_text,
        tools=allowed,
        summary=summary,
        notes=(PROVE_IT,) if any(t.name == "propose_edit" for t in allowed) else (),
        mcp="mcp" in granted,
        tools_optional=workspace is None,
        specialist=working,
        identity=identity,
        offered=offered,
        project=body.image is None,
        memory=(
            MemoryQuery(conversation.id, "\n".join(recent) or last_text, ladder[0])
            if body.image is None
            else None
        ),
    )

    overlay = await pending_overlay(session, conversation.id) if workspace is not None else None

    auto = requested == AUTO and body.image is None
    auto_start, remote_ok, verify = None, False, False
    if auto:
        choice = await choose_models(
            session, ladder, history, built.system, built.tools, last_text, models,
            turns=turns_from(previous), specialist=working, normalize=normalize,
        )  # fmt: skip
        ladder, remote_ok, verify, auto_start = (
            choice.ladder, choice.remote_ok, choice.verify, choice.auto_start
        )  # fmt: skip
        if choice.note:
            spec_reason += f" · {choice.note}"
    return PreparedChat(
        conversation.id,
        history,
        created,
        ladder=ladder,
        request_id=request_id,
        auto=requested == AUTO,
        workspace_id=workspace.id if workspace else None,
        system=built.system,
        tools=built.tools,
        tools_optional=built.tools_optional,
        specialist=built.specialist,
        specialist_reason=spec_reason,
        specialist_candidates=[{"slug": c.slug, "name": c.name} for c in candidates],
        skills=built.skills,
        workspace_root=workspace.root_path if workspace else None,
        agent_system=built.agent_system,
        image=body.image,
        image_source_id=image_source if body.image is not None else None,
        prompt=body.content,
        request=last_text,
        auto_start=auto_start,
        remote_ok=remote_ok,
        verify=verify,
        judge=workspace is not None
        and (workspace.auto_apply or (await load_options(session)).judge_goal),
        context=built.memory,
        overlay=overlay,
    )


async def pending_overlay(session: AsyncSession, conversation_id: uuid.UUID) -> dict[str, str]:
    """File con le modifiche proposte in questa conversazione e non ancora decise: le letture
    e la sandbox li vedono così, e una nuova proposta parte da lì."""
    rows = await session.scalars(
        select(EditProposal)
        .where(EditProposal.conversation_id == conversation_id, EditProposal.status == "pending")
        .order_by(EditProposal.created_at)
    )
    return {p.path: p.new_content for p in rows}
