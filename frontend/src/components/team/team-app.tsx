"use client";

import { TableProposal } from "@/components/team/table-proposal";
import { PrivacyToggle } from "@/components/workspace/privacy-toggle";
import { Activity, FolderGit2, History, LoaderCircle, Lock, PanelRightClose, Pencil, PencilLine, Plus, RotateCcw, Trash2, UserPlus, Users } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { Select, SelectContent, SelectItem, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Composer } from "@/components/chat/composer";
import { NoModels } from "@/components/setup/no-models";
import {
  type AgentSuggestion,
  api,
  type SpecialistSuggestion,
  type Attachment,
  type ChatEvent,
  type ModelInfo,
  type PlannedTaskInfo,
  type Proposal,
  type SectionColor,
  type Team,
  type TeamEvent,
  type TeamRun,
  type TeamRunSummary,
  teamApi,
  type Workspace,
  type ProposalAction,
  withDecision,
} from "@/lib/api";
import { applyEvent, finishTurn, fromMessages } from "@/lib/transcript";
import { cn } from "@/lib/utils";

import { DocumentsBar } from "./documents-bar";
import { RunView, type LiveRun, type LiveTask, type TaskActivity } from "./run-view";
import { LadderAdvice } from "@/components/settings/ladder-advice";
import { AgentDialog, type AgentDraft, CoordinatorDialog, SectionDialog, type SectionDraft } from "./team-dialogs";
import { type SeatStatus, WorkTable } from "./work-table";
import { LOCALE, tr, trServer } from "@/i18n";

const TEAM_KEY = "aiorch.team";
const APPROVE_KEY = "aiorch.team.approve-plan";
const HISTORY_KEY = "aiorch.team.history-open";

function liveTask(t: PlannedTaskInfo, position: number): LiveTask {
  return {
    id: t.id, agent_id: t.agent_id, agent_name: t.agent, section_name: t.section, position,
    instruction: t.instruction, depends_on: t.depends_on, status: "pending", output: "", model: null,
    conversation_id: null, stats: null, items: [], round: t.round ?? 0,
  };  // prettier-ignore
}

/** Esito di una revisione salvata: l'ultima riga «ESITO: …» del risultato. */
function storedVerdict(output: string): LiveTask["review"] {
  const matches = [...output.matchAll(/ESITO:\s*\**\s*(OK|DA CORREGGERE)\b\**\s*[—:-]*\s*(.*)/gi)];
  const last = matches.at(-1);
  return last ? { ok: last[1].toUpperCase() === "OK", feedback: last[2].trim() } : undefined;
}

