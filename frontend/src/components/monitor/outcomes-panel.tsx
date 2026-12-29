"use client";

import { useEffect, useState } from "react";

import { shortName } from "@/components/chat/image-controls";
import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/choice";
import { formatUsd, type ModelOutcomes, monitorApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

function Share({ value, total }: { value: number; total: number }) {
  return (
    <td className="py-1.5 pr-3 text-right">
      <span className={cn(!value && "text-muted-foreground")}>{value}</span>
      <span className="ml-1.5 inline-block w-9 text-xs text-muted-foreground">{Math.round((value / total) * 100)}%</span>
    </td>
  );
}

const duration = (s: number) =>
  s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1).replace(".", ",")} h`;

/** Quanto è costato arrivare a un'approvazione; senza successi, quanto è andato a vuoto. */
function PerSuccess({ model: m }: { model: ModelOutcomes["types"][number]["models"][number] }) {
  if (m.seconds_per_success === null) {
    return (
      <td className="py-1.5 text-right whitespace-nowrap text-muted-foreground" title={tr("Tempo speso senza nessuna approvazione")}>
        {m.seconds ? tr("{0} a vuoto", duration(m.seconds)) : "—"}
      </td>
    );
  }
  return (
    <td className="py-1.5 text-right whitespace-nowrap">
      {duration(m.seconds_per_success)}
      {m.cost_per_success_usd ? <span className="text-muted-foreground"> · {formatUsd(m.cost_per_success_usd)}</span> : null}
    </td>
  );
}

function headline(group: ModelOutcomes["types"][number], days: number): string {
  const best = group.models.find((m) => m.model === group.best_local);
  if (!best) return tr("Negli ultimi {0} giorni nessun modello locale ha abbastanza modifiche approvate per dire quale sia il migliore.", days);
  return tr("Il miglior modello locale degli ultimi {0} giorni è {1}: {2} {3} su {4}{5}.", days, shortName(best.model), best.approved, best.approved === 1 ? tr("compito approvato") : tr("compiti approvati"), best.tasks, best.seconds_per_success ? tr(", uno ogni {0} di lavoro", duration(best.seconds_per_success)) : "");
}

/** Quale modello riesce a scrivere codice al tavolo, per tipo di lavoro. */
export function OutcomesPanel() {
  const [data, setData] = useState<ModelOutcomes | null>(null);
  const [days, setDays] = useState(30);
  const [excluded, setExcluded] = useState<string[]>([]);

  useEffect(() => {
    void monitorApi.writers().then((w) => setExcluded(w.excluded), () => setExcluded([]));
  }, []);

  useEffect(() => {
    void monitorApi.outcomes(days).then(setData, () => setData(null));
  }, [days]);

  return (
    <section aria-label={tr("Chi riesce a scrivere codice")} className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <h2 className="text-sm font-semibold text-muted-foreground">{tr("Chi riesce a scrivere codice")}</h2>
        <Choice
          size="sm"
          className="ml-auto"
          label={tr("Periodo degli esiti")}
          value={String(days)}
          options={[
            { value: "7", label: tr("7 giorni") },
            { value: "30", label: tr("30 giorni") },
            { value: "90", label: tr("90 giorni") },
          ]}
          onChange={(d) => setDays(Number(d))}
        />
      </div>

      {excluded.length ? (
        <ul aria-label={tr("Modelli tolti dalla scrittura del codice")} className="flex flex-col gap-1">
          {excluded.map((model) => (
            <li key={model} className="flex items-center gap-2 text-sm text-muted-foreground">
              <span>
                <span className="font-mono text-[0.8rem] text-foreground">{shortName(model)}</span>{" "}{tr("non scrive codice")}</span>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => void monitorApi.changeWriter(model, "restore").then((w) => setExcluded(w.excluded))}
              >{tr("Rimettilo")}</Button>
            </li>
          ))}
        </ul>
      ) : null}

      {data && !data.types.length ? <p className="text-sm text-muted-foreground">{tr("Nessun compito di scrittura al tavolo nel periodo.")}</p> : null}

      {data?.types.map((group) => {
        const ran = group.models.filter((m) => m.tasks);
        const never = group.models.filter((m) => m.unavailable);
        return (
          <div key={group.work_type} className="flex min-w-0 flex-col gap-2 rounded-xl border border-border bg-card p-4">
            <h3 className="text-sm font-medium">
              {group.work_type} <span className="font-normal text-muted-foreground">· {group.tasks} {group.tasks === 1 ? tr("compito") : tr("compiti")}</span>
            </h3>
            <p className="text-sm text-muted-foreground">{headline(group, data.days)}</p>
            {ran.length ? (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-left text-xs text-muted-foreground">
                    <tr>
                      <th className="py-1 pr-3 font-normal">{tr("Modello")}</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Compiti")}</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Ha scritto")}</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Approvato")}</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Applicato da te")}</th>
                      <th className="py-1 text-right font-normal">{tr("Per ogni successo")}</th>
                    </tr>
                  </thead>
                  <tbody className="tabular-nums">
                    {ran.map((m) => (
                      <tr key={m.model} className="border-t border-border/60">
                        <td className="max-w-64 truncate py-1.5 pr-3" title={m.model}>
                          <span className="font-mono text-[0.8rem]">{shortName(m.model)}</span>
                          <span className="ml-2 text-xs text-muted-foreground">{m.remote ? "cloud" : tr("locale")}</span>
                        </td>
                        <td className="py-1.5 pr-3 text-right">{m.tasks}</td>
                        <Share value={m.wrote} total={m.tasks} />
                        <Share value={m.approved} total={m.tasks} />
                        <Share value={m.applied} total={m.tasks} />
                        <PerSuccess model={m} />
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
            {never.length ? (
              <p className="text-xs text-muted-foreground">{tr("Non partiti (quota o errore del servizio, fuori dal conto):")}{" "}{never.map((m) => `${shortName(m.model)} ${m.unavailable}×`).join(", ")}.
              </p>
            ) : null}
          </div>
        );
      })}

      {data?.types.length ? (
        <p className="text-xs text-muted-foreground">{tr("Solo i compiti di scrittura al tavolo. «Approvato»: la revisione ha detto OK. Le percentuali sono sul totale dei compiti. «Per ogni successo»: tutto il tempo (e la spesa) del modello, tentativi falliti compresi, diviso per i compiti approvati.")}</p>
      ) : null}
    </section>
  );
}
