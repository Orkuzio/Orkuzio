import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    false,
    true,
)
from sqlalchemy import false as sa_false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    root_path: Mapped[str] = mapped_column(Text)
    # "local_only" impedisce al router di usare modelli cloud (vedi piano §3).
    privacy_policy: Mapped[str] = mapped_column(String(32), default="local_only")
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversations: Mapped[list["Conversation"]] = relationship(back_populates="workspace")

    @property
    def auto_apply(self) -> bool:
        return bool((self.settings or {}).get("auto_apply"))


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(200), default="Nuova conversazione")
    model: Mapped[str] = mapped_column(String(200))
    # "chat" = visibile nella sidebar; "team" = lavoro interno di un agente del tavolo.
    kind: Mapped[str] = mapped_column(String(16), default="chat", server_default="chat")
    # Specialista scelto per questa conversazione (slug); vuoto = generale.
    specialist: Mapped[str] = mapped_column(String(40), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )

    workspace: Mapped[Workspace | None] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        order_by="Message.created_at",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # system | user | assistant | tool
    content: Mapped[str] = mapped_column(Text)
    # Assistant: chiamate richieste dal modello [{id, name, arguments}].
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # Tool: nome dello strumento e id della chiamata a cui risponde.
    tool_name: Mapped[str | None] = mapped_column(String(64))
    tool_call_id: Mapped[str | None] = mapped_column(String(64))
    # Richiesta a cui appartiene (come nel registro delle azioni): per la traccia completa.
    request_id: Mapped[str] = mapped_column(String(64), default="", server_default="", index=True)
    # Solo user: id degli allegati inviati con il messaggio.
    attachment_ids: Mapped[list[str] | None] = mapped_column(JSON)
    model: Mapped[str | None] = mapped_column(String(200))
    # Statistiche della generazione, servono al Model Monitor (fase 4).
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    # Tempi di dettaglio (Ollama): generazione, elaborazione del prompt, caricamento del modello.
    gen_ms: Mapped[int | None] = mapped_column(Integer)
    prompt_ms: Mapped[int | None] = mapped_column(Integer)
    load_ms: Mapped[int | None] = mapped_column(Integer)
    # Modelli locali: quota in VRAM (100 = tutto su GPU) e nome della GPU.
    # Costo della risposta in dollari (dai prezzi del modello o dichiarato dal servizio).
    cost_usd: Mapped[float | None] = mapped_column()
    gpu_percent: Mapped[int | None] = mapped_column(Integer)
    gpu: Mapped[str | None] = mapped_column(String(120))
    # Dettagli specifici del tipo di risposta, es. immagini: {"image": {width, height, ...}}.
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class EditProposal(Base):
    """Modifica proposta da un agente: non tocca il disco finché l'utente non la applica."""

    __tablename__ = "edit_proposals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16))  # edit | create
    explanation: Mapped[str] = mapped_column(Text, default="")
    # sha256 del file quando la proposta è stata creata (None per i file nuovi):
    # se il file cambia nel frattempo, l'applicazione viene rifiutata.
    base_sha256: Mapped[str | None] = mapped_column(String(64))
    new_content: Mapped[str] = mapped_column(Text)
    diff: Mapped[str] = mapped_column(Text)
    # pending|applied|rejected|reverted
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Contenuto del file prima dell'applicazione (None per un file creato): serve ad annullarla.
    previous_content: Mapped[str | None] = mapped_column(Text)
    revertible: Mapped[bool] = mapped_column(default=False, server_default=false())
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Provider(Base):
    """Servizio di modelli configurato dall'interfaccia: Ollama o compatibile con l'API OpenAI."""

    __tablename__ = "providers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Usato nei riferimenti ai modelli: @<slug>/<modello>.
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    # "ollama" (API nativa: ragionamento, contesto, immagini) oppure "openai" (compatibile).
    kind: Mapped[str] = mapped_column(String(16), default="openai", server_default="openai")
    base_url: Mapped[str] = mapped_column(Text)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    # Remoto = i dati escono dalla macchina (vale la privacy dei workspace e la conferma di Auto).
    remote: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Modelli scelti dall'utente: [{id, capabilities, context_length, remote?}].
    # "remote" per singolo modello serve per i modelli ":cloud" di un Ollama locale.
    models: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # Dove leggere l'elenco dei modelli, se non è quello predefinito del tipo (GET <base>/models
    # per i compatibili OpenAI): un percorso relativo alla base o un indirizzo completo.
    models_url: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # Documento del tavolo di lavoro: resta legato al team e vale per tutte le sue richieste.
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), index=True
    )
    # Documenti del progetto (workspace) e note dello specialista: contesto curato a mano.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    specialist_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("specialists.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16))  # image | text | pdf
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    # Testo estratto (file di testo, PDF); None per le immagini.
    extracted_text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AppSetting(Base):
    """Impostazioni modificabili dall'interfaccia (es. la scala della modalità Auto)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class Team(Base):
    """Tavolo di lavoro: sezioni con agenti, un coordinatore e uno storico di richieste."""

    __tablename__ = "teams"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100))
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL")
    )
    # Modello che pianifica e riassume ("auto" = primo della scala Auto).
    coordinator_model: Mapped[str] = mapped_column(String(200), default="auto")
    # Modello della revisione: «auto-diverso» (un modello diverso dall'autore se privacy,
    # capacità e budget lo permettono), «agent» (quello dell'agente che rivede) o un modello.
    review_model: Mapped[str] = mapped_column(
        String(200), default="auto-diverso", server_default="auto-diverso"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    sections: Mapped[list["TeamSection"]] = relationship(
        back_populates="team", order_by="TeamSection.position", cascade="all, delete-orphan"
    )
    agents: Mapped[list["TeamAgent"]] = relationship(
        back_populates="team", order_by="TeamAgent.position", cascade="all, delete-orphan"
    )
    documents: Mapped[list["Attachment"]] = relationship(
        order_by="Attachment.created_at", cascade="all, delete-orphan"
    )


class TeamSection(Base):
    __tablename__ = "team_sections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(60))
    # Cosa fa la sezione: entra nelle istruzioni dei suoi agenti e del coordinatore.
    description: Mapped[str] = mapped_column(Text, default="")
    color: Mapped[str] = mapped_column(String(16), default="amber")
    position: Mapped[int] = mapped_column(Integer, default=0)

    team: Mapped[Team] = relationship(back_populates="sections")
    # Dichiarata perché SQLAlchemy inserisca le sezioni prima dei loro agenti (chiave esterna)
    # ed elimini gli agenti insieme alla sezione.
    agents: Mapped[list["TeamAgent"]] = relationship(
        back_populates="section", cascade="all, delete-orphan", overlaps="agents,team"
    )


class TeamAgent(Base):
    __tablename__ = "team_agents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), index=True
    )
    section_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("team_sections.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(200), default="auto")
    # In Auto: da quale gradino della scala parte (es. «@ollama/mistral-small:24b»); le salite
    # restano. None: decide la stima di difficoltà, come per tutti.
    auto_start: Mapped[str | None] = mapped_column(String(200), default=None)
    # Carattere e competenze dell'agente, aggiunti alle sue istruzioni.
    persona: Mapped[str] = mapped_column(Text, default="")
    # Nei workspace: può proporre modifiche ai file (diff da approvare).
    can_edit: Mapped[bool] = mapped_column(Boolean, default=False)
    # general | coding | debug | research | devops: decide strumenti e istruzioni.
    profile: Mapped[str] = mapped_column(String(16), default="general", server_default="general")
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Al tavolo: partecipa ai lavori. «Togli dal tavolo» lo mette da parte (si rimette con un
    # clic); eliminarlo è un'altra azione.
    seated: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # A riposo ma richiamabile: il coordinatore lo può scegliere per una richiesta e lo rimette al
    # tavolo. Chi è stato tolto a mano (seated falso, on_call falso) non viene mai richiamato.
    on_call: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    team: Mapped[Team] = relationship(back_populates="agents")
    section: Mapped[TeamSection] = relationship(back_populates="agents")


class TeamRun(Base):
    """Una richiesta inviata al tavolo: piano del coordinatore, compiti e sintesi finale."""

    __tablename__ = "team_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), index=True
    )
    request: Mapped[str] = mapped_column(Text)
    # Allegati di questa sola richiesta (i documenti del tavolo valgono per tutte).
    attachment_ids: Mapped[list[str] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|done|error|stopped
    plan_notes: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text)
    # Stato per riprendere dopo un riavvio: consenso al cloud (None = non ancora chiesto),
    # ripianificazione già fatta, quante volte è stato ripreso.
    state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )

    tasks: Mapped[list["TeamTask"]] = relationship(
        back_populates="run", order_by="TeamTask.position", cascade="all, delete-orphan"
    )


class TeamTask(Base):
    __tablename__ = "team_tasks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("team_runs.id", ondelete="CASCADE"), index=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("team_agents.id", ondelete="SET NULL")
    )
    # Copiati: restano leggibili anche se l'agente viene modificato o tolto.
    agent_name: Mapped[str] = mapped_column(String(60))
    section_name: Mapped[str] = mapped_column(String(60))
    position: Mapped[int] = mapped_column(Integer, default=0)
    instruction: Mapped[str] = mapped_column(Text)
    # Posizioni dei compiti di cui serve il risultato (gli altri possono andare in parallelo).
    depends_on: Mapped[list[int] | None] = mapped_column(JSON)
    # Giri di revisione: istruzione di partenza e numero del giro (per riprendere il lavoro).
    origin: Mapped[str] = mapped_column(Text, default="", server_default="")
    round: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Criteri di accettazione dal piano del coordinatore (li riceve chi rivede).
    criteria: Mapped[str] = mapped_column(Text, default="", server_default="")
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|running|done|error
    output: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str | None] = mapped_column(String(200))
    # Conversazione interna (tipo "team") con i passi dell'agente: strumenti e proposte.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    stats: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Tentativi (Execution): uno per giro dell'agente su questo compito, anche quelli interrotti
    # da un riavvio. {execution, conversation_id, started_at, finished_at, status, model}
    attempts: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # Consegna strutturata per chi viene dopo: {done, files, checks, todo} (orchestration/handoff).
    handoff: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Solo per le revisioni: esito verificato con le prove (orchestration/verify).
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    run: Mapped[TeamRun] = relationship(back_populates="tasks")


class IndexedFile(Base):
    """File di un workspace già indicizzato: l'hash dice se va rifatto."""

    __tablename__ = "indexed_files"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64))
    # Dimensione e data di modifica: se non cambiano non serve rileggere il file.
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, default=0)
    chunks: Mapped[int] = mapped_column(Integer, default=0)
    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IndexChunk(Base):
    """Pezzo indicizzato: il testo resta qui (ricerca per parole), il vettore in Qdrant con lo
    stesso id."""

    __tablename__ = "index_chunks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(Text, index=True)
    start_line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int] = mapped_column(Integer)
    symbol: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16), default="code")
    text: Mapped[str] = mapped_column(Text)


