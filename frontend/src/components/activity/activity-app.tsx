"use client";

import {
  Activity as ActivityIcon,
  CalendarClock,
  Check,
  ChevronRight,
  CircleHelp,
  Layers,
  LoaderCircle,
  MessageSquareText,
  RotateCcw,
  Undo2,
  Users,
  X,
} from "lucide-react";
import { Orco } from "@/components/brand/orco";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { AssistantPanel } from "@/components/activity/assistant-panel";
import { ProposalCard } from "@/components/chat/tool-card";
import { KIND } from "@/components/monitor/jobs-panel";
import { Button } from "@/components/ui/button";
import {
  type Activity,
  type ActivityProposal,
  type ActivityRun,
  activityApi,
  adminApi,
  api,
  type ProposalAction,
  type UncertainAction,
  type ProposalSource,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const REFRESH_MS = 5_000;

const PHASE: Record<string, string> = {
  planning: tr("il coordinatore pianifica"),
  consent: tr("aspetta la tua risposta sul cloud"),
  working: tr("agenti al lavoro"),
  summary: tr("sintesi finale"),
  queued: tr("routine interrotta, riprende con la coda"),
};

const RUN_STATUS: Record<ActivityRun["status"], [string, string]> = {
  running: [tr("In corso"), "bg-agent animate-pulse"],
  done: [tr("Fatto"), "bg-emerald-400"],
  error: [tr("Errore"), "bg-destructive"],
  stopped: [tr("Fermato"), "bg-muted-foreground"],
  planned: [tr("Piano simulato, da eseguire"), "bg-amber-400/60"],
};

/** Un elemento per ogni gruppo di lavori dello stesso tipo, stato ed errore. */
function grouped<T extends { kind: string; status: string; last_error?: string | null }>(jobs: T[]) {
  const groups = new Map<string, { job: T; count: number }>();
  for (const job of jobs) {
    const key = [job.status, job.kind, job.status === "failed" ? job.last_error : ""].join("|");
    const group = groups.get(key);
    if (group) group.count += 1;
    else groups.set(key, { job, count: 1 });
  }
  return [...groups.values()];
}

function ago(iso: string | null): string {
  if (!iso) return "—";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return tr("adesso");
  if (s < 3600) return tr("{0} min fa", Math.round(s / 60));
  if (s < 86_400) return tr("{0} h fa", Math.round(s / 3600));
  return new Date(iso).toLocaleDateString(LOCALE, { day: "numeric", month: "short" });
}

function upcoming(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const time = d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString()
    ? tr("oggi alle {0}", time)
    : tr("{0} alle {1}", d.toLocaleDateString(LOCALE, { weekday: "short", day: "numeric" }), time);
}

function sourceHref(source: ProposalSource | null): string | null {
  if (!source) return null;
  return source.kind === "chat" ? `/?c=${source.conversation_id}` : `/team?team=${source.team_id}&run=${source.run_id}`;
}

function Section({
  icon: Icon,
  title,
  count,
  children,
  action,
}: {
  icon: typeof Layers;
  title: string;
  count?: number;
  children: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
        <Icon className="size-4 text-primary" /> {title}
        {count ? <span className="rounded-full bg-primary/15 px-2 text-xs text-primary">{count}</span> : null}
        <span className="ml-auto">{action}</span>
      </h2>
      {children}
    </section>
  );
}

function UncertainRow({ action, onResolved }: { action: UncertainAction; onResolved: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [server, tool] = action.tool.split("__");
  async function resolve(happened: boolean) {
    setBusy(true);
    try {
      await activityApi.resolve(action.key, happened);
      await onResolved();
    } finally {
      setBusy(false);
    }
  }
  return (
    <li className="flex flex-col gap-1.5 rounded-xl border border-amber-500/30 bg-amber-500/5 px-4 py-3 text-sm">
      <p className="flex flex-wrap items-center gap-x-2">
        <span className="font-medium">
          {server} · {tool}
        </span>
        <span className="text-xs text-muted-foreground">{action.actor}</span>
        {action.updated_at ? (
          <span className="text-xs text-muted-foreground">{new Date(action.updated_at).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" })}</span>
        ) : null}
        {action.request_id ? (
          <Link href={`/trace?r=${action.request_id}`} className="text-xs text-muted-foreground hover:underline">{tr("traccia")}</Link>
        ) : null}
      </p>
      <p className="truncate font-mono text-xs text-muted-foreground">{JSON.stringify(action.args)}</p>
      {action.detail ? <p className="text-xs text-muted-foreground">{action.detail}</p> : null}
      <div className="flex gap-2 pt-1">
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void resolve(true)}>
          <Check />{" "}{tr("È avvenuta")}</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void resolve(false)}>
          <X />{" "}{tr("Non è avvenuta")}</Button>
      </div>
    </li>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="rounded-xl border border-dashed border-border/60 px-4 py-3 text-sm text-muted-foreground">{children}</p>;
}

function ProposalRow({
  proposal,
  onAction,
}: {
  proposal: ActivityProposal;
  onAction: (id: string, action: ProposalAction) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<ProposalAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const href = sourceHref(proposal.source);
  async function act(action: ProposalAction) {
    setBusy(action);
    setError(null);
    try {
      await onAction(proposal.id, action);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }
  return (
    <li className="rounded-xl border border-border/60 bg-card/60 text-sm">
      <div className="flex flex-wrap items-center gap-2 px-3 py-2">
        <button type="button" className="flex min-w-0 items-center gap-1.5" onClick={() => setOpen((o) => !o)} title={tr("Mostra o nascondi il diff")}>
          <ChevronRight className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} />
          <span className="truncate font-mono">{proposal.path}</span>
        </button>
        <span className="text-xs text-muted-foreground">
          {proposal.workspace_name}
          {proposal.source ? " · " : ""}
          {href && proposal.source ? (
            <Link href={href} className="hover:underline">
              {proposal.source.kind === "team" ? (tr("tavolo —") + " ") : "chat — "}
              {proposal.source.title}
            </Link>
          ) : null}
          {" · "}
          {ago(proposal.status === "applied" ? proposal.decided_at : proposal.created_at)}
        </span>
        <span className="ml-auto flex gap-1">
          {proposal.status === "pending" ? (
            <>
              <Button size="xs" variant="ghost" disabled={busy !== null} onClick={() => void act("reject")}>
                {busy === "reject" ? <LoaderCircle className="animate-spin" /> : <X />}{" "}{tr("Rifiuta")}</Button>
              <Button size="xs" disabled={busy !== null} onClick={() => void act("apply")}>
                {busy === "apply" ? <LoaderCircle className="animate-spin" /> : <Check />}{" "}{tr("Applica")}</Button>
            </>
          ) : proposal.revertible ? (
            <Button
              size="xs"
              variant="ghost"
              disabled={busy !== null}
              title={tr("Rimette il file com'era prima (solo se non è cambiato dopo)")}
              onClick={() => void act("revert")}
            >
              {busy === "revert" ? <LoaderCircle className="animate-spin" /> : <Undo2 />}{" "}{tr("Annulla")}</Button>
          ) : null}
        </span>
      </div>
      {error ? <p className="border-t border-destructive/40 bg-destructive/10 px-3 py-1.5 text-destructive">{error}</p> : null}
      {open ? (
        <div className="border-t border-border/60 p-2">
          <ProposalCard proposal={proposal} onDecide={(id, action) => onAction(id, action)} />
        </div>
      ) : null}
    </li>
  );
}

/** Attività: lavori in corso, cose da approvare, modifiche recenti, coda e routine in un punto. */
export function ActivityApp() {
  const [data, setData] = useState<Activity | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setData(await activityApi.get());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
    const timer = setInterval(() => void reload(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [reload]);

  async function onAction(id: string, action: ProposalAction) {
    await api.decideProposal(id, action);
    await reload();
  }

  const running = data?.team_runs.filter((r) => r.status === "running") ?? [];
  const recent = data?.team_runs.filter((r) => r.status !== "running") ?? [];
  const failedJobs = data?.jobs?.jobs.filter((j) => j.status === "failed") ?? [];
  const activeJobs = data?.jobs?.jobs.filter((j) => j.status !== "failed") ?? [];

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-4xl flex-col gap-7 px-6 py-8">
        <header className="flex flex-wrap items-center gap-3">
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <ActivityIcon className="size-5 text-primary" />{" "}{tr("Attività")}</h1>
          {data ? (
            <p className="ml-auto text-sm text-muted-foreground">
              {data.counts.running}{" "}{tr("in corso ·")}{" "}{data.counts.to_approve}{" "}{tr("da approvare")}{data.counts.failed_jobs ? (" " + tr("· {0} lavori falliti", data.counts.failed_jobs)) : ""}
            </p>
          ) : null}
        </header>
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        {!data ? (
          <LoaderCircle className="size-5 animate-spin text-muted-foreground" />
        ) : (
          <>
            <AssistantPanel onChanged={() => void reload()} />

            <Section icon={Users} title={tr("Lavori al tavolo in corso")} count={running.length}>
              {running.length ? (
                <ul className="flex flex-col gap-2">
                  {running.map((r) => (
                    <RunRow key={r.id} run={r} />
                  ))}
                </ul>
              ) : (
                <div className="flex items-center gap-4 rounded-xl border border-dashed border-border/60 px-4 py-3 text-sm text-muted-foreground">
                  <Orco pose="dorme" className="h-16 w-auto shrink-0" />{" "}{tr("Nessun lavoro in corso.")}</div>
              )}
            </Section>

            <Section icon={Check} title={tr("Da approvare")} count={data.pending_proposals.length}>
              {data.pending_proposals.length ? (
                <ul className="flex flex-col gap-2">
                  {data.pending_proposals.map((p) => (
                    <ProposalRow key={p.id} proposal={p} onAction={onAction} />
                  ))}
                </ul>
              ) : (
                <Empty>{tr("Nessuna modifica in attesa.")}</Empty>
              )}
            </Section>

            {data.uncertain_actions.length ? (
              <Section icon={CircleHelp} title={tr("Azioni con esito incerto")} count={data.uncertain_actions.length}>
                <p className="text-xs text-muted-foreground">{tr("Partite verso un servizio esterno senza che arrivasse la risposta (tempo scaduto, connessione caduta, riavvio). Non si ripetono da sole: controlla sul servizio e di' com'è andata.")}</p>
                <ul className="flex flex-col gap-2">
                  {data.uncertain_actions.map((a) => (
                    <UncertainRow key={a.key} action={a} onResolved={reload} />
                  ))}
                </ul>
              </Section>
            ) : null}

            <Section icon={Undo2} title={tr("Modifiche applicate di recente")}>
              {data.applied_proposals.length ? (
                <ul className="flex flex-col gap-2">
                  {data.applied_proposals.map((p) => (
                    <ProposalRow key={p.id} proposal={p} onAction={onAction} />
                  ))}
                </ul>
              ) : (
                <Empty>{tr("Nessuna modifica applicata di recente.")}</Empty>
              )}
            </Section>

            <Section icon={Users} title={tr("Lavori al tavolo recenti")}>
              {recent.length ? (
                <ul className="flex flex-col gap-2">
                  {recent.map((r) => (
                    <RunRow key={r.id} run={r} />
                  ))}
                </ul>
              ) : (
                <Empty>{tr("Nessun lavoro al tavolo.")}</Empty>
              )}
            </Section>

            <Section
              icon={Layers}
              title={tr("Lavori in background")}
              count={activeJobs.length + failedJobs.length}
              action={
                failedJobs.length ? (
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={async () => {
                      await adminApi.retryJobs();
                      await reload();
                    }}
                  >
                    <RotateCcw />{" "}{tr("Riprova i falliti")}</Button>
                ) : (
                  <Link href="/monitor" className="text-xs hover:underline">{tr("Dettagli nel Monitor")}</Link>
                )
              }
            >
              {data.jobs === null ? (
                <Empty>{tr("Coda dei lavori non attiva.")}</Empty>
              ) : activeJobs.length + failedJobs.length ? (
                <ul className="flex flex-col gap-1 text-sm">
                  {grouped([...failedJobs, ...activeJobs]).map(({ job: j, count }) => (
                    <li key={j.id} className="flex items-center gap-2 rounded-lg border border-border/60 bg-card/60 px-3 py-1.5">
                      <span
                        className={cn(
                          "size-2 shrink-0 rounded-full",
                          j.status === "failed" ? "bg-destructive" : j.status === "running" ? "animate-pulse bg-agent" : "bg-amber-400",
                        )}
                      />
                      {KIND[j.kind] ?? j.kind}
                      <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{j.status === "failed" ? j.last_error : ""}</span>
                      <span
                        className={cn(
                          "shrink-0 rounded-md px-2 text-xs font-medium tabular-nums",
                          j.status === "failed" ? "bg-destructive/15 text-destructive" : j.status === "running" ? "bg-agent/15 text-agent" : "bg-amber-400/15 text-amber-400",
                        )}
                      >
                        {count > 1 ? `${count} ` : ""}
                        {j.status === "failed" ? (count > 1 ? tr("falliti") : tr("fallito")) : j.status === "running" ? tr("in corso") : tr("in coda")}
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty>{tr("Niente in coda")}{data.jobs.paused ? (" " + tr("(coda in pausa)")) : ""}.</Empty>
              )}
            </Section>

            <Section icon={CalendarClock} title={tr("Routine")} action={<Link href="/routines" className="text-xs hover:underline">{tr("Gestisci")}</Link>}>
              {data.routines.length ? (
                <ul className="flex flex-col gap-1 text-sm">
                  {data.routines.map((r) => (
                    <li
                      key={r.id}
                      className={cn("flex flex-wrap items-center gap-2 rounded-lg border border-border/60 bg-card/60 px-3 py-1.5", !r.enabled && "opacity-60")}
                    >
                      <span className="font-medium">{r.name}</span>
                      <span className="text-xs text-muted-foreground">
                        {!r.enabled
                          ? tr("sospesa")
                          : r.next_run_at
                            ? tr("prossima {0}", upcoming(r.next_run_at))
                            : tr("parte da un evento (commit o file cambiati)")}
                        {r.last_run_at ? (" " + tr("· ultima {0}", ago(r.last_run_at))) : ""}
                        {r.last_status === "error" ? (" " + tr("· errore: {0}", r.last_error)) : ""}
                      </span>
                      {r.conversation_id ? (
                        <Link href={`/?c=${r.conversation_id}`} className="ml-auto flex items-center gap-1 text-xs hover:underline">
                          <MessageSquareText className="size-3.5" />{" "}{tr("Rapporti")}</Link>
                      ) : null}
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty>{tr("Nessuna routine.")}</Empty>
              )}
            </Section>
          </>
        )}
      </div>
    </div>
  );
}

function RunRow({ run }: { run: ActivityRun }) {
  const [label, dot] = RUN_STATUS[run.status] ?? [run.status, "bg-muted-foreground"];
  return (
    <li>
      <Link
        href={`/team?team=${run.team_id}&run=${run.id}`}
        className="flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-card/60 px-3 py-2 text-sm hover:border-primary/50"
      >
        <span className={cn("size-2 shrink-0 rounded-full", dot)} />
        <span className="text-xs text-muted-foreground">{run.team}</span>
        <span className="min-w-0 flex-1 truncate">{run.request}</span>
        <span className="text-xs text-muted-foreground">
          {run.phase ? PHASE[run.phase] ?? run.phase : label}
          {run.tasks_total ? (" " + tr("· {0}/{1} compiti", run.tasks_done, run.tasks_total)) : ""} · {ago(run.created_at)}
        </span>
      </Link>
      {run.status === "error" && run.error ? <p className="px-3 pt-1 text-xs text-destructive">{run.error}</p> : null}
    </li>
  );
}
