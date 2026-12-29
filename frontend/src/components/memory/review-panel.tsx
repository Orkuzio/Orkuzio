"use client";

import { Archive, Check, CheckCheck, LoaderCircle, Pencil, RefreshCcw, ScanSearch, ShieldAlert, Sparkles, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { type Fact, type HygieneReport, memoryApi, type Workspace } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

function ago(iso?: string): string {
  if (!iso) return tr("mai");
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60_000);
  if (minutes < 2) return tr("adesso");
  if (minutes < 90) return tr("{0} min fa", minutes);
  const hours = Math.round(minutes / 60);
  return hours < 36 ? tr("{0} h fa", hours) : tr("{0} giorni fa", Math.round(hours / 24));
}

/** Ricordi da rivedere (nuovi e segnalati dal controllo col codice) e ricordi archiviati. */
export function ReviewPanel({ workspaces, onChanged }: { workspaces: Workspace[]; onChanged: () => Promise<void> }) {
  const { prompt } = useConfirm();
  const [queue, setQueue] = useState<Fact[] | null>(null);
  const [archived, setArchived] = useState<Fact[]>([]);
  const [report, setReport] = useState<HygieneReport>({});
  const [showArchived, setShowArchived] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const reload = useCallback(async () => {
    const [q, a, r] = await Promise.all([memoryApi.review(), memoryApi.archived(), memoryApi.hygiene()]);
    setQueue(q);
    setArchived(a);
    setReport(r);
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  async function act(id: string, action: () => Promise<unknown>) {
    setBusy(id);
    try {
      await action();
      await reload();
      await onChanged();
    } finally {
      setBusy(null);
    }
  }

  if (queue === null) return null;
  const flagged = queue.filter((f) => f.review === "flagged" || f.review === "revisit");
  const fresh = queue.filter((f) => f.review !== "flagged" && f.review !== "revisit");
  const name = (f: Fact) => workspaces.find((w) => w.id === f.workspace_id)?.name;

  return (
    <section className="flex flex-col gap-3 rounded-xl border border-primary/30 bg-[linear-gradient(180deg,color-mix(in_oklch,var(--primary)_5%,transparent),transparent_70%)] p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="flex items-center gap-2 font-semibold">
          <ScanSearch className="size-4 text-primary" />{" "}{tr("Da rivedere")}<span className="rounded-full bg-primary/15 px-2 text-xs tabular-nums text-primary">{queue.length}</span>
        </h2>
        <span className="text-xs text-muted-foreground">{tr("Ultimo controllo")}{" "}{ago(report.at)}
          {report.at
            ? (" " + tr("· {0} verificati col codice, {1} segnalati, {2} doppioni uniti, {3} archiviati{4}{5}", report.checked ?? 0, report.flagged ?? 0, report.merged ?? 0, report.archived ?? 0, report.orphans ? tr(", {0} vettori orfani tolti", report.orphans) : "", report.revisit ? tr(", {0} decisioni da rivalutare", report.revisit) : ""))
            : ""}
        </span>
        <div className="ml-auto flex gap-1.5">
          <Button
            size="sm"
            variant="ghost"
            disabled={busy === "hygiene"}
            title={tr("Verifica i ricordi col codice dei workspace e unisce i doppioni (ogni giorno lo fa da solo)")}
            onClick={() => void act("hygiene", async () => setReport(await memoryApi.runHygiene()))}
          >
            {busy === "hygiene" ? <LoaderCircle className="animate-spin" /> : <ScanSearch />}{" "}{tr("Controlla ora")}</Button>
          {fresh.length > 1 ? (
            <Button size="sm" variant="secondary" disabled={busy === "all"} onClick={() => void act("all", () => memoryApi.confirmMany(fresh.map((f) => f.id)))}>
              <CheckCheck />{" "}{tr("Conferma i")}{" "}{fresh.length}{" "}{tr("nuovi")}</Button>
          ) : null}
        </div>
      </div>

      {queue.length === 0 ? (
        <p className="text-sm text-muted-foreground">{tr("Niente da rivedere. I ricordi che i modelli estraggono dalle conversazioni arrivano qui prima di essere usati; il controllo quotidiano rimanda qui quelli che il codice smentisce.")}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {[...flagged, ...fresh].map((f) => (
            <li
              key={f.id}
              className={cn(
                "flex flex-col gap-2 rounded-lg border bg-card p-3 text-sm",
                f.review === "flagged" ? "border-destructive/40" : "border-border",
              )}
            >
              <div className="flex items-start gap-2">
                {f.review === "revisit" ? (
                  <RefreshCcw className="mt-0.5 size-4 shrink-0 text-amber-400" />
                ) : f.review === "flagged" ? (
                  <ShieldAlert className="mt-0.5 size-4 shrink-0 text-destructive" />
                ) : (
                  <Sparkles className="mt-0.5 size-4 shrink-0 text-primary" />
                )}
                <div className="min-w-0 flex-1">
                  <p>
                    {f.subject ? <span className="font-medium">{f.subject}: </span> : null}
                    {f.content}
                  </p>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {f.status === "pending" ? tr("Non ancora usato") : tr("Già in uso")} · {f.source === "agent" ? tr("detto da un agente") : tr("estratto da una conversazione")}
                    {name(f) ? ` · ${name(f)}` : (" " + tr("· vale ovunque"))}
                    {f.replaces_id ? (" " + tr("· sostituirà un ricordo precedente")) : ""}
                  </p>
                  {f.kind === "decision" && f.details ? <DecisionDetails details={f.details} /> : null}
                  {f.review_note ? (
                    <p className={cn("mt-1.5 rounded-md px-2 py-1 text-xs", f.review === "revisit" ? "bg-amber-400/10 text-foreground" : "bg-destructive/10 text-destructive")}>
                      {f.review_note}
                    </p>
                  ) : null}
                </div>
              </div>
              <div className="flex gap-1.5 self-end">
                <Button size="xs" variant="ghost" disabled={busy === f.id} onClick={() => void act(f.id, () => memoryApi.remove(f.id))}>
                  <X />{" "}{tr("Scarta")}</Button>
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={busy === f.id}
                  onClick={async () => {
                    const content = await prompt({
                      title: tr("Correggi il ricordo"),
                      description: f.review_note || tr("Correggerlo vale anche come conferma."),
                      label: tr("Ricordo"),
                      initial: f.content,
                      confirmLabel: tr("Salva e conferma"),
                    });
                    if (content && content.length >= 8) await act(f.id, () => memoryApi.update(f.id, { content }));
                  }}
                >
                  <Pencil />{" "}{tr("Correggi")}</Button>
                <Button size="xs" disabled={busy === f.id} onClick={() => void act(f.id, () => memoryApi.confirm(f.id))}>
                  <Check /> {f.review === "flagged" ? tr("È giusto così") : f.review === "revisit" ? tr("Ancora valida") : tr("Conferma")}
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {archived.length ? (
        <div className="flex flex-col gap-2">
          <button type="button" onClick={() => setShowArchived((v) => !v)} className="flex items-center gap-1.5 self-start text-xs text-muted-foreground hover:text-foreground">
            <Archive className="size-3.5" /> {archived.length}{" "}{tr("archiviati (vecchi e mai usati)")}{" "}{showArchived ? "▴" : "▾"}
          </button>
          {showArchived ? (
            <ul className="flex flex-col gap-1.5">
              {archived.map((f) => (
                <li key={f.id} className="flex items-center gap-2 rounded-md border border-border/60 px-3 py-1.5 text-xs text-muted-foreground">
                  <span className="min-w-0 flex-1 truncate" title={f.content}>
                    {f.content}
                  </span>
                  <Button size="xs" variant="ghost" onClick={() => void act(f.id, () => memoryApi.confirm(f.id))}>{tr("Ripristina")}</Button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

/** Perché, alternative scartate e quando rivedere una decisione. */
export function DecisionDetails({ details }: { details: NonNullable<Fact["details"]> }) {
  return (
    <dl className="mt-1.5 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
      {details.rationale ? (
        <>
          <dt className="text-muted-foreground">{tr("Perché")}</dt>
          <dd>{details.rationale}</dd>
        </>
      ) : null}
      {details.alternatives?.length ? (
        <>
          <dt className="text-muted-foreground">{tr("Scartate")}</dt>
          <dd>{details.alternatives.join(" · ")}</dd>
        </>
      ) : null}
      {details.revisit || details.revisit_on ? (
        <>
          <dt className="text-muted-foreground">{tr("Da rivedere")}</dt>
          <dd>
            {details.revisit}
            {details.revisit_on ? (" " + tr("(entro il {0})", new Date(details.revisit_on).toLocaleDateString(LOCALE))) : ""}
          </dd>
        </>
      ) : null}
      {details.state && details.state !== "active" ? (
        <>
          <dt className="text-muted-foreground">{tr("Stato")}</dt>
          <dd className={details.state === "revisit" ? "text-amber-400" : "text-muted-foreground"}>
            {details.state === "revisit" ? tr("da rivalutare") : tr("superata")}
          </dd>
        </>
      ) : null}
    </dl>
  );
}
