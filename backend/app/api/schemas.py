import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PrivacyPolicy = Literal["local_only", "cloud_allowed"]


class ModelOut(BaseModel):
    name: str
    provider: str
    capabilities: list[str]
    parameter_size: str | None
    size_bytes: int | None
    remote: bool


class ModelsOut(BaseModel):
    default: str
    models: list[ModelOut]


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    request_id: str = ""
    tool_calls: list[dict[str, Any]] | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    attachment_ids: list[str] | None = None
    model: str | None
    tokens_in: int | None
    tokens_out: int | None
    duration_ms: int | None
    gen_ms: int | None = None
    prompt_ms: int | None = None
    load_ms: int | None = None
    cost_usd: float | None = None
    gpu_percent: int | None = None
    gpu: str | None = None
    meta: dict[str, Any] | None = None
    created_at: datetime


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID | None
    title: str
    model: str
    specialist: str = ""
    created_at: datetime
    updated_at: datetime


class ConversationOut(ConversationSummary):
    messages: list[MessageOut]
    attachments: list["AttachmentOut"] = []


class SummaryRequest(BaseModel):
    """Riassumi e riparti: il modello scelto nella chat (vuoto = quello della conversazione)."""

    model: str | None = Field(default=None, max_length=200)


class ConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


ImageQuality = Literal["low", "medium", "high"]


class ImageOptions(BaseModel):
    """Generazione di immagini: dimensioni in pixel, qualità e numero di immagini."""

    width: int = Field(default=1024, ge=256, le=4096)
    height: int = Field(default=1024, ge=256, le=4096)
    quality: ImageQuality = "medium"
    n: int = Field(default=1, ge=1, le=4)
    seed: int | None = None
    # Modifica di un'immagine già nella conversazione (es. una generata prima). Se manca e il
    # messaggio ha un'immagine allegata, si modifica quella.
    source_id: uuid.UUID | None = None
    # Quanto cambiarla: 0.05 = ritocco, 1 = rifatta da capo.
    strength: float = Field(default=0.7, ge=0.05, le=1.0)
    # Maschera (allegato PNG, bianco = zona da ridisegnare): il resto resta identico.
    mask_id: uuid.UUID | None = None
    # Un modello locale riscrive il prompt in inglese, più dettagliato (solo immagini locali).
    enhance: bool = True
    # Solo con un modello video: durata in secondi; oltre 5 il video è fatto a segmenti.
    seconds: int = Field(default=3, ge=1, le=20)


class ImageDefaults(BaseModel):
    """Valori proposti nella modalità Immagine (Impostazioni → Immagini)."""

    model: str | None = None
    width: int = Field(default=1024, ge=256, le=4096)
    height: int = Field(default=1024, ge=256, le=4096)
    quality: ImageQuality = "medium"
    n: int = Field(default=1, ge=1, le=4)


class ChatRequest(BaseModel):
    conversation_id: uuid.UUID | None = None
    # Solo per una conversazione nuova: la lega al workspace e attiva gli strumenti.
    workspace_id: uuid.UUID | None = None
    # "auto" lascia scegliere e scalare al sistema.
    model: str | None = None
    content: str = ""
    attachment_ids: list[uuid.UUID] = []
    # Riprende la conversazione senza un nuovo messaggio (dopo la conferma di una scalata).
    resume: bool = False
    # None = comportamento di default del modello; False disattiva il "thinking" (qwen3).
    think: bool | None = None
    # Presente = genera immagini dal testo (il modello deve avere "image_generation").
    image: ImageOptions | None = None
    # Specialista per questa conversazione (slug); "" = scelta automatica, None = invariato.
    specialist: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def _content_or_resume(self) -> "ChatRequest":
        if self.image is not None and not self.content.strip():
            raise ValueError("Descrivi l'immagine da generare")
        if self.resume:
            if self.conversation_id is None:
                raise ValueError("resume richiede conversation_id")
        elif not self.content.strip() and not self.attachment_ids:
            raise ValueError("Messaggio vuoto")
        return self


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    root_path: str = Field(min_length=1)
    privacy_policy: PrivacyPolicy = "local_only"


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    privacy_policy: PrivacyPolicy | None = None
    # Applica da sé le modifiche della chat quando i test passano.
    auto_apply: bool | None = None


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    root_path: str
    privacy_policy: str
    auto_apply: bool = False
    created_at: datetime


class TreeEntry(BaseModel):
    path: str
    type: Literal["file", "dir"]
    size: int | None = None


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    path: str
    text: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool


class ProposalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID | None
    path: str
    kind: str
    explanation: str
    diff: str
    status: str
    created_at: datetime
    decided_at: datetime | None
    revertible: bool = False
    reverted_at: datetime | None = None