/** Cosa sta facendo l'agente dopo questo evento (solo per lo stato in tempo reale). */
function nextActivity(current: TaskActivity | undefined, name: string, data: Record<string, unknown>): TaskActivity | undefined {
  const now = Date.now();
  switch (name) {
    case "step": {
      const model = current?.model;
      const speed = data.speed as { model?: string; tokens_per_s?: number } | undefined;
      // La velocità vale solo per lo stesso modello (dopo una salita è un altro).
      const same = speed?.model && model && speed.model.replace(/^@[^/]+\//, "") === model.replace(/^@[^/]+\//, "");
      return { kind: "model", since: now, model, speed: same ? speed?.tokens_per_s : current?.speed };
    }
    case "meta":
      return { kind: "model", since: now, model: (data.model as string | undefined) ?? current?.model };
    case "escalate":
      return { kind: "model", since: now, model: data.to as string };
    case "token":
      return current?.kind === "writing"
        ? { ...current, chars: (current.chars ?? 0) + String(data.text ?? "").length }
        : { kind: "writing", since: now, chars: String(data.text ?? "").length, model: current?.model };
    case "thinking":
      return current?.kind === "thinking" ? current : { kind: "thinking", since: now, model: current?.model };
    case "tool_call":
      return { kind: "tool", since: now, tool: data.name as string, args: (data.arguments as Record<string, unknown>) ?? {}, model: current?.model, speed: current?.speed };
    case "tool_result":
      return { kind: "model", since: now, model: current?.model, speed: current?.speed };
    case "done":
    case "error":
      return undefined;
    default:
      return current;
  }
}

/** Lavoro fermato: i compiti ancora aperti si chiudono come fa il backend (errore «Interrotto»),
 *  così rotelline, attività e collegamenti non restano accesi. */
function stopped(run: LiveRun, extra: Partial<LiveRun> = {}): LiveRun {
  return {
    ...run,
    ...extra,
    status: "stopped",
    tasks: run.tasks.map((t) =>
      t.status === "running" || t.status === "pending" ? { ...t, status: "error", output: t.output || tr("Interrotto"), activity: undefined } : t,
    ),
  };
}

function fromStored(run: TeamRun): LiveRun {
  return {
    id: run.id,
    request: run.request,
    // In corso: la fase dal flusso degli eventi (o «running» se sta per essere ripreso).
    status: run.live ? (run.live.phase as LiveRun["status"]) : (run.status as LiveRun["status"]),
    notes: run.plan_notes,
    coordinator: null,
    simulation: run.simulation ? { tasks: run.simulation, cloud: [] } : undefined,
    conflicts: run.conflicts ?? undefined,
    usage: run.usage ?? undefined,
    advice: run.advice ?? undefined,
    summary: run.summary,
    error: run.error,
    proposals: Object.fromEntries(run.proposals.map((p) => [p.id, p])),
    attachments: run.attachments,
    tasks: run.tasks.map((t) => ({
      ...t,
      commands: (run.pending_commands ?? []).filter((c) => c.task_id === t.id),
      items: finishTurn(fromMessages(run.steps[t.id] ?? []), false),
      // Passi salvati: un messaggio dell'agente per passo.
      steps: (run.steps[t.id] ?? [])
        .filter((m) => m.role === "assistant")
        .map((m, i) => ({
          index: i + 1,
          model: m.model ?? "",
          think: null,
          tokens_in: m.tokens_in,
          tokens_out: m.tokens_out,
          duration_ms: m.duration_ms,
          cost_usd: m.cost_usd ?? null,
          tools: (m.tool_calls ?? []).map((c) => c.name),
        })),
      review: storedVerdict(t.output),
    })),
  };
}

const NO_WORKSPACE = "__none__";

export function TeamApp() {
  const { confirm, prompt } = useConfirm();
  const [teams, setTeams] = useState<Team[] | null>(null);
  const [teamId, setTeamId] = useState<string | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [providerNames, setProviderNames] = useState<Record<string, string>>({});
  const [ladder, setLadder] = useState<string[]>([]);
  const [history, setHistory] = useState<TeamRunSummary[]>([]);
  const [prefill, setPrefill] = useState<{ text: string; seq: number } | undefined>(undefined);
  const [run, setRun] = useState<LiveRun | null>(null);
  const [busy, setBusy] = useState(false);
  // «Prima solo il piano»: il coordinatore pianifica e si vede chi farebbe cosa, senza eseguire.
  // La colonna delle richieste compare solo quando la si apre (la scelta si ricorda).
  const [historyOpen, setHistoryOpen] = useState(
    () => typeof window !== "undefined" && window.localStorage.getItem(HISTORY_KEY) === "on",
  );
  const toggleHistory = () => {
    window.localStorage.setItem(HISTORY_KEY, historyOpen ? "off" : "on");
    setHistoryOpen(!historyOpen);
  };
  // Piano da approvare prima di far lavorare gli agenti: la scelta predefinita (si ricorda).
  const [simulate, setSimulateState] = useState(
    () => typeof window === "undefined" || window.localStorage.getItem(APPROVE_KEY) !== "off",
  );
  const setSimulate = (on: boolean) => {
    setSimulateState(on);
    window.localStorage.setItem(APPROVE_KEY, on ? "on" : "off");
  };
  const [error, setError] = useState<string | null>(null);
  const [agentDialog, setAgentDialog] = useState<AgentDraft | null>(null);
  const [suggestions, setSuggestions] = useState<AgentSuggestion[]>([]);
  // Specialisti utili alla richiesta che si sta scrivendo (il tavolo non li ha al lavoro).
  const [draftRequest, setDraftRequest] = useState("");
  const [specialists, setSpecialists] = useState<SpecialistSuggestion[]>([]);
  useEffect(() => {
    if (!teamId || draftRequest.trim().length < 10) {
      setSpecialists([]);
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      teamApi
        .specialistSuggestions(teamId, draftRequest, controller.signal)
        .then(setSpecialists)
        .catch(() => undefined);
    }, 600);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [teamId, draftRequest, teams]);
  const [sectionDialog, setSectionDialog] = useState<SectionDraft | null>(null);
  const [coordinatorOpen, setCoordinatorOpen] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  // Ultimo evento ricevuto (per ricollegarsi senza ripeterli) e fine del lavoro.
  const seqRef = useRef(0);
  const finishedRef = useRef(false);
  // Per l'avvio della pagina (effetto che gira una volta sola).
  const loadHistoryRef = useRef<(teamId: string, runId?: string | null) => Promise<void>>(async () => {});

  const team = teams?.find((t) => t.id === teamId) ?? null;
  const workspace = workspaces.find((w) => w.id === team?.workspace_id) ?? null;

  const refreshTeams = useCallback(async () => {
    const list = await teamApi.list();
    setTeams(list);
    return list;
  }, []);

  const refreshHistory = useCallback(async (id: string) => setHistory(await teamApi.runs(id)), []);

  useEffect(() => {
    (async () => {
      try {
        const [list, ws, m, providers, auto] = await Promise.all([
          refreshTeams(),
          api.workspaces(),
          api.models(),
          api.providers(),
          api.autoSettings(),
        ]);
        setWorkspaces(ws);
        setModels(m.models);
        setProviderNames(Object.fromEntries(providers.map((p) => [p.slug, p.name])));
        setLadder(auto.ladder);
        // Da un link (es. Attività): ?team=…&run=… apre quel tavolo e quel lavoro.
        const params = new URLSearchParams(window.location.search);
        const wanted = params.get("team") ?? window.localStorage.getItem(TEAM_KEY);
        let current = list.find((t) => t.id === wanted) ?? list[0];
        if (!current) {
          // Primo accesso: un tavolo con le sezioni e gli agenti predefiniti.
          current = await teamApi.create({ name: tr("Il mio team") });
          setTeams([current]);
        }
        setTeamId(current.id);
        await loadHistoryRef.current(current.id, params.get("team") === current.id ? params.get("run") : null);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    })();
  }, [refreshTeams, refreshHistory]);

  function selectTeam(id: string) {
    abortRef.current?.abort();
    setTeamId(id);
    setRun(null);
    window.localStorage.setItem(TEAM_KEY, id);
    void loadHistory(id);
  }

  const replaceTeam = (updated: Team) =>
    setTeams((list) => (list ?? []).map((t) => (t.id === updated.id ? updated : t)));

  async function reloadTeam() {
    if (!teamId) return;
    replaceTeam(await teamApi.list().then((l) => l.find((t) => t.id === teamId)!));
  }

  /** Dialogo per un agente nuovo nella sezione, con gli agenti di sistema che il tavolo non ha. */
  async function newAgent(section: { id: string; name: string }) {
    if (!teamId) return;
    setSuggestions(await teamApi.agentSuggestions(teamId).catch(() => []));
    setAgentDialog({
      section_id: section.id, name: "", model: "auto", persona: "", profile: "general",
      can_edit: section.name.toLowerCase().includes("codic"),
    });  // prettier-ignore
  }

  const colorOf = (sectionName: string): SectionColor =>
    team?.sections.find((s) => s.name === sectionName)?.color ?? "slate";

  const updateTask = (taskId: string, change: (task: LiveTask) => LiveTask) =>
    setRun((r) => (r ? { ...r, tasks: r.tasks.map((t) => (t.id === taskId ? change(t) : t)) } : r));

  function onEvent(event: TeamEvent) {
    const seq = (event.data as { seq?: number }).seq;
    if (typeof seq === "number") seqRef.current = Math.max(seqRef.current, seq);
    if (["done", "error", "stopped", "planned"].includes(event.event)) finishedRef.current = true;
    switch (event.event) {
      case "run":
        setRun((r) => (r ? { ...r, id: event.data.run_id } : r));
        break;
      case "phase":
        setRun((r) => (r ? { ...r, status: event.data.phase } : r));
        break;
      case "plan":
        setRun((r) =>
          r
            ? {
                ...r,
                status: "working",
                notes: event.data.notes,
                coordinator: event.data.coordinator,
                // Ripreso: i compiti già mostrati restano come sono.
                tasks: event.data.tasks.map((t, i) => r.tasks.find((x) => x.id === t.id) ?? liveTask(t, i)),
              }
            : r,
        );
        break;
      case "task_added":
        setRun((r) =>
          r && !r.tasks.some((t) => t.id === event.data.task.id)
            ? { ...r, tasks: [...r.tasks, liveTask(event.data.task, r.tasks.length)] }
            : r,
        );
        break;
      case "task_waits":
        updateTask(event.data.task_id, (t) => ({ ...t, depends_on: event.data.depends_on }));
        break;
      case "review":
        updateTask(event.data.task_id, (t) => ({ ...t, review: { ok: event.data.ok, feedback: event.data.feedback } }));
        break;
      case "replan":
        setRun((r) => (r ? { ...r, replan: event.data } : r));
        break;
      case "consent_request":
        setRun((r) => (r ? { ...r, status: "consent", consent: { agents: event.data.agents } } : r));
        break;
      case "consent":
        setRun((r) => (r && r.consent ? { ...r, consent: { ...r.consent, allow: event.data.allow } } : r));
        break;
      case "task_start":
        updateTask(event.data.task_id, (t) => ({
          ...t, status: "running", remote: event.data.remote, activity: { kind: "model", since: Date.now() },
        }));  // prettier-ignore
        break;
      case "task_event": {
        const inner = { event: event.data.event, data: event.data.data } as ChatEvent;
        if (inner.event === "proposal") {
          const proposal = inner.data as Proposal;
          setRun((r) => (r ? { ...r, proposals: { ...r.proposals, [proposal.id]: proposal } } : r));
        }
        if (inner.event === "step_usage") {
          const step = inner.data;
          updateTask(event.data.task_id, (t) => ({ ...t, steps: [...(t.steps ?? []), step] }));
          break;
        }
        if (event.data.event === "nudge") {
          // Richiamo del tavolo («hai solo raccontato le modifiche»): un avviso nel registro.
          updateTask(event.data.task_id, (t) => ({
            ...t,
            items: [...t.items, { kind: "notice", id: `nudge-${Date.now()}`, text: tr("Richiamo: proponi le modifiche con gli strumenti"), detail: String(event.data.data.text ?? "") }],
            activity: { kind: "model", since: Date.now() },
          }));  // prettier-ignore
          break;
        }
        updateTask(event.data.task_id, (t) => ({
          ...t,
          items: applyEvent(t.items, inner, t.model ?? ""),
          activity: nextActivity(t.activity, event.data.event, event.data.data),
        }));
        break;
      }
      case "task_done":
        updateTask(event.data.task_id, (t) => ({
          ...t,
          activity: undefined,
          status: event.data.status,
          output: event.data.output,
          model: event.data.model,
          stats: event.data.stats,
          items: finishTurn(t.items, false),
        }));
        break;
      case "summary_token":
        setRun((r) => (r ? { ...r, summary: r.summary + event.data.text } : r));
        break;
      case "done":
        setRun((r) => (r ? { ...r, status: "done" } : r));
        break;
      case "resumed":
        setRun((r) => (r ? { ...r, resumed: { discarded: event.data.discarded } } : r));
        break;
      case "stopped":
        setRun((r) => (r ? stopped(r) : r));
        break;
      case "simulation":
        setRun((r) => (r ? { ...r, simulation: event.data } : r));
        break;
      case "planned":
        setRun((r) => (r ? { ...r, status: "planned" } : r));
        break;
      case "budget":
        // Il budget di un compito (tentativi) si vede sul compito; qui solo quello del lavoro.
        if (!event.data.task_id) setRun((r) => (r ? { ...r, budget: event.data.reason } : r));
        break;
      case "usage":
        setRun((r) => (r ? { ...r, usage: event.data } : r));
        break;
      case "verification": {
        const { task_id, ...verification } = event.data;
        updateTask(task_id, (t) => ({ ...t, verification }));
        break;
      }
      case "conflicts":
        setRun((r) => (r ? { ...r, conflicts: event.data.files } : r));
        break;
      case "advice":
        setRun((r) => (r ? { ...r, advice: event.data } : r));
        break;
      case "budget_request":
        setRun((r) => (r ? { ...r, budgetRequests: { ...r.budgetRequests, [event.data.key]: { ...event.data } } } : r));
        break;
      case "budget_answer":
        setRun((r) => {
          const current = r?.budgetRequests?.[event.data.key];
          return r && current
            ? { ...r, budgetRequests: { ...r.budgetRequests, [event.data.key]: { ...current, allow: event.data.allow } } }
            : r;
        });
        break;
      case "budget_extended":
        setRun((r) => (r ? { ...r, budget: undefined } : r));
        break;
      case "error":
        setRun((r) => (r ? { ...r, status: "error", error: event.data.message } : r));
        break;
    }
  }

  /** Segue un lavoro in corso finché finisce; se la connessione cade (es. riavvio del backend)
   *  si ricollega dall'ultimo evento ricevuto. */
  async function follow(teamId: string, runId: string, controller: AbortController) {
    for (let attempt = 0; attempt < 90 && !finishedRef.current && !controller.signal.aborted; attempt++) {
      try {
        await teamApi.attach(teamId, runId, seqRef.current, onEvent, controller.signal);
      } catch {
        // backend in riavvio: si riprova
      }
      if (finishedRef.current || controller.signal.aborted) break;
      await new Promise((resolve) => setTimeout(resolve, 2000));
      // Lavoro non più in esecuzione (chiuso mentre eravamo scollegati): si mostra com'è salvato.
      try {
        const stored = await teamApi.run(teamId, runId);
        if (!stored.live && stored.status !== "running") {
          setRun(fromStored(stored));
          finishedRef.current = true;
        } else if (stored.live && stored.live.seq < seqRef.current) {
          // Il backend è ripartito: gli eventi ricominciano da capo.
          seqRef.current = 0;
        }
      } catch {
        // ancora giù
      }
    }
  }

  async function send(text: string, attachments: Attachment[]) {
    if (!team || !text.trim() || busy) return;
    const controller = new AbortController();
    abortRef.current = controller;
    seqRef.current = 0;
    finishedRef.current = false;
    setBusy(true);
    setRun({
      id: null, request: text, status: "planning", notes: "", coordinator: null, tasks: [],
      summary: "", error: null, proposals: {}, attachments,
    });  // prettier-ignore
    let runId: string | null = null;
    const track = (event: TeamEvent) => {
      if (event.event === "run") runId = event.data.run_id;
      onEvent(event);
    };
    try {
      await teamApi.start(team.id, text, attachments.map((a) => a.id), track, controller.signal, simulate);
      if (runId && !finishedRef.current) await follow(team.id, runId, controller);
    } catch (e) {
      if (runId && !controller.signal.aborted) await follow(team.id, runId, controller);
      else if (!controller.signal.aborted)
        setRun((r) => (r ? { ...r, status: "error", error: e instanceof Error ? e.message : String(e) } : r));
    } finally {
      setBusy(false);
      abortRef.current = null;
      void refreshHistory(team.id);
    }
  }

  /** Test falliti: parte un lavoro di correzione e lo si segue; alla fine si rilegge com'è
   *  salvato, che comprende anche le modifiche del lavoro precedente. */
  async function fixTests() {
    if (!team || !run?.id || busy) return;
    const { run_id: runId } = await teamApi.fixTests(team.id, run.id);
    const controller = new AbortController();
    abortRef.current = controller;
    seqRef.current = 0;
    finishedRef.current = false;
    setBusy(true);
    setRun(fromStored(await teamApi.run(team.id, runId)));
    try {
      await follow(team.id, runId, controller);
      if (!controller.signal.aborted) setRun(fromStored(await teamApi.run(team.id, runId)));
    } finally {
      setBusy(false);
      abortRef.current = null;
      void refreshHistory(team.id);
    }
  }

  /** Piano da approvare: il coordinatore lo rifà con il commento dell'utente. */
  async function revisePlanned(feedback: string) {
    if (!team || !run?.id || busy) return;
    const runId = run.id;
    const controller = new AbortController();
    abortRef.current = controller;
    seqRef.current = 0;
    finishedRef.current = false;
    setBusy(true);
    setRun((r) => (r ? { ...r, status: "planning", tasks: [], simulation: undefined, notes: "" } : r));
    try {
      await teamApi.revise(team.id, runId, feedback, onEvent, controller.signal);
      if (!finishedRef.current) await follow(team.id, runId, controller);
    } catch (e) {
      if (!controller.signal.aborted)
        setRun((r) => (r ? { ...r, status: "error", error: e instanceof Error ? e.message : String(e) } : r));
    } finally {
      setBusy(false);
      abortRef.current = null;
      void refreshHistory(team.id);
    }
  }

  /** Piano da approvare: dopo una modifica a un compito si ricarica com'è salvato. */
  async function reloadPlanned() {
    if (!team || !run?.id) return;
    setRun(fromStored(await teamApi.run(team.id, run.id)));
  }

  /** Esegue il piano simulato aperto, così com'è. */
  async function executePlanned() {
    if (!team || !run?.id || busy) return;
    const runId = run.id;
    const controller = new AbortController();
    abortRef.current = controller;
    seqRef.current = 0;
    finishedRef.current = false;
    setBusy(true);
    setRun((r) => (r ? { ...r, status: "working", simulation: undefined } : r));
    try {
      await teamApi.execute(team.id, runId, onEvent, controller.signal);
      if (!finishedRef.current) await follow(team.id, runId, controller);
    } catch (e) {
      if (!controller.signal.aborted)
        setRun((r) => (r ? { ...r, status: "error", error: e instanceof Error ? e.message : String(e) } : r));
    } finally {
      setBusy(false);
      abortRef.current = null;
      void refreshHistory(team.id);
    }
  }

  /** Ferma il lavoro nel backend (chiudere o cambiare pagina non lo ferma). */
  async function stopRun() {
    if (team && run?.id) {
      try {
        await teamApi.stop(team.id, run.id);
        return; // l'evento «stopped» chiude il flusso
      } catch {
        // già finito
      }
    }
    abortRef.current?.abort();
    setRun((r) => (r ? stopped(r) : r));
  }

  async function openRun(runId: string, teamId = team?.id) {
    if (!teamId || busy) return;
    const stored = await teamApi.run(teamId, runId);
    setRun(fromStored(stored));
    if (!stored.live) return;
    // Lavoro in corso: ci si aggancia dagli eventi successivi a quelli già salvati.
    const controller = new AbortController();
    abortRef.current = controller;
    seqRef.current = stored.live.seq;
    finishedRef.current = false;
    setBusy(true);
    try {
      await follow(teamId, runId, controller);
    } finally {
      setBusy(false);
      abortRef.current = null;
      void refreshHistory(teamId);
    }
  }

  /** Aprendo un tavolo con un lavoro in corso, lo si segue subito. */
  async function loadHistory(teamId: string, runId: string | null = null) {
    const runs = await teamApi.runs(teamId);
    setHistory(runs);
    const active = runs.find((r) => r.id === runId) ?? runs.find((r) => r.status === "running");
    if (active) void openRun(active.id, teamId);
  }
  useEffect(() => {
    loadHistoryRef.current = loadHistory;
  });

  async function decide(id: string, action: ProposalAction) {
    const updated = await api.decideProposal(id, action);
    setRun((r) => (r ? { ...r, proposals: withDecision(r.proposals, updated) } : r));
  }

  // Stato dei posti: chi sta lavorando, chi aspetta, chi ha finito (solo per la richiesta aperta).
  const statuses: Record<string, SeatStatus> = {};
  for (const task of run?.tasks ?? []) {
    if (!task.agent_id) continue;
    const status: SeatStatus =
      task.status === "running" ? "working" : task.status === "pending" ? "queued" : task.status;
    if (statuses[task.agent_id] !== "working") statuses[task.agent_id] = status;
  }
  const modelProps = { models, providerNames, workspace, preferred: ladder };

  if (error) return <p className="m-8 text-destructive">{error}</p>;
  if (!teams || !team) return <LoaderCircle className="m-8 size-5 animate-spin text-muted-foreground" />;

  return (
    <div className="flex h-full overflow-hidden">
      <main className="flex min-w-0 flex-1 flex-col">
        {/* Barra della pagina: dove sei (Tavolo di lavoro / nome) a sinistra, il contesto a destra. */}
        <header className="flex min-h-14 shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b border-border px-5 py-2">
            <h1 className="text-base font-normal whitespace-nowrap text-muted-foreground max-md:sr-only">{tr("Tavolo di lavoro")}</h1>
            <span className="text-muted-foreground/70 max-md:hidden" aria-hidden>/</span>
            <Select value={team.id} onValueChange={(value) => value && selectTeam(String(value))}>
              <SelectTrigger
                aria-label={tr("Tavolo")}
                className="h-9 gap-1.5 border-transparent bg-transparent px-2 text-base font-semibold tracking-tight hover:border-input dark:bg-transparent"
              >
                <SelectValue>{trServer(team.name)}</SelectValue>
              </SelectTrigger>
              <SelectContent align="start" alignItemWithTrigger={false}>
                {teams.map((t) => (
                  <SelectItem key={t.id} value={t.id}>
                    <Users className="text-muted-foreground" />
                    {trServer(t.name)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button
              variant="ghost"
              size="icon-sm"
              title={tr("Rinomina il tavolo")}
              onClick={async () => {
                const name = await prompt({
                  title: tr("Rinomina il tavolo"),
                  label: tr("Nome"),
                  initial: team.name,
                  confirmLabel: tr("Rinomina"),
                });
                if (!name || name === team.name) return;
                replaceTeam(await teamApi.update(team.id, { name }));
              }}
            >
              <Pencil />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="ml-3"
              onClick={async () => {
                const name = await prompt({
                  title: tr("Nuovo tavolo"),
                  description: tr("Un gruppo di agenti con le sue sezioni, i suoi documenti e il suo storico."),
                  label: tr("Nome"),
                  initial: tr("Nuovo team"),
                  confirmLabel: tr("Crea"),
                });
                if (!name) return;
                const created = await teamApi.create({ name });
                setTeams((list) => [...(list ?? []), created]);
                selectTeam(created.id);
              }}
            >
              <Plus />{" "}{tr("Nuovo tavolo")}</Button>
            <div className="ml-auto flex items-center gap-2 text-sm">
              <Select
                value={team.workspace_id ?? NO_WORKSPACE}
                onValueChange={async (value) =>
                  replaceTeam(
                    await teamApi.update(
                      team.id,
                      value && value !== NO_WORKSPACE ? { workspace_id: String(value) } : { clear_workspace: true },
                    ),
                  )
                }
              >
                <SelectTrigger aria-label={tr("Workspace del tavolo")} className="h-9 min-w-40">
                  <FolderGit2 className="text-muted-foreground" />
                  <SelectValue>
                    {workspaces.find((w) => w.id === team.workspace_id)?.name ?? tr("Nessun workspace")}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent align="end" alignItemWithTrigger={false}>
                  <SelectItem value={NO_WORKSPACE}>{tr("Nessuno (solo ragionamento)")}</SelectItem>
                  {workspaces.length ? <SelectSeparator /> : null}
                  {workspaces.map((w) => (
                    <SelectItem key={w.id} value={w.id}>
                      {w.name}
                      {w.privacy_policy === "local_only" ? <Lock className="text-muted-foreground" /> : null}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {workspace ? (
                <PrivacyToggle
                  labelled
                  workspace={workspace}
                  onUpdated={(w) => setWorkspaces((list) => list.map((x) => (x.id === w.id ? w : x)))}
                />
              ) : null}
              <Link
                href="/activity"
                title={tr("Attività: lavori in corso, da approvare e coda")}
                aria-label={tr("Apri le attività")}
                className="grid size-8 place-items-center rounded-lg hover:bg-control"
              >
                <Activity className="size-4" />
              </Link>
              <Button
                variant="ghost"
                size="icon-sm"
                title={tr("Elimina il tavolo")}
                disabled={teams.length < 2}
                onClick={async () => {
                  const ok = await confirm({
                    title: tr("Eliminare il tavolo?"),
                    description: <>{tr("«")}{team.name}{tr("» verrà eliminato con agenti, documenti e storico dei lavori.")}</>,
                    confirmLabel: tr("Elimina"),
                    destructive: true,
                  });
                  if (!ok) return;
                  await teamApi.remove(team.id);
                  const rest = await refreshTeams();
                  if (rest[0]) selectTeam(rest[0].id);
                }}
              >
                <Trash2 />
              </Button>
              {historyOpen ? null : (
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="hidden lg:inline-flex"
                  onClick={toggleHistory}
                  aria-expanded={false}
                  title={tr("Richieste al tavolo")}
                  aria-label={tr("Mostra le richieste al tavolo")}
                >
                  <History />
                </Button>
              )}
            </div>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-6xl flex-col gap-5 px-6 py-6">
          <TableProposal team={team} onApplied={replaceTeam} />
          <LadderAdvice className="mt-3" onApplied={async () => setLadder((await api.autoSettings()).ladder)} />

          <NoModels />
          <WorkTable
            team={team}
            statuses={statuses}
            coordinatorBusy={run?.status === "planning" || run?.status === "summary" ? run.status : null}
            onEditCoordinator={() => setCoordinatorOpen(true)}
            onEditSection={(s) => setSectionDialog({ id: s.id, name: s.name, description: s.description, color: s.color })}
            onAddSection={() => setSectionDialog({ name: "", description: "", color: "slate" })}
            onEditAgent={(a) => setAgentDialog({ ...a })}
            onAddAgent={(s) => void newAgent(s)}
          >
            <div className="flex flex-col gap-2">
              <DocumentsBar teamId={team.id} documents={team.documents} onChanged={reloadTeam} />
              <label
                className="flex w-fit items-center gap-2 text-xs text-muted-foreground"
                title={tr("Il coordinatore presenta il piano (chi fa cosa, con quali modelli e strumenti): lo approvi, lo fai rivedere con un commento o correggi i compiti. Nessun agente lavora prima di «Approva e avvia»")}
              >
                <input
                  type="checkbox"
                  className="accent-[var(--primary)]"
                  checked={simulate}
                  onChange={(e) => setSimulate(e.target.checked)}
                />{tr("Approva il piano prima di partire")}</label>
              <Composer
                streaming={busy}
                placeholder={
                  workspace
                    ? tr("Invia una richiesta al tavolo (lavora su «{0}»)…  Allegati: graffetta, trascina o Ctrl+V", workspace.name)
                    : tr("Invia una richiesta al tavolo…  Allegati: graffetta, trascina o Ctrl+V")
                }
                onSend={(text, attachments) => void send(text, attachments)}
                onStop={() => void stopRun()}
                prefill={prefill}
                onTextChange={setDraftRequest}
              />
              {specialists.length ? (
                <div className="flex flex-wrap items-center gap-1.5 text-xs" aria-label={tr("Specialisti consigliati")}>
                  <span className="text-muted-foreground">{tr("Per questa richiesta servirebbe:")}</span>
                  {specialists.map((s) => (
                    <Button
                      key={s.slug}
                      size="sm"
                      variant="outline"
                      className="h-7"
                      title={s.reason}
                      onClick={async () => {
                        if (s.agent_id) {
                          await teamApi.updateAgent(team.id, s.agent_id, { seated: true });
                          await reloadTeam();
                        } else if (s.draft) {
                          setSuggestions([]);
                          setAgentDialog({
                            section_id: s.draft.section_id ?? team.sections[0]?.id ?? "",
                            name: s.draft.name, model: "auto", persona: s.draft.persona,
                            profile: s.draft.profile, can_edit: s.draft.can_edit,
                          });  // prettier-ignore
                        }
                      }}
                    >
                      <UserPlus /> {s.agent_id ? tr("Rimetti {0} ({1})", s.agent_name, s.name) : s.name}
                      <span className="text-muted-foreground">· {s.reason}</span>
                    </Button>
                  ))}
                </div>
              ) : null}
            </div>
          </WorkTable>

          {run ? (
            <RunView
              run={run}
              teamId={team?.id}
              onFixTests={fixTests}
              colorOf={colorOf}
              onDecide={decide}
              onConsent={async (allow) => {
                if (team && run.id) await teamApi.consent(team.id, run.id, allow);
              }}
              onExecute={executePlanned}
              onRevisePlan={revisePlanned}
              onEditPlanTask={async (taskId, instruction) => {
                if (!team || !run.id) return;
                await teamApi.editPlanTask(team.id, run.id, taskId, instruction);
                await reloadPlanned();
              }}
              onRemovePlanTask={async (taskId) => {
                if (!team || !run.id) return;
                await teamApi.removePlanTask(team.id, run.id, taskId);
                await reloadPlanned();
              }}
              onDiscardPlan={async () => {
                if (!team || !run.id) return;
                await teamApi.discardPlan(team.id, run.id);
                setRun((r) => (r ? stopped(r, { simulation: undefined, error: null }) : r));
                void refreshHistory(team.id);
              }}
              onBudget={async (key, allow) => {
                if (team && run.id) await teamApi.budget(team.id, run.id, key, allow);
              }}
              onApplyAdvice={async (adviceId) => {
                if (!team || !run.id) return;
                const advice = await teamApi.applyAdvice(team.id, run.id, adviceId);
                setRun((r) => (r ? { ...r, advice } : r));
                await reloadTeam(); // partenza Auto e modello della revisione stanno nel tavolo
              }}
              onEditAgent={(agentId) => {
                const agent = team?.agents.find((a) => a.id === agentId);
                if (agent) setAgentDialog({ ...agent });
              }}
              onRevertAll={async (ids) => {
                const reverted = await api.revertProposals(ids);
                setRun((r) =>
                  r ? { ...r, proposals: { ...r.proposals, ...Object.fromEntries(reverted.map((p) => [p.id, p])) } } : r,
                );
              }}
            />
          ) : null}
        </div>
        </div>
      </main>

      {historyOpen ? (
      <aside className="hidden w-72 shrink-0 flex-col border-l border-border/60 bg-sidebar lg:flex">
        <button
          type="button"
          onClick={toggleHistory}
          aria-expanded
          className="flex items-center gap-2 px-4 pt-5 pb-3 text-xs font-medium text-muted-foreground hover:text-foreground"
          title={tr("Chiudi l'elenco delle richieste")}
        >
          <History className="size-3.5" />{" "}{tr("Richieste al tavolo")}<PanelRightClose className="ml-auto size-4" />
        </button>
        <ul className="min-h-0 flex-1 overflow-y-auto px-2 pb-4">
          {history.length === 0 ? <li className="px-2 text-sm text-muted-foreground">{tr("Nessuna richiesta.")}</li> : null}
          {history.map((h) => (
            <li
              key={h.id}
              className={cn("group relative rounded-md hover:bg-sidebar-accent", run?.id === h.id && "bg-sidebar-accent")}
            >
              <span className="absolute top-1 right-1 hidden gap-0.5 group-focus-within:flex group-hover:flex">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void send(h.request, [])}
                  className="grid size-6 place-items-center rounded-full bg-sidebar text-muted-foreground hover:text-foreground disabled:opacity-50"
                  title={tr("Rinvia la stessa richiesta al tavolo")}
                  aria-label={tr("Rinvia la richiesta")}
                >
                  <RotateCcw className="size-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setPrefill((p) => ({ text: h.request, seq: (p?.seq ?? 0) + 1 }))}
                  className="grid size-6 place-items-center rounded-full bg-sidebar text-muted-foreground hover:text-foreground"
                  title={tr("Copia la richiesta nel campo, per modificarla prima di inviarla")}
                  aria-label={tr("Modifica e rinvia")}
                >
                  <PencilLine className="size-3.5" />
                </button>
              </span>
              <button
                onClick={() => void openRun(h.id)}
                disabled={busy}
                className="w-full rounded-md px-2 py-1.5 pr-14 text-left text-sm"
              >
                <span className="line-clamp-2">{h.request}</span>
                <span className="text-[0.76rem] text-muted-foreground">
                  {new Date(h.created_at).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" })}
                  {h.status !== "done" ? ` · ${h.status === "error" ? tr("errore") : h.status === "running" ? tr("in corso") : tr("interrotta")}` : ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </aside>
      ) : null}

      {agentDialog ? (
        <AgentDialog
          initial={agentDialog}
          sections={team.sections}
          {...modelProps}
          onClose={() => setAgentDialog(null)}
          onSave={async ({ id, ...body }) => {
            if (id) await teamApi.updateAgent(team.id, id, body);
            else await teamApi.addAgent(team.id, body);
            setAgentDialog(null);
            await reloadTeam();
          }}
          suggestions={agentDialog.id ? [] : suggestions}
          onGenerate={agentDialog.id ? undefined : (description) => teamApi.generateAgent(team.id, description, agentDialog.section_id)}
          onSeat={
            agentDialog.id
              ? async (seated) => {
                  await teamApi.updateAgent(team.id, agentDialog.id!, { seated });
                  setAgentDialog(null);
                  await reloadTeam();
                }
              : undefined
          }
          onDelete={
            agentDialog.id
              ? async () => {
                  await teamApi.removeAgent(team.id, agentDialog.id!);
                  setAgentDialog(null);
                  await reloadTeam();
                }
              : undefined
          }
        />
      ) : null}
      {sectionDialog ? (
        <SectionDialog
          initial={sectionDialog}
          agentCount={team.agents.filter((a) => a.section_id === sectionDialog.id).length}
          onClose={() => setSectionDialog(null)}
          onSave={async ({ id, ...body }) => {
            if (id) await teamApi.updateSection(team.id, id, body);
            setSectionDialog(null);
            if (id) {
              await reloadTeam();
              return;
            }
            // Sezione nuova: subito il dialogo per farci sedere qualcuno (agenti di sistema o generato).
            const section = await teamApi.addSection(team.id, body);
            await reloadTeam();
            await newAgent(section);
          }}
          onDelete={
            sectionDialog.id
              ? async () => {
                  await teamApi.removeSection(team.id, sectionDialog.id!);
                  setSectionDialog(null);
                  await reloadTeam();
                }
              : undefined
          }
        />
      ) : null}
      {coordinatorOpen ? (
        <CoordinatorDialog
          model={team.coordinator_model}
          reviewModel={team.review_model}
          {...modelProps}
          onClose={() => setCoordinatorOpen(false)}
          onSave={async (model, reviewModel) => {
            replaceTeam(await teamApi.update(team.id, { coordinator_model: model, review_model: reviewModel }));
            setCoordinatorOpen(false);
          }}
        />
      ) : null}
    </div>
  );
}
