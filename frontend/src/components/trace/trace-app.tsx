"use client";

import { Bot, Cloud, Cpu, Hourglass, Layers, LoaderCircle, MessageSquareText, ShieldCheck, Users, Waypoints, Wrench } from "lucide-react";
import Link from "next/link";
import { Fragment, useCallback, useEffect, useState } from "react";

import { formatUsd, type Trace, traceApi, type TraceEvent } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const number = new Intl.NumberFormat(LOCALE);
const seconds = (ms: number) => `${(ms / 1000).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} s`;

function clock(iso: string | null): string {
  return iso ? new Date(iso).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—";
}

function offset(iso: string | null, start: string | null): string {
  if (!iso || !start) return "";
  const ms = new Date(iso).getTime() - new Date(start).getTime();
  return `+${seconds(Math.max(0, ms))}`;
}

const SECTION_LABEL: Record<string, string> = {
  specialist: tr("specialista"),
  project: tr("progetto"),
  readme: "README",
  facts: tr("memoria"),
  index: tr("indice"),
  conversations: tr("conversazioni passate"),
  tasks: tr("attività"),
};
const SOURCE_LABEL: Record<string, string> = {
  facts: tr("Ricordi"),
  files: tr("File"),
  conversations: tr("Conversazioni"),
  tasks: tr("Attività"),
  previous: tr("Dai colleghi"),
  documents: tr("Documenti"),
};

const OUTCOME: Record<string, string> = {
  ok: "text-emerald-400",
  done: "text-emerald-400",
  error: "text-destructive",
  failed: "text-destructive",
  blocked: "text-destructive",
  timeout: "text-destructive",
  rejected: "text-muted-foreground",
  uncertain: "text-amber-400",
};

/** Colore dell'icona per tipo di passo: modello, strumento, controllo, attesa, contesto, lavoro in coda. */
function tone(kind: string): string {
  if (kind === "model") return "text-agent";
  if (kind.startsWith("audit:tool")) return "text-sky-400";
  if (kind.startsWith("audit")) return "text-primary";
  if (kind === "wait") return "text-amber-400";
  return "text-muted-foreground";
}

/** Chi sta lavorando in questo passo; attese e lavori in coda non cambiano agente. */
function actor(event: TraceEvent): string | null {
  if (event.kind === "job" || event.kind === "wait" || !event.who) return null;
  return event.who.replace(/^agente /, "");
}

function EventRow({ event, start }: { event: TraceEvent; start: string | null }) {
  const Icon =
    event.kind === "context"
      ? Layers
      : event.kind === "model"
        ? Bot
      : event.kind === "wait"
        ? Hourglass
      : event.kind === "job"
        ? Cpu
        : event.kind.startsWith("audit:tool")
          ? Wrench
          : event.kind.startsWith("audit")
            ? ShieldCheck
            : MessageSquareText;
  const details: string[] = [];
  if (event.kind === "model") {
    if (event.tokens_in || event.tokens_out) details.push(tr("{0} → {1} token", number.format(event.tokens_in ?? 0), number.format(event.tokens_out ?? 0)));
    if (event.duration_ms) details.push(seconds(event.duration_ms));
    if (event.load_ms && event.load_ms > 50) details.push(tr("caricamento {0}", seconds(event.load_ms)));
    if (event.cost_usd) details.push(formatUsd(event.cost_usd));
    if (event.gpu) details.push(event.gpu);
    if (event.tools?.length) details.push(tr("chiama {0}", event.tools.join(", ")));
    else if (event.answer_chars) details.push(tr("risposta di {0} caratteri", number.format(event.answer_chars)));
  }
  if (event.kind === "wait" && event.duration_ms) details.push(seconds(event.duration_ms));
  if (event.kind === "context") {
    for (const section of event.sections ?? []) details.push(`${SECTION_LABEL[section.name] ?? section.name}: ${section.status}`);
  }
  if (event.specialist) details.push(event.specialist + (event.skills?.length ? ` · ${event.skills.join(", ")}` : ""));
  if (event.attempts) details.push(tr("tentativi {0}", event.attempts));
  return (
    <li className="grid grid-cols-[5.5rem_1fr] gap-3 text-sm">
      <span className="pt-0.5 text-right font-mono text-xs text-muted-foreground" title={clock(event.at)}>
        {offset(event.at, start)}
      </span>
      <div className="flex min-w-0 flex-col gap-0.5 rounded-lg border border-border/60 bg-card/60 px-3 py-1.5">
        <p className="flex flex-wrap items-center gap-x-2">
          <Icon className={cn("size-3.5 shrink-0", tone(event.kind))} />
          <span className="font-medium">{event.label}</span>
          <span className="text-xs text-muted-foreground">{event.who}</span>
          {event.outcome ? <span className={cn("text-xs", OUTCOME[event.outcome] ?? "text-muted-foreground")}>{event.outcome}</span> : null}
        </p>
        {details.length ? (
          <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground tabular-nums">
            {details.map((detail, i) => (
              <span key={i}>{detail}</span>
            ))}
          </p>
        ) : null}
        {event.detail ? <p className="text-xs text-muted-foreground">{event.detail}</p> : null}
        {event.sources
          ? Object.entries(event.sources)
              .filter(([, values]) => values.length)
              .map(([key, values]) => (
                <p key={key} className="truncate text-xs text-muted-foreground" title={values.join("\n")}>
                  {SOURCE_LABEL[key] ?? key}: {key === "facts" ? tr("{0} ricordi", values.length) : values.join(", ")}
                </p>
              ))
          : null}
        {event.args && Object.keys(event.args).length ? (
          <p className="truncate font-mono text-xs text-muted-foreground">{JSON.stringify(event.args)}</p>
        ) : null}
      </div>
    </li>
  );
}

