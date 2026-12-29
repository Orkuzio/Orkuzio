"use client";

import { AlertTriangle, ArrowUpRight, Bell, Check, ChevronRight, LoaderCircle, MessageSquareText, Wrench, X } from "lucide-react";
import { useEffect, useState } from "react";

import { AssistantText } from "@/components/chat/message-view";
import { ICONS, ToolCard, describe } from "@/components/chat/tool-card";
import type { ProposalAction } from "@/lib/api";
import { isClimb, isNudge, type Item, type ToolItem } from "@/lib/transcript";
import { cn } from "@/lib/utils";

import type { LiveTask, TaskActivity } from "./run-view";
import { LOCALE, tr, trFormat, trServer } from "@/i18n";

const EDIT_TOOLS = new Set(["propose_edit", "create_file", "propose_patch", "withdraw_edit"]);
const SEARCH_TOOLS = new Set(["search", "semantic_search", "list_dir", "search_history"]);
/** Da qui in su, passi uguali di fila si raggruppano in una riga sola. */
const GROUP_FROM = 3;
/** Nessun avanzamento da così tanto: probabile blocco o generazione lunghissima. */
const STALL_MS = 3 * 60_000;
/** Un agente CLI (Claude Code, Copilot) legge e ragiona con i suoi strumenti e manda il testo
 *  alla fine: minuti senza niente di visibile sono normali (visto dal vivo: falso allarme). */
const CLI_STALL_MS = 15 * 60_000;
const CLI_AGENT = /^@?(claude-code|copilot)\b/;

type Row =
  | { kind: "tool"; item: ToolItem }
  | { kind: "group"; name: string; items: ToolItem[] }
  | { kind: "text"; item: Extract<Item, { kind: "text" }> }
  | { kind: "notice"; item: Extract<Item, { kind: "notice" }> };

/** I passi del compito come righe: gli strumenti uguali di fila diventano un gruppo. */
export function rowsOf(items: Item[]): Row[] {
  const rows: Row[] = [];
  for (const item of items) {
    if (item.kind === "tool") {
      const last = rows.at(-1);
      if (last?.kind === "group" && last.name === item.name) {
        last.items.push(item);
        continue;
      }
      const run = rows.slice(-(GROUP_FROM - 1));
      if (run.length === GROUP_FROM - 1 && run.every((r) => r.kind === "tool" && r.item.name === item.name)) {
        rows.splice(rows.length - run.length, run.length, {
          kind: "group",
          name: item.name,
          items: [...run.map((r) => (r as { item: ToolItem }).item), item],
        });
        continue;
      }
      rows.push({ kind: "tool", item });
    } else if (item.kind === "text" && (item.content.trim() || item.streaming || item.error)) {
      rows.push({ kind: "text", item });
    } else if (item.kind === "notice") {
      rows.push({ kind: "notice", item });
    }
  }
  return rows;
}

/** Segnali che qualcosa non torna, dai passi del compito (gli stessi che fanno salire Auto). */
export function warningsOf(task: LiveTask, proposals: number): string[] {
  const tools = task.items.filter((i): i is ToolItem => i.kind === "tool");
  const out: string[] = [];
  const editErrors = tools.filter((t) => EDIT_TOOLS.has(t.name) && t.status === "error").length;
  if (editErrors >= 2) out.push(tr("{0} modifiche non riuscite", editErrors));
  let streak = 0;
  let worst = 0;
  for (const t of tools) {
    streak = SEARCH_TOOLS.has(t.name) ? streak + 1 : 0;
    worst = Math.max(worst, streak);
  }
  if (worst >= 5) out.push(tr("{0} ricerche di fila senza leggere né modificare", worst));
  const seen = new Map<string, number>();
  for (const t of tools) {
    const key = t.name + JSON.stringify(t.args);
    seen.set(key, (seen.get(key) ?? 0) + 1);
  }
  const repeated = [...seen.values()].filter((n) => n >= 2).length;
  if (repeated) out.push(repeated === 1 ? tr("una chiamata ripetuta uguale") : tr("{0} chiamate ripetute uguali", repeated));
  const errors = tools.filter((t) => t.status === "error").length;
  if (errors >= 4) out.push(tr("{0} strumenti in errore", errors));
  const climbs = task.items.filter((i) => i.kind === "notice" && isClimb(i.text)).length;
  if (climbs) out.push(climbs === 1 ? tr("è dovuto salire di modello") : tr("è salito di modello {0} volte", climbs));
  if (task.items.some((i) => i.kind === "notice" && isNudge(i.text))) out.push(tr("richiamato: aveva solo raccontato le modifiche"));
  const edits = tools.filter((t) => EDIT_TOOLS.has(t.name));
  if (task.status === "done" && edits.length && proposals === 0)
    out.push(tr("ha provato a modificare ma nessuna modifica è andata a buon fine"));
  return out;
}

