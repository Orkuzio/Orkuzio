"use client";

import { Activity, AlertTriangle, Check, ChevronRight, Lightbulb, MessageSquareText, Pencil, Settings2, Cloud, FlaskConical, LoaderCircle, Play, RotateCcw, Terminal, Trash2, Undo2, Waypoints, X } from "lucide-react";
import { AppLogo } from "@/components/brand/app-logo";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useState } from "react";

import { RunTests } from "@/components/team/run-tests";
import { AssistantText, UserMessage } from "@/components/chat/message-view";
import { CommandCard, ProposalCard, ToolCard } from "@/components/chat/tool-card";
import { ActivityLine, CompactLog, warningsOf } from "@/components/team/compact-log";
import { TokenRing } from "@/components/chat/token-ring";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { AdviceItem, Attachment, BudgetRequest, Proposal, RunAdvice, ProposalAction, RunUsage, SectionColor, SimulatedTask, StepUsage, TeamTask } from "@/lib/api";
import type { Item } from "@/lib/transcript";
import type { TokenUsage } from "@/lib/usage";
import { shortName } from "@/components/chat/image-controls";
import { cn } from "@/lib/utils";

import { AgentMonitor } from "./agent-monitor";
import { FlowView } from "./flow-view";
import { Avatar } from "./work-table";
import { LOCALE, tr, trFormat, trServer } from "@/i18n";

export type LiveTask = TeamTask & {
  items: Item[];
  /** Passi dell'agente (modello, token, tempo, strumenti) per l'Agent Monitor. */
  steps?: StepUsage[];
  remote?: boolean;
  /** Giro di revisione (0 = piano iniziale). */
  round?: number;
  /** Esito dato da chi rivede. */
  review?: { ok: boolean; feedback: string };
  /** Cosa sta facendo adesso (solo mentre lavora): per vedere subito se è fermo o gira a vuoto. */
  activity?: TaskActivity;
  /** Comandi in attesa della tua approvazione (da un lavoro riaperto). */
  commands?: { id: string; command: string; reason: string }[];
};

export type TaskActivity = {
  kind: "model" | "writing" | "thinking" | "tool";
  /** Da quando (ms, orologio del browser). */
  since: number;
  /** Strumento in esecuzione. */
  tool?: string;
  args?: Record<string, unknown>;
  /** Caratteri scritti finora (testo che arriva). */
  chars?: number;
  model?: string;
  /** Token/s del modello nell'ultimo passo: stima di cosa scrive mentre non manda niente. */
  speed?: number;
};

/** Token dei compiti, divisi tra modelli locali e cloud (le statistiche dicono se era remoto). */
export function runUsage(tasks: LiveTask[]): TokenUsage {
  const usage: TokenUsage = { local: { in: 0, out: 0 }, cloud: { in: 0, out: 0 } };
  for (const task of tasks) {
    const stats = task.stats as (TeamTask["stats"] & { remote?: boolean }) | null;
    if (!stats) continue;
    const bucket = stats.remote ? usage.cloud : usage.local;
    bucket.in += stats.tokens_in ?? 0;
    bucket.out += stats.tokens_out ?? 0;
    // Scrittura ibrida: lo stesso compito ha il piano in cloud e il codice scritto in locale.
    usage.local.in += stats.local_tokens_in ?? 0;
    usage.local.out += stats.local_tokens_out ?? 0;
  }
  return usage;
}

/** Ricarichi del modello locale nel lavoro e secondi persi a caricarlo. */
export function runReloads(tasks: LiveTask[]): { count: number; seconds: number } {
  let count = 0;
  let ms = 0;
  for (const task of tasks) {
    const stats = task.stats as (TeamTask["stats"] & { remote?: boolean; reloads?: number }) | null;
    if (!stats || stats.remote) continue;
    count += stats.reloads ?? 0;
    ms += stats.load_ms ?? 0;
  }
  return { count, seconds: Math.round(ms / 1000) };
}

export type LiveRun = {
  id: string | null;
  request: string;
  status: "planning" | "consent" | "working" | "summary" | "done" | "error" | "stopped" | "running" | "planned";
  notes: string;
  coordinator: string | null;
  tasks: LiveTask[];
  summary: string;
  error: string | null;
  proposals: Record<string, Proposal>;
  /** Allegati di questa richiesta. */
  attachments: Attachment[];
  /** Domanda sul cloud per gli agenti del piano, e risposta data. */
  consent?: { agents: { agent: string; models: string[] }[]; allow?: boolean };
  /** Ripianificazione del coordinatore dopo un errore. */
  replan?: { notes: string; count: number };
  /** Ripreso dopo un riavvio del backend (proposte interrotte scartate). */
  resumed?: { discarded: number };
  /** Piano simulato: cosa farebbe ogni agente; si esegue con «Esegui questo piano». */
  simulation?: { tasks: SimulatedTask[]; cloud: { agent: string; models: string[] }[] };
  /** Budget del lavoro esaurito: i compiti non partiti sono chiusi. */
  budget?: string;
  /** File con proposte da più agenti dello stesso lavoro. */
  conflicts?: { path: string; agents: string[] }[];
  /** Consumi del lavoro con i limiti (aggiornati a ogni compito finito). */
  usage?: RunUsage;
  /** Consiglio sui modelli dopo un lavoro scadente. */
  advice?: RunAdvice;
  /** Budget esaurito: richieste «continuo?» (con la risposta, una volta data). */
  budgetRequests?: Record<string, BudgetRequest & { allow?: boolean }>;
};

/** Avviso quando il modello locale viene ricaricato spesso: ogni ricarico perde la cache del prompt. */
function ReloadNote({ reloads }: { reloads: { count: number; seconds: number } }) {
  if (reloads.count < 3) return null;
  return (
    <span
      className="text-xs text-amber-300"
      title={tr("Ollama ha ricaricato il modello più volte: di solito un'altra app usa lo stesso Ollama con un contesto diverso, o il contesto è cresciuto. Ogni ricarico perde la cache del prompt.")}
    >{tr("Ricarichi del modello:")}{" "}{reloads.count} ({reloads.seconds} s)
    </span>
  );
}