class ApplyOut(ProposalOut):
    # Modifiche precedenti sullo stesso file, applicate insieme perché questa parte da loro.
    also_applied: list[uuid.UUID] = []


class RevertIn(BaseModel):
    proposal_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


ProviderKind = Literal["ollama", "openai", "comfyui", "claude_code", "copilot"]
HTTP_KINDS = ("ollama", "openai", "comfyui")


class ProviderModel(BaseModel):
    id: str = Field(min_length=1)
    capabilities: list[str] = ["completion"]
    context_length: int | None = None
    # Remoto anche se il provider è locale (modelli ":cloud" di Ollama).
    remote: bool = False
    # Dollari per milione di token, per il calcolo dei costi (vuoto = gratis o sconosciuto).
    price_in: float | None = Field(default=None, ge=0)
    price_out: float | None = Field(default=None, ge=0)


class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    kind: ProviderKind = "openai"
    # Per gli agenti CLI (claude_code, copilot) è il comando da eseguire, es. "claude".
    base_url: str = Field(min_length=1)
    api_key: str | None = None
    remote: bool = True
    enabled: bool = True
    models: list[ProviderModel] = []
    # Elenco dei modelli se non è quello predefinito (percorso relativo alla base o URL).
    models_url: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check(self) -> "ProviderIn":
        if self.kind == "openai":
            from app.llm.registry import split_base_url

            self.base_url = split_base_url(self.base_url)
        if self.kind in HTTP_KINDS and not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url deve iniziare con http:// o https://")
        if self.kind not in HTTP_KINDS:
            self.remote = True  # gli agenti CLI mandano sempre i dati ai loro servizi cloud
        return self


class ProviderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, min_length=1)
    # None = invariata, "" = rimuove la chiave.
    api_key: str | None = None
    remote: bool | None = None
    enabled: bool | None = None
    models: list[ProviderModel] | None = None
    # "" = torna all'elenco predefinito.
    models_url: str | None = Field(default=None, max_length=500)


class ProviderOut(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    kind: ProviderKind
    base_url: str
    has_key: bool
    remote: bool
    enabled: bool
    models: list[ProviderModel]
    models_url: str | None = None
    from_server: bool = False  # nodo host: è il collegamento al server


class DiscoverIn(BaseModel):
    """Modelli offerti da un servizio: per un provider salvato o prima di salvarlo."""

    provider_id: uuid.UUID | None = None
    kind: ProviderKind | None = None
    base_url: str | None = None
    api_key: str | None = None
    models_url: str | None = None


class DiscoveredModel(BaseModel):
    id: str
    capabilities: list[str]
    context_length: int | None = None
    description: str | None = None
    remote: bool = False
    price_in: float | None = None
    price_out: float | None = None


class AttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    mime: str
    kind: str
    size: int
    created_at: datetime


class AutoSettings(BaseModel):
    """Scala della modalità Auto: dal modello più leggero al più capace.
    Voci: "qwen3:8b", "qwen3:8b+think" (con ragionamento), "@openrouter/…" (remoto)."""

    ladder: list[str] = Field(min_length=1)
    # Token cloud al giorno usabili senza chiedere conferma (0 = chiede sempre).
    cloud_budget_tokens: int = Field(default=0, ge=0, le=100_000_000)
    # Ogni risposta viene controllata dal modello del gradino successivo (più lento).
    verify_answers: bool = False
    # Tetto di spesa del mese in dollari (0 = nessuno).
    monthly_limit_usd: float = Field(default=0, ge=0, le=100_000)
    # Cloud senza limite: niente domanda e niente tetto di token al giorno.
    cloud_unlimited: bool = False
    # A lavoro finito in chat, un secondo passaggio confronta il codice con la richiesta.
    judge_goal: bool = True


class RungStatsOut(BaseModel):
    starts: int
    successes: int


class AutoSettingsOut(AutoSettings):
    default_ladder: list[str]
    # Per voce della scala: quante volte è stata il punto di partenza e quante ha risposto.
    stats: dict[str, RungStatsOut] = {}
    cloud_used_today: int = 0
    spent_month_usd: float = 0
    spent_today_usd: float = 0


SectionColor = Literal["violet", "sky", "emerald", "amber", "rose", "slate"]


class TeamSectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    description: str = ""
    color: SectionColor = "slate"


class TeamSectionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    description: str | None = None
    color: SectionColor | None = None
    position: int | None = None


class TeamSectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str
    color: str
    position: int


# Specialista dell'agente (slug): i profili storici più quelli configurati. Si verifica che
# esista e sia attivo quando si salva l'agente.
AgentProfile = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")]


class TeamAgentIn(BaseModel):
    section_id: uuid.UUID
    name: str = Field(min_length=1, max_length=60)
    model: str = "auto"
    persona: str = ""
    can_edit: bool = False
    profile: AgentProfile = "general"
    auto_start: str | None = None


class TeamAgentPatch(BaseModel):
    section_id: uuid.UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=60)
    model: str | None = None
    persona: str | None = None
    can_edit: bool | None = None
    profile: AgentProfile | None = None
    # "" toglie la partenza fissata (torna la stima di difficoltà).
    auto_start: str | None = None
    # False: fuori dal tavolo (non partecipa ai lavori, resta per essere rimesso).
    seated: bool | None = None


class TeamAgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    section_id: uuid.UUID
    name: str
    model: str
    persona: str
    can_edit: bool
    profile: str
    position: int
    auto_start: str | None = None
    seated: bool = True


class AgentSuggestionOut(BaseModel):
    """Un agente proposto: di sistema (mancante dal tavolo) o generato da una descrizione."""

    name: str
    persona: str
    profile: str
    can_edit: bool
    section: str | None = None  # sezione di sistema in cui siede di solito


class SpecialistSuggestIn(BaseModel):
    request: str = Field(max_length=20_000)


class AgentGenerateIn(BaseModel):
    description: str = Field(min_length=3, max_length=2000)
    section_id: uuid.UUID | None = None


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    workspace_id: uuid.UUID | None = None
    # Parte con le sezioni Design, Ragionamento, Codice, Revisione e un agente ciascuna.
    with_defaults: bool = True


class TeamPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    workspace_id: uuid.UUID | None = None
    clear_workspace: bool = False
    coordinator_model: str | None = None
    review_model: str | None = Field(default=None, min_length=1, max_length=200)


class TeamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    workspace_id: uuid.UUID | None
    coordinator_model: str
    review_model: str = "auto-diverso"
    created_at: datetime
    sections: list[TeamSectionOut]
    agents: list[TeamAgentOut]
    documents: list[AttachmentOut] = []


class TeamTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_id: uuid.UUID | None
    agent_name: str
    section_name: str
    position: int
    instruction: str
    depends_on: list[int] | None = None
    round: int = 0
    criteria: str = ""
    status: str
    output: str
    model: str | None
    conversation_id: uuid.UUID | None
    stats: dict[str, Any] | None
    attempts: list[dict[str, Any]] | None = None
    handoff: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None


class TeamRunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    request: str
    status: str
    created_at: datetime


class TeamRunLive(BaseModel):
    """Lavoro in esecuzione in questo processo: ci si collega agli eventi dopo `seq`."""

    seq: int
    phase: str


class TeamRunOut(TeamRunSummary):
    live: TeamRunLive | None = None
    # Piano simulato (status «planned»): agenti, modelli e strumenti previsti per ogni compito.
    simulation: list[dict[str, Any]] | None = None
    # File proposti da più agenti dello stesso lavoro (anche a lavoro finito).
    conflicts: list[dict[str, Any]] | None = None
    # Consumi del lavoro con i limiti (registro, Q3): token, costo, minuti, compiti.
    usage: dict[str, Any] | None = None
    # Consiglio sui modelli dopo un lavoro scadente: segnali e cambi applicabili.
    advice: dict[str, Any] | None = None
    # Comandi chiesti dagli agenti che aspettano la tua approvazione (il compito è fermo lì).
    pending_commands: list[dict[str, Any]] = []
    plan_notes: str
    summary: str
    error: str | None
    tasks: list[TeamTaskOut]
    proposals: list[ProposalOut] = []
    attachments: list[AttachmentOut] = []
    # Per ogni compito, i passi dell'agente (strumenti e testo) per ricostruire la vista.
    steps: dict[str, list[MessageOut]] = {}


class TeamRunIn(BaseModel):
    request: str = Field(min_length=1)
    attachment_ids: list[uuid.UUID] = []
    # Solo il piano, con agenti, modelli e strumenti previsti: nessun agente lavora finché
    # l'utente non chiede di eseguirlo (POST …/runs/{id}/execute).
    simulate: bool = False


class DelegateIn(BaseModel):
    """Una chat affida una richiesta al tavolo."""

    conversation_id: uuid.UUID
    team_id: uuid.UUID | None = None  # None: il tavolo del workspace della chat (o uno nuovo)
    request: str = Field(default="", max_length=8000)  # "": l'ultimo messaggio dell'utente


class TeamDocumentIn(BaseModel):
    attachment_id: uuid.UUID


class TeamConsentIn(BaseModel):
    allow: bool


