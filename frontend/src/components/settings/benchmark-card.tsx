"use client";

import { ArrowRight, BarChart3, LoaderCircle, Wand2 } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { type AutoBenchmark, benchmarkApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const short = (key: string) => key.replace(/^@[^/]+\//, "").replace("+think", " · ragiona");
const CATEGORY_HINT: Record<string, string> = {
  semplici: tr("domande brevi, senza segnali di difficoltà"),
  medie: tr("un segnale: richiesta lunga, analisi, «perché»…"),
  difficili: tr("più segnali, o codice ed errori incollati"),
};

/** Come rispondono davvero i gradini della scala, per tipo di richiesta, e l'ordine proposto. */
export function BenchmarkCard({ onApplied }: { onApplied: () => Promise<void> }) {
  const [data, setData] = useState<AutoBenchmark | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void benchmarkApi.get().then(setData, () => setData(null));
  }, []);
  if (!data) return null;

  const rungs = data.ladder;
  return (
    <section className="flex flex-col gap-3">
      <div>
        <h3 className="flex items-center gap-2 font-semibold">
          <BarChart3 className="size-4 text-primary" />{" "}{tr("Come rispondono, dai dati reali")}</h3>
        <p className="text-sm text-muted-foreground">{tr("Ultimi")}{" "}{data.window_days}{" "}{tr("giorni,")}{" "}{data.turns}{" "}{tr("risposte Auto. «Da solo» = ha risposto senza dover salire al gradino successivo. Velocità del gradino quando ha risposto.")}</p>
      </div>
      {data.turns === 0 ? (
        <p className="rounded-lg border border-dashed border-border p-3 text-sm text-muted-foreground">{tr("Ancora nessuna risposta in modalità Auto: i dati arrivano usando la chat.")}</p>
      ) : (
        <div className="thin-scroll overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-xs">
            <thead className="bg-secondary/60 text-muted-foreground">
              <tr>
                <th className="px-3 py-2 text-left font-medium">{tr("Gradino")}</th>
                {(["semplici", "medie", "difficili"] as const).map((c) => (
                  <th key={c} className="px-3 py-2 text-left font-medium" title={CATEGORY_HINT[c]}>{tr("Richieste {0}", tr(c))}
                  </th>
                ))}
                <th className="px-3 py-2 text-right font-medium">{tr("Velocità")}</th>
              </tr>
            </thead>
            <tbody>
              {rungs.map((key) => (
                <tr key={key} className="border-t border-border/60">
                  <td className="px-3 py-2 font-mono">{short(key)}</td>
                  {(["semplici", "medie", "difficili"] as const).map((c) => {
                    const cell = data.categories[c]?.[key];
                    return (
                      <td key={c} className="px-3 py-2 tabular-nums">
                        {cell?.starts ? (
                          <span className={cn((cell.rate ?? 0) >= 0.6 ? "text-emerald-400" : (cell.rate ?? 0) < 0.3 ? "text-destructive" : "text-foreground")}>
                            {Math.round((cell.rate ?? 0) * 100)}{tr("% da solo")}<span className="text-muted-foreground"> · {cell.starts}</span>
                          </span>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </td>
                    );
                  })}
                  <td className="px-3 py-2 text-right tabular-nums text-muted-foreground">
                    {data.overall[key]?.tok_s ? `${data.overall[key].tok_s} tok/s` : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="flex flex-col gap-2 rounded-lg border border-border bg-card p-3 text-sm">
        <p className="flex items-center gap-2 font-medium">
          <Wand2 className="size-4 text-primary" />{" "}{tr("Ordine proposto")}{!data.changed ? <span className="text-xs font-normal text-muted-foreground">{tr("· è già quello attuale")}</span> : null}
        </p>
        <ol className="flex flex-col gap-1 text-xs">
          {data.proposal.map((key, i) => {
            const before = data.ladder.indexOf(key);
            return (
              <li key={key} className="flex items-center gap-2">
                <span className="w-4 text-right tabular-nums text-muted-foreground">{i + 1}</span>
                <span className="font-mono">{short(key)}</span>
                {before !== i ? (
                  <span className="flex items-center gap-1 text-primary">
                    <ArrowRight className="size-3" />{" "}{tr("da")}{" "}{before + 1}
                  </span>
                ) : null}
                <span className="ml-auto truncate text-muted-foreground" title={data.reasons[key]}>
                  {data.reasons[key]}
                </span>
              </li>
            );
          })}
        </ol>
        <div className="flex flex-wrap items-center gap-3 pt-1">
          <Button
            size="sm"
            disabled={!data.changed || busy}
            onClick={async () => {
              setBusy(true);
              try {
                setData(await benchmarkApi.set({ apply: true }));
                await onApplied();
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? <LoaderCircle className="animate-spin" /> : null}{" "}{tr("Applica l'ordine proposto")}</Button>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input
              type="checkbox"
              className="accent-[var(--primary)]"
              checked={data.auto_apply}
              onChange={async (e) => setData(await benchmarkApi.set({ auto_apply: e.target.checked }))}
            />{tr("Riordina da sola una volta alla settimana (i modelli cloud restano dopo quelli locali)")}</label>
        </div>
      </div>
    </section>
  );
}