/** Consumo del lavoro rispetto ai limiti del Run: token, costo, tempo, compiti. */
/** Le note del piano: il ragionamento del coordinatore, poi il tavolo proposto con gli agenti a
 * pillole. Il testo arriva in un pezzo solo («… Tavolo proposto — Lavorano: …; …»). */
function PlanNotes({ notes, title = true }: { notes?: string | null; title?: boolean }) {
  const [reasoning = "", table = ""] = (notes ?? "").split(/\s*Tavolo proposto\s*—\s*/);
  const why = reasoning.replace(/^[\s—-]+/, "").trim();
  const parts = table
    .replace(/\.\s*$/, "")
    .split(/;\s*/)
    .filter(Boolean);
  const working = parts.find((p) => p.startsWith("Lavorano:"))?.slice("Lavorano:".length).split(/,\s*(?![^()]*\))/) ?? [];
  const others = parts.filter((p) => !p.startsWith("Lavorano:"));
  return (
    <div className="flex flex-col gap-1.5">
      {title ? <span className="font-medium">{tr("Piano")}</span> : null}
      {why ? <p className="max-w-prose text-muted-foreground">{why}</p> : null}
      {working.length ? (
        <div className="flex flex-wrap items-center gap-1.5" aria-label={tr("Tavolo proposto")}>
          <span className="text-xs text-muted-foreground">{tr("Al tavolo")}</span>
          {working.map((entry) => {
            const [, name = entry, role = ""] = /^(.*?)\s*(?:\((.*)\))?$/.exec(entry.trim()) ?? [];
            return (
              <span key={entry} className="rounded-full bg-agent/10 px-2 py-0.5 text-xs">
                <span className="font-medium">{name}</span>
                {role ? <span className="text-muted-foreground"> · {trServer(role)}</span> : null}
              </span>
            );
          })}
        </div>
      ) : null}
      {others.length ? <p className="text-xs text-muted-foreground">{others.map(trServer).join(" · ")}</p> : null}
    </div>
  );
}

function UsageBars({ usage }: { usage: RunUsage }) {
  const rows: [string, number, number, (v: number) => string][] = [
    [tr("Token"), usage.tokens, usage.limits.tokens, (v) => v.toLocaleString(LOCALE)],
    [tr("Costo"), usage.cost_usd, usage.limits.cost_usd, (v) => "$" + v.toFixed(2)],
    [tr("Tempo"), usage.minutes, usage.limits.minutes, (v) => Math.round(v) + " min"],
    [tr("Compiti"), usage.tasks, usage.limits.tasks, (v) => String(v)],
  ];
  return (
    <div className="mt-3 grid grid-cols-2 gap-x-6 gap-y-2 border-t border-border/50 pt-3 text-xs text-muted-foreground sm:grid-cols-4" aria-label={tr("Consumi del lavoro")}>
      {rows.map(([label, used, limit, show]) => {
        const share = limit ? Math.min(1, used / limit) : 0;
        const tone = share >= 1 ? "bg-destructive" : share >= 0.8 ? "bg-amber-400" : "bg-primary/70";
        return (
          <div key={label} className="flex flex-col gap-0.5" title={label + ": " + show(used) + (" " + tr("su") + " ") + (limit ? show(limit) : tr("nessun limite"))}>
            <span>
              {label} {show(used)}
              {limit ? " / " + show(limit) : ""}
            </span>
            <span className="h-1 overflow-hidden rounded-full bg-muted">
              <span className={cn("block h-full rounded-full", tone)} style={{ width: share * 100 + "%" }} />
            </span>
          </div>
        );
      })}
    </div>
  );
}


const VERIFICATION_STYLE: Record<string, string> = {
  verified: "bg-emerald-400/15 text-emerald-300",
  approved: "bg-amber-400/15 text-amber-300",
  contradicted: "bg-destructive/15 text-destructive",
  rejected: "bg-amber-400/15 text-amber-400",
  unreviewed: "bg-muted text-muted-foreground",
};

const STATUS_LABEL: Record<TeamTask["status"], string> = {
  pending: tr("in attesa"),
  running: tr("al lavoro"),
  done: tr("fatto"),
  error: tr("non riuscito"),
};

const ATTEMPT_LABEL: Record<string, string> = {
  running: tr("in corso"),
  done: tr("riuscito"),
  error: tr("errore"),
  interrupted: tr("interrotto da un riavvio"),
  stopped: tr("fermato"),
};

