"use client";

import { AlertTriangle, Cpu, LoaderCircle, Pause, Play, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { adminApi, type JobInfo, type JobsSummary } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

export const KIND: Record<string, string> = {
  index_workspace: tr("Indice del progetto"),
  index_turn: tr("Memoria della conversazione"),
  extract_memory: tr("Estrazione dei ricordi"),
  backfill_turns: tr("Recupero delle conversazioni passate"),
  run_titles: tr("Titoli dei lavori al tavolo"),
  memory_hygiene: tr("Controllo della memoria"),
  routine_run: tr("Routine"),
  assistant_briefing: tr("Briefing dell'assistente"),
  auto_benchmark: tr("Benchmark dei modelli"),
};

function when(iso: string): string {
  const s = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
  if (s <= 0) return tr("pronto");
  return s < 90 ? tr("tra {0} s", s) : tr("tra {0} min", Math.round(s / 60));
}

/** Coda dei lavori in background e chi ha la GPU in questo momento. */
export function JobsPanel() {
  const [data, setData] = useState<JobsSummary | null>(null);
  const refresh = useCallback(async () => {
    try {
      setData(await adminApi.jobs());
    } catch {
      setData(null);
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
    const timer = setInterval(() => void refresh(), 3000);
    return () => clearInterval(timer);
  }, [refresh]);

  if (!data) return null;
  const { gpu, counts } = data;
  const owner = gpu.chat ? "Chat" : gpu.team ? tr("Tavolo di lavoro") : gpu.background ? tr("Lavori in background") : tr("Nessuno");
  const waiting = !gpu.background_allowed && (counts.queued ?? 0) > 0;

  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <h2 className="text-sm font-semibold text-muted-foreground">{tr("Coda dei lavori")}</h2>
        <div className="ml-auto flex gap-1">
          {counts.failed ? (
            <Button size="xs" variant="ghost" onClick={async () => (await adminApi.retryJobs(), refresh())}>
              <RotateCcw />{" "}{tr("Riprova i falliti")}</Button>
          ) : null}
          <Button size="xs" variant="ghost" onClick={async () => (await adminApi.pauseJobs(!data.paused), refresh())}>
            {data.paused ? <Play /> : <Pause />} {data.paused ? tr("Riprendi") : tr("Metti in pausa")}
          </Button>
        </div>
      </div>
      <div className="rounded-xl border border-border bg-card p-4 text-sm">
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
          <span className="flex items-center gap-2">
            <Cpu className="size-4 text-primary" />{tr("GPU a:")}{" "}<strong className="font-medium">{owner}</strong>
          </span>
          {(["queued", "running", "failed", "done"] as const).map((s) => (
            <span key={s} className={cn("text-muted-foreground", s === "failed" && counts.failed && "text-destructive")}>
              {{ queued: tr("In coda"), running: tr("In corso"), failed: tr("Falliti"), done: tr("Fatti (3 gg)") }[s]}:{" "}
              <span className="tabular-nums text-foreground">{counts[s] ?? 0}</span>
            </span>
          ))}
        </div>
        <p className="mt-2 text-xs text-muted-foreground">
          {data.paused
            ? tr("In pausa: nessun lavoro parte finché non riprendi.")
            : waiting
              ? tr("I lavori aspettano: la chat o il tavolo hanno la precedenza, ripartono dopo 20 s di quiete.")
              : tr("Prima la chat, poi il tavolo, poi questi lavori. Se la chat riparte, il lavoro in corso cede la GPU e torna in coda.")}
        </p>
        {data.jobs.length ? (
          <ul className="mt-3 flex flex-col divide-y divide-border/60">
            {data.jobs.map((job: JobInfo) => (
              <li key={job.id} className="flex items-center gap-3 py-1.5 text-xs">
                {job.status === "running" ? (
                  <LoaderCircle className="size-3.5 animate-spin text-agent" />
                ) : job.status === "failed" ? (
                  <AlertTriangle className="size-3.5 text-destructive" />
                ) : (
                  <span className="size-1.5 rounded-full bg-muted-foreground/60" />
                )}
                <span className="font-medium">{KIND[job.kind] ?? job.kind}</span>
                <span className="text-muted-foreground">
                  {job.status === "queued" ? when(job.run_after) : job.status === "running" ? tr("in corso") : tr("fallito")}
                  {job.attempts ? (" " + tr("· tentativo {0}/{1}", job.attempts, job.max_attempts)) : ""}
                </span>
                {job.last_error ? (
                  <span className="ml-auto max-w-[50%] truncate text-destructive/80" title={job.last_error}>
                    {job.last_error}
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </section>
  );
}
