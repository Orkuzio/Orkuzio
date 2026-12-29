import { localize, tr, trServer } from "@/i18n";

// Stessa origine della pagina: Next.js inoltra /api al backend (src/app/api/[...path]/route.ts).
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";

export type ModelInfo = {
  name: string;
  provider: string;
  capabilities: string[];
  parameter_size: string | null;
  size_bytes: number | null;
  remote: boolean;
  context_length?: number | null;
};

export const AUTO_MODEL = "auto";

export type ConversationSummary = {
  id: string;
  workspace_id: string | null;
  title: string;
  model: string;
  /** Specialista scelto per la conversazione ("" = automatico). */
  specialist?: string;
  created_at: string;
  updated_at: string;
};

export type ToolCallInfo = { id: string; name: string; arguments: Record<string, unknown> };

export type Message = {
  id: string;
  role: "system" | "user" | "assistant" | "tool" | "summary";
  content: string;
  /** Richiesta a cui appartiene: apre la traccia (/trace?r=…). */
  request_id?: string;
  tool_calls: ToolCallInfo[] | null;
  tool_name: string | null;
  tool_call_id: string | null;
  attachment_ids: string[] | null;
  model: string | null;
  tokens_in: number | null;
  tokens_out: number | null;
  duration_ms: number | null;
  gen_ms?: number | null;
  prompt_ms?: number | null;
  load_ms?: number | null;
  /** Costo in dollari (dai prezzi del modello o dichiarato dal servizio). */
  cost_usd?: number | null;
  gpu_percent?: number | null;
  gpu?: string | null;
  meta?: { image?: ImageDetails; context?: ContextSources; window?: ContextWindow; auto_applied?: string[] } | null;
  created_at: string;
};

/** Token occupati nel contesto del modello e quelli disponibili (in locale: quanti stanno in GPU). */
export type ContextWindow = { used: number; size: number };

/** Statistiche di una richiesta (somma dei passi) mostrate sotto la risposta. */
export type GenerationStats = {
  /** Richiesta: apre la traccia completa (modelli, strumenti, lavori). */
  request_id?: string;
  tokens_in?: number | null;
  tokens_out?: number | null;
  /** Scrittura ibrida: token fatti in locale dentro un compito pagato (quelli sopra). */
  local_tokens_in?: number | null;
  local_tokens_out?: number | null;
  duration_ms?: number | null;
  gen_ms?: number | null;
  prompt_ms?: number | null;
  load_ms?: number | null;
  /** Passi in cui Ollama ha ricaricato il modello (cache del prompt persa). */
  reloads?: number | null;
  cost_usd?: number | null;
  gpu_percent?: number | null;
  gpu?: string | null;
  remote?: boolean;
  image?: ImageDetails;
};

export type Attachment = {
  id: string;
  filename: string;
  mime: string;
  kind: "image" | "video" | "text" | "pdf";
  size: number;
  created_at: string;
};

export type Conversation = ConversationSummary & { messages: Message[]; attachments: Attachment[] };

export type ProviderKind = "ollama" | "openai" | "comfyui" | "claude_code" | "copilot";

export const IMAGE_CAPABILITY = "image_generation";
/** Modello di immagini che in realtà produce video. */
export const VIDEO_CAPABILITY = "video_generation";

export type ImageQuality = "low" | "medium" | "high";

export type ImageOptions = {
  width: number;
  height: number;
  quality: ImageQuality;
  n: number;
  /** Riscrivi il prompt con un modello locale (attivo se non detto). */
  enhance?: boolean;
  /** Solo video: durata in secondi. */
  seconds?: number;
};

/** Modifica di un'immagine: quale (se già nella conversazione) e quanto cambiarla. */
/** `mask_id`: maschera (allegato PNG), bianco = zona da ridisegnare. */
export type ImageEdit = { source_id?: string; strength?: number; mask_id?: string };

export type ImageDefaults = ImageOptions & { model: string | null };

/** Dettagli di una generazione di immagini (riga sotto il risultato). */
export type ImageDetails = Partial<ImageOptions> & {
  steps?: number;
  family?: string;
  seed?: number;
  /** Il prompt riscritto da un modello locale, quello usato davvero. */
  prompt?: string;
  video?: boolean;
  edit?: boolean;
  strength?: number;
  source_id?: string;
  /** Solo la zona della maschera è stata ridisegnata. */
  masked?: boolean;
  /** Modifica su istruzione (Qwen-Image 2.1), non img2img. */
  instruct?: boolean;
};

/** Agenti CLI: "base_url" contiene il comando, niente chiave, sempre remoti. */
export const AGENT_KINDS: ProviderKind[] = ["claude_code", "copilot"];

export type ProviderModel = {
  id: string;
  capabilities: string[];
  context_length?: number | null;
  /** Remoto anche se il provider è locale (modelli ":cloud" di Ollama). */
  remote?: boolean;
  /** Dollari per milione di token (vuoto = gratis o sconosciuto). */
  price_in?: number | null;
  price_out?: number | null;
};

export type Provider = {
  id: string;
  slug: string;
  name: string;
  kind: ProviderKind;
  base_url: string;
  has_key: boolean;
  remote: boolean;
  enabled: boolean;
  models: ProviderModel[];
  /** Elenco dei modelli se non è quello predefinito (percorso o indirizzo completo). */
  models_url?: string | null;
  /** Nodo host: è il collegamento al server, si cambia da «Server e host». */
  from_server?: boolean;
};

export type ProviderInput = {
  name: string;
  slug?: string;
  kind?: ProviderKind;
  base_url: string;
  /** Solo in scrittura: "" rimuove la chiave, assente la lascia invariata. */
  api_key?: string;
  remote: boolean;
  enabled: boolean;
  models: ProviderModel[];
  /** "" torna all'elenco predefinito. */
  models_url?: string;
};

export type DiscoveredModel = ProviderModel & { description?: string | null };

export type PrivacyPolicy = "local_only" | "cloud_allowed";

export type IndexStatus = {
  state: "idle" | "queued" | "indexing" | "error";
  files: number;
  chunks: number;
  done: number;
  todo: number;
  model: string | null;
  error: string | null;
  updated_at: number | null;
  /** Commit della storia git nell'indice. */
  commits: number;
  /** File rimasti fuori perché la cartella supera il limite, e in quali cartelle. */
  skipped: number;
  skipped_in: string[];
};

export type SearchHit = {
  path: string;
  start_line: number;
  end_line: number;
  symbol: string | null;
  text: string;
  score: number;
  via: string[];
};

export type MemorySettings = {
  embedding_model: string;
  /** Indicizza da solo i workspace e li segue quando i file cambiano. */
  auto_index: boolean;
  /** Mette nel prompt i pezzi del progetto pertinenti. */
  project_context: boolean;
  /** Richiama le conversazioni passate pertinenti. */
  conversation_memory: boolean;
  /** Estrae fatti, entità e relazioni dalle conversazioni. */
  long_term_memory: boolean;
  /** Modello che legge le conversazioni (locale di default). */
  extraction_model: string;
  /** Ricordi nuovi: confirm (da confermare, non usati) | use (usati, ma in revisione) | off */
  review_mode: "confirm" | "use" | "off";
};

export type FactKind = "profile" | "preference" | "decision" | "problem" | "solution" | "project" | "fact";

export type Fact = {
  id: string;
  kind: FactKind;
  subject: string;
  content: string;
  workspace_id: string | null;
  conversation_id: string | null;
  source: "conversation" | "agent" | "user";
  confidence: number;
  status: "active" | "pending" | "archived" | "superseded" | "deleted";
  superseded_by: string | null;
  pinned: boolean;
  /** Globale per scelta: vale anche nei workspace. Senza workspace e non globale: solo fuori. */
  is_global: boolean;
  created_at: string;
  updated_at: string;
  /** "" | new (nuovo, da guardare) | flagged (il controllo col codice ha trovato un problema) */
  review: "" | "new" | "flagged" | "revisit";
  /** Solo decisioni: perché, alternative scartate, stato, quando rivederla. */
  details?: { rationale?: string; alternatives?: string[]; state?: "active" | "superseded" | "revisit"; revisit?: string; revisit_on?: string } | null;
  review_note: string;
  replaces_id: string | null;
  use_count: number;
  last_used_at: string | null;
};

export type HygieneReport = {
  at?: string;
  checked?: number;
  flagged?: number;
  cleared?: number;
  merged?: number;
  decayed?: number;
  archived?: number;
  orphans?: number;
  revisit?: number;
};

export type GraphNode = {
  id: string;
  name: string;
  kind: string;
  description: string;
  facts: number;
  workspace_id: string | null;
};
export type GraphEdge = { id: string; source: string; target: string; kind: string };
export type MemoryStatus = {
  facts: number;
  superseded: number;
  pending: number;
  to_review: number;
  archived: number;
  entities: number;
  conversations_read: number;
  extracting: boolean;
};

