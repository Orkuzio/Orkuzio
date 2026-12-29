"use client";

import { AlertTriangle, LoaderCircle, RotateCcw } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";

import type { Proposal, SectionColor } from "@/lib/api";
import { isNudge, type Item } from "@/lib/transcript";
import { cn } from "@/lib/utils";

import { activityText, warningsOf } from "./compact-log";
import { COLORS } from "./work-table";
import type { LiveRun, LiveTask } from "./run-view";
import { tr } from "@/i18n";

/** Ultimi passi mostrati nella striscia di un compito (gli altri contati in «+N»). */
const MAX_CHIPS = 36;

type Chip = { tone: string; title: string };

const TONES = {
  read: "bg-sky-400/80",
  search: "bg-slate-400/70",
  edit: "bg-emerald-400",
  command: "bg-violet-400/80",
  error: "bg-red-500",
  text: "bg-muted-foreground/50",
  climb: "bg-sky-200",
  nudge: "bg-amber-400",
  other: "bg-slate-500/60",
} as const;

const READ = new Set(["read_file", "project_summary", "git_show", "fetch_url"]);
const SEARCH = new Set(["search", "semantic_search", "list_dir", "search_history", "git_log", "web_search", "recall"]);
const EDIT = new Set(["propose_edit", "create_file", "propose_patch", "withdraw_edit"]);

/** I passi di un compito come segni colorati: una fila di segni uguali è un loop. */
export function chipsOf(items: Item[]): Chip[] {
  const chips: Chip[] = [];
  for (const item of items) {
    if (item.kind === "tool") {
      const tone =
        item.status === "error"
          ? TONES.error
          : EDIT.has(item.name)
            ? TONES.edit
            : READ.has(item.name)
              ? TONES.read
              : SEARCH.has(item.name)
                ? TONES.search
                : item.name === "run_command"
                  ? TONES.command
                  : TONES.other;
      chips.push({ tone, title: `${item.name}${item.status === "error" ? (" " + tr("(errore)")) : ""}` });
    } else if (item.kind === "text" && (item.content.trim() || item.error)) {
      chips.push({ tone: item.error ? TONES.error : TONES.text, title: item.error ? tr("errore") : tr("risposta") });
    } else if (item.kind === "notice") {
      const nudge = isNudge(item.text);
      chips.push({ tone: nudge ? TONES.nudge : TONES.climb, title: item.text });
    }
  }
  return chips;
}

/** Livello di ogni compito: 0 se non dipende da nessuno, altrimenti uno più del più profondo. */
export function depthsOf(tasks: { depends_on: number[] | null }[]): number[] {
  const depth: number[] = [];
  tasks.forEach((task, i) => {
    const deps = (task.depends_on ?? []).filter((d) => d < i);
    depth[i] = deps.length ? Math.max(...deps.map((d) => depth[d] ?? 0)) + 1 : 0;
  });
  return depth;
}

const STATUS_RING: Record<string, string> = {
  pending: "border-border/60 opacity-70",
  running: "border-agent shadow-[0_0_0_1px] shadow-agent/40",
  done: "border-emerald-500/50",
  error: "border-red-500/70",
};