class TeamBudgetIn(BaseModel):
    """Risposta a «budget esaurito: continuo?». `key`: «run», «task:<id>», «execution:<id>»."""

    key: str = Field(min_length=1, max_length=80)
    allow: bool


class IndexStatusOut(BaseModel):
    state: str
    files: int
    chunks: int
    done: int
    todo: int
    model: str | None
    error: str | None
    updated_at: float | None
    commits: int = 0
    skipped: int = 0
    skipped_in: list[str] = []


class SearchHitOut(BaseModel):
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    text: str
    score: float
    via: tuple[str, ...]


class MemorySettingsIO(BaseModel):
    embedding_model: str = Field(min_length=1, max_length=200)
    auto_index: bool = True
    project_context: bool = True
    conversation_memory: bool = True
    long_term_memory: bool = True
    extraction_model: str = Field(default="qwen3:8b", min_length=1, max_length=200)
    review_mode: Literal["confirm", "use", "off"] = "confirm"


FactKind = Literal["profile", "preference", "decision", "problem", "solution", "project", "fact"]


class FactIn(BaseModel):
    content: str = Field(min_length=8, max_length=2000)
    kind: FactKind = "fact"
    subject: str = Field(default="", max_length=200)
    workspace_id: uuid.UUID | None = None
    pinned: bool = False
    # Vale in tutti i workspace (solo senza workspace). None: profilo e preferenze sì, il resto no.
    is_global: bool | None = None


class DecisionDetails(BaseModel):
    rationale: str = Field(default="", max_length=600)
    alternatives: list[str] = Field(default_factory=list, max_length=6)
    state: Literal["active", "superseded", "revisit"] = "active"
    revisit: str = Field(default="", max_length=300)
    revisit_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class FactPatch(BaseModel):
    content: str | None = Field(default=None, min_length=8, max_length=2000)
    kind: FactKind | None = None
    subject: str | None = Field(default=None, max_length=200)
    pinned: bool | None = None
    details: DecisionDetails | None = None
    is_global: bool | None = None


class FactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    subject: str
    content: str
    workspace_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    source: str
    confidence: float
    status: str
    superseded_by: uuid.UUID | None
    pinned: bool
    is_global: bool = False
    created_at: datetime
    updated_at: datetime
    review: str = ""
    review_note: str = ""
    details: dict[str, Any] | None = None
    replaces_id: uuid.UUID | None = None
    use_count: int = 0
    last_used_at: datetime | None = None


class EntityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    kind: str
    description: str
    workspace_id: uuid.UUID | None


class GraphNode(BaseModel):
    id: str
    name: str
    kind: str
    description: str
    facts: int
    workspace_id: str | None


class GraphEdge(BaseModel):
    id: str
    source: str
    target: str
    kind: str


class GraphOut(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class ExtractIn(BaseModel):
    conversation_id: uuid.UUID | None = None
    limit: int = Field(default=50, ge=1, le=500)


class MemoryStatusOut(BaseModel):
    facts: int
    superseded: int
    pending: int = 0
    to_review: int = 0
    archived: int = 0
    entities: int
    conversations_read: int
    extracting: bool


class McpAccessIn(BaseModel):
    enabled: bool


class McpAccessOut(BaseModel):
    enabled: bool
    has_token: bool
    url: str
    # Presente solo quando è appena stato generato: non si può rileggere.
    token: str | None = None


class SharingIn(BaseModel):
    enabled: bool


class NodeHostIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class NodeConnectIn(BaseModel):
    url: str = Field(min_length=1, max_length=300)
    token: str = Field(min_length=1, max_length=200)


class HostCloudIn(BaseModel):
    cloud_models: list[str] = Field(max_length=200)
    monthly_usd: float = Field(ge=0, le=100_000)
    monthly_tokens: int = Field(ge=0, le=10_000_000_000)


class CloudModelOut(BaseModel):
    """Modello cloud di questo server che si può concedere a un host."""

    name: str
    priced: bool
    price_in: float | None = None
    price_out: float | None = None


class SharedHostOut(BaseModel):
    id: str
    name: str
    created_at: str
    cloud_models: list[str]
    monthly_usd: float
    monthly_tokens: int
    # Consumi del mese: dollari, e token dei modelli senza prezzo.
    used_usd: float
    used_tokens: int


class NodeOut(BaseModel):
    role: Literal["server", "host"]
    # Lato server: condivisione accesa, porta, indirizzi in rete e host autorizzati.
    sharing: bool
    port: int
    addresses: list[str]
    hosts: list[SharedHostOut]
    cloud_models: list[CloudModelOut]
    # Lato host: il server a cui è collegato.
    server_url: str | None
    # Il token di un host appena aggiunto: non si può rileggere.
    token: str | None = None
