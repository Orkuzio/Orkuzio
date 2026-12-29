"use client";

import { LoaderCircle, WandSparkles } from "lucide-react";
import { type ReactNode, useState } from "react";

import { CloudBudget, cloudDraft, cloudValues, needsCap } from "@/components/settings/cloud-budget";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { Segmented } from "@/components/ui/segmented";
import { tr } from "@/i18n";
import { type AutoSettings, type AutoSettingsInput, ladderApi, type ModelInfo } from "@/lib/api";

/** Budget proposto accendendo il cloud automatico (lo stesso dei consigli del tavolo). */
const FIRST_BUDGET = "100000";

const nameOf = (entry: string) => entry.replace(/\+think$/, "");
const short = (entry: string) => entry.replace(/^@[^/]+\//, "").replace("+think", " · ragiona");

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
      <dt className="font-medium">{label}</dt>
      <dd className="text-muted-foreground">{children}</dd>
    </div>
  );
}

/** Modalità Auto in Base: cosa fa, quando usa il cloud e quanto può spendere. La scala, le
 *  statistiche e gli altri controlli sono in Esperto e qui restano come sono. */
export function AutoSimple({ settings, models, onSave }: { settings: AutoSettings; models: ModelInfo[]; onSave: (body: AutoSettingsInput) => Promise<void> }) {
  const { confirm } = useConfirm();
  const [cloud, setCloud] = useState(() => cloudDraft(settings));
  const [automatic, setAutomatic] = useState(Boolean(settings.cloud_unlimited) || settings.cloud_budget_tokens > 0);
  const [busy, setBusy] = useState<"save" | "optimize" | null>(null);
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null);

  const byName = new Map(models.map((m) => [m.name, m]));
  const usable = settings.ladder.map((e) => byName.get(nameOf(e))).filter((m) => m !== undefined);
  const distinct = [...new Set(usable)];
  const values = cloudValues(cloud);
  const saved = cloudValues(cloudDraft(settings));
  const dirty = JSON.stringify(values) !== JSON.stringify(saved);
  const missing = needsCap(cloud, settings);

  const current: AutoSettingsInput = {
    ladder: settings.ladder,
    ...saved,
    verify_answers: settings.verify_answers,
    judge_goal: settings.judge_goal ?? true,
  };

  async function run(kind: "save" | "optimize", work: () => Promise<string | null>) {
    setBusy(kind);
    setMessage(null);
    try {
      const text = await work();
      if (text) setMessage({ text });
    } catch (e) {
      setMessage({ text: e instanceof Error ? e.message : String(e), error: true });
    } finally {
      setBusy(null);
    }
  }

  const optimize = () =>
    run("optimize", async () => {
      const { ladder, notes } = await ladderApi.optimize(settings.ladder);
      const next = [...new Set(ladder)];
      if (next.join() === settings.ladder.join()) return tr("Niente da cambiare: i modelli sono già nell'ordine migliore.");
      const ok = await confirm({
        title: tr("Applicare l'ordine proposto?"),
        description: (
          <>
            {tr("Auto proverà i modelli in quest'ordine: {0}.", next.map(short).join(" → "))}
            {notes.length ? (
              <ul className="mt-2 list-disc pl-4 text-xs">
                {notes.map((note) => <li key={note}>{note}</li>)}
              </ul>
            ) : null}
          </>
        ),
        confirmLabel: tr("Applica"),
      });
      if (!ok) return null;
      await onSave({ ...current, ladder: next });
      return tr("Fatto: Auto usa il nuovo ordine.");
    });

  const changeCloud = (mode: "ask" | "auto") => {
    setAutomatic(mode === "auto");
    // Tornando indietro ricompare quello che c'era; spento, il cloud chiede sempre.
    const before = cloudDraft(settings);
    setCloud(
      mode === "ask"
        ? { ...cloud, budget: "", unlimited: false }
        : { ...cloud, unlimited: before.unlimited, budget: before.budget || FIRST_BUDGET },
    );
  };

  return (
    <section className="flex flex-col gap-4 text-sm">
      <p className="text-muted-foreground">{tr("ORKUZIO sceglie da solo il modello più adatto a ogni richiesta: parte dal più leggero e passa a uno più capace solo se serve.")}</p>
      <dl className="divide-y divide-border rounded-lg border border-border bg-card">
        <Row label={tr("Stato")}>
          {distinct.length ? (
            <><span className="text-emerald-400">{tr("Attiva")}</span>{" · "}{distinct.length === 1 ? tr("1 modello") : tr("{0} modelli", distinct.length)}</>
          ) : (
            <span className="text-amber-400">{tr("Nessun modello disponibile: aggiungine uno nei provider")}</span>
          )}
        </Row>
        {distinct.length ? (
          <Row label={tr("Preferenza")}>{distinct[0].remote ? tr("Modelli cloud") : tr("Modelli locali")}</Row>
        ) : null}
        <Row label={tr("Utilizzo del cloud")}>
          <Segmented
            label={tr("Utilizzo del cloud")}
            value={automatic ? "auto" : "ask"}
            onChange={changeCloud}
            options={[
              { value: "ask", label: tr("Con conferma"), hint: tr("Auto ti chiede ogni volta prima di usare un modello cloud") },
              { value: "auto", label: tr("Automatico"), hint: tr("Auto usa il cloud da solo, entro i limiti che scegli") },
            ]}
          />
        </Row>
        {automatic ? (
          <div className="grid gap-4 px-4 py-3 sm:grid-cols-2">
            <CloudBudget draft={cloud} saved={settings} onChange={setCloud} />
          </div>
        ) : null}
      </dl>
      <p className="text-xs text-muted-foreground">{tr("I workspace «solo locale» non usano mai il cloud. L'elenco dei modelli, le statistiche e gli altri controlli sono in modalità Esperto.")}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="secondary" size="sm" disabled={busy !== null || !settings.ladder.length} onClick={() => void optimize()}>
          {busy === "optimize" ? <LoaderCircle className="animate-spin" /> : <WandSparkles />} {tr("Ottimizza automaticamente")}
        </Button>
        {dirty ? (
          <Button
            size="sm"
            className="ml-auto"
            disabled={busy !== null || missing}
            onClick={() => void run("save", async () => { await onSave({ ...current, ...values }); return tr("Salvato."); })}
          >{tr("Salva")}</Button>
        ) : null}
      </div>
      {message ? <p role="status" className={message.error ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>{message.text}</p> : null}
    </section>
  );
}