class IndexedTurn(Base):
    """Risposta di una conversazione già messa nella memoria delle conversazioni passate."""

    __tablename__ = "indexed_turns"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Fact(Base):
    """Un ricordo strutturato: estratto dalle conversazioni, detto da un agente o scritto
    dall'utente. Un fatto che ne contraddice uno vecchio lo sostituisce (lo storico resta)."""

    __tablename__ = "facts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # profile | preference | decision | problem | solution | project | fact
    kind: Mapped[str] = mapped_column(String(24), default="fact")
    subject: Mapped[str] = mapped_column(String(200), default="")
    content: Mapped[str] = mapped_column(Text)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), index=True
    )
    # conversation | agent | user
    source: Mapped[str] = mapped_column(String(16), default="conversation")
    confidence: Mapped[float] = mapped_column(default=0.7)
    # active | pending (da confermare: non entra nel contesto) | archived (vecchio e mai usato)
    # | superseded | deleted
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    # Revisione: "" | new (nuovo, da guardare) | flagged (il controllo ha trovato un problema:
    # fuori dal contesto) | revisit (decisione arrivata alla data di revisione: resta nel contesto)
    review: Mapped[str] = mapped_column(String(16), default="", server_default="", index=True)
    review_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Ricordo da confermare che, confermato, sostituirà questo (finché no, il vecchio resta).
    replaces_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("facts.id", ondelete="SET NULL")
    )
    # Uso: ogni volta che il ricordo entra nel contesto di una risposta.
    # Decisioni: {"rationale", "alternatives": [...], "state": active|superseded|revisit,
    # "revisit": "<quando o a quale condizione rivederla>", "revisit_on": "AAAA-MM-GG"}.
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    use_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("facts.id", ondelete="SET NULL")
    )
    # Fa parte del profilo: sempre nel contesto (preferenze, hardware, strumenti).
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    # Globale per scelta esplicita: vale in tutti i workspace. Un ricordo senza workspace e non
    # globale vale solo fuori dai workspace (chat senza progetto), mai dentro un altro progetto.
    is_global: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Entity(Base):
    """Nodo del knowledge graph: progetto, tecnologia, modulo, file, problema, persona…"""

    __tablename__ = "entities"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    # Nome normalizzato (minuscolo, spazi singoli): due entità uguali non si duplicano.
    key: Mapped[str] = mapped_column(String(200), index=True)
    kind: Mapped[str] = mapped_column(String(24), default="concept")
    description: Mapped[str] = mapped_column(Text, default="")
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Relation(Base):
    """Arco del knowledge graph, es. progetto —usa→ tecnologia, modulo —ha problema→ bug."""

    __tablename__ = "relations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), index=True
    )
    target_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(60))
    fact_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("facts.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FactEntity(Base):
    """Entità citate da un fatto (per richiamare i fatti di un'entità e viceversa)."""

    __tablename__ = "fact_entities"

    fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facts.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True
    )