/** Fonti che il context engine ha messo nel prompt di una risposta. */
export type ContextSources = {
  facts?: { id: string; kind: string; content: string }[];
  tasks?: { id: string; title: string }[];
  /** Chat: pezzi del progetto e conversazioni passate (al tavolo non ci sono). */
  files?: { path: string; start: number; end: number; symbol: string | null }[];
  conversations?: { id: string; title: string; score: number }[];
  /** Tavolo: colleghi da cui dipende il compito e documenti del tavolo. */
  previous?: { task_id: string; agent: string; handoff: boolean }[];
  documents?: string[];
};

export type Workspace = {
  id: string;
  name: string;
  root_path: string;
  privacy_policy: PrivacyPolicy;
  /** Applica da sé le modifiche della chat quando i test passano. */
  auto_apply?: boolean;
  created_at: string;
};

export type TreeEntry = { path: string; type: "file" | "dir"; size?: number | null };

export type FileContent = {
  path: string;
  text: string;
  start_line: number;
  end_line: number;
  total_lines: number;
  truncated: boolean;
};

export type Proposal = {
  id: string;
  workspace_id: string;
  conversation_id: string | null;
  path: string;
  kind: "edit" | "create";
  explanation: string;
  diff: string;
  status: "pending" | "applied" | "rejected" | "reverted";
  created_at: string;
  decided_at: string | null;
  /** Applicata con lo stato precedente salvato: si può annullare. */
  revertible?: boolean;
  reverted_at?: string | null;
  /** Nella risposta di «Applica»: le precedenti sullo stesso file, applicate insieme. */
  also_applied?: string[];
};

/** Aggiorna l'elenco dopo una decisione, comprese le modifiche applicate insieme. */
export function withDecision(map: Record<string, Proposal>, updated: Proposal): Record<string, Proposal> {
  const next = { ...map, [updated.id]: updated };
  for (const id of updated.also_applied ?? []) {
    const earlier = map[id];
    if (earlier) next[id] = { ...earlier, status: "applied", revertible: true };
  }
  return next;
}

export type ProposalAction = "apply" | "reject" | "revert";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: init?.headers,
  });
  if (!response.ok) {
    const detail = await errorDetail(response);
    redirectToLogin(response.status, detail);
    throw new ApiError(response.status, trServer(detail));
  }
  return (response.status === 204 ? undefined : localize(await response.json())) as T;
}

/** Con la password impostata e la sessione scaduta: si va alla pagina di accesso. */
function redirectToLogin(status: number, detail: string) {
  if (status !== 401 || detail !== "Accesso richiesto" || typeof window === "undefined") return;
  if (window.location.pathname === "/login") return;
  const next = encodeURIComponent(window.location.pathname + window.location.search);
  // Ricarica completa: fuori da un componente non c'è il router, e lo stato va azzerato.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign(`/login?next=${next}`);
}

async function errorDetail(response: Response): Promise<string> {
  try {
    const body = await response.json();
    return typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
  } catch {
    return response.statusText;
  }
}

