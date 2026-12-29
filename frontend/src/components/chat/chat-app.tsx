"use client";

import { Brain, Cloud, FolderTree, MessageSquareText } from "lucide-react";
import { Orco } from "@/components/brand/orco";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";

import { AutoApplied } from "@/components/chat/auto-applied";
import { Composer } from "@/components/chat/composer";
import { ContextMeter } from "@/components/chat/context-meter";
import { DelegateButton } from "@/components/chat/delegate-button";
import { ModelPicker } from "@/components/chat/model-picker";
import { type ActiveSpecialist, SpecialistPicker } from "@/components/chat/specialist-picker";
import { Starters } from "@/components/chat/starters";
import { TasksButton } from "@/components/chat/tasks-button";
import { TokenRing } from "@/components/chat/token-ring";
import {
  type ImageSettings,
  preferredImageModel,
} from "@/components/chat/image-controls";
import {
  AssistantText,
  EscalationCard,
  Notice,
  SummaryCard,
  UserMessage,
} from "@/components/chat/message-view";
import { ToolCard } from "@/components/chat/tool-card";
import { NoModels } from "@/components/setup/no-models";
import { Button } from "@/components/ui/button";
import { Hint } from "@/components/ui/hint";
import { useChatSidebar, WORKSPACE_KEY } from "@/components/shell/app-shell";
import { Explorer } from "@/components/workspace/explorer";
import { AutoApplyToggle } from "@/components/workspace/auto-apply-toggle";
import { PrivacyToggle } from "@/components/workspace/privacy-toggle";
import { WorkspaceSwitcher } from "@/components/workspace/workspace-switcher";
import {
  api,
  type Attachment,
  AUTO_MODEL,
  type ChatRequest,
  type ConversationSummary,
  type ModelInfo,
  type Proposal,
  streamChat,
  streamSummary,
  type Workspace,
  type ProposalAction,
  withDecision,
} from "@/lib/api";
import {
  applyEvent,
  type EscalationItem,
  finishTurn,
  fromMessages,
  type Item,
  startResume,
  startTurn,
} from "@/lib/transcript";
import { contextState, tokenUsage } from "@/lib/usage";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const MODEL_KEY = "aiorch.model";

function setUrlConversation(id: string | null) {
  const url = new URL(window.location.href);
  if (id) url.searchParams.set("c", id);
  else url.searchParams.delete("c");
  window.history.replaceState(null, "", url);
}

/** Perché un modello non è usabile nel workspace attivo (null = usabile). */
function unavailableReason(
  model: ModelInfo,
  workspace: Workspace | null,
): string | null {
  if (!workspace || model.name === AUTO_MODEL) return null;
  if (model.remote && workspace.privacy_policy === "local_only")
    return tr("workspace solo locale");
  // Gli agenti CLI (Claude Code, Copilot) usano i propri strumenti.
  if (!model.capabilities.some((c) => c === "tools" || c === "agent"))
    return tr("senza strumenti");
  return null;
}

