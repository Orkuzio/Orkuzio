"use client";

import {
  AlertTriangle,
  Archive,
  Check,
  CheckCircle2,
  ChevronDown,
  Coins,
  Cpu,
  History,
  Inbox,
  LayoutDashboard,
  LoaderCircle,
  type LucideIcon,
  PauseCircle,
  Play,
} from "lucide-react";
import { Orco } from "@/components/brand/orco";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { shortName } from "@/components/chat/image-controls";
import { Button, buttonVariants } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { assistantApi, type Dashboard, type DashboardAlert, dashboardApi, type DashboardEntry, formatUsd, monitorApi, type MonitorLive, type WriterAction, workApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr, trServer } from "@/i18n";

const REFRESH_MS = 5_000;
const ALERTS_MS = 20_000;
/** Quante cose da fare si vedono senza aprire il resto. */
const SHOWN = 3;

/** Cosa introduce le poche parole della card principale. */
const SHORT_LABEL: Partial<Record<DashboardAlert["kind"], string>> = {
  unverified: tr("Ultimo problema su"),
  incomplete_run: tr("L’ultima"),
};

/** Il verbo sul pulsante, per le voci che si risolvono nella loro pagina. */
const OPEN_LABEL: Partial<Record<DashboardAlert["kind"], string>> = {
  proposals: tr("Approva"),
  unverified: tr("Correggi"),
  stuck_run: tr("Sblocca"),
  uncertain_actions: tr("Conferma"),
  decision_revisit: tr("Rivedi"),
  memories: tr("Rivedi"),
};

/** «Oggi», «Ieri», oppure il giorno. */
function dayLabel(iso: string | null): string {
  if (!iso) return tr("Senza data");
  const date = new Date(iso);
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  if (date.toDateString() === new Date().toDateString()) return tr("Oggi");
  if (date.toDateString() === yesterday.toDateString()) return tr("Ieri");
  return date.toLocaleDateString(LOCALE, { weekday: "long", day: "numeric", month: "long" });
}

const time = (iso: string | null) => (iso ? new Date(iso).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }) : "");

