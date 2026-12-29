"use client";

import { Check, LoaderCircle, X } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { type EvalReport, evalApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

/** Domande con risposta attesa (evals/cases.json): da rilanciare dopo ogni modifica alla ricerca. */
export function EvalSection() {
  const [report, setReport] = useState<EvalReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [answers, setAnswers] = useState(true);

  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">{tr("Domande «dove si trova…?» e «ricordi…?» con la risposta attesa, in")}{" "}<code>evals/cases.json</code>{tr(". Misura se il file o il ricordo giusto arriva tra i primi risultati. Anche da terminale:")}{" "}<code>make eval</code>.
        </p>
      </div>
      <div className="flex flex-col gap-3 rounded-lg border border-border bg-card p-3 text-sm">
        <div className="flex items-center gap-3">
          <Button
            size="sm"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setError(null);
              try {
                setReport(await evalApi.run(answers));
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e));
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? <LoaderCircle className="animate-spin" /> : null}{" "}{tr("Esegui la valutazione")}</Button>
          <label className="flex items-center gap-1.5 text-xs text-muted-foreground" title={tr("Un modello locale risponde alle domande con risposta attesa: si controlla che citi file e nomi giusti")}>
            <input type="checkbox" className="accent-[var(--primary)]" checked={answers} onChange={(e) => setAnswers(e.target.checked)} />{tr("Valuta anche le risposte")}</label>
          {report ? (
            <span className="tabular-nums">{tr("trovati tra i primi")}{" "}{report.k}:{" "}
              <b className={report.hit_rate === 1 ? "text-emerald-400" : "text-amber-400"}>{Math.round(report.hit_rate * 100)}%</b> · MRR{" "}
              {report.mrr.toFixed(2)} · {report.cases.length}{" "}{tr("domande")}{report.answer_rate !== null ? (
                <>
                  {" "}{tr("· risposte giuste:")}{" "}
                  <b className={report.answer_rate === 1 ? "text-emerald-400" : "text-amber-400"}>{Math.round(report.answer_rate * 100)}%</b>
                  {report.model ? <span className="text-muted-foreground"> ({report.model})</span> : null}
                </>
              ) : null}
            </span>
          ) : null}
        </div>
        {error ? <p className="text-destructive">{error}</p> : null}
        {report?.gate ? (
          <div className={cn("rounded-lg border px-3 py-2 text-xs", report.gate.passed ? "border-emerald-400/40 bg-emerald-400/5" : "border-destructive/50 bg-destructive/10")}>
            <p className="font-medium">
              {report.gate.passed ? tr("Soglie rispettate") : tr("Valutazione non superata")}
              <span className="font-normal text-muted-foreground">
                {" "}{tr("· soglie: hit@5 ≥")}{" "}{Math.round((report.gate.thresholds.hit_rate ?? 0) * 100)}%, MRR ≥ {report.gate.thresholds.mrr ?? "—"}{tr(", risposte ≥")}{" "}
                {Math.round((report.gate.thresholds.answer_rate ?? 0) * 100)}{tr("%, calo massimo")}{" "}{report.gate.thresholds.max_drop ?? 0.05} (evals/thresholds.json)
              </span>
            </p>
            {report.gate.failures.map((f) => (
              <p key={f} className="text-destructive">
                {f}
              </p>
            ))}
            {report.history?.length ? (
              <p className="mt-1 text-muted-foreground">{tr("Ultime esecuzioni:")}{" "}
                {report.history
                  .slice(-6)
                  .map((h) => `${h.passed ? "✓" : "✕"} ${h.commit || "?"} MRR ${h.metrics.mrr ?? "—"}`)
                  .join(" · ")}
              </p>
            ) : null}
          </div>
        ) : null}
        {report ? (
          <ul className="flex flex-col gap-1">
            {report.cases.map((c, i) => (
              <li key={i} className="flex items-start gap-2" title={c.error ?? (c.hit ? "" : tr("Trovati: {0}", c.found.join(", ")))}>
                {c.error ? (
                  <X className="mt-0.5 size-4 shrink-0 text-destructive" />
                ) : c.hit ? (
                  <Check className="mt-0.5 size-4 shrink-0 text-emerald-400" />
                ) : (
                  <X className="mt-0.5 size-4 shrink-0 text-amber-400" />
                )}
                <span className="min-w-0 flex-1">
                  {c.question}
                  {c.workspace ? <span className="text-muted-foreground"> · {c.workspace}</span> : null}
                  <span className={cn("block text-xs text-muted-foreground", c.error && "text-destructive")}>
                    {c.error ?? (c.rank ? tr("posizione {0}", c.rank) : tr("non trovato (attesi: {0})", c.expected.join(", ")))}
                  </span>
                  {c.answer ? (
                    <span className={cn("mt-1 block rounded-md px-2 py-1 text-xs", c.correct ? "bg-emerald-400/10" : "bg-amber-400/10")}>
                      {c.correct ? (tr("Risposta giusta:") + " ") : (tr("Mancano {0}:", c.missing.join(", ")) + " ")}
                      <span className="text-muted-foreground">{c.answer}</span>
                    </span>
                  ) : null}
                </span>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </section>
  );
}