function minutes(ms: number): string {
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}`;
}

/** Vista del flusso: una corsia per agente, i compiti per livello di dipendenza con le frecce,
 *  e per ognuno la striscia dei passi. Si vede subito dove gira a vuoto o cosa è fallito. */
export function FlowView({
  run,
  colorOf,
  onOpenTask,
}: {
  run: LiveRun;
  colorOf: (sectionName: string) => SectionColor;
  onOpenTask?: (taskId: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<number, HTMLElement>());
  const [lines, setLines] = useState<{ from: number; to: number; d: string }[]>([]);
  const [now, setNow] = useState(() => Date.now());
  const [width, setWidth] = useState<number | null>(null);
  const tasks = run.tasks;
  const depths = depthsOf(tasks);
  const lanes = [...new Set(tasks.map((t) => t.agent_name))];
  const columns = Math.max(0, ...depths) + 1;
  const running = tasks.some((t) => t.status === "running");

  // Frecce: misurate dopo il disegno, rifatte quando cambiano i compiti o le dimensioni.
  const shape = tasks.map((t) => `${t.id}:${t.status}:${t.items.length}`).join("|");
  useLayoutEffect(() => {
    const container = box.current;
    if (!container) return;
    const measure = () => {
      const base = container.getBoundingClientRect();
      const next: { from: number; to: number; d: string }[] = [];
      tasks.forEach((task, i) => {
        const target = nodes.current.get(i);
        if (!target) return;
        for (const d of task.depends_on ?? []) {
          const source = nodes.current.get(d);
          if (!source) continue;
          const a = source.getBoundingClientRect();
          const b = target.getBoundingClientRect();
          const x1 = a.right - base.left + container.scrollLeft;
          const y1 = a.top + a.height / 2 - base.top;
          const x2 = b.left - base.left + container.scrollLeft;
          const y2 = b.top + b.height / 2 - base.top;
          const bend = Math.max(24, (x2 - x1) / 2);
          next.push({ from: d, to: i, d: `M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}` });
        }
      });
      setLines(next);
      setWidth(container.scrollWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(container);
    return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shape]);

  // Mentre lavora, il tempo nei compiti in corso avanza ogni secondo.
  useLayoutEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);

  if (!tasks.length) return null;
  return (
    <div ref={box} className="thin-scroll relative overflow-x-auto rounded-xl border border-border/60 bg-card/40 p-3">
      <svg className="pointer-events-none absolute inset-0 h-full" style={{ width: width ?? "100%" }} aria-hidden>
        {lines.map((line) => (
          <path
            key={`${line.from}-${line.to}`}
            d={line.d}
            fill="none"
            strokeWidth={1.5}
            className={cn(tasks[line.from]?.status === "error" ? "stroke-red-500/60" : "stroke-muted-foreground/40")}
          />
        ))}
      </svg>
      <div
        className="relative grid items-start gap-x-8 gap-y-3"
        style={{ gridTemplateColumns: `6rem repeat(${columns}, minmax(12rem, 14rem))` }}
        aria-label={tr("Flusso del lavoro")}
      >
        {lanes.map((agent) => {
          const laneTasks = tasks.map((t, i) => ({ t, i })).filter(({ t }) => t.agent_name === agent);
          const color = colorOf(laneTasks[0].t.section_name);
          return (
            <div key={agent} className="contents">
              <div className="flex items-center gap-1.5 self-center text-xs font-medium">
                <span className={cn("size-2 rounded-full", COLORS[color].dot)} />
                {agent}
              </div>
              {Array.from({ length: columns }, (_, col) => (
                <div key={col} className="flex flex-col gap-2">
                  {laneTasks
                    .filter(({ i }) => depths[i] === col)
                    .map(({ t, i }) => (
                      <FlowNode
                        key={t.id}
                        task={t}
                        index={i}
                        now={now}
                        proposals={run.proposals}
                        refFor={(el) => (el ? nodes.current.set(i, el) : nodes.current.delete(i))}
                        onOpen={onOpenTask}
                      />
                    ))}
                </div>
              ))}
            </div>
          );
        })}
      </div>
      <p className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[0.74rem] text-muted-foreground">
        {(
          [
            ["read", tr("lettura")],
            ["search", tr("ricerca")],
            ["edit", tr("modifica")],
            ["command", tr("comando")],
            ["error", tr("errore")],
            ["text", tr("risposta")],
            ["climb", tr("sale di modello")],
            ["nudge", tr("richiamo")],
          ] as const
        ).map(([tone, label]) => (
          <span key={tone} className="flex items-center gap-1">
            <span className={cn("inline-block h-2.5 w-1.5 rounded-sm", TONES[tone])} /> {label}
          </span>
        ))}
      </p>
    </div>
  );
}

function FlowNode({
  task,
  index,
  now,
  proposals,
  refFor,
  onOpen,
}: {
  task: LiveTask;
  index: number;
  now: number;
  proposals: Record<string, Proposal>;
  refFor: (el: HTMLElement | null) => void;
  onOpen?: (taskId: string) => void;
}) {
  const chips = chipsOf(task.items);
  const shown = chips.slice(-MAX_CHIPS);
  const proposed = task.items.filter((i) => i.kind === "tool" && i.proposalId && proposals[i.proposalId]).length;
  const warnings = warningsOf(task, proposed);
  const ms = (task.steps ?? []).reduce((a, s) => a + (s.duration_ms ?? 0), 0);
  const tokens = (task.steps ?? []).reduce((a, s) => a + (s.tokens_in ?? 0) + (s.tokens_out ?? 0), 0);
  const live = task.status === "running" && task.activity ? activityText(task.activity, now) : null;
  const model = (task.model ?? task.activity?.model ?? "").replace(/^@[^/]+\//, "");
  return (
    <button
      ref={refFor}
      type="button"
      onClick={() => onOpen?.(task.id)}
      title={task.instruction}
      aria-label={tr("Compito {0} di {1}", index + 1, task.agent_name)}
      className={cn(
        "flex w-full flex-col gap-1.5 rounded-lg border bg-background/80 p-2 text-left text-[0.76rem] hover:bg-muted/40",
        STATUS_RING[task.status] ?? "border-border/60",
      )}
    >
      <span className="flex items-center gap-1.5">
        <span className="text-muted-foreground">#{index + 1}</span>
        {task.round ? (
          <span className="flex items-center gap-0.5 rounded-full bg-sky-400/15 px-1 text-sky-300">
            <RotateCcw className="size-2.5" /> {task.round + 1}
          </span>
        ) : null}
        {task.status === "running" ? <LoaderCircle className="size-3 animate-spin text-agent" /> : null}
        <span className="truncate text-foreground">{task.instruction.split("\n")[0]}</span>
      </span>
      <span className="flex min-h-2.5 flex-wrap gap-px" aria-label={tr("{0} passi", chips.length)}>
        {chips.length > MAX_CHIPS ? <span className="mr-1 text-muted-foreground">+{chips.length - MAX_CHIPS}</span> : null}
        {shown.map((chip, k) => (
          <span key={k} title={chip.title} className={cn("inline-block h-2.5 w-1.5 rounded-sm", chip.tone)} />
        ))}
        {!chips.length ? <span className="text-muted-foreground">{task.status === "pending" ? tr("in attesa") : "—"}</span> : null}
      </span>
      <span className="flex flex-wrap items-center gap-x-1.5 text-muted-foreground">
        {model ? <span className="truncate">{model}</span> : null}
        {ms ? <span>· {minutes(ms)}</span> : null}
        {tokens ? <span>· {tokens >= 1000 ? `${Math.round(tokens / 1000)}k` : tokens} tok</span> : null}
        {proposed ? <span className="text-emerald-400">· {proposed}{" "}{tr("modif.")}</span> : null}
      </span>
      {live ? <span className={cn("truncate", live.stalled ? "text-amber-300" : "text-agent")}>{live.text}</span> : null}
      {warnings.length ? (
        <span className="flex items-center gap-1 text-amber-300" title={warnings.join("\n")}>
          <AlertTriangle className="size-3" /> {warnings[0]}
          {warnings.length > 1 ? ` (+${warnings.length - 1})` : ""}
        </span>
      ) : null}
    </button>
  );
}