function ago(iso: string): string {
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return tr("adesso");
  if (s < 3600) return tr("{0} min fa", Math.round(s / 60));
  if (s < 86_400) return tr("{0} h fa", Math.round(s / 3600));
  if (s < 7 * 86_400) {
    const days = Math.round(s / 86_400);
    return days === 1 ? tr("1 giorno fa") : tr("{0} giorni fa", days);
  }
  return new Date(iso).toLocaleDateString(LOCALE, { day: "numeric", month: "short" });
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function Card({ icon: Icon, title, aside, children, className }: { icon: LucideIcon; title: string; aside?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section aria-label={title} className={cn("flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-4", className)}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-sm font-medium">
          <Icon className="size-4 text-primary" /> {title}
        </h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

type Handlers = {
  busy: boolean;
  onDecide: (model: string, action: WriterAction) => void;
  onResume: (alert: DashboardAlert) => void;
  onArchive: (alert: DashboardAlert) => void;
  onDone: (taskId: string) => void;
};

/** I pulsanti di una cosa da fare. Il principale è pieno solo sulla prima. */
function Actions({ alert: a, big, busy, onDecide, onResume, onArchive, onDone }: Handlers & { alert: DashboardAlert; big?: boolean }) {
  const size = big ? "lg" : "xs";
  const variant = big ? "default" : "secondary";
  const main = cn(big && "px-6");
  // Nelle righe di coda resta solo l'icona: il verbo da leggere è quello principale.
  const archiveLabel = a.runs.length > 1 ? tr("Archivia tutte e {0}", a.runs.length) : tr("Archivia");
  const archive = a.runs.length ? (
    <Button
      key="archive"
      size={big ? size : "icon-xs"}
      variant="ghost"
      className={cn(!big && "text-muted-foreground")}
      disabled={busy}
      aria-label={archiveLabel}
      title={tr("{0}: sparisce da qui, il lavoro resta al tavolo", archiveLabel)}
      onClick={() => onArchive(a)}
    >
      <Archive /> {big ? archiveLabel : null}
    </Button>
  ) : null;
  const keep = a.model ? (
    <Button key="keep" size={size} variant="ghost" disabled={busy} title={tr("L’avviso conterà solo le revisioni da adesso in poi")} onClick={() => onDecide(a.model!, "keep")}>{tr("Dagli un’altra possibilità")}</Button>
  ) : null;
  const primary = a.task_id ? (
    <Button key="main" size={size} variant={variant} className={main} disabled={busy} onClick={() => onDone(a.task_id!)}>
      <Check />{" "}{tr("Fatta")}</Button>
  ) : a.model ? (
    <Button key="main" size={size} variant={variant} className={main} disabled={busy} onClick={() => onDecide(a.model!, "exclude")}>{tr("Togli")}</Button>
  ) : a.kind === "incomplete_run" ? (
    <Button key="main" size={size} variant={variant} className={main} disabled={busy} title={tr("Riprende l’ultima richiesta: ripartono solo i compiti non riusciti")} onClick={() => onResume(a)}>
      <Play /> {big && a.runs.length > 1 ? tr("Riprendi l’ultima") : tr("Riprendi")}
    </Button>
  ) : OPEN_LABEL[a.kind] ? (
    <Link key="main" href={a.href} className={cn(buttonVariants({ size, variant }), main)}>
      {OPEN_LABEL[a.kind]}
    </Link>
  ) : null;
  // Sulla card grande il pulsante principale viene per primo, nelle righe sta in fondo a destra.
  return <>{big ? [primary, archive, keep] : [archive, keep, primary]}</>;
}

/** «Da fare ora»: la prima cosa in grande («se ne fai una, fai questa»), poi al massimo altre due
 *  in righe compatte; il resto si apre a richiesta. */
function ToDo({ items, ...handlers }: Handlers & { items: DashboardAlert[] }) {
  const [all, setAll] = useState(false);
  const [first, ...others] = items;
  const rest = items.length - SHOWN;
  if (!first) {
    return (
      <Card icon={Inbox} title={tr("Da fare ora")}>
        <p className="flex items-center gap-4 text-sm text-muted-foreground">
          <Orco pose="dorme" className="h-16 w-auto shrink-0" />{" "}{tr("Niente aspetta te.")}</p>
      </Card>
    );
  }
  const urgent = first.level === "alta";
  const [what, ...where] = first.title.split(" · ");
  return (
    <section aria-label={tr("Da fare ora")} className="flex flex-col gap-2">
      <div className={cn("flex flex-col items-start gap-4 rounded-2xl border-2 px-6 py-7", urgent ? "border-destructive/60 bg-destructive/15" : "border-amber-400/50 bg-amber-400/10")}>
        <Link href={first.href} title={first.detail} className="group flex flex-col gap-3">
          <span className="text-2xl leading-tight font-semibold tracking-tight text-balance group-hover:underline sm:text-3xl">{what}</span>
          {where.length ? <span className="text-base font-medium">{where.join(" · ")}</span> : null}
          {first.short ? (
            <span className="flex flex-col text-sm">
              {SHORT_LABEL[first.kind] ? <span className="text-muted-foreground">{SHORT_LABEL[first.kind]}</span> : null}
              <span>{first.short}</span>
            </span>
          ) : null}
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <Actions alert={first} big {...handlers} />
        </div>
      </div>
      {others.length ? (
        <ul aria-label={tr("Poi")} className="flex flex-col px-1">
          {(all ? others : others.slice(0, SHOWN - 1)).map((a) => (
            <li key={`${a.kind}-${a.title}-${a.detail}`} className="flex items-center gap-2.5 rounded-lg px-3 py-1 transition-colors hover:bg-muted/40">
              <span aria-label={a.level === "alta" ? tr("Urgente") : tr("Da fare")} className={cn("size-1.5 shrink-0 rounded-full", a.level === "alta" ? "bg-destructive" : "bg-amber-400")} />
              <Link href={a.href} title={a.detail} className="min-w-0 flex-1 truncate text-sm text-muted-foreground hover:text-foreground">
                {a.title}
              </Link>
              <span className="flex shrink-0 items-center gap-1">
                <Actions alert={a} {...handlers} />
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {rest > 0 ? (
        <button type="button" aria-expanded={all} onClick={() => setAll((v) => !v)} className="flex items-center gap-1 self-start px-1 text-sm text-muted-foreground hover:text-foreground">
          <ChevronDown className={cn("size-4 transition-transform", all && "rotate-180")} />
          {all ? tr("Mostra solo le prime tre") : rest === 1 ? tr("Mostra un’altra cosa da fare") : tr("Mostra le altre {0}", rest)}
        </button>
      ) : null}
    </section>
  );
}

/** Cosa è successo, giorno per giorno: una riga breve per voce, il dettaglio si apre con un
 *  clic. Le voci uguali nello stesso giorno stanno in una riga sola. */
function Timeline({ entries }: { entries: DashboardEntry[] }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!entries.length) return <p className="text-sm text-muted-foreground">{tr("Ancora niente da raccontare.")}</p>;
  const days = new Map<string, Map<string, { entry: DashboardEntry; times: number }>>();
  for (const entry of entries) {
    const label = dayLabel(entry.at);
    const day = days.get(label) ?? new Map<string, { entry: DashboardEntry; times: number }>();
    days.set(label, day);
    const key = `${label}-${entry.ok}-${entry.tag}-${entry.title}`;
    const seen = day.get(key);
    if (seen) seen.times += 1;
    else day.set(key, { entry, times: 1 });
  }
  return (
    <div className="flex flex-col gap-4">
      {[...days].map(([label, rows]) => (
        <div key={label} className="flex flex-col gap-1">
          <h3 className="text-xs font-medium text-muted-foreground first-letter:uppercase">{label}</h3>
          <ul className="flex flex-col">
            {[...rows].map(([key, { entry, times }]) => (
              <li key={key} className={cn("rounded-lg", open === key && "bg-muted/40")}>
                <button
                  type="button"
                  aria-expanded={open === key}
                  onClick={() => setOpen(open === key ? null : key)}
                  className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-muted/60"
                >
                  {entry.ok ? (
                    <CheckCircle2 aria-label={tr("Riuscito")} className="size-4 shrink-0 text-emerald-400" />
                  ) : (
                    <AlertTriangle aria-label={tr("Non riuscito")} className="size-4 shrink-0 text-amber-400" />
                  )}
                  <span className="min-w-0 flex-1 truncate text-sm">{entry.title}</span>
                  {times > 1 ? <span className="shrink-0 text-xs text-muted-foreground tabular-nums">x{times}</span> : null}
                  <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{time(entry.at)}</span>
                  <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground/70 transition-transform", open === key && "rotate-180")} />
                </button>
                {open === key ? (
                  <div className="flex flex-col items-start gap-2 pr-2 pb-3 pl-9 text-sm">
                    {entry.full ? <p className="max-w-3xl text-muted-foreground">{entry.full}</p> : null}
                    {entry.detail ? (
                      <p className="max-w-3xl">
                        <span className="font-medium">{entry.ok ? (tr("Com’è andata:") + " ") : (tr("Cosa non va:") + " ")}</span>
                        {entry.detail}
                      </p>
                    ) : null}
                    <Link href={entry.href} className={buttonVariants({ size: "sm", variant: "secondary" })}>
                      {entry.kind === "memory" ? tr("Apri nella memoria") : entry.kind === "team" ? tr("Apri al tavolo {0}", entry.tag) : tr("Apri")}
                    </Link>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** I progetti, uno per riquadro: cosa c'è da sistemare, cosa è in sospeso, l'ultima cosa fatta. */
function Projects({ projects, alerts, busy, onResume }: { projects: Dashboard["projects"]; alerts: DashboardAlert[]; busy: boolean; onResume: (alert: DashboardAlert) => void }) {
  return (
    <ul aria-label={tr("Progetti")} className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {projects.map((p) => {
        const mine = (kind: DashboardAlert["kind"]) => alerts.find((a) => a.kind === kind && a.runs.some((r) => r.team_id === p.team_id));
        const broken = mine("unverified");
        const paused = mine("incomplete_run");
        return (
          <li key={p.team_id} className="flex flex-col gap-2 rounded-xl border border-border bg-card p-4">
            <div className="flex items-baseline justify-between gap-2">
              <Link href={p.href} className="truncate font-medium hover:underline">
                {trServer(p.name)}
              </Link>
              <span className="shrink-0 text-xs text-muted-foreground">{ago(p.last_at)}</span>
            </div>
            <ul className="flex flex-col gap-1 text-sm">
              {broken ? (
                <li className="flex items-center gap-2">
                  <AlertTriangle className="size-4 text-destructive" /> {plural(broken.runs.length, tr("problema"), tr("problemi"))}
                </li>
              ) : null}
              {paused ? (
                <li className="flex items-center gap-2">
                  <PauseCircle className="size-4 text-amber-400" /> {plural(paused.runs.length, tr("richiesta in sospeso"), tr("richieste in sospeso"))}
                </li>
              ) : null}
              <li className="flex items-center gap-2 text-muted-foreground">
                <CheckCircle2 className="size-4 text-emerald-400" /> {p.completed_at ? tr("Ultimo completamento {0}", ago(p.completed_at)) : tr("Ancora nessun completamento")}
              </li>
            </ul>
            <div className="mt-auto flex flex-wrap gap-2 pt-1">
              <Link href={p.href} className={buttonVariants({ size: "sm", variant: "secondary" })}>{tr("Apri")}</Link>
              {paused ? (
                <Button size="sm" variant="ghost" disabled={busy} title={tr("Riprende l’ultima richiesta interrotta")} onClick={() => onResume(paused)}>
                  <Play />{" "}{tr("Riprendi")}</Button>
              ) : null}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** Il semaforo: si capisce a colpo d'occhio se si può lanciare qualcosa. */
function Health({ system, live }: { system: Dashboard["system"]; live: MonitorLive | null }) {
  if (!live) return null;
  const down = live.ollama.some((s) => !s.reachable);
  const [label, dot] = down
    ? [tr("Modelli locali non raggiungibili"), "bg-destructive"]
    : system.queue.paused
      ? [tr("Coda in pausa"), "bg-amber-400"]
      : system.running_runs || system.agents.length || system.queue.running
        ? [tr("Al lavoro"), "bg-amber-400"]
        : [tr("Pronta"), "bg-emerald-400"];
  return (
    <span role="status" className="flex items-center gap-2 rounded-full bg-muted px-3 py-1 text-xs font-medium">
      <span className={cn("size-2 rounded-full", dot)} /> {label}
    </span>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline gap-3 text-sm">
      <dt className="w-28 shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 flex-1">{children}</dd>
    </div>
  );
}

function System({ system, live }: { system: Dashboard["system"]; live: MonitorLive | null }) {
  const models = live?.ollama.flatMap((s) => s.models) ?? [];
  const gpus = live?.system.gpus ?? [];
  const { queue } = system;
  return (
    <dl className="flex flex-col gap-2">
      <Fact label={tr("In memoria")}>
        {!live ? "…" : models.length ? models.map((m) => shortName(m.name)).join(", ") : tr("nessun modello locale caricato")}
      </Fact>
      {gpus.map((g) => (
        <Fact key={g.index} label="GPU">
          <span className="tabular-nums">
            {g.utilization}% · VRAM {(g.memory_used_mb / 1024).toFixed(1)} / {(g.memory_total_mb / 1024).toFixed(1)} GB
            {g.temperature_c != null ? ` · ${g.temperature_c} °C` : ""}
          </span>
        </Fact>
      ))}
      <Fact label={tr("Agenti attivi")}>
        {system.agents.length ? (
          <ul>
            {system.agents.map((a, i) => (
              <li key={`${a.href}-${a.name}-${i}`} className="truncate">
                <Link href={a.href} className="hover:underline">
                  {a.name}
                </Link>
                <span className="text-muted-foreground">
                  {" "}
                  · {a.team}
                  {a.model ? ` · ${shortName(a.model)}` : ""}
                </span>
              </li>
            ))}
          </ul>
        ) : system.running_runs ? (
          tr("{0} in corso", plural(system.running_runs, tr("lavoro"), tr("lavori")))
        ) : (
          tr("nessuno")
        )}
      </Fact>
      <Fact label={tr("Coda")}>
        {queue.paused ? <span className="text-amber-400">{tr("in pausa ·")}{" "}</span> : null}
        {queue.running || queue.queued ? tr("{0} in corso, {1} in attesa", queue.running, queue.queued) : tr("vuota")}
      </Fact>
    </dl>
  );
}

function Costs({ costs }: { costs: Dashboard["costs"] }) {
  const limit = costs.monthly_limit_usd;
  const share = limit ? Math.min(1, costs.month_usd / limit) : 0;
  return (
    <>
      <div className="grid grid-cols-3 gap-3">
        {[
          [tr("Oggi"), costs.today_usd],
          [tr("7 giorni"), costs.week_usd],
          [tr("Mese"), costs.month_usd],
        ].map(([label, value]) => (
          <div key={label} className="flex flex-col gap-0.5">
            <span className="text-xs text-muted-foreground">{label}</span>
            <span className="text-2xl font-semibold tabular-nums">{formatUsd(Number(value))}</span>
          </div>
        ))}
      </div>
      {limit ? (
        <div className="flex flex-col gap-1">
          <div className="h-1.5 overflow-hidden rounded-full bg-muted">
            <div className={cn("h-full rounded-full", share >= 0.85 ? "bg-destructive" : "bg-primary")} style={{ width: `${share * 100}%` }} />
          </div>
          <span className="text-xs text-muted-foreground">{tr("Tetto del mese:")}{" "}{formatUsd(limit)}</span>
        </div>
      ) : null}
      <Link href="/monitor" className="text-xs text-muted-foreground hover:underline">{tr("Dettaglio per modello nel Monitor")}</Link>
    </>
  );
}

export function DashboardApp() {
  const [data, setData] = useState<Dashboard | null>(null);
  const [live, setLive] = useState<MonitorLive | null>(null);
  const [error, setError] = useState<string | null>(null);
  // null finché non arrivano: «Niente aspetta te» si dice solo quando è vero.
  const [alerts, setAlerts] = useState<DashboardAlert[] | null>(null);

  // Se la lettura non riesce resta l'elenco di prima.
  const loadAlerts = useCallback(() => void dashboardApi.alerts().then(setAlerts, () => undefined), []);

  useEffect(() => {
    loadAlerts();
    const timer = setInterval(loadAlerts, ALERTS_MS);
    return () => clearInterval(timer);
  }, [loadAlerts]);

  const router = useRouter();
  const { confirm } = useConfirm();
  const [busy, setBusy] = useState(false);
  // Separato da `error`, che l'aggiornamento ogni pochi secondi cancella.
  const [actionError, setActionError] = useState<string | null>(null);

  /** Esegue la scelta fatta su un avviso e rilegge gli avvisi. */
  const act = useCallback(
    async (action: () => Promise<unknown>) => {
      setBusy(true);
      setActionError(null);
      try {
        await action();
      } catch (e) {
        setActionError(e instanceof Error ? e.message : String(e));
      } finally {
        loadAlerts();
        setBusy(false);
      }
    },
    [loadAlerts],
  );

  const resume = (alert: DashboardAlert) =>
    void act(async () => {
      const run = alert.runs[0];
      await assistantApi.resumeRun(run.team_id, run.run_id);
      router.push(`/team?team=${run.team_id}&run=${run.run_id}`);
    });

  const archive = async (alert: DashboardAlert) => {
    const many = alert.runs.length;
    if (many > 1) {
      const ok = await confirm({
        title: tr("Archiviare {0} richieste?", many),
        description: tr("Non compariranno più tra le cose da fare. Restano nello storico del tavolo."),
        confirmLabel: tr("Archivia"),
      });
      if (!ok) return;
    }
    await act(() => Promise.all(alert.runs.map((r) => assistantApi.dismiss(r.run_id))));
  };

  const refresh = useCallback(async () => {
    // La GPU a parte: se il Monitor non risponde il resto si vede lo stesso.
    void monitorApi.live().then(setLive, () => setLive(null));
    try {
      setData(await dashboardApi.get());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
    const timer = setInterval(() => void refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-6xl flex-col gap-4 px-6 py-8">
        <header>
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <LayoutDashboard className="size-5 text-primary" /> Dashboard
          </h1>
        </header>

        {error ? <p className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</p> : null}
        {!data && !error ? <LoaderCircle className="size-5 animate-spin text-muted-foreground" /> : null}

        {actionError ? <p className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{actionError}</p> : null}

        {alerts ? (
          <ToDo
            items={alerts}
            busy={busy}
            onDecide={(model, action) => void act(() => monitorApi.changeWriter(model, action))}
            onResume={resume}
            onArchive={(alert) => void archive(alert)}
            onDone={(id) => void act(() => workApi.updateTask(id, { status: "done" }))}
          />
        ) : null}

        {data?.projects.length ? <Projects projects={data.projects} alerts={alerts ?? []} busy={busy} onResume={resume} /> : null}

        {data ? (
          <div className="grid items-start gap-4 lg:grid-cols-2">
            <Card icon={Cpu} title={tr("Stato AI")} aside={<Health system={data.system} live={live} />}>
              <System system={data.system} live={live} />
            </Card>
            <Card icon={Coins} title={tr("Costi")}>
              <Costs costs={data.costs} />
            </Card>
            <Card icon={History} title={tr("Cronologia")} className="lg:col-span-2">
              <Timeline entries={data.history} />
            </Card>
          </div>
        ) : null}
      </div>
    </div>
  );
}
