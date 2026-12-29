"use client";

import { LoaderCircle, Wrench } from "lucide-react";

import { AppLogo } from "@/components/brand/app-logo";
import { shortName } from "@/components/chat/image-controls";
import { formatUsd } from "@/lib/api";
import { formatTokens } from "@/lib/usage";
import { cn } from "@/lib/utils";

import type { LiveRun } from "./run-view";
import { tr } from "@/i18n";

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`;

/** Albero dell'esecuzione: coordinatore → compiti → passi (modello, token, tempo, strumenti). */
export function AgentMonitor({ run }: { run: LiveRun }) {
  const totals = run.tasks.reduce(
    (acc, t) => {
      for (const s of t.steps ?? []) {
        acc.in += s.tokens_in ?? 0;
        acc.out += s.tokens_out ?? 0;
        acc.ms += s.duration_ms ?? 0;
        acc.cost += s.cost_usd ?? 0;
        acc.steps += 1;
      }
      return acc;
    },
    { in: 0, out: 0, ms: 0, cost: 0, steps: 0 },
  );

  return (
    <div className="rounded-xl border border-border bg-card/40 p-3 font-mono text-xs">
      <p className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground">
        <span className="flex items-center gap-1.5 font-sans text-sm text-foreground">
          <AppLogo size={18} />{" "}{tr("Coordinatore")}</span>
        {run.coordinator ? <span>{shortName(run.coordinator)}</span> : null}
        <span>
          {run.tasks.length}{" "}{tr("compiti ·")}{" "}{totals.steps}{" "}{tr("passi ·")}{" "}{formatTokens(totals.in)} → {formatTokens(totals.out)}{" "}{tr("token")}{totals.ms ? (" " + tr("· {0} di modello", seconds(totals.ms))) : ""}
          {totals.cost ? ` · ${formatUsd(totals.cost)}` : ""}
        </span>
      </p>
      <ol className="flex flex-col gap-2 border-l border-border/70 pl-3">
        {run.tasks.map((task, i) => {
          const steps = task.steps ?? [];
          const tIn = steps.reduce((a, s) => a + (s.tokens_in ?? 0), 0);
          const tOut = steps.reduce((a, s) => a + (s.tokens_out ?? 0), 0);
          const ms = steps.reduce((a, s) => a + (s.duration_ms ?? 0), 0);
          const deps = (task.depends_on ?? []).map((d) => `#${d + 1}`).join(", ");
          return (
            <li key={task.id} className="flex flex-col gap-1">
              <p className="flex flex-wrap items-center gap-x-2 font-sans text-[0.8rem]">
                <span className="text-muted-foreground">#{i + 1}</span>
                <span className="font-medium">{task.agent_name}</span>
                <span className="text-muted-foreground">{task.section_name}</span>
                {deps ? <span className="text-muted-foreground">{tr("dopo")}{" "}{deps}</span> : null}
                <span
                  className={cn(
                    "ml-auto",
                    task.status === "done" && "text-emerald-400",
                    task.status === "error" && "text-destructive",
                    task.status === "running" && "text-agent",
                  )}
                >
                  {task.status === "running" ? <LoaderCircle className="mr-1 inline size-3 animate-spin" /> : null}
                  {task.status}
                </span>
              </p>
              {steps.length ? (
                <ol className="flex flex-col gap-0.5 border-l border-border/50 pl-3 text-muted-foreground">
                  {steps.map((s) => (
                    <li key={s.index} className="flex flex-wrap items-center gap-x-2">
                      <span>{tr("passo")}{" "}{s.index}</span>
                      <span className="text-foreground/80">
                        {shortName(s.model)}
                        {s.think ? (" " + tr("+ragionamento")) : ""}
                      </span>
                      <span>
                        {formatTokens(s.tokens_in ?? 0)} → {formatTokens(s.tokens_out ?? 0)}
                      </span>
                      {s.duration_ms ? <span>{seconds(s.duration_ms)}</span> : null}
                      {s.cost_usd ? <span className="text-primary">{formatUsd(s.cost_usd)}</span> : null}
                      {s.tools.length ? (
                        <span className="flex items-center gap-1 text-agent/90">
                          <Wrench className="size-3" /> {s.tools.join(", ")}
                        </span>
                      ) : (
                        <span>{tr("risposta")}</span>
                      )}
                    </li>
                  ))}
                  <li className="text-muted-foreground">{tr("totale")}{" "}{formatTokens(tIn)} → {formatTokens(tOut)}{" "}{tr("token")}{ms ? ` · ${seconds(ms)}` : ""}
                  </li>
                </ol>
              ) : task.status === "pending" ? (
                <p className="pl-3 text-muted-foreground">{tr("in attesa")}</p>
              ) : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