export function ChatApp() {
  const [models, setModels] = useState<ModelInfo[]>([]);
  // Finché l'elenco delle chat non è arrivato non si sa se è il primo avvio.
  const [loaded, setLoaded] = useState(false);
  const [defaultModel, setDefaultModel] = useState("");
  const [model, setModel] = useState<string>("");
  const [think, setThink] = useState(false);
  // Specialista: "" = automatico; l'ultimo usato davvero arriva dall'evento meta.
  const [specialist, setSpecialist] = useState("");
  const [activeSpecialist, setActiveSpecialist] = useState<ActiveSpecialist | null>(null);
  // Modalità Immagine: modelli che generano immagini e impostazioni della prossima richiesta.
  const [imageModels, setImageModels] = useState<ModelInfo[]>([]);
  const [providerNames, setProviderNames] = useState<Record<string, string>>(
    {},
  );
  const [autoLadder, setAutoLadder] = useState<string[]>([]);
  const [imageMode, setImageMode] = useState(false);
  // Messaggio già inviato riportato nel campo per modificarlo.
  const [prefill, setPrefill] = useState<{ text: string; seq: number; attachments: Attachment[] }>();
  // Immagine della conversazione da modificare (pulsante «Modifica» su un'immagine generata).
  const [editSource, setEditSource] = useState<Attachment | null>(null);
  const [imageSettings, setImageSettings] = useState<ImageSettings>({
    model: "",
    width: 1024,
    height: 1024,
    quality: "medium",
    n: 1,
  });
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [now, setNow] = useState(() => new Date(0));
  const [activeId, setActiveId] = useState<string | null>(null);
  // Cambiando conversazione: lo specialista scelto per quella (o automatico).
  useEffect(() => {
    const conversation = conversations.find((c) => c.id === activeId);
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSpecialist(conversation?.specialist ?? "");
    setActiveSpecialist(null);
    // Solo al cambio di conversazione, non a ogni aggiornamento dell'elenco.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId]);
  const [items, setItems] = useState<Item[]>([]);
  const [proposals, setProposals] = useState<Record<string, Proposal>>({});
  const [streaming, setStreaming] = useState(false);
  // Riassunto della chat in corso («parte 1 di 2») o perché non è riuscito.
  const [summarizing, setSummarizing] = useState<string | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [explorerOpen, setExplorerOpen] = useState(false);
  const [openPath, setOpenPath] = useState<string | null>(null);
  const [fileVersion, setFileVersion] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);

  const workspace = workspaces.find((w) => w.id === workspaceId) ?? null;

  const refreshConversations = useCallback(async () => {
    const list = await api.conversations();
    setNow(new Date());
    setConversations(list);
  }, []);

  const loadProposals = useCallback(async (conversationId: string) => {
    const list = await api.proposals(conversationId);
    setProposals(Object.fromEntries(list.map((p) => [p.id, p])));
  }, []);

  const resetChat = useCallback(() => {
    abortRef.current?.abort();
    setSummaryError(null);
    setActiveId(null);
    setItems([]);
    setProposals({});
    setUrlConversation(null);
  }, []);

  const openConversation = useCallback(
    async (id: string) => {
      abortRef.current?.abort();
      setSummaryError(null);
      try {
        const conv = await api.conversation(id);
        setActiveId(conv.id);
        setModel(conv.model);
        setItems(fromMessages(conv.messages, conv.attachments));
        setUrlConversation(conv.id);
        stickToBottom.current = true;
        if (conv.workspace_id !== workspaceId) {
          setWorkspaceId(conv.workspace_id);
        }
        await loadProposals(conv.id);
      } catch {
        setUrlConversation(null);
      }
    },
    [loadProposals, workspaceId],
  );

  useEffect(() => {
    (async () => {
      try {
        const [modelList, workspaceList] = await Promise.all([
          api.models(),
          api.workspaces(),
        ]);
        setModels(modelList.models);
        setDefaultModel(modelList.default);
        const storedModel = window.localStorage.getItem(MODEL_KEY);
        const usable =
          storedModel === AUTO_MODEL ||
          modelList.models.some((m) => m.name === storedModel);
        setModel(
          (current) =>
            current || (usable && storedModel ? storedModel : AUTO_MODEL),
        );
        setWorkspaces(workspaceList);
        void api
          .providers()
          .then((list) =>
            setProviderNames(
              Object.fromEntries(list.map((p) => [p.slug, p.name])),
            ),
          )
          .catch(() => setProviderNames({}));
        void api
          .autoSettings()
          .then((a) => setAutoLadder(a.ladder))
          .catch(() => setAutoLadder([]));
        // Immagini: se il servizio non risponde la chat funziona lo stesso.
        void Promise.all([api.imageModels(), api.imageDefaults()])
          .then(([list, defaults]) => {
            setImageModels(list.models);
            const preferred = preferredImageModel(list.models, defaults.model);
            setImageSettings({
              model: preferred,
              width: defaults.width,
              height: defaults.height,
              quality: defaults.quality,
              n: defaults.n,
            });
          })
          .catch(() => setImageModels([]));
        const stored = window.localStorage.getItem(WORKSPACE_KEY);
        const initialWs = workspaceList.some((w) => w.id === stored)
          ? stored
          : null;
        setWorkspaceId(initialWs);
        await refreshConversations();
        setLoaded(true);
        const fromUrl = new URLSearchParams(window.location.search).get("c");
        if (fromUrl) await openConversation(fromUrl);
      } catch (error) {
        setBackendError(error instanceof Error ? error.message : String(error));
      }
    })();
    // Solo al primo caricamento.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [items, proposals]);

  function addWorkspace(w: Workspace) {
    setWorkspaces((list) => [...list, w].sort((a, b) => a.name.localeCompare(b.name)));
    selectWorkspace(w.id);
  }

  function selectWorkspace(id: string | null) {
    setWorkspaceId(id);
    if (id) window.localStorage.setItem(WORKSPACE_KEY, id);
    else window.localStorage.removeItem(WORKSPACE_KEY);
    setExplorerOpen(false);
    setOpenPath(null);
    resetChat();
    void refreshConversations();
    // Il modello attuale potrebbe non essere usabile nel nuovo workspace.
    const ws = workspaces.find((w) => w.id === id) ?? null;
    const current = models.find((m) => m.name === model);
    if (current && unavailableReason(current, ws)) {
      const fallback = models.find(
        (m) => m.name === defaultModel && !unavailableReason(m, ws),
      );
      if (fallback) setModel(fallback.name);
    }
  }

  function chooseModel(name: string) {
    setModel(name);
    window.localStorage.setItem(MODEL_KEY, name);
  }

  async function runStream(
    request: ChatRequest,
    prepare: (items: Item[]) => Item[],
    label: string,
  ) {
    const controller = new AbortController();
    abortRef.current = controller;
    stickToBottom.current = true;
    setStreaming(true);
    setSummaryError(null);
    setItems(prepare);

    let failure: string | undefined;
    try {
      await streamChat(
        request,
        (event) => {
          if (event.event === "meta") {
            const candidates = event.data.specialist_candidates ?? [];
            setActiveSpecialist(
              event.data.specialist || candidates.length
                ? {
                    ref: event.data.specialist ?? "",
                    reason: event.data.specialist_reason ?? "",
                    skills: event.data.skills ?? [],
                    candidates,
                  }
                : null,
            );
          }
          if (event.event === "meta" && event.data.created) {
            setActiveId(event.data.conversation_id);
            setUrlConversation(event.data.conversation_id);
            void refreshConversations();
          }
          if (event.event === "proposal") {
            setProposals((map) => ({ ...map, [event.data.id]: event.data }));
            if (event.data.status === "applied") setFileVersion((v) => v + 1);
          }
          setItems((list) => applyEvent(list, event, label));
        },
        controller.signal,
      );
    } catch (error) {
      if (!controller.signal.aborted)
        failure = error instanceof Error ? error.message : String(error);
    } finally {
      setItems((list) => finishTurn(list, controller.signal.aborted, failure));
      setStreaming(false);
      if (abortRef.current === controller) abortRef.current = null;
      void refreshConversations();
    }
  }

  /** Riassume la chat: i messaggi restano, il modello riparte dal riassunto. */
  async function summarize() {
    if (!activeId || streaming) return;
    const controller = new AbortController();
    abortRef.current = controller;
    stickToBottom.current = true;
    setStreaming(true);
    setSummaryError(null);
    setSummarizing(tr("Riassumo la chat…"));
    try {
      await streamSummary(
        activeId,
        model,
        (event) => {
          if (controller.signal.aborted) return;
          if (event.event === "progress" && event.data.parts > 1)
            setSummarizing(tr("Riassumo la chat, parte {0} di {1}…", event.data.part, event.data.parts));
          if (event.event === "summary")
            setItems((list) => [...list, { kind: "summary", ...event.data }]);
          if (event.event === "error") setSummaryError(event.data.message);
        },
        controller.signal,
      );
    } catch (error) {
      if (!controller.signal.aborted)
        setSummaryError(error instanceof Error ? error.message : String(error));
    } finally {
      setSummarizing(null);
      setStreaming(false);
      if (abortRef.current === controller) abortRef.current = null;
    }
  }

  async function send(
    text: string,
    attachments: Attachment[],
    image?: ImageSettings,
    source: Attachment | null = editSource,
  ) {
    if (image) {
      const { model: imageModel, strength, maskId, maskUrl, ...options } = image;
      // Da modificare: l'immagine allegata ora, oppure quella scelta con «Modifica».
      const editing = attachments.length > 0 || source !== null;
      const shown = attachments.length ? attachments : source ? [source] : [];
      await runStream(
        {
          conversation_id: activeId ?? undefined,
          workspace_id: activeId ? undefined : (workspaceId ?? undefined),
          model: imageModel,
          content: text,
          attachment_ids: attachments.map((a) => a.id),
          image: {
            ...options,
            ...(editing ? { strength: strength ?? 0.7 } : {}),
            ...(source && !attachments.length ? { source_id: source.id } : {}),
            ...(editing && maskId ? { mask_id: maskId } : {}),
          },
        },
        (list) => startTurn(list, text, imageModel, shown),
        imageModel,
      );
      setEditSource(null);
      if (maskUrl) URL.revokeObjectURL(maskUrl);
      setImageSettings((current) => ({ ...current, maskId: undefined, maskUrl: undefined }));
      return;
    }
    const supportsThinking = models
      .find((m) => m.name === model)
      ?.capabilities.includes("thinking");
    await runStream(
      {
        conversation_id: activeId ?? undefined,
        workspace_id: activeId ? undefined : (workspaceId ?? undefined),
        model,
        content: text,
        attachment_ids: attachments.map((a) => a.id),
        specialist,
        think: model !== AUTO_MODEL && supportsThinking ? think : undefined,
      },
      (list) => startTurn(list, text, model, attachments),
      model,
    );
  }

  /** Se il messaggio in posizione `index` chiedeva un'immagine o un video, le impostazioni
   *  con cui rifarlo (prese dalla risposta che ha avuto). */
  function imageRequestAt(index: number) {
    const rest = items.slice(index + 1);
    const end = rest.findIndex((i) => i.kind === "user");
    const reply = (end === -1 ? rest : rest.slice(0, end)).findLast((i) => i.kind === "text");
    if (reply?.kind !== "text") return null;
    const made = reply.stats?.image;
    if (!made && !imageModels.some((m) => m.name === reply.model)) return null;
    const settings: ImageSettings = {
      ...imageSettings,
      model: reply.model ?? imageSettings.model,
      width: made?.width ?? imageSettings.width,
      height: made?.height ?? imageSettings.height,
      quality: made?.quality ?? imageSettings.quality,
      seconds: made?.seconds ?? imageSettings.seconds,
      strength: made?.strength ?? imageSettings.strength,
      n: reply.images?.length || 1,
      maskId: undefined,
      maskUrl: undefined,
    };
    // Con una zona disegnata, o senza l'immagine di partenza, rifarla da sola darebbe altro.
    const item = items[index];
    const complete = !made?.masked && !(made?.edit && item.kind === "user" && !item.attachments.length);
    return { settings, complete };
  }

  function editMessage(index: number) {
    const item = items[index];
    if (item.kind !== "user") return;
    const request = imageRequestAt(index);
    setEditSource(null);
    setImageMode(request !== null);
    if (request) setImageSettings(request.settings);
    setPrefill((p) => ({ text: item.content, attachments: item.attachments, seq: (p?.seq ?? 0) + 1 }));
  }

  function resendMessage(index: number) {
    const item = items[index];
    if (item.kind !== "user") return;
    const request = imageRequestAt(index);
    if (request && !request.complete) return editMessage(index);
    void send(item.content, item.attachments, request?.settings, null);
  }

  async function decideEscalation(item: EscalationItem, accept: boolean) {
    setItems((list) =>
      list.map((i) =>
        i.kind === "escalation" && i.id === item.id
          ? { ...i, status: accept ? "accepted" : "declined" }
          : i,
      ),
    );
    if (!accept || !activeId) return;
    await runStream(
      { conversation_id: activeId, resume: true, model: item.to },
      (list) => startResume(list, item.to),
      item.to,
    );
  }

  async function decide(id: string, action: ProposalAction) {
    const updated = await api.decideProposal(id, action);
    setProposals((map) => withDecision(map, updated));
    if (action !== "reject") setFileVersion((v) => v + 1);
  }

  function openFile(path: string | null) {
    setExplorerOpen(true);
    setOpenPath(path);
  }

  const isAuto = model === AUTO_MODEL;
  const current = models.find((m) => m.name === model);
  // Un modello non più configurato conta come cloud solo se lo dice il nome (":cloud").
  const usage = tokenUsage(
    items,
    (name) =>
      models.find((m) => m.name === name)?.remote ?? name.endsWith(":cloud"),
  );
  const canThink =
    !isAuto && (current?.capabilities.includes("thinking") ?? false);
  const currentProblem = current ? unavailableReason(current, workspace) : null;
  const title = conversations.find((c) => c.id === activeId)?.title ?? "";

  useChatSidebar({
    conversations,
    workspaces,
    workspaceId,
    now,
    activeId,
    onSelect: (id) => void openConversation(id),
    onNew: resetChat,
    onRename: (id, title) => void api.rename(id, title).then(() => refreshConversations()),
    onDelete: (id) =>
      void api.remove(id).then(() => {
        if (id === activeId) resetChat();
        return refreshConversations();
      }),
    top: (
      <WorkspaceSwitcher
        workspaces={workspaces}
        activeId={workspaceId}
        onSelect={selectWorkspace}
        onCreated={addWorkspace}
        onRemoved={(id) => {
          setWorkspaces((list) => list.filter((w) => w.id !== id));
          selectWorkspace(null);
        }}
      />
    ),
  });

  return (
    <div className="flex h-full overflow-hidden">
      <main className="flex min-w-0 flex-1 flex-col">
        {/* @container: quando la colonna si stringe (pannello File aperto) restano le icone. */}
        <header className="app-header @container relative z-20 flex h-16 shrink-0 items-center gap-2 px-4">
          <ModelPicker
            value={model}
            models={models}
            providerNames={providerNames}
            cloudDisabledReason={
              workspace?.privacy_policy === "local_only"
                ? tr("workspace solo locale")
                : null
            }
            unavailableReason={(m) => unavailableReason(m, workspace)}
            preferred={autoLadder}
            onChange={chooseModel}
          />
          <SpecialistPicker value={specialist} active={activeSpecialist} onChange={setSpecialist} />

          {canThink ? (
            <Hint label={think ? tr("Ragionamento attivo: più lento, ma con gli strumenti trova molto meglio. Clic per spegnerlo.") : tr("Ragionamento spento: risposte più rapide. Clic per accenderlo.")}>
              <Button
                variant={think ? "secondary" : "ghost"}
                size="icon-sm"
                aria-pressed={think}
                aria-label={tr("Ragionamento del modello")}
                onClick={() => setThink((v) => !v)}
              >
                <Brain className={cn(think && "text-primary")} />
              </Button>
            </Hint>
          ) : null}

          <div className="flex min-w-0 flex-1 justify-center px-2">
            {title ? (
              <p
                className="flex h-9 max-w-full min-w-0 items-center gap-2 rounded-lg bg-[var(--control)] px-3.5 text-sm font-medium @max-3xl:hidden"
                title={title}
              >
                <MessageSquareText className="size-4 shrink-0 text-muted-foreground" />
                <span className="truncate" data-testid="chat-title">
                  {title}
                </span>
              </p>
            ) : null}
          </div>

          <div className="flex shrink-0 items-center gap-1">
            {current?.remote ? (
              <Hint label={tr("Modello remoto: i messaggi di questa chat escono dalla macchina.")}>
                <span className="grid size-8 place-items-center text-amber-400" aria-label={tr("Modello remoto")}>
                  <Cloud className="size-4" />
                </span>
              </Hint>
            ) : null}
            <DelegateButton
              conversationId={activeId}
              workspaceId={workspace?.id ?? null}
              lastRequest={[...items].reverse().find((i) => i.kind === "user")?.content ?? ""}
              disabled={streaming}
              onDelegated={() => {
                if (activeId) void openConversation(activeId);
              }}
            />
            <TokenRing usage={usage} compact />
            <TasksButton workspaceId={workspace?.id ?? null} refreshKey={streaming} compact />
            {workspace ? (
              <>
                <PrivacyToggle
                  workspace={workspace}
                  onUpdated={(w) => setWorkspaces((list) => list.map((x) => (x.id === w.id ? w : x)))}
                />
                <AutoApplyToggle
                  workspace={workspace}
                  onUpdated={(w) => setWorkspaces((list) => list.map((x) => (x.id === w.id ? w : x)))}
                />
                <Hint label={tr("File del progetto: albero, indice, storia git e pull request.")}>
                  <Button
                    variant={explorerOpen ? "secondary" : "ghost"}
                    size="icon-sm"
                    aria-pressed={explorerOpen}
                    aria-label={tr("File del progetto")}
                    onClick={() => setExplorerOpen((v) => !v)}
                  >
                    <FolderTree />
                  </Button>
                </Hint>
              </>
            ) : null}
          </div>
        </header>

        <div
          ref={scrollRef}
          className="min-h-0 flex-1 overflow-y-auto"
          onScroll={(e) => {
            const el = e.currentTarget;
            stickToBottom.current =
              el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
        >
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-6 py-8">
            {backendError ? (
              <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
                <p className="font-medium text-destructive">{tr("Backend non raggiungibile")}</p>
                <p className="mt-1 text-muted-foreground">{backendError}</p>
              </div>
            ) : null}
            {items.length === 0 && !backendError ? (
              <div className="flex flex-col items-start gap-2 pt-[18vh]">
                {/* Solo al primo avvio: dopo, la chat resta sgombra. */}
                {loaded && (models.length === 0 || conversations.length === 0) ? <Orco pose="coordina" className="mb-4 h-52 w-auto max-w-full" /> : null}
                <h1 className="text-2xl font-semibold tracking-tight">
                  {workspace
                    ? tr("Lavoriamo su {0}?", workspace.name)
                    : tr("Di cosa ci occupiamo?")}
                </h1>
                {loaded && models.length === 0 ? <NoModels className="w-full" /> : null}
                <p className="text-muted-foreground">
                  {models.length === 0 ? null : workspace ? (
                    <>{tr("L'assistente può cercare e leggere i file in")}{" "}
                      <span className="font-mono break-all text-foreground">
                        {workspace.root_path.replace(/^\/home\/[^/]+/, "~")}
                      </span>{" "}{tr("e proporre modifiche, che applichi tu.")}</>
                  ) : (
                    <>{tr("Chat semplice, senza accesso ai file. Scegli un workspace a sinistra per lavorare su un progetto.")}</>
                  )}
                </p>
                {loaded && models.length > 0 ? (
                  <Starters
                    workspace={workspace}
                    onPrompt={(text) => {
                      setImageMode(false);
                      setPrefill((p) => ({ text, attachments: [], seq: (p?.seq ?? 0) + 1 }));
                    }}
                    onWorkspace={addWorkspace}
                  />
                ) : null}
              </div>
            ) : null}
            {items.map((item, index) => {
              if (item.kind === "user")
                return (
                  <UserMessage
                    key={item.id}
                    item={item}
                    disabled={streaming || !model || Boolean(backendError)}
                    onEdit={() => editMessage(index)}
                    onResend={() => resendMessage(index)}
                  />
                );
              if (item.kind === "text")
                return (
                  <Fragment key={item.id}>
                  <AssistantText
                    item={item}
                    remote={models.find((m) => m.name === item.model)?.remote}
                    onEditImage={(picture) => {
                      setEditSource(picture);
                      setImageMode(true);
                    }}
                  />
                  {item.autoApplied ? (
                    <AutoApplied
                      proposals={item.autoApplied.flatMap((id) => proposals[id] ?? [])}
                      onReverted={(list) => {
                        setProposals((map) => ({ ...map, ...Object.fromEntries(list.map((p) => [p.id, p])) }));
                        setFileVersion((v) => v + 1);
                      }}
                    />
                  ) : null}
                  </Fragment>
                );
              if (item.kind === "notice")
                return <Notice key={item.id} item={item} />;
              if (item.kind === "summary")
                return <SummaryCard key={item.id} item={item} />;
              if (item.kind === "escalation")
                return (
                  <EscalationCard
                    key={item.id}
                    item={item}
                    disabled={streaming}
                    onDecide={(it, accept) => void decideEscalation(it, accept)}
                  />
                );
              return (
                <ToolCard
                  key={item.id}
                  item={item}
                  proposal={
                    item.proposalId ? proposals[item.proposalId] : undefined
                  }
                  onOpenFile={workspace ? openFile : undefined}
                  onDecide={decide}
                />
              );
            })}
          </div>
        </div>

        <div className="mx-auto w-full max-w-3xl shrink-0 px-6 pb-5">
          {currentProblem ? (
            <p className="mb-2 text-sm text-amber-400">
              {model}{" "}{tr("non è usabile qui (")}{currentProblem}{tr("): scegline un altro.")}</p>
          ) : null}
          {summarizing ? (
            <p className="mb-2 animate-pulse text-sm text-muted-foreground" role="status">
              {summarizing}
            </p>
          ) : null}
          {summaryError ? (
            <p className="mb-2 text-sm text-destructive" role="alert">
              {summaryError}
            </p>
          ) : null}
          <Composer
            meter={
              activeId ? (
                <ContextMeter
                  state={contextState(items)}
                  disabled={streaming || !model || currentProblem !== null}
                  onSummarize={() => void summarize()}
                />
              ) : null
            }
            streaming={streaming}
            prefill={prefill}
            disabled={
              !model ||
              Boolean(backendError) ||
              (currentProblem !== null && !imageMode)
            }
            image={{
              enabled: imageMode,
              settings: imageSettings,
              models: imageModels,
              onToggle: () => {
                setImageMode((on) => !on);
                setEditSource(null);
              },
              source: editSource
                ? { id: editSource.id, name: editSource.filename, url: api.attachmentUrl(editSource.id) }
                : null,
              onClearSource: () => setEditSource(null),
              onChange: setImageSettings,
              disabledReason: (m) =>
                m.remote && workspace?.privacy_policy === "local_only"
                  ? tr("workspace solo locale")
                  : null,
            }}
            onSend={(text, attachments, image) =>
              void send(text, attachments, image)
            }
            onStop={() => abortRef.current?.abort()}
          />
        </div>
      </main>

      {workspace && explorerOpen ? (
        <Explorer
          workspaceId={workspace.id}
          workspaceName={workspace.name}
          openPath={openPath}
          version={fileVersion}
          onOpenFile={setOpenPath}
          onClose={() => setExplorerOpen(false)}
        />
      ) : null}
    </div>
  );
}