const json = (body: unknown): RequestInit => ({
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** Risultato del benchmark delle modifiche su un modello locale. */
export type EditBench = { passed: number; total: number; seconds: number; edits_ok?: number; edits?: number; told?: number; errors?: string[]; at?: number };

/** Un modello consigliato dalla libreria di Ollama, con la variante che sta nella GPU. */
export type LibraryModel = {
  name: string;
  description: string;
  capabilities: string[];
  downloads: number;
  sizes: string[];
  tag: string | null;
  size_gb: number | null;
  context: string | null;
  fits: boolean;
  smallest_gb: number;
  installed: boolean;
  in_ladder: boolean;
  bench: EditBench | null;
  bench_state: string | null;
  suggestion: { position: number | null; reason: string } | null;
  /** Risponde in chat (false: es. modelli «decision», non servono agli agenti). */
  chats?: boolean;
};

export type ModelLibrary = {
  items: LibraryModel[];
  error: string | null;
  fetched_at: number;
  vram_gb: number | null;
  source: string;
  ladder: string[];
  can_install: boolean;
  benchmarks: Record<string, EditBench>;
  /** Scala dai benchmark: dal più veloce al più capace, senza i gradini superati da altri. */
  recommended: { ladder: string[]; removed: { entry: string; reason: string }[]; changed: boolean };
};

export type PullEvent =
  | { event: "progress"; data: { status: string; completed: number | null; total: number | null } }
  | { event: "done"; data: { model: string; bench: string } }
  | { event: "error"; data: { message: string } };

export type LadderHealth = {
  healthy: boolean;
  issues: string[];
  ladder: string[];
  current: string[];
  /** C'è una scala da applicare (altrimenti solo suggerimenti). */
  changed: boolean;
  /** Da decidere a mano: cloud fuori dalla scala, modelli senza «strumenti». */
  hints: string[];
};

export const ladderApi = {
  health: () => request<LadderHealth>("/models/ladder-health"),
  /** «Ottimizza»: ordine proposto per la scala data (non salva niente). */
  optimize: (ladder: string[]) =>
    request<{ ladder: string[]; notes: string[] }>("/models/ladder-optimize", { method: "POST", ...json({ ladder }) }),
  apply: (current: string[]) =>
    request<{ ladder: string[]; applied: boolean }>("/models/ladder-health/apply", { method: "POST", ...json({ current }) }),
};

/** Una modifica proposta al tavolo per adattarlo allo stack del progetto. */
export type TableChange = { action: "add" | "seat" | "rest"; agent_id: string; name: string; slug: string; reason: string };

/** Specialista utile alla richiesta che il tavolo non ha al lavoro. */
export type SpecialistSuggestion = {
  slug: string;
  name: string;
  reason: string;
  /** Agente con quello specialista fuori dal tavolo: si rimette. */
  agent_id: string | null;
  agent_name: string | null;
  /** Bozza di agente nuovo (da rivedere nel dialogo). */
  draft: { name: string; persona: string; profile: AgentProfile; can_edit: boolean; section_id: string | null } | null;
};

/** Configurazione iniziale guidata (/benvenuto). */
export type Setup = {
  /** Guida ancora da fare (installazione nuova, o mai vista e senza modelli): si apre da sola. */
  pending: boolean;
  /** Usa i modelli di un altro computer (nodo host). */
  host: boolean;
  ollama: { url: string; reachable: boolean };
  local_models: string[];
  cloud_models: string[];
  starters: { tag: string; size_gb: number; recommended: boolean }[];
  vram_gb: number | null;
  ram_gb: number;
  /** Il modello per cercare nei progetti e nella memoria. */
  memory_model: { tag: string; size_gb: number; installed: boolean };
  workspaces: number;
};

/** Versione installata e ultima pubblicata. */
export type Updates = {
  version: string | null;
  /** Com'è installato: app desktop, Docker (`orkuzio`) o dal repository (vuoto). */
  kind: "desktop" | "docker" | "";
  /** Controllo automatico acceso. */
  check: boolean;
  latest: string | null;
  available: boolean;
  notes: string;
  url: string | null;
  error: string | null;
  /** Lavori al tavolo in corso, che un riavvio interromperebbe. */
  busy: number;
};

export const updatesApi = {
  get: () => request<Updates>("/updates"),
  checkNow: () => request<Updates>("/updates/check", { method: "POST" }),
  set: (check: boolean) => request<Updates>("/updates", { method: "PUT", ...json({ check }) }),
};

export const setupApi = {
  get: () => request<Setup>("/setup"),
  connectOllama: (base_url?: string) => request<void>("/setup/ollama", { method: "POST", ...json({ base_url: base_url || null }) }),
  finish: (model: string | null) => request<void>("/setup/finish", { method: "POST", ...json({ model }) }),
};

export const libraryApi = {
  get: (refresh = false) => request<ModelLibrary>(`/models/library${refresh ? "?refresh=true" : ""}`),
  /** Installa il modello sul server Ollama locale, con l'avanzamento; poi parte il benchmark. */
  pull: (model: string, onEvent: (e: PullEvent) => void, signal?: AbortSignal, bench = true) =>
    streamEvents<PullEvent>("/models/library/pull", { model, bench }, onEvent, signal),
  bench: (model: string) => request<{ model: string; bench: string }>("/models/library/bench", { method: "POST", ...json({ model }) }),
};

export const api = {
  models: () => request<{ default: string; models: ModelInfo[] }>("/models"),
  imageModels: () =>
    request<{ default: string; models: ModelInfo[] }>(`/models?capability=${IMAGE_CAPABILITY}`),
  imageDefaults: () => request<ImageDefaults>("/settings/images"),
  saveImageDefaults: (body: ImageDefaults) =>
    request<ImageDefaults>("/settings/images", { method: "PUT", ...json(body) }),
  /** Le chat di tutti i progetti: la barra laterale le raggruppa. */
  conversations: () => request<ConversationSummary[]>("/conversations?limit=200"),
  conversation: (id: string) => request<Conversation>(`/conversations/${id}`),
  rename: (id: string, title: string) =>
    request<ConversationSummary>(`/conversations/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),
  remove: (id: string) => request<void>(`/conversations/${id}`, { method: "DELETE" }),

  workspaces: () => request<Workspace[]>("/workspaces"),
  createWorkspace: (body: { name: string; root_path: string; privacy_policy: PrivacyPolicy }) =>
    request<Workspace>("/workspaces", { method: "POST", ...json(body) }),
  updateWorkspace: (id: string, body: { name?: string; privacy_policy?: PrivacyPolicy; auto_apply?: boolean }) =>
    request<Workspace>(`/workspaces/${id}`, { method: "PATCH", ...json(body) }),
  removeWorkspace: (id: string) => request<void>(`/workspaces/${id}`, { method: "DELETE" }),
  folders: (path?: string) =>
    request<FolderListing>(`/workspaces/folders${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  indexStatus: (id: string) => request<IndexStatus>(`/workspaces/${id}/index`),
  startIndex: (id: string) => request<IndexStatus>(`/workspaces/${id}/index`, { method: "POST" }),
  clearIndex: (id: string) => request<void>(`/workspaces/${id}/index`, { method: "DELETE" }),
  searchWorkspace: (id: string, q: string) =>
    request<SearchHit[]>(`/workspaces/${id}/search?q=${encodeURIComponent(q)}`),
  memorySettings: () => request<MemorySettings>("/settings/memory"),
  saveMemorySettings: (body: MemorySettings) =>
    request<MemorySettings>("/settings/memory", { method: "PUT", ...json(body) }),
  embeddingModels: () => request<{ default: string; models: ModelInfo[] }>("/models?capability=embedding"),
  tree: (id: string, path = ".") =>
    request<TreeEntry[]>(`/workspaces/${id}/tree?path=${encodeURIComponent(path)}&depth=1`),
  file: (id: string, path: string) =>
    request<FileContent>(`/workspaces/${id}/file?path=${encodeURIComponent(path)}`),

  providers: () => request<Provider[]>("/providers"),
  createProvider: (body: ProviderInput) =>
    request<Provider>("/providers", { method: "POST", ...json(body) }),
  updateProvider: (id: string, body: Partial<ProviderInput>) =>
    request<Provider>(`/providers/${id}`, { method: "PATCH", ...json(body) }),
  removeProvider: (id: string) => request<void>(`/providers/${id}`, { method: "DELETE" }),
  discover: (body: { provider_id?: string; kind?: ProviderKind; base_url?: string; api_key?: string; models_url?: string }) =>
    request<DiscoveredModel[]>("/providers/discover", { method: "POST", ...json(body) }),

  autoSettings: () => request<AutoSettings>("/settings/auto"),
  saveAutoSettings: (body: AutoSettingsInput) =>
    request<AutoSettings>("/settings/auto", {
      method: "PUT",
      ...json(body),
    }),

  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file, file.name || "incollata.png");
    return request<Attachment>("/attachments", { method: "POST", body: form });
  },
  attachmentUrl: (id: string) => `${API_URL}/attachments/${id}/content`,
  /** Voce → testo in locale (Whisper sul backend): l'audio non esce dalla macchina. */
  transcribe: (audio: Blob, language?: string) => {
    const form = new FormData();
    form.append("file", audio, audio.type.includes("ogg") ? "voce.ogg" : "voce.webm");
    if (language) form.append("language", language);
    return request<{ text: string; language: string; duration_s: number }>("/audio/transcriptions", { method: "POST", body: form });
  },

  proposals: (conversationId: string) =>
    request<Proposal[]>(`/proposals?conversation_id=${conversationId}`),
  applyProposal: (id: string) => request<Proposal>(`/proposals/${id}/apply`, { method: "POST" }),
  rejectProposal: (id: string) => request<Proposal>(`/proposals/${id}/reject`, { method: "POST" }),
  /** Annulla una modifica applicata (rifiuta se il file è cambiato dopo). */
  revertProposal: (id: string) => request<Proposal>(`/proposals/${id}/revert`, { method: "POST" }),
  /** Annulla più modifiche applicate, dall'ultima alla prima: tutte o nessuna. */
  revertProposals: (ids: string[]) =>
    request<Proposal[]>("/proposals/revert", { method: "POST", ...json({ proposal_ids: ids }) }),
  decideProposal: (id: string, action: ProposalAction) =>
    request<Proposal>(`/proposals/${id}/${action}`, { method: "POST" }),
};

export type AutoSettingsInput = {
  ladder: string[];
  /** Token cloud al giorno usabili senza conferma (0 = chiede sempre). */
  cloud_budget_tokens: number;
  /** Il gradino successivo controlla ogni risposta (più lento). */
  verify_answers: boolean;
  /** Tetto di spesa del mese in dollari (0 = nessuno). */
  monthly_limit_usd: number;
  /** Cloud senza limite: niente domanda e niente tetto di token al giorno. */
  cloud_unlimited?: boolean;
  /** A lavoro finito in chat, un secondo passaggio confronta il codice con la richiesta. */
  judge_goal?: boolean;
};

export type AutoSettings = AutoSettingsInput & {
  default_ladder: string[];
  /** Per voce della scala: volte in cui è stata il punto di partenza e volte in cui ha risposto. */
  stats: Record<string, { starts: number; successes: number }>;
  cloud_used_today: number;
  spent_month_usd: number;
  spent_today_usd: number;
};

/** Un passo dell'agente: modello, token, tempo e strumenti chiamati (Agent Monitor). */
export type StepUsage = {
  index: number;
  model: string;
  think: boolean | null;
  tokens_in: number | null;
  tokens_out: number | null;
  duration_ms: number | null;
  cost_usd: number | null;
  tools: string[];
};

export type ChatEvent =
  | {
      event: "meta";
      data: {
        conversation_id: string;
        model: string;
        think: boolean | null;
        auto: boolean;
        created: boolean;
        workspace_id: string | null;
        tools: boolean;
        specialist?: string;
        specialist_reason?: string;
        /** Più specialisti adatti allo stack e la richiesta non sceglie: l'utente ne indica uno. */
        specialist_candidates?: { slug: string; name: string }[];
        skills?: string[];
      };
    }
  | {
      event: "escalate";
      data: { from: string; to: string; to_label: string; think: boolean | null; reason: string };
    }
  | { event: "escalation_request"; data: { from: string; to: string; to_label: string; reason: string } }
  | { event: "step"; data: { index: number } }
  | { event: "retract"; data: Record<string, never> }
  | { event: "notice"; data: { text: string; detail?: string } }
  | { event: "command_request"; data: { id: string; call_id: string; command: string; reason: string; cwd: string; allowed_by: string; sandbox?: boolean; kind?: "command" | "mcp" } }
  | { event: "command_started"; data: { id: string; call_id: string; command: string } }
  | { event: "step_usage"; data: StepUsage }
  | { event: "context"; data: ContextSources }
  | { event: "tool_call"; data: ToolCallInfo }
  | {
      event: "tool_result";
      data: {
        id: string;
        name: string;
        ok: boolean;
        display: Record<string, unknown>;
        preview: string;
      };
    }
  | { event: "proposal"; data: Proposal }
  | { event: "image_status"; data: { status: "generating"; n: number; video?: boolean } }
  | { event: "images"; data: { attachments: Attachment[] } }
  | { event: "token"; data: { text: string } }
  | { event: "thinking"; data: { text: string } }
  | {
      event: "done";
      data: {
        message_id: string;
        steps?: number;
        /** Modifiche applicate da sole: i test passavano. */
        auto_applied?: string[];
        model?: string;
        window?: ContextWindow | null;
      } & GenerationStats;
    }
  | { event: "error"; data: { message: string } };

/** Analizza un blocco SSE ("event: x\ndata: {...}"); null per keepalive e commenti. */
export function parseSseBlock(block: string): ChatEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith(":")) continue;
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (data.length === 0) return null;
  return { event, data: localize(JSON.parse(data.join("\n")), "") } as ChatEvent;
}

export type ChatRequest = {
  conversation_id?: string;
  workspace_id?: string;
  model?: string;
  content?: string;
  attachment_ids?: string[];
  /** Riprende dopo la conferma di una scalata, senza nuovo messaggio. */
  resume?: boolean;
  /** Modalità Immagine: genera immagini dal testo con il modello indicato. */
  image?: ImageOptions & ImageEdit;
  think?: boolean;
  /** Specialista: "" = automatico (progetto o stack), altrimenti lo slug. */
  specialist?: string;
};

/** POST /chat e consegna gli eventi SSE man mano che arrivano. */
/** POST con risposta SSE: consegna gli eventi man mano che arrivano. */
async function streamEvents<E>(
  path: string,
  body: unknown,
  onEvent: (event: E) => void,
  signal?: AbortSignal,
  method: "POST" | "GET" = "POST",
): Promise<void> {
  const response = await fetch(`${API_URL}${path}`, {
    method,
    headers:
      method === "POST"
        ? { "Content-Type": "application/json", Accept: "text/event-stream" }
        : { Accept: "text/event-stream" },
    body: method === "POST" ? JSON.stringify(body) : undefined,
    signal,
  });
  if (!response.ok || !response.body) {
    const detail = await errorDetail(response);
    redirectToLogin(response.status, detail);
    throw new ApiError(response.status, trServer(detail));
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replaceAll("\r\n", "\n");
    let index: number;
    while ((index = buffer.indexOf("\n\n")) !== -1) {
      const parsed = parseSseBlock(buffer.slice(0, index));
      buffer = buffer.slice(index + 2);
      if (parsed) onEvent(parsed as E);
    }
  }
  const rest = parseSseBlock(buffer);
  if (rest) onEvent(rest as E);
}