function elapsed(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}

function shortModel(model?: string): string {
  return model ? model.replace(/^@[^/]+\//, "") : "";
}

/** Cosa sta facendo adesso e da quanto: «sta scrivendo da 3 min» invece di una scheda ferma. */
export function activityText(activity: TaskActivity, now: number): { text: string; stalled: boolean } {
  const since = now - activity.since;
  const model = shortModel(activity.model);
  const on = model ? ` (${model})` : "";
  let text: string;
  switch (activity.kind) {
    case "tool":
      text = `${describe({ kind: "tool", id: "", name: activity.tool ?? "", args: activity.args ?? {}, status: "running" })}`;
      break;
    case "writing":
      text = tr("Scrive la risposta{0} · {1} caratteri", on, (activity.chars ?? 0).toLocaleString(LOCALE));
      break;
    case "thinking":
      text = tr("Ragiona{0}", on);
      break;
    default:
      // Il modello lavora ma non manda niente: sta pensando o scrivendo una chiamata a uno
      // strumento (Ollama la manda solo alla fine).
      text = tr("Il modello lavora{0}: pensa o scrive una modifica", on);
      // Stima dalla velocità dell'ultimo passo: Ollama manda la chiamata solo quando è finita.
      if (activity.speed) {
        const tokens = Math.round((activity.speed * since) / 1000);
        text += (" " + tr("· circa {0} token (stima a {1} token/s)", tokens.toLocaleString(LOCALE), activity.speed.toLocaleString(LOCALE)));
      }
  }
  const cli = CLI_AGENT.test(activity.model ?? "");
  if (cli && (activity.kind === "thinking" || activity.kind === "model")) {
    text = tr("{0} lavora con i suoi strumenti (legge e ragiona): il risultato arriva alla fine", model);
  }
  return { text: tr("{0} · da {1}", text, elapsed(since)), stalled: since >= (cli ? CLI_STALL_MS : STALL_MS) };
}

export function ActivityLine({ activity }: { activity: TaskActivity }) {
  const now = useNow(true);
  const { text, stalled } = activityText(activity, now);
  return (
    <p className={cn("flex items-center gap-1.5 text-xs", stalled ? "text-amber-300" : "text-agent")}>
      {stalled ? <AlertTriangle className="size-3.5" /> : <LoaderCircle className="size-3.5 animate-spin" />}
      {text}
      {stalled ? (" " + tr("· nessun avanzamento visibile da molti minuti")) : ""}
    </p>
  );
}

/** Registro sintetico dei passi: una riga per passo, gruppi per i passi ripetuti, dettagli a richiesta. */
export function CompactLog({ task, onDecide }: { task: LiveTask; onDecide: (id: string, action: ProposalAction) => Promise<void> }) {
  const rows = rowsOf(task.items);
  if (!rows.length) return null;
  return (
    <ol className="flex flex-col">
      {rows.map((row, i) => (
        <LogRow key={rowKey(row, i)} row={row} onDecide={onDecide} />
      ))}
    </ol>
  );
}

function rowKey(row: Row, i: number): string {
  return row.kind === "group" ? `g-${row.items[0].id}` : `${row.kind}-${row.item.id}-${i}`;
}

function StatusIcon({ status }: { status: ToolItem["status"] }) {
  if (status === "running") return <LoaderCircle className="size-3.5 animate-spin text-agent" />;
  if (status === "error") return <X className="size-3.5 text-destructive" />;
  return <Check className="size-3.5 text-emerald-400" />;
}

function errorLine(item: ToolItem): string {
  return (item.preview ?? "").replace(/^ERRORE:\s*/, "").split("\n")[0].slice(0, 160);
}

function LogRow({ row, onDecide }: { row: Row; onDecide: (id: string, action: ProposalAction) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  let icon: React.ReactNode;
  let label: React.ReactNode;
  let tone = "";
  let detail: React.ReactNode = null;
  if (row.kind === "tool") {
    const Icon = ICONS[row.item.name] ?? Wrench;
    icon = <Icon className="size-3.5 text-muted-foreground" />;
    label = (
      <>
        <span className="truncate">{describe(row.item)}</span>
        {row.item.status === "error" ? <span className="truncate text-destructive"> — {errorLine(row.item)}</span> : null}
      </>
    );
    tone = row.item.status === "error" ? "text-foreground" : "";
    detail = <ToolCard item={row.item} onDecide={onDecide} />;
  } else if (row.kind === "group") {
    const Icon = ICONS[row.name] ?? Wrench;
    const errors = row.items.filter((t) => t.status === "error").length;
    const empty = row.items.filter((t) => /Nessun risultato/i.test(t.preview ?? "")).length;
    icon = <Icon className="size-3.5 text-amber-300" />;
    label = (
      <span className="truncate text-amber-200">
        {row.items.length} × {describe(row.items[0]).split(/[“"]/)[0].trim().toLowerCase()}{" "}{tr("di fila")}{errors ? (" " + tr("· {0} in errore", errors)) : ""}
        {empty ? (" " + tr("· {0} senza risultati", empty)) : ""}
      </span>
    );
    detail = (
      <ul className="flex flex-col gap-1">
        {row.items.map((item) => (
          <li key={item.id} className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <StatusIcon status={item.status} />
            <span className="truncate">{describe(item)}</span>
            {item.status === "error" ? <span className="truncate text-destructive">— {errorLine(item)}</span> : null}
          </li>
        ))}
      </ul>
    );
  } else if (row.kind === "notice") {
    const nudge = isNudge(row.item.text);
    icon = nudge ? <Bell className="size-3.5 text-amber-300" /> : <ArrowUpRight className="size-3.5 text-sky-300" />;
    label = (
      <span className={cn("truncate", nudge ? "text-amber-200" : "text-sky-200")}>
        {trServer(row.item.text)}
        {row.item.detail ? <span className="text-muted-foreground"> — {row.item.detail.split("\n")[0].slice(0, 140)}</span> : null}
      </span>
    );
  } else {
    icon = <MessageSquareText className="size-3.5 text-muted-foreground" />;
    const first = trFormat(row.item.content).trim().split("\n").find((l) => l.trim()) ?? "";
    label = (
      <span className="truncate">
        {row.item.error ? <span className="text-destructive">{row.item.error}</span> : row.item.streaming ? tr("Scrive…") : tr("Risponde")}
        {first ? <span className="text-muted-foreground"> — {first.replace(/[#*`]/g, "").slice(0, 140)}</span> : null}
      </span>
    );
    detail = <AssistantText item={{ ...row.item, content: trFormat(row.item.content) }} />;
  }
  const status =
    row.kind === "tool" ? (
      <StatusIcon status={row.item.status} />
    ) : row.kind === "group" ? (
      <AlertTriangle className="size-3.5 text-amber-300" />
    ) : null;
  return (
    <li className="flex flex-col">
      <button
        type="button"
        className={cn("flex min-w-0 items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs hover:bg-muted/50", tone, !detail && "cursor-default")}
        onClick={() => detail && setOpen((v) => !v)}
        aria-expanded={detail ? open : undefined}
      >
        {detail ? <ChevronRight className={cn("size-3 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} /> : <span className="w-3" />}
        <span className="shrink-0">{icon}</span>
        <span className="flex min-w-0 flex-1">{label}</span>
        {status ? <span className="shrink-0">{status}</span> : null}
      </button>
      {open && detail ? <div className="ml-6 mb-1 mt-0.5">{detail}</div> : null}
    </li>
  );
}