function TaskCard({
  task,
  color,
  proposals,
  waitsFor,
  parallel,
  onDecide,
}: {
  task: LiveTask;
  color: SectionColor;
  proposals: Record<string, Proposal>;
  /** Nomi degli agenti di cui aspetta il risultato. */
  waitsFor: string[];
  /** Sta lavorando insieme ad altri agenti (modelli cloud). */
  parallel: boolean;
  onDecide: (id: string, action: ProposalAction) => Promise<void>;
}) {
  const pending = task.items.filter(
    (i) => i.kind === "tool" && i.proposalId && proposals[i.proposalId]?.status === "pending",
  ).length;
  // Comandi che aspettano te: in evidenza, sempre (nel registro sintetico la scheda dello
  // strumento è chiusa; visto dal vivo: un compito fermo un'ora senza che si vedesse perché).
  const waiting = [
    ...task.items.flatMap((i) => (i.kind === "tool" && i.command && i.command.state === "pending" ? [i.command] : [])),
    ...(task.commands ?? []).map((c) => ({ ...c, state: "pending" as const })),
  ].filter((c, index, all) => all.findIndex((other) => other.id === c.id) === index);
  // Sintetico (una riga per passo, gruppi, avvisi), Dettagli (tutti i passi) o Descrizione (il
  // testo del compito, spesso lungo: non occupa più la scheda).
  const [view, setView] = useState<"Sintetico" | "Dettagli" | "Descrizione">("Sintetico");
  const proposed = task.items.filter((i) => i.kind === "tool" && i.proposalId).length;
  const warnings = warningsOf(task, proposed);
  return (
    <li
      id={`task-${task.id}`}
      aria-label={tr("Compito di {0}", task.agent_name)}
      className={cn("rounded-xl border bg-card/60", task.status === "running" ? "border-agent/60" : "border-border/60")}
    >
      <div className="flex w-full items-start gap-3 p-3 text-left">
        <Avatar name={task.agent_name} color={color} size="sm" />
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 text-sm">
            <span className="font-medium">{task.agent_name}</span>
            <span className="text-xs text-muted-foreground">{trServer(task.section_name)}</span>
            {parallel ? (
              <span className="rounded-full bg-agent/15 px-1.5 py-0.5 text-[0.74rem] text-agent">{tr("in parallelo · cloud")}</span>
            ) : null}
            {waitsFor.length ? (
              <span className="text-[0.76rem] text-muted-foreground">{tr("dopo")}{" "}{waitsFor.join(", ")}</span>
            ) : null}
            {task.round ? (
              <span className="flex items-center gap-1 rounded-full bg-sky-400/15 px-1.5 py-0.5 text-[0.74rem] text-sky-300">
                <RotateCcw className="size-2.5" />{" "}{tr("giro")}{" "}{task.round + 1}
              </span>
            ) : null}
            {task.review ? (
              <span
                className={cn(
                  "flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[0.74rem]",
                  task.review.ok ? "bg-emerald-400/15 text-emerald-300" : "bg-amber-400/15 text-amber-400",
                )}
                title={task.review.feedback || undefined}
              >
                {task.review.ok ? <Check className="size-2.5" /> : <X className="size-2.5" />}
                {task.review.ok ? tr("approvato") : tr("da correggere")}
              </span>
            ) : null}
            {task.verification ? (
              <span
                className={cn("rounded-full px-1.5 py-0.5 text-[0.74rem]", VERIFICATION_STYLE[task.verification.status])}
                title={task.verification.evidence.length ? task.verification.evidence.join("\n") : tr("Nessun comando di verifica eseguito")}
              >
                {task.verification.label}
              </span>
            ) : null}
            {task.verification?.review ? (
              <span
                className={cn(
                  "rounded-full px-1.5 py-0.5 text-[0.74rem]",
                  task.verification.review.same_model ? "bg-amber-400/15 text-amber-300" : "bg-muted text-muted-foreground",
                )}
                title={task.verification.review.reason}
              >
                {task.verification.review.same_model
                  ? tr("stesso modello dell'autore")
                  : (tr("rivisto con") + " ") + shortName(task.verification.review.reviewer_model) + (" " + tr("(autore:") + " ") +
                    task.verification.review.author_models.map(shortName).join(", ") + ")"}
              </span>
            ) : null}
            {(task.attempts?.length ?? 0) > 1 ? (
              <span
                className="rounded-full bg-muted px-1.5 py-0.5 text-[0.74rem] text-muted-foreground"
                title={task.attempts!.map((a, i) => tr("Tentativo {0}: {1}{2}", i + 1, ATTEMPT_LABEL[a.status] ?? a.status, a.model ? ` (${a.model})` : "")).join("\n")}
              >
                {task.attempts!.length}{" "}{tr("tentativi")}</span>
            ) : null}
            <span
              className={cn(
                "ml-auto text-xs",
                task.status === "done" && "text-emerald-400",
                task.status === "error" && "text-destructive",
                task.status === "running" && "text-agent",
              )}
            >
              {task.status === "running" ? <LoaderCircle className="mr-1 inline size-3 animate-spin" /> : null}
              {STATUS_LABEL[task.status]}
              {pending ? (" " + tr("· {0} da approvare", pending === 1 ? tr("1 modifica") : tr("{0} modifiche", pending))) : ""}
            </span>
          </span>
          {waiting.length ? (
            <span className="mt-1 flex items-center gap-1.5 text-xs font-medium text-amber-400">
              <Terminal className="size-3.5" />{" "}{tr("Aspetta la tua approvazione per")}{" "}{waiting.length === 1 ? tr("un comando") : tr("{0} comandi", waiting.length)}
            </span>
          ) : task.status === "running" && task.activity ? (
            <span className="mt-1 block">
              <ActivityLine activity={task.activity} />
            </span>
          ) : null}
          {warnings.length ? (
            <span className="mt-1 flex flex-wrap gap-1">
              {warnings.map((w) => (
                <span key={w} className="flex items-center gap-1 rounded-full bg-amber-400/15 px-1.5 py-0.5 text-[0.74rem] text-amber-300">
                  <AlertTriangle className="size-2.5" /> {w}
                </span>
              ))}
            </span>
          ) : null}
        </span>
      </div>
      {waiting.length ? (
        <div className="flex flex-col gap-2 border-t border-border/60 p-3" aria-label={tr("Comandi da approvare")}>
          {waiting.map((command) => (
            <CommandCard key={command.id} command={command} />
          ))}
        </div>
      ) : null}
      <div className="flex flex-col gap-3 border-t border-border/60 p-3">
          {task.handoff ? (
            <dl className="grid grid-cols-[6rem_1fr] gap-x-3 gap-y-1 rounded-lg bg-muted/40 px-3 py-2 text-xs">
              <dt className="col-span-2 font-medium text-foreground">{tr("Consegna")}</dt>
              {task.handoff.done ? (
                <>
                  <dt className="text-muted-foreground">{tr("Fatto")}</dt>
                  <dd>{task.handoff.done}</dd>
                </>
              ) : null}
              {task.handoff.files?.length ? (
                <>
                  <dt className="text-muted-foreground">{tr("File")}</dt>
                  <dd className="font-mono break-all">{task.handoff.files.join(", ")}</dd>
                </>
              ) : null}
              <dt className="text-muted-foreground">{tr("Verifiche")}</dt>
              <dd>{task.handoff.checks || tr("nessuna")}</dd>
              {task.handoff.todo ? (
                <>
                  <dt className="text-muted-foreground">{tr("Da fare")}</dt>
                  <dd>{task.handoff.todo}</dd>
                </>
              ) : null}
            </dl>
          ) : null}
          {task.items.length === 0 && task.status === "pending" ? (
            <p className="text-sm text-muted-foreground">{tr("Aspetta il proprio turno.")}</p>
          ) : null}
          <div className="flex items-center gap-1 text-[0.76rem]">
            {(["Sintetico", "Dettagli", "Descrizione"] as const).map((label) => (
              <button
                key={label}
                type="button"
                aria-pressed={view === label}
                onClick={() => setView(label)}
                className={cn(
                  "rounded-full px-2 py-0.5",
                  view === label ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {tr(label)}
              </button>
            ))}
            {task.items.length ? (
              <span className="ml-auto text-muted-foreground">{task.items.filter((i) => i.kind === "tool").length}{" "}{tr("passi")}</span>
            ) : null}
          </div>
          {view === "Descrizione" ? (
            <p className="whitespace-pre-wrap text-sm text-muted-foreground">{task.instruction}</p>
          ) : view === "Dettagli" ? (
            task.items.map((item) =>
              item.kind === "text" ? (
                <AssistantText key={item.id} item={{ ...item, content: trFormat(item.content) }} />
              ) : item.kind === "tool" ? (
                // Le proposte si approvano tutte insieme in «Modifiche», dopo l'esito: qui solo il passo.
                <ToolCard key={item.id} item={item} onDecide={onDecide} />
              ) : null,
            )
          ) : (
            <CompactLog task={task} onDecide={onDecide} />
          )}
          {task.status === "error" && task.output ? (
            <p className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">{task.output}</p>
          ) : null}
        </div>
    </li>
  );
}

function ConsentCard({
  consent,
  onAnswer,
}: {
  consent: NonNullable<LiveRun["consent"]>;
  onAnswer?: (allow: boolean) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const answered = consent.allow !== undefined;
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-amber-400/40 bg-amber-400/[0.06] p-3 text-sm">
      <p className="flex items-center gap-2 font-medium">
        <Cloud className="size-4 text-amber-400" />{" "}{tr("Questo piano usa il cloud")}</p>
      <ul className="text-muted-foreground">
        {consent.agents.map((a) => (
          <li key={a.agent}>
            <span className="text-foreground">{a.agent}</span> — {a.models.join(", ")}
          </li>
        ))}
      </ul>
      {answered ? (
        <p className="text-xs text-muted-foreground">
          {consent.allow ? tr("Cloud permesso per questo lavoro.") : tr("Solo locale: chi ha solo modelli cloud salta il compito.")}
        </p>
      ) : (
        <div className="flex gap-2">
          <Button
            size="sm"
            disabled={busy || !onAnswer}
            onClick={async () => {
              setBusy(true);
              await onAnswer?.(true);
            }}
          >{tr("Permetti il cloud")}</Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || !onAnswer}
            onClick={async () => {
              setBusy(true);
              await onAnswer?.(false);
            }}
          >{tr("Solo locale")}</Button>
        </div>
      )}
    </div>
  );
}

/** Piano da approvare: per ogni compito chi lo fa, con quali modelli e strumenti. Si approva, si fa
 *  rivedere al coordinatore con un commento, si corregge o toglie un compito, o si scarta. */
function SimulationView({
  simulation,
  tasks,
  notes,
  onExecute,
  onRevise,
  onEditTask,
  onRemoveTask,
  onDiscard,
}: {
  simulation: NonNullable<LiveRun["simulation"]>;
  tasks: LiveTask[];
  notes?: string;
  onExecute?: () => Promise<void>;
  onRevise?: (feedback: string) => Promise<void>;
  onEditTask?: (taskId: string, instruction: string) => Promise<void>;
  onRemoveTask?: (taskId: string) => Promise<void>;
  onDiscard?: () => Promise<void>;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [revising, setRevising] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const instructionOf = (taskId: string) => tasks.find((t) => t.id === taskId)?.instruction ?? "";

  async function act(key: string, action: () => Promise<void>) {
    setBusy(key);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-amber-400/40 bg-amber-400/5 p-4 text-sm" aria-label={tr("Piano da approvare")}>
      <p className="flex items-center gap-2 font-medium">
        <FlaskConical className="size-4 text-amber-400" />{" "}{tr("Piano da approvare: nessun agente ha ancora lavorato")}</p>
      {notes ? <div className="text-xs"><PlanNotes notes={notes} title={false} /></div> : null}
      {simulation.cloud.length ? (
        <p className="text-xs text-muted-foreground">
          <Cloud className="mr-1 inline size-3.5" />{tr("Avviandolo ti verrà chiesto il cloud per:")}{" "}{simulation.cloud.map((c) => `${c.agent} (${c.models.join(", ")})`).join("; ")}.
        </p>
      ) : (
        <p className="text-xs text-muted-foreground">{tr("Solo modelli locali: niente esce da questa macchina.")}</p>
      )}
      <ol className="flex flex-col gap-2">
        {simulation.tasks.map((t, i) => (
          <li key={t.task_id} className="rounded-lg border border-border/60 bg-card/60 px-3 py-2">
            <div className="flex flex-wrap items-center gap-x-2">
              <span className="font-medium">
                {i + 1}. {t.agent}
              </span>
              <span className="text-xs text-muted-foreground">{t.specialist}</span>
              {t.depends_on.length ? (
                <span className="text-xs text-muted-foreground">{tr("dopo")}{" "}{t.depends_on.map((d) => d + 1).join(", ")}</span>
              ) : null}
              {onEditTask && editing?.id !== t.task_id ? (
                <button
                  className="ml-auto text-muted-foreground hover:text-foreground"
                  aria-label={tr("Correggi il compito {0}", i + 1)}
                  title={tr("Correggi l'istruzione")}
                  onClick={() => setEditing({ id: t.task_id, text: instructionOf(t.task_id) })}
                >
                  <Pencil className="size-3.5" />
                </button>
              ) : null}
              {onRemoveTask && simulation.tasks.length > 1 ? (
                <button
                  className={cn("text-muted-foreground hover:text-destructive", !(onEditTask && editing?.id !== t.task_id) && "ml-auto")}
                  aria-label={tr("Togli il compito {0}", i + 1)}
                  title={tr("Togli il compito (chi ne dipendeva eredita le sue dipendenze)")}
                  disabled={busy !== null}
                  onClick={() => void act(`remove-${t.task_id}`, () => onRemoveTask(t.task_id))}
                >
                  <X className="size-3.5" />
                </button>
              ) : null}
            </div>
            {editing?.id === t.task_id ? (
              <div className="mt-2 flex flex-col gap-2">
                <Textarea
                  aria-label={tr("Istruzione del compito {0}", i + 1)}
                  value={editing.text}
                  onChange={(e) => setEditing({ id: t.task_id, text: e.target.value })}
                  className="min-h-20 text-sm"
                />
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    disabled={!editing.text.trim() || busy !== null}
                    onClick={() =>
                      void act(`edit-${t.task_id}`, async () => {
                        await onEditTask?.(t.task_id, editing.text);
                        setEditing(null);
                      })
                    }
                  >{tr("Salva")}</Button>
                  <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>{tr("Annulla")}</Button>
                </div>
              </div>
            ) : instructionOf(t.task_id) ? (
              <p className="mt-1 whitespace-pre-wrap text-[0.85rem]">{instructionOf(t.task_id)}</p>
            ) : null}
            <p className="mt-1 text-xs text-muted-foreground">
              {t.problem ? (
                <span className="text-destructive">{t.problem}</span>
              ) : (
                <>{tr("Modelli:")}{" "}{t.models.map((m) => `${m.model}${m.remote ? " (cloud)" : ""}`).join(" → ") || "—"}</>
              )}
            </p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {[t.edits ? tr("propone modifiche ai file") : tr("non modifica file"), t.commands ? tr("lancia comandi (sandbox)") : "", t.web ? tr("cerca sul web") : ""]
                .filter(Boolean)
                .join(" · ")}
              {t.skills.length ? (" " + tr("· skill: {0}", t.skills.join(", "))) : ""}
            </p>
            {t.capabilities ? (
              <p className="mt-1 flex flex-wrap gap-1">
                {Object.entries(t.capabilities.reasons).map(([capability, reason]) => (
                  <span
                    key={capability}
                    title={reason}
                    className={cn(
                      "rounded-full px-1.5 py-0.5 font-mono text-[11.5px]",
                      t.capabilities!.granted.includes(capability)
                        ? "bg-emerald-400/15 text-emerald-300"
                        : "bg-muted text-muted-foreground/70 line-through",
                    )}
                  >
                    {capability}
                  </span>
                ))}
              </p>
            ) : null}
            {t.tools.length ? <p className="mt-0.5 font-mono text-xs text-muted-foreground">{t.tools.join(" ")}</p> : null}
          </li>
        ))}
      </ol>
      {revising && onRevise ? (
        <div className="flex flex-col gap-2">
          <Textarea
            aria-label={tr("Cosa cambiare nel piano")}
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
            placeholder={tr("es. Niente analisi: Max implementa subito in action.php, poi Vera rivede")}
            className="min-h-20 text-sm"
            autoFocus
          />
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={feedback.trim().length < 3 || busy !== null}
              onClick={() => void act("revise", () => onRevise(feedback.trim()))}
            >
              {busy === "revise" ? <LoaderCircle className="animate-spin" /> : <RotateCcw />}{" "}{tr("Rifai il piano")}</Button>
            <Button size="sm" variant="ghost" onClick={() => setRevising(false)}>{tr("Annulla")}</Button>
          </div>
        </div>
      ) : null}
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
      <div className="flex flex-wrap gap-2">
        {onExecute ? (
          <Button size="sm" disabled={busy !== null} onClick={() => void act("execute", onExecute)}>
            {busy === "execute" ? <LoaderCircle className="animate-spin" /> : <Play />}{" "}{tr("Approva e avvia")}</Button>
        ) : null}
        {onRevise && !revising ? (
          <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => setRevising(true)}>
            <MessageSquareText />{" "}{tr("Rivedi")}</Button>
        ) : null}
        {onDiscard ? (
          <Button size="sm" variant="ghost" className="text-muted-foreground" disabled={busy !== null} onClick={() => void act("discard", onDiscard)}>
            <Trash2 />{" "}{tr("Scarta")}</Button>
        ) : null}
      </div>
    </div>
  );
}

export function RunView({
  run,
  teamId,
  onFixTests,
  colorOf,
  onDecide,
  onConsent,
  onRevertAll,
  onExecute,
  onRevisePlan,
  onEditPlanTask,
  onRemovePlanTask,
  onDiscardPlan,
  onApplyAdvice,
  onEditAgent,
  onBudget,
}: {
  run: LiveRun;
  teamId?: string;
  /** Test falliti: un nuovo lavoro corregge partendo da queste modifiche. */
  onFixTests?: () => Promise<void>;
  colorOf: (sectionName: string) => SectionColor;
  onDecide: (id: string, action: ProposalAction) => Promise<void>;
  onConsent?: (allow: boolean) => Promise<void>;
  /** Annulla tutte le modifiche applicate di questo lavoro (dall'ultima alla prima). */
  onRevertAll?: (ids: string[]) => Promise<void>;
  /** Piano da approvare: lo avvia così com'è. */
  onExecute?: () => Promise<void>;
  onRevisePlan?: (feedback: string) => Promise<void>;
  onEditPlanTask?: (taskId: string, instruction: string) => Promise<void>;
  onRemovePlanTask?: (taskId: string) => Promise<void>;
  onDiscardPlan?: () => Promise<void>;
  /** Applica un consiglio sui modelli del lavoro. */
  onApplyAdvice?: (adviceId: string) => Promise<void>;
  /** Apre l'agente per cambiarne a mano le impostazioni. */
  onEditAgent?: (agentId: string) => void;
  /** Risposta a «budget esaurito: continuo?». */
  onBudget?: (key: string, allow: boolean) => Promise<void>;
}) {
  const [monitor, setMonitor] = useState(false);
  const [flow, setFlow] = useState(true);
  const [reverting, setReverting] = useState(false);
  const [revertError, setRevertError] = useState<string | null>(null);
  const applied = Object.values(run.proposals).filter((p) => p.status === "applied" && p.revertible);
  const pending = Object.values(run.proposals).filter((p) => p.status === "pending").length;
  const pendingAgents = run.tasks
    .filter((t) => t.items.some((i) => i.kind === "tool" && i.proposalId && run.proposals[i.proposalId]?.status === "pending"))
    .map((t) => t.agent_name)
    .filter((name, i, all) => all.indexOf(name) === i);
  const finished = run.status === "done" || run.status === "stopped" || run.status === "error";
  return (
    <div className="flex flex-col gap-4">
      <UserMessage item={{ kind: "user", id: `request-${run.id}`, content: run.request, attachments: run.attachments }} />

      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <AppLogo size={26} className="shrink-0" />
        <div className="min-w-0 flex-[1_1_16rem] text-sm">
          {run.status === "planning" ? (
            <p className="text-muted-foreground">
              <LoaderCircle className="mr-1.5 inline size-3.5 animate-spin" />{tr("Il coordinatore sta dividendo il lavoro…")}</p>
          ) : (
            <PlanNotes notes={run.notes} />
          )}
          {run.usage ? <UsageBars usage={run.usage} /> : null}
          {run.budget ? (
            <p className="mt-1 text-xs text-destructive">{run.budget}{tr(": i compiti non ancora partiti sono stati chiusi.")}</p>
          ) : null}
          {pending ? (
            <p className="mt-1 text-xs text-amber-300">
              {pending === 1 ? tr("1 modifica ai file da approvare") : tr("{0} modifiche ai file da approvare", pending)}{" "}{tr("(di")}{" "}
              {pendingAgents.join(", ")}{tr("): le trovi in «Modifiche», dopo l'esito finale, una per una o tutte insieme. Nulla cambia nei file finché non le applichi.")}</p>
          ) : finished && run.tasks.length && Object.keys(run.proposals).length === 0 ? (
            <p className="mt-1 text-xs text-muted-foreground">{tr("Nessuna modifica ai file proposta in questo lavoro: se un agente racconta di aver cambiato dei file, non è avvenuto.")}</p>
          ) : null}
          {run.conflicts?.length ? (
            <p className="mt-1 text-xs text-amber-300">{tr("Più agenti hanno proposto modifiche agli stessi file:")}{" "}
              {run.conflicts.map((c) => `${c.path} (${c.agents.join(", ")})`).join("; ")}{tr(". Applicale nell'ordine e controllale insieme.")}</p>
          ) : null}
          {run.resumed ? (
            <p className="mt-1 text-xs text-muted-foreground">
              <RotateCcw className="mr-1 inline size-3" />{tr("Ripreso dopo un riavvio: i compiti finiti restano, quelli interrotti ripartono")}{run.resumed.discarded
                ? (" " + tr("({0} proposte non approvate del tentativo interrotto scartate)", run.resumed.discarded))
                : ""}
              .
            </p>
          ) : null}
          {run.replan ? (
            <p className="mt-1 text-xs text-muted-foreground">
              <RotateCcw className="mr-1 inline size-3" />{tr("Ripianificato dopo un errore:")}{" "}{run.replan.notes || tr("nessun compito in più")}
              {run.replan.count ? (" " + tr("(+{0} compiti)", run.replan.count)) : ""}
            </p>
          ) : null}
        </div>
        <div className="flex basis-full flex-wrap items-center gap-2 pl-9">
        {applied.length && onRevertAll ? (
          <Button
            size="sm"
            variant="ghost"
            disabled={reverting}
            title={tr("Rimette i file com'erano prima di questo lavoro (solo se non sono cambiati dopo)")}
            onClick={async () => {
              setReverting(true);
              setRevertError(null);
              try {
                await onRevertAll(applied.map((p) => p.id));
              } catch (e) {
                setRevertError(e instanceof Error ? e.message : String(e));
              } finally {
                setReverting(false);
              }
            }}
          >
            {reverting ? <LoaderCircle className="animate-spin" /> : <Undo2 />}{tr("Annulla le modifiche applicate (")}{applied.length})
          </Button>
        ) : null}
        {run.id ? (
          <Button
            size="sm"
            variant="ghost"
            nativeButton={false}
            render={<Link href={`/trace?r=${run.id.replaceAll("-", "").slice(0, 16)}`} />}
            title={tr("Traccia del lavoro: ogni passo di ogni agente, strumenti, token e tempi")}
          >
            <Waypoints />{" "}{tr("Traccia")}</Button>
        ) : null}
        <Button
          size="sm"
          variant={flow ? "secondary" : "ghost"}
          onClick={() => setFlow((v) => !v)}
          title={tr("Flusso del lavoro: corsie per agente, dipendenze e striscia dei passi di ogni compito")}
        >
          <Waypoints />{" "}{tr("Flusso")}</Button>
        <Button
          size="sm"
          variant={monitor ? "secondary" : "ghost"}
          onClick={() => setMonitor((v) => !v)}
          title={tr("Agent Monitor: ogni passo di ogni agente, con modello, token, tempo e strumenti")}
        >
          <Activity /> Monitor
        </Button>
        <TokenRing usage={runUsage(run.tasks)} title={tr("Token di questo lavoro")} />
        <ReloadNote reloads={runReloads(run.tasks)} />
        </div>
      </div>

      {flow && run.tasks.length ? (
        <FlowView
          run={run}
          colorOf={colorOf}
          onOpenTask={(taskId) => {
            const card = document.getElementById(`task-${taskId}`);
            card?.scrollIntoView({ behavior: "smooth", block: "start" });
          }}
        />
      ) : null}

      {monitor && run.tasks.length ? <AgentMonitor run={run} /> : null}

      {run.consent ? <ConsentCard consent={run.consent} onAnswer={run.status === "consent" ? onConsent : undefined} /> : null}

      {Object.values(run.budgetRequests ?? {}).map((request) => (
        <BudgetCard key={request.key} request={request} onAnswer={onBudget} />
      ))}

      {revertError ? <p className="text-sm text-destructive">{revertError}</p> : null}
      {run.simulation && run.status === "planned" ? (
        <SimulationView
          simulation={run.simulation}
          tasks={run.tasks}
          notes={run.notes}
          onExecute={onExecute}
          onRevise={onRevisePlan}
          onEditTask={onEditPlanTask}
          onRemoveTask={onRemovePlanTask}
          onDiscard={onDiscardPlan}
        />
      ) : null}
      {run.tasks.length && !(run.simulation && run.status === "planned") ? (
        <ol className="flex flex-col gap-2">
          {run.tasks.map((task) => {
            const running = run.tasks.filter((t) => t.status === "running");
            return (
              <TaskCard
                key={task.id}
                task={task}
                color={colorOf(task.section_name)}
                proposals={run.proposals}
                waitsFor={(task.depends_on ?? []).map((i) => run.tasks[i]?.agent_name).filter(Boolean)}
                parallel={task.status === "running" && Boolean(task.remote) && running.length > 1}
                onDecide={onDecide}
              />
            );
          })}
        </ol>
      ) : null}

      {run.summary || run.status === "summary" ? (
        <div className="rounded-2xl border border-primary/30 bg-primary/[0.04] p-4">
          <p className="mb-2 flex items-center gap-2 text-xs font-semibold text-primary">
            <AppLogo size={18} />{" "}{tr("Sintesi del coordinatore")}{run.status === "summary" ? <LoaderCircle className="size-3 animate-spin" /> : null}
          </p>
          <div className="md text-[0.95rem] leading-relaxed">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{run.summary || "…"}</ReactMarkdown>
          </div>
        </div>
      ) : null}

      {teamId && run.id && run.status === "done" && Object.keys(run.proposals).length ? (
        <RunTests key={run.id} teamId={teamId} runId={run.id} onFix={onFixTests} />
      ) : null}

      {Object.keys(run.proposals).length ? <ChangesPanel run={run} onDecide={onDecide} /> : null}

      {run.advice?.items.length ? <AdviceCard advice={run.advice} onApply={onApplyAdvice} onEditAgent={onEditAgent} /> : null}

      {run.error ? (
        <p className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">{run.error}</p>
      ) : null}
      {run.status === "stopped" ? <p className="text-sm text-muted-foreground">{tr("Interrotto.")}</p> : null}
    </div>
  );
}