/** Traccia di una richiesta: ogni passo del modello, strumento, agente e lavoro in una timeline. */
export function TraceApp() {
  const [recent, setRecent] = useState<Awaited<ReturnType<typeof traceApi.recent>>>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [trace, setTrace] = useState<Trace | null>(null);
  const [error, setError] = useState<string | null>(null);

  const open = useCallback(async (requestId: string) => {
    setSelected(requestId);
    setTrace(null);
    setError(null);
    window.history.replaceState(null, "", `/trace?r=${requestId}`);
    try {
      setTrace(await traceApi.get(requestId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void traceApi.recent().then(setRecent);
    const wanted = new URLSearchParams(window.location.search).get("r");
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (wanted) void open(wanted);
  }, [open]);

  const team = trace?.team_run;
  return (
    <div className="flex h-full overflow-hidden">
      <aside className="hidden w-72 shrink-0 flex-col border-r border-border/60 bg-sidebar md:flex">
        <p className="px-4 pt-5 pb-3 text-xs font-medium text-muted-foreground">{tr("Richieste recenti")}</p>
        <ul className="min-h-0 flex-1 overflow-y-auto px-2 pb-4">
          {recent.map((r) => (
            <li key={r.request_id}>
              <button
                type="button"
                onClick={() => void open(r.request_id)}
                className={cn("w-full rounded-md px-2 py-1.5 text-left text-sm hover:bg-sidebar-accent", selected === r.request_id && "bg-sidebar-accent")}
              >
                <span className="flex items-center gap-1.5">
                  {r.kind === "team" ? <Users className="size-3.5 shrink-0 text-primary" /> : <MessageSquareText className="size-3.5 shrink-0 text-muted-foreground" />}
                  <span className="truncate">{r.request || tr("(senza testo)")}</span>
                </span>
                <span className="block text-xs text-muted-foreground">{new Date(r.at).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" })}</span>
              </button>
            </li>
          ))}
        </ul>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-4xl flex-col gap-5 px-6 py-8">
          <header className="flex flex-wrap items-center gap-3">
            <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
              <Waypoints className="size-5 text-primary" />{" "}{tr("Traccia")}</h1>
            {selected ? <span className="font-mono text-xs text-muted-foreground">{selected}</span> : null}
          </header>
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          {!selected ? (
            <p className="text-sm text-muted-foreground">{tr("Scegli una richiesta: vedi ogni passo del modello, gli strumenti con il loro esito, gli agenti del tavolo e i lavori in background che ne sono nati, con token, tempi e costi. I testi dei messaggi non compaiono.")}</p>
          ) : !trace && !error ? (
            <LoaderCircle className="size-5 animate-spin text-muted-foreground" />
          ) : trace ? (
            <>
              <section className="flex flex-col gap-2 rounded-xl border border-border/60 bg-card/60 p-4 text-sm">
                <p className="font-medium">{trace.request || tr("(senza testo)")}</p>
                <p className="text-xs text-muted-foreground">
                  {trace.kind === "team" ? tr("Lavoro al tavolo") : "Chat"} · {clock(trace.started)}{" "}{tr("· durata")}{" "}{seconds(trace.elapsed_ms)} · {trace.totals.steps}{" "}{tr("passi del modello (")}{seconds(trace.totals.model_ms)}) · {number.format(trace.totals.tokens_in)} → {number.format(trace.totals.tokens_out)}{" "}{tr("token ·")}{" "}
                  {trace.totals.tools}{" "}{tr("strumenti")}{trace.totals.wait_gpu_ms ? (" " + tr("· in coda per la GPU {0}", seconds(trace.totals.wait_gpu_ms))) : ""}
                  {trace.totals.wait_user_ms ? (" " + tr("· in attesa di te {0}", seconds(trace.totals.wait_user_ms))) : ""}
                  {trace.totals.cost_usd ? ` · ${formatUsd(trace.totals.cost_usd)}` : ""}
                  {trace.totals.errors ? (" " + tr("· {0} errori", trace.totals.errors)) : ""}
                </p>
                <p className="flex flex-wrap gap-2 text-xs text-muted-foreground">
                  {Object.entries(trace.models).map(([model, n]) => (
                    <span key={model} className="rounded-full bg-muted px-2 py-0.5">
                      {model.includes("cloud") ? <Cloud className="mr-1 inline size-3" /> : null}
                      {model} × {n}
                    </span>
                  ))}
                </p>
                {team ? (
                  <p className="text-xs text-muted-foreground">
                    <Link href={`/team?team=${team.team_id}&run=${team.id}`} className="hover:underline">{tr("Apri il lavoro")}</Link>{" "}
                    · {team.tasks.map((t) => `${t.agent} (${t.status})`).join(", ")}
                  </p>
                ) : trace.conversations[0] ? (
                  <p className="text-xs text-muted-foreground">
                    <Link href={`/?c=${trace.conversations[0].id}`} className="hover:underline">{tr("Apri la conversazione")}</Link>
                  </p>
                ) : null}
              </section>
              <ol className="flex flex-col gap-1.5">
                {trace.events.map((event, i) => {
                  const who = actor(event);
                  const previous = trace.events.slice(0, i).map(actor).findLast((name) => name !== null);
                  return (
                    <Fragment key={i}>
                      {team && who && who !== previous ? (
                        <li className="mt-3 ml-[6.25rem] flex items-center gap-1.5 text-sm font-semibold first:mt-0">
                          <Users className="size-3.5 text-muted-foreground" /> {who}
                        </li>
                      ) : null}
                      <EventRow event={event} start={trace.started} />
                    </Fragment>
                  );
                })}
              </ol>
            </>
          ) : null}
        </div>
      </main>
    </div>
  );
}
