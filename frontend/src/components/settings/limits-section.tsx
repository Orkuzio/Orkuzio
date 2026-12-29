"use client";

import { LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type LimitsReport, limitsApi } from "@/lib/api";
import { LOCALE, tr } from "@/i18n";

const number = new Intl.NumberFormat(LOCALE);
const usd = (v: number | null | undefined) => (v == null ? "—" : "$" + v.toFixed(2));

/** Limiti e consumi (Q3): la gerarchia dei limiti, i consumi registrati e le soglie per provider.
 *  `compact`: solo i consumi (Monitor). */
export function LimitsSection({ compact = false }: { compact?: boolean }) {
  const [report, setReport] = useState<LimitsReport | null>(null);
  const [draft, setDraft] = useState<Record<string, { monthly_usd: string; monthly_tokens: string }>>({});
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    const data = await limitsApi.get();
    setReport(data);
    setDraft(
      Object.fromEntries(
        data.providers.map((p) => [
          p.slug,
          { monthly_usd: p.limits.monthly_usd?.toString() ?? "", monthly_tokens: p.limits.monthly_tokens?.toString() ?? "" },
        ]),
      ),
    );
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  if (!report) return <LoaderCircle className="size-5 animate-spin text-muted-foreground" />;
  const g = report.global;
  return (
    <section className="flex flex-col gap-4 text-sm">
      {compact ? null : (
        <p className="text-muted-foreground">{tr("I limiti valgono a livelli: globale, lavoro (Run), compito (Task), esecuzione di un agente e provider. Il registro dei consumi è sempre aggiornato, anche quando un limite non è impostato; ogni blocco dice livello e limite («Budget esaurito: livello Task — tentativi 3/3»).")}</p>
      )}
      {compact ? null : (
        <div className="grid gap-2 sm:grid-cols-2">
          <Level title={tr("Globale")} rows={[
            [tr("Spesa del mese"), `${usd(g.monthly_cost_usd.used)} / ${g.monthly_cost_usd.limit ? usd(g.monthly_cost_usd.limit) : tr("nessun tetto")}`],
            [tr("Token cloud di oggi"), `${number.format(g.daily_cloud_tokens.used)} / ${g.daily_cloud_tokens.unlimited ? tr("senza limite") : g.daily_cloud_tokens.limit ? number.format(g.daily_cloud_tokens.limit) : tr("nessun budget (chiede)")}`],
          ]} note={tr("Tetto e budget del giorno: Impostazioni → Modalità Auto.")} />
          <Level title={tr("Lavoro (Run)")} rows={[
            [tr("Token"), number.format(report.run.tokens)],
            [tr("Tempo di un'esecuzione"), `${report.run.minutes} min`],
            [tr("Costo"), usd(report.run.cost_usd)],
            [tr("Compiti"), String(report.run.tasks)],
          ]} />
          <Level title={tr("Compito (Task)")} rows={[[tr("Tentativi complessivi"), tr("{0} (primo avvio compreso; le riprese dopo un riavvio non contano)", report.task.attempts)]]} />
          <Level title={tr("Esecuzione di un agente")} rows={[
            [tr("Passi per gradino"), String(report.execution.steps)],
            [tr("Token"), number.format(report.execution.tokens)],
            [tr("Tempo"), `${report.execution.minutes} min`],
            [tr("Token di una risposta"), report.execution.output_tokens ? number.format(report.execution.output_tokens) : tr("nessun tetto")],
          ]} note={tr("Variabili AIORCH_TEAM_RUN_MAX_*, AIORCH_TEAM_TASK_MAX_ATTEMPTS, AIORCH_AGENT_MAX_*.")} />
        </div>
      )}
      <div className="flex flex-col gap-2 rounded-lg border border-border bg-card p-3">
        <p className="font-medium">{tr("Provider · consumi del mese")}</p>
        {report.providers.length === 0 ? <p className="text-xs text-muted-foreground">{tr("Nessun consumo questo mese.")}</p> : null}
        <table className="w-full text-xs">
          <thead className="text-left text-muted-foreground">
            <tr>
              <th className="py-1 font-normal">Provider</th>
              <th className="py-1 font-normal">{tr("Passi")}</th>
              <th className="py-1 font-normal">{tr("Token")}</th>
              <th className="py-1 font-normal">{tr("Costo")}</th>
              {compact ? null : <th className="py-1 font-normal">{tr("Soglia del mese ($ · token)")}</th>}
            </tr>
          </thead>
          <tbody>
            {report.providers.map((p) => (
              <tr key={p.slug} className="border-t border-border/60">
                <td className="py-1.5 font-mono">{p.slug}</td>
                <td>{number.format(p.steps ?? 0)}</td>
                <td>{number.format(p.tokens ?? 0)}</td>
                <td>{usd(p.cost_usd ?? 0)}</td>
                {compact ? null : (
                  <td className="flex gap-1.5 py-1">
                    <Input
                      className="h-7 w-20 text-xs"
                      inputMode="decimal"
                      placeholder={tr("nessuna")}
                      aria-label={tr("Soglia in dollari per {0}", p.slug)}
                      value={draft[p.slug]?.monthly_usd ?? ""}
                      onChange={(e) => setDraft((d) => ({ ...d, [p.slug]: { ...d[p.slug], monthly_usd: e.target.value } }))}
                    />
                    <Input
                      className="h-7 w-28 text-xs"
                      inputMode="numeric"
                      placeholder={tr("nessuna")}
                      aria-label={tr("Soglia in token per {0}", p.slug)}
                      value={draft[p.slug]?.monthly_tokens ?? ""}
                      onChange={(e) => setDraft((d) => ({ ...d, [p.slug]: { ...d[p.slug], monthly_tokens: e.target.value } }))}
                    />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
        {compact ? null : (
          <div className="flex items-center gap-3">
            <Button
              size="sm"
              variant="secondary"
              onClick={async () => {
                setMessage(null);
                try {
                  await limitsApi.setProviders(
                    Object.fromEntries(
                      Object.entries(draft).map(([slug, v]) => [
                        slug,
                        { monthly_usd: v.monthly_usd ? Number(v.monthly_usd) : null, monthly_tokens: v.monthly_tokens ? Number(v.monthly_tokens) : null },
                      ]),
                    ),
                  );
                  await load();
                  setMessage(tr("Soglie salvate. Oltre la soglia i modelli di quel provider escono dalla scala Auto."));
                } catch (e) {
                  setMessage(e instanceof Error ? e.message : String(e));
                }
              }}
            >{tr("Salva le soglie")}</Button>
            <span className="text-xs text-muted-foreground">{tr("Facoltative e spente di default: restano comunque i limiti globali e del lavoro.")}</span>
          </div>
        )}
        {message ? <p className="text-xs text-muted-foreground">{message}</p> : null}
      </div>
    </section>
  );
}

function Level({ title, rows, note }: { title: string; rows: [string, string][]; note?: string }) {
  return (
    <div className="rounded-lg border border-border bg-card p-3">
      <p className="mb-1 font-medium">{title}</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-muted-foreground">{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      {note ? <p className="mt-1 text-xs text-muted-foreground">{note}</p> : null}
    </div>
  );
}