/** Tutte le modifiche proposte nel lavoro, con il diff: una per una o tutte insieme, nell'ordine
 *  in cui sono state proposte (una modifica può partire dal risultato della precedente). */
function ChangesPanel({ run, onDecide }: { run: LiveRun; onDecide: (id: string, action: ProposalAction) => Promise<void> }) {
  const proposals = Object.values(run.proposals).sort((a, b) => a.created_at.localeCompare(b.created_at));
  const pending = proposals.filter((p) => p.status === "pending");
  const [open, setOpen] = useState(pending.length > 0);
  const [busy, setBusy] = useState<ProposalAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const agentOf = new Map<string, string>();
  for (const t of run.tasks) for (const i of t.items) if (i.kind === "tool" && i.proposalId) agentOf.set(i.proposalId, t.agent_name);

  // Per ogni modifica in attesa, quante prima di lei toccano lo stesso file.
  const earlier = new Map<string, number>();
  const perFile = new Map<string, number>();
  for (const p of pending) {
    const n = perFile.get(p.path) ?? 0;
    earlier.set(p.id, n);
    perFile.set(p.path, n + 1);
  }

  async function all(action: "apply" | "reject") {
    setBusy(action);
    setError(null);
    for (const p of pending) {
      try {
        await onDecide(p.id, action);
      } catch (e) {
        // Ci si ferma alla prima che non riesce: le successive potrebbero dipendere da lei.
        setError(`${p.path}: ${e instanceof Error ? e.message : String(e)}`);
        break;
      }
    }
    setBusy(null);
  }

  return (
    <section className="rounded-xl border border-border/60 bg-card/60">
      <div className="flex flex-wrap items-center gap-2 p-3">
        <button className="flex min-w-0 flex-1 items-center gap-2 text-left text-sm" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          <ChevronRight className={cn("size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
          <span className="font-medium">{tr("Modifiche")}</span>
          <span className="text-xs text-muted-foreground">
            {proposals.length}{" "}{tr("proposte")}{pending.length ? (" " + tr("· {0} da approvare", pending.length)) : (" " + tr("· nessuna in attesa"))}
          </span>
        </button>
        {pending.length ? (
          <>
            <Button size="sm" disabled={busy !== null} onClick={() => void all("apply")}>
              {busy === "apply" ? <LoaderCircle className="animate-spin" /> : <Check />}{tr("Applica tutte (")}{pending.length})
            </Button>
            <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void all("reject")}>
              {busy === "reject" ? <LoaderCircle className="animate-spin" /> : <X />}{tr("Rifiuta tutte")}</Button>
          </>
        ) : null}
      </div>
      {error ? <p className="px-3 pb-2 text-xs text-destructive">{tr("Fermato su")}{" "}{error}</p> : null}
      {open ? (
        <ol className="flex flex-col gap-3 border-t border-border/60 p-3">
          {proposals.map((p) => (
            <li key={p.id} className="flex flex-col gap-1">
              {agentOf.get(p.id) ? <span className="text-xs text-muted-foreground">{tr("da")}{" "}{agentOf.get(p.id)}</span> : null}
              {earlier.get(p.id) ? (
                <span className="text-xs text-muted-foreground">{tr("Parte dalle modifiche precedenti allo stesso file: «Applica» esegue anche quelle, in ordine.")}</span>
              ) : null}
              <ProposalCard proposal={p} onDecide={onDecide} />
            </li>
          ))}
        </ol>
      ) : null}
    </section>
  );
}