/** POST /chat e consegna gli eventi SSE man mano che arrivano. */
export function streamChat(
  body: ChatRequest,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamEvents("/chat", body, onEvent, signal);
}

export type SummaryEvent =
  | { event: "progress"; data: { part: number; parts: number } }
  | { event: "summary"; data: { id: string; content: string; model: string } }
  | { event: "error"; data: { message: string } };

/** Riassume la chat: i messaggi restano, il modello riparte dal riassunto. */
export function streamSummary(
  conversationId: string,
  model: string,
  onEvent: (event: SummaryEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamEvents(`/conversations/${conversationId}/summary`, { model }, onEvent, signal);
}

// --- Tavolo di lavoro ---------------------------------------------------------------------

export type SectionColor = "violet" | "sky" | "emerald" | "amber" | "rose" | "slate";

export type TeamSection = { id: string; name: string; description: string; color: SectionColor; position: number };

export type TeamAgent = {
  id: string;
  section_id: string;
  name: string;
  model: string;
  persona: string;
  can_edit: boolean;
  profile: AgentProfile;
  position: number;
  /** In Auto: gradino della scala da cui parte (null: la stima di difficoltà). */
  auto_start?: string | null;
  /** Al tavolo (false: tolto, non partecipa ai lavori ma si può rimettere). */
  seated?: boolean;
};

/** Agente proposto: di sistema (manca dal tavolo) o generato da una descrizione. */
export type AgentSuggestion = {
  name: string;
  persona: string;
  profile: AgentProfile;
  can_edit: boolean;
  /** Sezione di sistema in cui siede di solito. */
  section: string | null;
};

export type Team = {
  id: string;
  name: string;
  workspace_id: string | null;
  coordinator_model: string;
  /** Modello della revisione: «auto-diverso» (predefinito), «agent» o un modello. */
  review_model?: string;
  created_at: string;
  sections: TeamSection[];
  agents: TeamAgent[];
  /** Documenti del tavolo: contesto per tutte le richieste. */
  documents: Attachment[];
};

export type TeamTask = {
  id: string;
  agent_id: string | null;
  agent_name: string;
  section_name: string;
  position: number;
  instruction: string;
  /** Posizioni dei compiti di cui serve il risultato. */
  depends_on: number[] | null;
  status: "pending" | "running" | "done" | "error";
  output: string;
  model: string | null;
  conversation_id: string | null;
  stats: GenerationStats | null;
  /** Consegna strutturata per chi viene dopo (sezione «## Consegna» del risultato). */
  handoff?: TaskHandoff | null;
  /** Solo revisioni: esito verificato con le prove (comandi eseguiti davvero). */
  verification?: TaskVerification | null;
  /** Tentativi (Execution), anche quelli interrotti da un riavvio, con la loro conversazione. */
  attempts?: { execution: string; conversation_id: string; started_at: string; finished_at?: string; status: string; model: string | null }[] | null;
};

export type TaskHandoff = { done?: string; files?: string[]; checks?: string; todo?: string };
export type TaskVerification = {
  status: "verified" | "approved" | "contradicted" | "rejected" | "unreviewed";
  label: string;
  evidence: string[];
  /** Chi ha rivisto con quale modello, rispetto agli autori. */
  review?: { author_models: string[]; reviewer_model: string; same_model: boolean; reason: string };
};

export type TeamRunSummary = { id: string; request: string; status: string; created_at: string };

/** Un compito di un piano simulato: cosa farebbe l'agente, senza eseguirlo. */
export type SimulatedTask = {
  task_id: string;
  agent: string;
  specialist: string;
  skills: string[];
  models: { model: string; remote: boolean }[];
  problem: string;
  tools: string[];
  edits: boolean;
  commands: boolean;
  web: boolean;
  /** Capacità effettive (read, edit, commands, web, tasks, memory, mcp) con il motivo di ognuna. */
  capabilities?: { granted: string[]; reasons: Record<string, string> };
  depends_on: number[];
};

export type TeamRun = TeamRunSummary & {
  /** Lavoro in esecuzione: ci si ricollega agli eventi dopo `seq`. */
  live?: { seq: number; phase: string } | null;
  /** Piano simulato (status «planned»). */
  simulation?: SimulatedTask[] | null;
  /** File proposti da più agenti dello stesso lavoro. */
  conflicts?: { path: string; agents: string[] }[] | null;
  /** Consumi del lavoro con i limiti (registro). */
  usage?: RunUsage | null;
  /** Consiglio sui modelli dopo un lavoro scadente. */
  advice?: RunAdvice | null;
  /** Comandi degli agenti che aspettano la tua approvazione (il compito è fermo lì). */
  pending_commands?: { id: string; command: string; reason: string; task_id: string }[];
  plan_notes: string;
  summary: string;
  error: string | null;
  tasks: TeamTask[];
  proposals: Proposal[];
  attachments: Attachment[];
  steps: Record<string, Message[]>;
};

export type PlannedTaskInfo = {
  id: string;
  agent_id: string;
  agent: string;
  section: string;
  instruction: string;
  depends_on: number[];
  round?: number;
};

export type TeamEvent =
  | { event: "run"; data: { run_id: string; team_id: string } }
  | { event: "phase"; data: { phase: "planning" | "consent" | "working" | "summary" } }
  | {
      event: "plan";
      data: {
        notes: string;
        coordinator: string;
        tasks: {
          id: string;
          agent_id: string;
          agent: string;
          section: string;
          instruction: string;
          depends_on: number[];
          round?: number;
        }[];
      };
    }
  | { event: "task_added"; data: { task: PlannedTaskInfo } }
  /** Una revisione è stata bocciata: il compito aspetta la nuova revisione. */
  | { event: "task_waits"; data: { task_id: string; depends_on: number[] } }
  | { event: "review"; data: { task_id: string; ok: boolean; feedback: string; round: number } }
  | { event: "replan"; data: { notes: string; count: number } }
  | { event: "consent_request"; data: { run_id: string; agents: { agent: string; models: string[] }[] } }
  | { event: "consent"; data: { allow: boolean } }
  | { event: "task_start"; data: { task_id: string; agent: string; remote: boolean } }
  | { event: "task_event"; data: { task_id: string; event: string; data: Record<string, unknown> } }
  | {
      event: "task_done";
      data: {
        task_id: string;
        status: TeamTask["status"];
        output: string;
        model: string | null;
        stats: GenerationStats | null;
        error: string | null;
      };
    }
  | { event: "summary_token"; data: { text: string } }
  | { event: "done"; data: { run_id: string } }
  /** Lavoro ripreso dopo un riavvio del backend: proposte interrotte scartate. */
  | { event: "resumed"; data: { run_id: string; attempt: number; discarded: number } }
  | { event: "stopped"; data: { run_id: string } }
  | { event: "simulation"; data: { tasks: SimulatedTask[]; cloud: { agent: string; models: string[] }[] } }
  | { event: "planned"; data: { run_id: string } }
  | { event: "budget"; data: { reason: string; used: number; limit?: number; level?: string; what?: string; max_tokens?: number; task_id?: string } }
  | { event: "usage"; data: RunUsage }
  | { event: "verification"; data: TaskVerification & { task_id: string } }
  | { event: "conflicts"; data: { files: { path: string; agents: string[] }[] } }
  | { event: "advice"; data: RunAdvice }
  | { event: "budget_request"; data: BudgetRequest }
  | { event: "budget_answer"; data: { key: string; allow: boolean } }
  | { event: "budget_extended"; data: { level: string; what: string; limit: number } }
  | { event: "error"; data: { message: string } };

/** Un cambio di impostazioni consigliato, motivato dai fatti del lavoro. */
export type AdviceItem = {
  id: string;
  kind: "agent_start" | "ladder_remove" | "ladder_add" | "review_model" | "cloud_budget";
  title: string;
  reasons: string[];
  change: Record<string, unknown>;
  before: string;
  after: string;
  applied: boolean;
};

/** Budget esaurito: il lavoro chiede se continuare. `key`: «run», «task:<id>», «execution:<id>». */
export type BudgetRequest = {
  key: string;
  reason: string;
  level: string;
  new_limit: number | string;
  agent?: string;
  task_id?: string;
  timeout_s: number;
};

/** Segnali del lavoro scadente e consigli applicabili. */
export type RunAdvice = { signs: string[]; items: AdviceItem[] };

/** Consumi di un lavoro del tavolo, con i limiti del Run (e quello dei tentativi per compito). */
export type RunUsage = {
  tokens: number;
  cost_usd: number;
  minutes: number;
  tasks: number;
  limits: { tokens: number; minutes: number; cost_usd: number; tasks: number; attempts?: number };
};

export type LimitsReport = {
  global: {
    monthly_cost_usd: { used: number; limit: number | null };
    daily_cloud_tokens: { used: number; limit: number | null; unlimited?: boolean };
  };
  run: { tokens: number; minutes: number; cost_usd: number; tasks: number };
  task: { attempts: number };
  execution: { steps: number; tokens: number; minutes: number; output_tokens?: number };
  providers: { slug: string; tokens?: number; cost_usd?: number; steps?: number; limits: { monthly_usd?: number; monthly_tokens?: number } }[];
};

export const limitsApi = {
  get: () => request<LimitsReport>("/limits"),
  setProviders: (body: Record<string, { monthly_usd?: number | null; monthly_tokens?: number | null }>) =>
    request<Record<string, { monthly_usd?: number; monthly_tokens?: number }>>("/limits/providers", { method: "PUT", ...json(body) }),
};

export type RunTestsState = {
  commands: string[];
  reason: string | null;
  result: { status: "passed" | "failed" | "skipped"; exit_code?: number; output?: string } | null;
};

export const teamApi = {
  list: () => request<Team[]>("/teams"),
  /** La chat affida una richiesta al tavolo: parte in background, la sintesi torna nella chat. */
  delegate: (body: { conversation_id: string; team_id?: string | null; request?: string }) =>
    request<{ run_id: string; team_id: string; team_name: string; created_team: boolean }>("/teams/delegate", {
      method: "POST",
      ...json(body),
    }),
  create: (body: { name: string; workspace_id?: string | null; with_defaults?: boolean }) =>
    request<Team>("/teams", { method: "POST", ...json(body) }),
  update: (
    id: string,
    body: { name?: string; workspace_id?: string; clear_workspace?: boolean; coordinator_model?: string; review_model?: string },
  ) => request<Team>(`/teams/${id}`, { method: "PATCH", ...json(body) }),
  remove: (id: string) => request<void>(`/teams/${id}`, { method: "DELETE" }),
  addSection: (id: string, body: { name: string; description?: string; color?: SectionColor }) =>
    request<TeamSection>(`/teams/${id}/sections`, { method: "POST", ...json(body) }),
  updateSection: (id: string, sectionId: string, body: Partial<Omit<TeamSection, "id">>) =>
    request<TeamSection>(`/teams/${id}/sections/${sectionId}`, { method: "PATCH", ...json(body) }),
  removeSection: (id: string, sectionId: string) =>
    request<void>(`/teams/${id}/sections/${sectionId}`, { method: "DELETE" }),
  addAgent: (id: string, body: Omit<TeamAgent, "id" | "position">) =>
    request<TeamAgent>(`/teams/${id}/agents`, { method: "POST", ...json(body) }),
  updateAgent: (id: string, agentId: string, body: Partial<Omit<TeamAgent, "id" | "position">>) =>
    request<TeamAgent>(`/teams/${id}/agents/${agentId}`, { method: "PATCH", ...json(body) }),
  removeAgent: (id: string, agentId: string) =>
    request<void>(`/teams/${id}/agents/${agentId}`, { method: "DELETE" }),
  tableProposal: (id: string) => request<TableChange[]>(`/teams/${id}/table-proposal`),
  applyTableProposal: (id: string) => request<Team>(`/teams/${id}/table-proposal/apply`, { method: "POST" }),
  agentSuggestions: (id: string) => request<AgentSuggestion[]>(`/teams/${id}/agent-suggestions`),
  specialistSuggestions: (id: string, text: string, signal?: AbortSignal) =>
    request<SpecialistSuggestion[]>(`/teams/${id}/specialist-suggestions`, { method: "POST", ...json({ request: text }), signal }),
  generateAgent: (id: string, description: string, sectionId?: string) =>
    request<AgentSuggestion>(`/teams/${id}/agents/generate`, {
      method: "POST",
      ...json({ description, section_id: sectionId ?? null }),
    }),
  runs: (id: string) => request<TeamRunSummary[]>(`/teams/${id}/runs`),
  run: (id: string, runId: string) => request<TeamRun>(`/teams/${id}/runs/${runId}`),
  start: (
    id: string,
    requestText: string,
    attachmentIds: string[],
    onEvent: (e: TeamEvent) => void,
    signal?: AbortSignal,
    simulate = false,
  ) =>
    streamEvents(
      `/teams/${id}/runs`,
      { request: requestText, attachment_ids: attachmentIds, simulate },
      onEvent,
      signal,
    ),
  /** Esegue un piano simulato così com'è. */
  execute: (id: string, runId: string, onEvent: (e: TeamEvent) => void, signal?: AbortSignal) =>
    streamEvents(`/teams/${id}/runs/${runId}/execute`, {}, onEvent, signal),
  /** Piano da approvare: il coordinatore lo rifà seguendo il commento. */
  revise: (id: string, runId: string, feedback: string, onEvent: (e: TeamEvent) => void, signal?: AbortSignal) =>
    streamEvents(`/teams/${id}/runs/${runId}/revise`, { feedback }, onEvent, signal),
  editPlanTask: (id: string, runId: string, taskId: string, instruction: string) =>
    request<{ simulation: SimulatedTask[] }>(`/teams/${id}/runs/${runId}/tasks/${taskId}`, { method: "PATCH", ...json({ instruction }) }),
  removePlanTask: (id: string, runId: string, taskId: string) =>
    request<{ simulation: SimulatedTask[] }>(`/teams/${id}/runs/${runId}/tasks/${taskId}`, { method: "DELETE" }),
  discardPlan: (id: string, runId: string) => request<void>(`/teams/${id}/runs/${runId}/discard`, { method: "POST" }),
  /** Si ricollega a un lavoro in corso: gli eventi dopo `after`, poi i nuovi. */
  attach: (id: string, runId: string, after: number, onEvent: (e: TeamEvent) => void, signal?: AbortSignal) =>
    streamEvents(`/teams/${id}/runs/${runId}/events?after=${after}`, null, onEvent, signal, "GET"),
  /** Ferma il lavoro (chiudere la pagina non lo ferma: continua in background). */
  stop: (id: string, runId: string) => request<void>(`/teams/${id}/runs/${runId}/stop`, { method: "POST" }),
  tests: (id: string, runId: string) => request<RunTestsState>(`/teams/${id}/runs/${runId}/tests`),
  fixTests: (id: string, runId: string) =>
    request<{ run_id: string }>(`/teams/${id}/runs/${runId}/fix`, { method: "POST" }),
  chooseTests: (id: string, runId: string, action: "run" | "skip") =>
    request<RunTestsState>(`/teams/${id}/runs/${runId}/tests`, { method: "POST", ...json({ action }) }),
  addDocument: (id: string, attachmentId: string) =>
    request<Attachment>(`/teams/${id}/documents`, { method: "POST", ...json({ attachment_id: attachmentId }) }),
  /** Risposta alla domanda «questo piano usa il cloud, confermi?». */
  consent: (id: string, runId: string, allow: boolean) =>
    request<void>(`/teams/${id}/runs/${runId}/consent`, { method: "POST", ...json({ allow }) }),
  removeDocument: (id: string, attachmentId: string) =>
    request<void>(`/teams/${id}/documents/${attachmentId}`, { method: "DELETE" }),
  /** Risposta a «budget esaurito: continuo?». */
  budget: (id: string, runId: string, key: string, allow: boolean) =>
    request<void>(`/teams/${id}/runs/${runId}/budget`, { method: "POST", ...json({ key, allow }) }),
  /** Applica un consiglio sui modelli del lavoro; restituisce il consiglio aggiornato. */
  applyAdvice: (id: string, runId: string, adviceId: string) =>
    request<RunAdvice>(`/teams/${id}/runs/${runId}/advice/${encodeURIComponent(adviceId)}/apply`, { method: "POST" }),
};

// --- Attività ----------------------------------------------------------------------------------

export type ProposalSource =
  | { kind: "chat"; conversation_id: string; title: string }
  | { kind: "team"; team_id: string; run_id: string; title: string };

export type ActivityProposal = Proposal & { workspace_name: string; source: ProposalSource | null };

export type ActivityRun = {
  id: string;
  team_id: string;
  team: string;
  request: string;
  status: "running" | "done" | "error" | "stopped" | "planned";
  error: string | null;
  /** Fase se è in esecuzione in questo momento. */
  phase: string | null;
  tasks_done: number;
  tasks_total: number;
  created_at: string;
};

export type ActivityRoutine = {
  id: string;
  name: string;
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_status: string;
  last_error: string;
  conversation_id: string | null;
};

/** Azione esterna (MCP) partita senza risposta: avvenuta o no lo dice l'utente. */
export type UncertainAction = {
  key: string;
  tool: string;
  args: Record<string, unknown>;
  actor: string;
  request_id: string;
  detail: string;
  conversation_id: string | null;
  updated_at: string | null;
};

export type Activity = {
  counts: { running: number; to_approve: number; failed_jobs: number };
  team_runs: ActivityRun[];
  pending_proposals: ActivityProposal[];
  applied_proposals: ActivityProposal[];
  uncertain_actions: UncertainAction[];
  jobs: JobsSummary | null;
  routines: ActivityRoutine[];
};

export type TraceEvent = {
  at: string | null;
  who: string;
  kind: string;
  label: string;
  outcome?: string;
  detail?: string;
  args?: Record<string, unknown>;
  tokens_in?: number | null;
  tokens_out?: number | null;
  duration_ms?: number | null;
  load_ms?: number | null;
  cost_usd?: number | null;
  gpu?: string | null;
  tools?: string[];
  answer_chars?: number;
  attempts?: number;
  specialist?: string;
  skills?: string[];
  /** Solo «contesto»: esito di ogni sezione e fonti usate (id, percorsi, titoli). */
  sections?: { name: string; status: string; chars: number }[];
  sources?: Record<string, string[]>;
};

export type Trace = {
  request_id: string;
  request: string;
  kind: "chat" | "team";
  team_run: { id: string; team_id: string; status: string; tasks: { agent: string; status: string; model: string | null }[] } | null;
  conversations: { id: string; title: string; kind: string }[];
  started: string | null;
  ended: string | null;
  elapsed_ms: number;
  totals: { tokens_in: number; tokens_out: number; cost_usd: number; model_ms: number; steps: number; tools: number; errors: number; wait_gpu_ms: number; wait_user_ms: number };
  models: Record<string, number>;
  events: TraceEvent[];
};

export const traceApi = {
  recent: () => request<{ request_id: string; at: string; kind: "chat" | "team"; request: string }[]>("/trace"),
  get: (requestId: string) => request<Trace>(`/trace/${encodeURIComponent(requestId)}`),
};

/** Assistente proattivo (spento di default): briefing di cosa merita attenzione. */
export type AssistantSettings = { enabled: boolean; at_time: string; post_to_chat: boolean; conversation_id: string | null };
export type BriefingItem = {
  kind: string;
  priority: "alta" | "media" | "bassa" | "info";
  title: string;
  detail: string;
  link: string;
  action: { kind: "resume_run" | "dismiss_run"; team_id: string; run_id: string } | null;
};
export type Briefing = {
  generated_at: string;
  counts: Record<BriefingItem["priority"], number>;
  items: BriefingItem[];
  conversation_id?: string;
};

export const assistantApi = {
  get: () => request<{ settings: AssistantSettings; briefing: Briefing | null }>("/assistant/briefing"),
  save: (body: Partial<Pick<AssistantSettings, "enabled" | "at_time" | "post_to_chat">>) =>
    request<AssistantSettings>("/assistant/settings", { method: "PUT", ...json(body) }),
  generate: () => request<Briefing>("/assistant/briefing", { method: "POST" }),
  dismiss: (runId: string) => request<void>(`/assistant/dismiss/${runId}`, { method: "POST" }),
  resumeRun: (teamId: string, runId: string) =>
    request<{ run_id: string }>(`/teams/${teamId}/runs/${runId}/resume`, { method: "POST" }),
};

/** Il riassunto della Dashboard (GPU e modelli in memoria: `monitorApi.live`). */
export type Dashboard = {
  system: {
    running_runs: number;
    agents: { name: string; model: string | null; team: string; href: string }[];
    queue: { queued: number; running: number; paused: boolean };
  };
  /** Cosa è successo, riuscito o no, dal più recente. */
  history: DashboardEntry[];
  /** I tavoli con del lavoro, dal più attivo di recente. */
  projects: { team_id: string; name: string; completed_at: string | null; last_at: string; href: string }[];
  costs: { today_usd: number; week_usd: number; month_usd: number; monthly_limit_usd: number };
};

export type DashboardEntry = {
  kind: "team" | "routine" | "job" | "memory";
  title: string;
  /** Il tavolo, o che tipo di voce è. */
  tag: string;
  /** Com'è andata, e il testo per intero: si vedono aprendo la riga. */
  detail: string;
  full: string;
  at: string | null;
  href: string;
  ok: boolean;
};

/** Una cosa da fare. */
export type DashboardAlert = {
  kind: "task" | "unverified" | "uncertain_actions" | "stuck_run" | "proposals" | "incomplete_run" | "decision_revisit" | "memories" | "model";
  level: "alta" | "media";
  title: string;
  detail: string;
  href: string;
  /** Le poche parole della card principale. */
  short: string;
  /** Solo per "model": il modello su cui decidere. */
  model: string | null;
  /** I lavori del tavolo dietro la voce, dal più recente. */
  runs: { team_id: string; run_id: string }[];
  /** Solo per "task": l'attività da segnare come fatta. */
  task_id: string | null;
};

export type WriterAction = "exclude" | "restore" | "keep";

export const dashboardApi = {
  get: () => request<Dashboard>("/dashboard"),
  alerts: () => request<DashboardAlert[]>("/dashboard/alerts"),
};

export const activityApi = {
  get: () => request<Activity>("/activity"),
  resolve: (key: string, happened: boolean) =>
    request<{ key: string; happened: boolean }>(`/activity/uncertain/${key}`, { method: "POST", ...json({ happened }) }),
};

export const memoryApi = {
  status: () => request<MemoryStatus>("/memory/status"),
  facts: (params: { q?: string; kind?: string; workspace_id?: string; status_filter?: string; pinned?: boolean }) => {
    const query = new URLSearchParams(
      Object.entries(params).flatMap(([k, v]) => (v === undefined || v === "" ? [] : [[k, String(v)]])),
    );
    return request<Fact[]>(`/memory/facts?${query}`);
  },
  create: (body: { content: string; kind: FactKind; subject?: string; workspace_id?: string | null; pinned?: boolean; is_global?: boolean }) =>
    request<Fact>("/memory/facts", { method: "POST", ...json(body) }),
  update: (id: string, body: Partial<Pick<Fact, "content" | "kind" | "subject" | "pinned" | "is_global">>) =>
    request<Fact>(`/memory/facts/${id}`, { method: "PATCH", ...json(body) }),
  remove: (id: string) => request<void>(`/memory/facts/${id}`, { method: "DELETE" }),
  history: (id: string) => request<Fact[]>(`/memory/facts/${id}/history`),
  graph: (workspaceId?: string | null) =>
    request<{ nodes: GraphNode[]; edges: GraphEdge[] }>(`/memory/graph${workspaceId ? `?workspace_id=${workspaceId}` : ""}`),
  entityFacts: (id: string) => request<Fact[]>(`/memory/entities/${id}/facts`),
  removeEntity: (id: string) => request<void>(`/memory/entities/${id}`, { method: "DELETE" }),
  review: () => request<Fact[]>("/memory/review"),
  archived: () => request<Fact[]>("/memory/archived"),
  confirm: (id: string) => request<Fact>(`/memory/facts/${id}/confirm`, { method: "POST" }),
  confirmMany: (ids: string[]) => request<Fact[]>("/memory/review/confirm", { method: "POST", ...json({ ids }) }),
  hygiene: () => request<HygieneReport>("/memory/hygiene"),
  runHygiene: () => request<HygieneReport>("/memory/hygiene/run", { method: "POST" }),
  extract: (conversationId?: string) =>
    request<MemoryStatus>("/memory/extract", { method: "POST", ...json(conversationId ? { conversation_id: conversationId } : {}) }),
};

export type MonitorLive = {
  system: {
    cpu_percent: number;
    cpu_count: number;
    ram_used_mb: number;
    ram_total_mb: number;
    gpus: {
      index: number;
      name: string;
      utilization: number;
      memory_used_mb: number;
      memory_total_mb: number;
      temperature_c: number | null;
      power_w: number | null;
    }[];
  };
  ollama: {
    provider: string;
    base_url: string;
    this_machine: boolean;
    /** Falso se il server non risponde. */
    reachable: boolean;
    models: {
      name: string;
      size_mb: number;
      vram_mb: number;
      gpu_percent: number | null;
      context_length: number | null;
      expires_at: string | null;
    }[];
  }[];
};

export type MonitorUsage = {
  models: {
    model: string;
    answers: number;
    tokens_in: number;
    tokens_out: number;
    tokens_per_s: number | null;
    avg_duration_ms: number | null;
    load_ms: number;
    cost_usd: number;
  }[];
  daily: { day: string; cost_usd: number }[];
  spent_today_usd: number;
  spent_month_usd: number;
  monthly_limit_usd: number;
};

/** Un modello sui compiti di scrittura del tavolo: ha scritto → approvato → applicato. */
export type ModelOutcome = {
  model: string;
  remote: boolean;
  tasks: number;
  wrote: number;
  reviewed: number;
  approved: number;
  applied: number;
  /** Volte in cui non è partito (quota, errore del servizio): fuori dal conto. */
  unavailable: number;
  /** Tempo e spesa totali, tentativi falliti compresi. */
  seconds: number;
  cost_usd: number;
  /** null se non ha nessun compito approvato. */
  seconds_per_success: number | null;
  cost_per_success_usd: number | null;
};

export type ModelOutcomes = {
  days: number;
  types: { work_type: string; tasks: number; best_local: string | null; models: ModelOutcome[] }[];
};

export const monitorApi = {
  outcomes: (days = 30) => request<ModelOutcomes>(`/monitor/outcomes?days=${days}`),
  writers: () => request<{ excluded: string[] }>("/monitor/writers"),
  changeWriter: (model: string, action: WriterAction) =>
    request<{ excluded: string[] }>("/monitor/writers", { method: "POST", ...json({ model, action }) }),
  live: () => request<MonitorLive>("/monitor/live"),
  usage: (days = 7) => request<MonitorUsage>(`/monitor/usage?days=${days}`),
};

/** Dollari con le cifre utili: 0.0042, 1.25, 120. */
export function formatUsd(value: number): string {
  if (value === 0) return "$0";
  if (value < 0.01) return "$" + value.toFixed(4);
  if (value < 100) return "$" + value.toFixed(2);
  return "$" + Math.round(value);
}

/** Slug dello specialista dell'agente: i profili storici più quelli configurati. */
export type AgentProfile = string;

export const PROFILE_LABELS: Record<AgentProfile, string> = {
  general: tr("Generale"),
  coding: "Coding",
  debug: "Debug",
  research: "Research",
  devops: "DevOps",
};

export type WorkTask = {
  id: string;
  title: string;
  detail: string;
  status: "open" | "done" | "cancelled";
  source: "user" | "agent" | "team";
  workspace_id: string | null;
  conversation_id: string | null;
  priority: TaskPriority;
  /** AAAA-MM-GG. */
  due_on: string | null;
  /** La scadenza a parole («scade domani»), vuota se non c'è. */
  due_label: string;
};

export type TaskPriority = "critical" | "high" | "normal" | "low";

export type CommandSettings = {
  allowlist: string[];
  auto_approve: boolean;
  /** Nella sandbox tutti i comandi partono senza chiedere (copia isolata, senza rete). */
  sandbox_all?: boolean;
  /** Nella sandbox anche una shell: pipe, `&&`, redirezioni. */
  sandbox_shell?: boolean;
  sandbox: boolean;
  /** Solo in lettura: Docker risponde. */
  sandbox_available?: boolean;
};
export type WebSettings = { provider: "none" | "searxng" | "brave" | "tavily"; url: string; has_key: boolean };

export const workApi = {
  decideCommand: (id: string, approve: boolean) =>
    request<void>(`/commands/${id}/decide`, { method: "POST", ...json({ approve }) }),
  commandSettings: () => request<CommandSettings>("/settings/commands"),
  saveCommandSettings: (body: CommandSettings) =>
    request<CommandSettings>("/settings/commands", { method: "PUT", ...json(body) }),
  webSettings: () => request<WebSettings>("/settings/web"),
  saveWebSettings: (body: { provider: WebSettings["provider"]; url: string; api_key?: string }) =>
    request<WebSettings>("/settings/web", { method: "PUT", ...json(body) }),
  tasks: (workspaceId?: string | null) =>
    request<WorkTask[]>(`/tasks${workspaceId ? `?workspace_id=${workspaceId}` : ""}`),
  addTask: (title: string, workspaceId?: string | null, priority: TaskPriority = "normal", dueOn: string | null = null) =>
    request<WorkTask>("/tasks", { method: "POST", ...json({ title, workspace_id: workspaceId ?? null, priority, due_on: dueOn }) }),
  updateTask: (id: string, body: Partial<Pick<WorkTask, "title" | "detail" | "status" | "priority" | "due_on">>) =>
    request<WorkTask>(`/tasks/${id}`, { method: "PATCH", ...json(body) }),
};

export type AuthStatus = { enabled: boolean; authenticated: boolean };

export const authApi = {
  status: () => request<AuthStatus>("/auth/status"),
  login: (password: string) => request<AuthStatus>("/auth/login", { method: "POST", ...json({ password }) }),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  setPassword: (newPassword: string, currentPassword?: string) =>
    request<AuthStatus>("/auth/password", {
      method: "PUT",
      ...json({ new_password: newPassword, current_password: currentPassword ?? null }),
    }),
  disable: (currentPassword: string) =>
    request<AuthStatus>("/auth/password", { method: "DELETE", ...json({ current_password: currentPassword }) }),
};

export type GitStatus = {
  is_repo: boolean;
  branch: string | null;
  remote: string | null;
  forge: "github" | "gitlab" | null;
  has_token: boolean;
  api_url: string | null;
  changed: string[];
};

export type PullRequestResult = { url: string; number: number | null; branch: string; base: string; commit: string };

export const gitApi = {
  status: (workspaceId: string) => request<GitStatus>(`/workspaces/${workspaceId}/git`),
  setForge: (workspaceId: string, body: { token?: string; api_url?: string }) =>
    request<GitStatus>(`/workspaces/${workspaceId}/forge`, { method: "PUT", ...json(body) }),
  pullRequest: (workspaceId: string, body: { title: string; branch: string; body: string; files: string[] }) =>
    request<PullRequestResult>(`/workspaces/${workspaceId}/pull-request`, { method: "POST", ...json(body) }),
};

export type EvalReport = {
  k: number;
  hit_rate: number;
  mrr: number;
  /** Risposte giuste sul totale dei casi con risposta attesa (se valutate). */
  answer_rate: number | null;
  model: string | null;
  file: string;
  gate?: EvalGate;
  history?: EvalHistoryEntry[];
  cases: {
    question: string;
    kind: "files" | "facts";
    workspace: string | null;
    expected: string[];
    found: string[];
    rank: number | null;
    error: string | null;
    hit: boolean;
    expect_answer: string[];
    answer: string | null;
    missing: string[];
    correct: boolean | null;
  }[];
};

export const evalApi = {
  run: (answers = false) => request<EvalReport>(`/evals/run${answers ? "?answers=true" : ""}`, { method: "POST" }),
};

export type BenchCell = { starts: number; successes: number; answered: number; rate: number | null; tok_s: number | null };
export type AutoBenchmark = {
  window_days: number;
  turns: number;
  categories: Partial<Record<"semplici" | "medie" | "difficili", Record<string, BenchCell>>>;
  overall: Record<string, BenchCell>;
  ladder: string[];
  proposal: string[];
  reasons: Record<string, string>;
  changed: boolean;
  auto_apply: boolean;
  applied_at: string | null;
};

export const benchmarkApi = {
  get: () => request<AutoBenchmark>("/settings/auto/benchmark"),
  set: (body: { apply?: boolean; auto_apply?: boolean }) =>
    request<AutoBenchmark>("/settings/auto/benchmark", { method: "POST", ...json(body) }),
};

// --- coda dei lavori e reset ------------------------------------------------------------------

export type JobInfo = {
  id: string;
  kind: string;
  key: string;
  status: "queued" | "running" | "done" | "failed";
  attempts: number;
  max_attempts: number;
  run_after: string;
  last_error: string;
};
export type JobsSummary = {
  counts: Partial<Record<JobInfo["status"], number>>;
  paused: boolean;
  gpu: { chat: number; team: number; background: number; quiet_s: number | null; background_allowed: boolean };
  jobs: JobInfo[];
};
export type ResetScope = "conversations" | "memory" | "index" | "tasks" | "teams" | "sandboxes";

export const adminApi = {
  jobs: () => request<JobsSummary>("/jobs"),
  retryJobs: () => request<{ queued: number }>("/jobs/retry", { method: "POST" }),
  pauseJobs: (paused: boolean) => request<{ paused: boolean }>("/jobs/pause", { method: "POST", ...json({ paused }) }),
  resetPreview: () => request<Partial<Record<ResetScope, number>>>("/admin/reset"),
  reset: (scopes: ResetScope[], backup: boolean) =>
    request<{ counts: Record<string, number>; backup: string | null }>("/admin/reset", {
      method: "POST",
      ...json({ scopes, backup, confirm: "RESET" }),
    }),
};

// --- server MCP esterni ------------------------------------------------------------------------

export type McpTool = { name: string; title: string; description: string; read_only: boolean };
export type McpServer = {
  id: string;
  name: string;
  slug: string;
  transport: "http" | "stdio";
  url: string;
  command: string;
  args: string[];
  auth: "none" | "bearer" | "oauth";
  approval: "always" | "writes" | "never";
  enabled: boolean;
  remote: boolean;
  status: "ok" | "error" | "auth_required" | "unknown";
  last_error: string;
  has_token: boolean;
  env_keys: string[];
  header_keys: string[];
  tools: McpTool[];
  disabled_tools: string[];
  checked_at: string | null;
};
export type McpServerIn = {
  name: string;
  transport: McpServer["transport"];
  url?: string;
  command?: string;
  args?: string[];
  auth: McpServer["auth"];
  token?: string | null;
  env?: Record<string, string> | null;
  approval: McpServer["approval"];
  enabled: boolean;
  disabled_tools: string[];
};

export const mcpApi = {
  list: () => request<McpServer[]>("/mcp-servers"),
  create: (body: McpServerIn) => request<McpServer>("/mcp-servers", { method: "POST", ...json(body) }),
  update: (id: string, body: McpServerIn) => request<McpServer>(`/mcp-servers/${id}`, { method: "PUT", ...json(body) }),
  remove: (id: string) => request<void>(`/mcp-servers/${id}`, { method: "DELETE" }),
  refresh: (id: string) => request<McpServer>(`/mcp-servers/${id}/refresh`, { method: "POST" }),
  oauthStart: (id: string) =>
    request<{ authorization_url?: string; connected?: number }>(`/mcp-servers/${id}/oauth/start`, {
      method: "POST",
      ...json({ origin: window.location.origin }),
    }),
  oauthWait: (id: string) => request<McpServer>(`/mcp-servers/${id}/oauth/wait`),
};

/** Modifica di un server già salvato, a partire da come lo restituisce l'API (segreti esclusi). */
export function mcpToInput(s: McpServer, patch: Partial<McpServerIn> = {}): McpServerIn {
  return {
    name: s.name,
    transport: s.transport,
    url: s.url,
    command: s.command,
    args: s.args,
    auth: s.auth,
    approval: s.approval,
    enabled: s.enabled,
    disabled_tools: s.disabled_tools,
    ...patch,
  };
}

export type FolderListing = {
  path: string;
  parent: string | null;
  roots: string[];
  folders: { name: string; path: string; git: boolean; project: string | null }[];
  truncated: boolean;
};

// --- routine ---------------------------------------------------------------------------------

export type Routine = {
  id: string;
  name: string;
  prompt: string;
  /** commit / changes: parte da un evento nel repository git del workspace, non a un orario. */
  schedule: "daily" | "weekdays" | "hourly" | "commit" | "changes";
  at_time: string;
  every_hours: number;
  workspace_id: string | null;
  model: string;
  /** Eseguita dal tavolo di lavoro (piano, agenti, revisione); null = da una chat. */
  team_id: string | null;
  enabled: boolean;
  conversation_id: string | null;
  last_run_at: string | null;
  next_run_at: string | null;
  last_status: "" | "ok" | "error" | "running" | "queued" | "waiting";
  last_error: string;
};
export type RoutineIn = Pick<Routine, "name" | "prompt" | "schedule" | "at_time" | "every_hours" | "workspace_id" | "model" | "team_id" | "enabled">;
export type RoutineTemplate = { name: string; prompt: string; schedule: Routine["schedule"]; at_time: string; needs_workspace: boolean };

export const routineApi = {
  list: () => request<Routine[]>("/routines"),
  templates: () => request<RoutineTemplate[]>("/routines/templates"),
  create: (body: RoutineIn) => request<Routine>("/routines", { method: "POST", ...json(body) }),
  update: (id: string, body: RoutineIn) => request<Routine>(`/routines/${id}`, { method: "PUT", ...json(body) }),
  remove: (id: string) => request<void>(`/routines/${id}`, { method: "DELETE" }),
  run: (id: string) => request<Routine>(`/routines/${id}/run`, { method: "POST" }),
};

// --- policy: arresto di emergenza e registro delle azioni -------------------------------------

/** `working`: qualcosa è al lavoro adesso (chat, tavolo o coda). */
export type EmergencyStop = { active: boolean; at?: string; reason?: string; working?: boolean };
export type AuditEvent = {
  id: string;
  at: string;
  request_id: string;
  actor: string;
  conversation_id: string | null;
  kind: "tool" | "approval" | "admin";
  name: string;
  args: Record<string, unknown>;
  outcome: string;
  detail: string;
  specialist?: string;
  skills?: string[];
};
export type EvalGate = { passed: boolean; failures: string[]; thresholds: Record<string, number> };
export type EvalHistoryEntry = { at: string; commit: string; source: string; cases: number; metrics: Record<string, number | null>; passed: boolean; failures: string[] };

export const policyApi = {
  stop: () => request<EmergencyStop>("/admin/emergency-stop"),
  setStop: (active: boolean, reason = "") =>
    request<EmergencyStop>("/admin/emergency-stop", { method: "POST", ...json({ active, reason }) }),
  audit: (params: { kind?: string; outcome?: string; limit?: number } = {}) => {
    const query = new URLSearchParams(Object.entries(params).flatMap(([k, v]) => (v === undefined || v === "" ? [] : [[k, String(v)]])));
    return request<AuditEvent[]>(`/audit?${query}`);
  },
};

// --- specialisti, skill, contesto di progetto ---------------------------------------------------

export type Skill = { id: string; name: string; version: string; description: string; tools: string[]; stacks: string[]; path: string; commit: string };
export type BaseProfile = "general" | "coding" | "debug" | "research" | "devops";
export type SpecialistIn = {
  name: string;
  description: string;
  base_profile: BaseProfile;
  instructions: string;
  model: string;
  stacks: string[];
  skills: string[];
  notes: string;
  enabled: boolean;
};
export type Specialist = SpecialistIn & {
  id: string;
  slug: string;
  builtin: boolean;
  version: number;
  history: (Partial<SpecialistIn> & { version?: number; cloned_from?: string })[];
  updated_at: string;
  agents: number;
  conversations: number;
};
export type ProjectInfo = {
  stack_detected: string[];
  stack: string[];
  stack_confirmed: boolean;
  default_specialist: string;
  suggested_specialist: string;
  /** Più specialisti adatti allo stack: la chat sceglie dalla richiesta o chiede. */
  candidates: string[];
  conventions: string;
};
export type ContextDocument = { id: string; filename: string; size: number; kind: string };

export const specialistApi = {
  list: () => request<Specialist[]>("/specialists"),
  skills: () => request<Skill[]>("/skills"),
  create: (body: SpecialistIn, cloneOf?: string) =>
    request<Specialist>(`/specialists${cloneOf ? `?clone_of=${cloneOf}` : ""}`, { method: "POST", ...json(body) }),
  update: (id: string, body: SpecialistIn) => request<Specialist>(`/specialists/${id}`, { method: "PUT", ...json(body) }),
  restore: (id: string, version: number) => request<Specialist>(`/specialists/${id}/restore/${version}`, { method: "POST" }),
  remove: (id: string) => request<void>(`/specialists/${id}`, { method: "DELETE" }),
  documents: (id: string) => request<ContextDocument[]>(`/specialists/${id}/documents`),
  attach: (id: string, attachmentId: string) => request<void>(`/specialists/${id}/documents/${attachmentId}`, { method: "PUT" }),
  detach: (id: string, attachmentId: string) => request<void>(`/specialists/${id}/documents/${attachmentId}`, { method: "DELETE" }),
};

export const projectApi = {
  get: (workspaceId: string) => request<ProjectInfo>(`/workspaces/${workspaceId}/project`),
  save: (workspaceId: string, body: { stack: string[]; default_specialist: string; conventions: string }) =>
    request<ProjectInfo>(`/workspaces/${workspaceId}/project`, { method: "PUT", ...json(body) }),
  documents: (workspaceId: string) => request<ContextDocument[]>(`/workspaces/${workspaceId}/documents`),
  attach: (workspaceId: string, attachmentId: string) =>
    request<void>(`/workspaces/${workspaceId}/documents/${attachmentId}`, { method: "PUT" }),
  detach: (workspaceId: string, attachmentId: string) =>
    request<void>(`/workspaces/${workspaceId}/documents/${attachmentId}`, { method: "DELETE" }),
};

/** Specialisti attivi, caricati una volta e condivisi tra i componenti. */
let specialistCache: Promise<Specialist[]> | null = null;
export function cachedSpecialists(refresh = false): Promise<Specialist[]> {
  if (refresh || !specialistCache) specialistCache = specialistApi.list().catch(() => []);
  return specialistCache;
}

export interface McpAccess {
  enabled: boolean;
  has_token: boolean;
  url: string;
  /** Solo appena generato. */
  token: string | null;
}

export const integrationsApi = {
  mcp: () => request<McpAccess>("/settings/integrations/mcp"),
  setMcp: (enabled: boolean) => request<McpAccess>("/settings/integrations/mcp", { method: "PUT", ...json({ enabled }) }),
  newMcpToken: () => request<McpAccess>("/settings/integrations/mcp/token", { method: "POST" }),
};

export interface SharedHost {
  id: string;
  name: string;
  created_at: string;
  cloud_models: string[];
  monthly_usd: number;
  monthly_tokens: number;
  used_usd: number;
  used_tokens: number;
}

export interface NodeInfo {
  role: "server" | "host";
  sharing: boolean;
  port: number;
  addresses: string[];
  hosts: SharedHost[];
  /** Modelli cloud di questo server che si possono concedere a un host. */
  cloud_models: { name: string; priced: boolean; price_in: number | null; price_out: number | null }[];
  server_url: string | null;
  /** Solo per un host appena aggiunto. */
  token: string | null;
}

export const nodeApi = {
  get: () => request<NodeInfo>("/node"),
  share: (enabled: boolean) => request<NodeInfo>("/node/sharing", { method: "PUT", ...json({ enabled }) }),
  addHost: (name: string) => request<NodeInfo>("/node/hosts", { method: "POST", ...json({ name }) }),
  removeHost: (id: string) => request<NodeInfo>(`/node/hosts/${id}`, { method: "DELETE" }),
  setCloud: (id: string, cloud: Pick<SharedHost, "cloud_models" | "monthly_usd" | "monthly_tokens">) =>
    request<NodeInfo>(`/node/hosts/${id}/cloud`, { method: "PUT", ...json(cloud) }),
  refresh: () => request<NodeInfo>("/node/refresh", { method: "POST" }),
  connect: (url: string, token: string) => request<NodeInfo>("/node/connect", { method: "PUT", ...json({ url, token }) }),
  disconnect: () => request<NodeInfo>("/node/connect", { method: "DELETE" }),
};