class ExtractionState(Base):
    """Fin dove una conversazione è già stata letta per estrarre i ricordi."""

    __tablename__ = "extraction_state"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HostUsage(Base):
    """Uso di un modello cloud di questo server da parte di un altro computer collegato. Serve al
    tetto del mese di quel computer; la spesa conta anche in quella del server."""

    __tablename__ = "host_usage"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Gli host stanno in `app_settings`: tolto uno, la sua spesa resta.
    host_id: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(Text)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    # None = prezzo sconosciuto (vale il tetto in token).
    cost_usd: Mapped[float | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class CommandRun(Base):
    """Comando chiesto da un agente: parte solo se è nella lista ammessa e l'utente lo approva."""

    __tablename__ = "command_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    command: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    # pending | approved | rejected | done | failed | timeout
    status: Mapped[str] = mapped_column(String(16), default="pending")
    exit_code: Mapped[int | None] = mapped_column(Integer)
    output: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Task(Base):
    """Attività da fare (dell'utente o proposte da un agente): quelle aperte stanno nel
    contesto delle conversazioni del loro workspace."""

    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    # open | done | cancelled
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    # user | agent | team
    source: Mapped[str] = mapped_column(String(16), default="user")
    # critical | high | normal | low (l'ordine in cui farle: `services/task_order.py`)
    priority: Mapped[str] = mapped_column(String(8), default="normal", server_default="normal")
    due_on: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Base):
    """Lavoro in background (indice, memoria, estrazione dei ricordi): sopravvive ai riavvii,
    si ritenta con attesa crescente e cede la GPU alla chat."""

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # Stesso tipo + stessa chiave in coda = un solo lavoro (es. un workspace, una conversazione).
    key: Mapped[str] = mapped_column(String(64), default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    priority: Mapped[int] = mapped_column(Integer, default=5)  # più basso = prima
    # queued | running | done | failed
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class McpServer(Base):
    """Server MCP esterno collegato (piano, evoluzione 3): i suoi strumenti vanno agli agenti.
    Segreti (header, variabili, token OAuth) cifrati con la chiave di data/secret.key."""

    __tablename__ = "mcp_servers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80))
    # Prefisso degli strumenti per i modelli (es. «notion» → notion__search).
    slug: Mapped[str] = mapped_column(String(32), unique=True)
    # http (Streamable HTTP) | stdio (comando locale)
    transport: Mapped[str] = mapped_column(String(8))
    url: Mapped[str] = mapped_column(Text, default="")
    command: Mapped[str] = mapped_column(Text, default="")
    args: Mapped[list[str]] = mapped_column(JSON, default=list)
    # none | bearer | oauth
    auth: Mapped[str] = mapped_column(String(8), default="none")
    secrets: Mapped[str] = mapped_column(Text, default="")  # JSON cifrato: header, env, token
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # always | writes | never: quando chiedere conferma prima di chiamare uno strumento.
    approval: Mapped[str] = mapped_column(String(8), default="writes")
    # Ultimo elenco di strumenti letto dal server (nome, descrizione, schema, sola lettura).
    tools: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    disabled_tools: Mapped[list[str]] = mapped_column(JSON, default=list)
    # ok | error | auth_required | unknown
    status: Mapped[str] = mapped_column(String(16), default="unknown")
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Routine(Base):
    """Un compito che un agente svolge da solo a intervalli (piano, evoluzione 8): il rapporto
    arriva in una chat dedicata."""

    __tablename__ = "routines"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    prompt: Mapped[str] = mapped_column(Text)
    # daily (ogni giorno a `at_time`) | weekdays (lun-ven a `at_time`) | hourly (ogni
    # `every_hours`) | commit (a ogni nuovo commit) | changes (file cambiati, dopo un po' di calma)
    schedule: Mapped[str] = mapped_column(String(16), default="daily")
    # Per commit e changes: ultimo HEAD / stato dei file visti e quando sono cambiati.
    trigger_state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    at_time: Mapped[str] = mapped_column(String(5), default="18:00")  # HH:MM, ora locale
    every_hours: Mapped[int] = mapped_column(Integer, default=6)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    model: Mapped[str] = mapped_column(String(200), default="auto")
    # Eseguita dal tavolo di lavoro (piano, agenti, revisione) invece che da una chat.
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Chat in cui arrivano i rapporti (creata alla prima esecuzione).
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ok | error | running | ""
    last_status: Mapped[str] = mapped_column(String(16), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    """Registro unico delle azioni (roadmap: audit log): strumenti chiamati, approvazioni,
    azioni di amministrazione. `request_id` lega le azioni di una stessa richiesta."""

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    request_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    # chi: «utente», «chat», «agente Max», «routine Test rotti», «sistema»
    actor: Mapped[str] = mapped_column(String(120), default="")
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    # tool | approval | admin
    kind: Mapped[str] = mapped_column(String(16), default="tool", index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    args: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # ok | error | blocked | approval | approved | rejected | done
    outcome: Mapped[str] = mapped_column(String(16), default="", index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    # Specialista (slug@versione) e skill attive quando l'azione è avvenuta.
    specialist: Mapped[str] = mapped_column(String(60), default="", server_default="")
    skills: Mapped[list[str]] = mapped_column(JSON, default=list)


class Specialist(Base):
    """Specialista configurabile (evoluzione dei profili): istruzioni, modello, skill, stack e
    note curate a mano. Gli strumenti vengono dal profilo di base e non si possono ampliare."""

    __tablename__ = "specialists"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Nome breve, usato da agenti del tavolo e conversazioni (es. «angular», «coding»).
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    # general | coding | debug | research | devops: strumenti e permessi di partenza.
    base_profile: Mapped[str] = mapped_column(String(16), default="general")
    instructions: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(200), default="auto")
    # Stack per cui è adatto (riconosciuti nel workspace): ["Angular"], ["WordPress"].
    stacks: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Skill abilitate (id dei file in skills/).
    skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Memoria specialistica: solo note scelte dall'utente, mai scritte dai progetti.
    notes: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Versioni precedenti (istantanee dei campi), dalla più recente.
    history: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ToolReceipt(Base):
    """Azione verso un servizio esterno (MCP) di un compito del tavolo o di una routine.

    La chiave è stabile tra un tentativo e l'altro dello stesso lavoro (ambito, strumento,
    argomenti). Il ciclo di vita è esplicito:

    - `started`: la ricevuta si scrive *prima* di inviare la chiamata;
    - `done`: il servizio ha risposto; se il lavoro riparte e rifà la stessa chiamata riceve il
      risultato salvato invece di ripetere l'azione (un invio, una creazione…);
    - `uncertain`: la chiamata è partita ma la risposta non è arrivata (tempo scaduto,
      connessione caduta, interruzione o riavvio): non si ripete da sola, chiede conferma, e
      dall'Attività l'utente dice com'è andata.

    Un errore restituito dal servizio vuol dire «non avvenuta»: la ricevuta si toglie.
    """

    __tablename__ = "tool_receipts"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    tool: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    display: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Lavoro a cui appartiene («run:task» del tavolo, «routine:id:lavoro»).
    scope: Mapped[str] = mapped_column(String(200), default="", server_default="", index=True)
    status: Mapped[str] = mapped_column(String(16), default="done", server_default="done")
    # Esecuzione (un giro dell'agente) che l'ha avviata: distingue un nuovo tentativo dal primo.
    execution: Mapped[str] = mapped_column(String(32), default="", server_default="")
    args: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # oscurati come nel registro
    actor: Mapped[str] = mapped_column(String(120), default="", server_default="")
    request_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