const ADVICE_MANUAL: Record<AdviceItem["kind"], string> = {
  agent_start: tr("Agente → «Auto: parti da»"),
  ladder_remove: tr("Impostazioni → Modalità Auto → scala"),
  ladder_add: tr("Impostazioni → Modalità Auto → scala"),
  review_model: tr("Impostazioni del tavolo → modello della revisione"),
  cloud_budget: tr("Impostazioni → Modalità Auto → budget cloud del giorno"),
};

/** Consiglio sui modelli dopo un lavoro scadente: perché (i fatti), cosa cambiare, prima → dopo.
 *  Si applica con un comando o a mano; nulla cambia da solo. */
function AdviceCard({
  advice,
  onApply,
  onEditAgent,
}: {
  advice: RunAdvice;
  onApply?: (adviceId: string) => Promise<void>;
  onEditAgent?: (agentId: string) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const open = advice.items.filter((i) => !i.applied);

  async function apply(ids: string[]) {
    if (!onApply) return;
    setError(null);
    for (const id of ids) {
      setBusy(id);
      try {
        await onApply(id);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
        break;
      }
    }
    setBusy(null);
  }

  return (
    <section className="flex flex-col gap-3 rounded-2xl border border-amber-400/30 bg-amber-400/[0.04] p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <p className="flex flex-1 items-center gap-2 text-xs font-semibold text-amber-300">
          <Lightbulb className="size-3.5" />{" "}{tr("Consiglio sui modelli")}</p>
        {open.length > 1 && onApply ? (
          <Button size="sm" disabled={busy !== null} onClick={() => void apply(open.map((i) => i.id))}>
            {busy ? <LoaderCircle className="animate-spin" /> : <Check />}{" "}{tr("Applica tutti (")}{open.length})
          </Button>
        ) : null}
      </div>
      <div>
        <p className="text-xs text-muted-foreground">{tr("Perché: questo lavoro è andato male.")}</p>
        <ul className="mt-1 list-disc pl-5 text-xs text-muted-foreground">
          {advice.signs.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ul>
      </div>
      <ol className="flex flex-col gap-2">
        {advice.items.map((item) => (
          <li key={item.id} className={cn("rounded-xl border border-border/60 bg-card/60 p-3", item.applied && "opacity-70")}>
            <div className="flex flex-wrap items-start gap-2">
              <p className="min-w-0 flex-1 font-medium">{item.title}</p>
              {item.applied ? (
                <span className="flex items-center gap-1 text-xs text-emerald-400">
                  <Check className="size-3.5" />{" "}{tr("Applicato")}</span>
              ) : (
                <>
                  {item.kind === "agent_start" && onEditAgent ? (
                    <Button size="sm" variant="ghost" onClick={() => onEditAgent(String(item.change.agent_id))} title={tr("Cambia a mano le impostazioni dell'agente")}>
                      <Settings2 />{" "}{tr("A mano")}</Button>
                  ) : null}
                  {onApply ? (
                    <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => void apply([item.id])}>
                      {busy === item.id ? <LoaderCircle className="animate-spin" /> : <Check />}{" "}{tr("Applica")}</Button>
                  ) : null}
                </>
              )}
            </div>
            <ul className="mt-1 list-disc pl-5 text-xs text-muted-foreground">
              {item.reasons.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
            <p className="mt-2 text-xs">
              <span className="text-muted-foreground">{tr("Prima:")}</span> <span className="font-mono">{item.before}</span>
              <br />
              <span className="text-muted-foreground">{tr("Dopo:")}</span> <span className="font-mono">{item.after}</span>
            </p>
            {!item.applied ? <p className="mt-1 text-xs text-muted-foreground">{tr("A mano:")}{" "}{ADVICE_MANUAL[item.kind]}</p> : null}
          </li>
        ))}
      </ol>
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
    </section>
  );
}

/** Budget esaurito: «continuo?». Senza risposta il lavoro si ferma come prima, allo scadere. */
function BudgetCard({
  request,
  onAnswer,
}: {
  request: BudgetRequest & { allow?: boolean };
  onAnswer?: (key: string, allow: boolean) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const what =
    request.level === "Run" ? tr("il lavoro") : request.level === "Task" ? tr("il compito di {0}", request.agent) : tr("il giro di {0}", request.agent);
  const limit = typeof request.new_limit === "number" ? request.new_limit.toLocaleString(LOCALE) : request.new_limit;
  async function answer(allow: boolean) {
    if (!onAnswer) return;
    setBusy(true);
    setError(null);
    try {
      await onAnswer(request.key, allow);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="flex flex-col gap-2 rounded-xl border border-amber-400/40 bg-amber-400/[0.05] p-3 text-sm">
      <p className="font-medium text-amber-300">{request.reason}</p>
      {request.allow === undefined ? (
        <>
          <p className="text-xs text-muted-foreground">{tr("Vuoi che")}{" "}{what}{" "}{tr("continui? Il limite diventa")}{" "}{limit}{tr(". Senza risposta entro")}{" "}{Math.round(request.timeout_s / 60)}{" "}{tr("minuti si ferma qui.")}</p>
          <div className="flex gap-2">
            <Button size="sm" disabled={busy || !onAnswer} onClick={() => void answer(true)}>
              {busy ? <LoaderCircle className="animate-spin" /> : <Play />}{" "}{tr("Continua")}</Button>
            <Button size="sm" variant="ghost" disabled={busy || !onAnswer} onClick={() => void answer(false)}>
              <X />{" "}{tr("Fermati qui")}</Button>
          </div>
        </>
      ) : (
        <p className="text-xs text-muted-foreground">
          {request.allow ? tr("Continuato: nuovo limite {0}.", limit) : tr("Fermato al budget.")}
        </p>
      )}
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
    </section>
  );
}
