"use client";

import { ArrowDown, ArrowUp, Brain, Cloud, GripVertical, LoaderCircle, Plus, RotateCcw, TriangleAlert, WandSparkles, X } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CloudBudget, cloudDraft, cloudValues, needsCap } from "@/components/settings/cloud-budget";
import { type AutoSettings, type AutoSettingsInput, ladderApi, type ModelInfo } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const THINK = "+think";

const parse = (entry: string) =>
  entry.endsWith(THINK) ? { model: entry.slice(0, -THINK.length), think: true } : { model: entry, think: false };



/** Quanto spesso un gradino risponde da solo quando Auto parte da lì. */
function SuccessRate({ stats }: { stats?: { starts: number; successes: number } }) {
  if (!stats?.starts) return null;
  const rate = Math.round((stats.successes / stats.starts) * 100);
  return (
    <span
      className={cn("text-xs tabular-nums", rate < 30 && stats.starts >= 5 ? "text-amber-400" : "text-muted-foreground")}
      title={tr("Partito da qui {0} volte negli ultimi 30 giorni, ha risposto da solo {1} volte. Sotto il 30% (con almeno 5 prove) Auto lo salta come punto di partenza.", stats.starts, stats.successes)}
    >{tr("riesce")}{" "}{rate}% ({stats.starts})
    </span>
  );
}

export function AutoSection({
  settings,
  models,
  providerNames = {},
  onSave,
}: {
  settings: AutoSettings;
  models: ModelInfo[];
  /** Nome leggibile dei provider (slug → nome), per la prima tendina. */
  providerNames?: Record<string, string>;
  onSave: (body: AutoSettingsInput) => Promise<void>;
}) {
  const { ladder, default_ladder: defaultLadder } = settings;
  // Una scala salvata con doppioni (prima del controllo) si mostra già senza: basta Salva.
  const [draft, setDraft] = useState(() => [...new Set(ladder)]);
  const [cloud, setCloud] = useState(() => cloudDraft(settings));
  const [verify, setVerify] = useState(settings.verify_answers);
  const [judgeGoal, setJudgeGoal] = useState(settings.judge_goal ?? true);
  const [adding, setAdding] = useState<string>("");
  // Due tendine: prima il provider, poi i suoi modelli (una sola lista lunga era scomoda). Locali prima.
  const providerSlugs = [...new Set(models.map((m) => m.provider))].sort((a, b) => {
    const remote = (slug: string) => models.some((m) => m.provider === slug && m.remote);
    return Number(remote(a)) - Number(remote(b)) || (providerNames[a] ?? a).localeCompare(providerNames[b] ?? b);
  });
  const [providerSlug, setProviderSlug] = useState<string>(providerSlugs[0] ?? "");
  const providerModels = models.filter((m) => m.provider === providerSlug);
  const shortModel = (name: string) => name.replace(/^@[^/]+\//, "");
  const [withThink, setWithThink] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [optimizing, setOptimizing] = useState(false);
  // Cosa ha cambiato «Ottimizza» (la proposta è nella lista, da salvare).
  const [optimized, setOptimized] = useState<{ notes: string[]; error?: string } | null>(null);
  const byName = new Map(models.map((m) => [m.name, m]));
  const cloudSettings = cloudValues(cloud);
  const dirty =
    JSON.stringify(draft) !== JSON.stringify(ladder) ||
    JSON.stringify(cloudSettings) !== JSON.stringify(cloudValues(cloudDraft(settings))) ||
    verify !== settings.verify_answers ||
    judgeGoal !== (settings.judge_goal ?? true);
  const noCap = needsCap(cloud, settings);
  const addingInfo = byName.get(adding);
  const addingEntry = withThink && addingInfo?.capabilities.includes("thinking") ? adding + THINK : adding;
  const alreadyIn = Boolean(adding) && draft.includes(addingEntry);
  // Trascinamento: riga presa e riga sopra cui si trova (lì andrà).
  const [dragging, setDragging] = useState<number | null>(null);
  const [over, setOver] = useState<number | null>(null);

  function moveTo(from: number, to: number) {
    if (from === to) return;
    const next = draft.slice();
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    setDraft(next);
  }

  /** Il modello è già nella scala in tutte le varianti possibili (con e senza ragionamento). */
  function fullyIn(m: ModelInfo) {
    return draft.includes(m.name) && (!m.capabilities.includes("thinking") || draft.includes(m.name + THINK));
  }

  async function optimize() {
    setOptimizing(true);
    try {
      const result = await ladderApi.optimize(draft);
      setDraft([...new Set(result.ladder)]);
      setOptimized({ notes: result.notes });
    } catch (e) {
      setOptimized({ notes: [], error: e instanceof Error ? e.message : String(e) });
    } finally {
      setOptimizing(false);
    }
  }

  async function save() {
    setSaving(true);
    setError(null);
    try {
      await onSave({
        ladder: [...new Set(draft)],
        ...cloudSettings,
        verify_answers: verify,
        judge_goal: judgeGoal,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">{tr("Dal modello più leggero al più capace. Per ogni richiesta Auto tiene solo i modelli adatti (strumenti nei workspace, vision con le immagini, contesto sufficiente) e parte dal gradino giusto: più in alto per le richieste difficili e da quello che ha funzionato nella conversazione. Se il modello si blocca o la risposta non va, sale al successivo. I modelli")}{" "}
          <span className="text-amber-400">{tr("remoti")}</span>{" "}{tr("si usano solo con la tua conferma o entro il budget del giorno, e mai nei workspace solo locali.")}</p>
      </div>

      {/* Azioni sulla scala intera in alto, sopra la lista che cambiano. */}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          disabled={optimizing || !draft.length}
          title={tr("Ordina la scala dal più leggero al più capace: locali dal benchmark, cloud dal più economico, agenti in abbonamento in cima; toglie chi non fa chat o è superato. Non salva: rivedi e premi Salva.")}
          onClick={optimize}
        >
          {optimizing ? <LoaderCircle className="animate-spin" /> : <WandSparkles />}{" "}{tr("Ottimizza")}</Button>
        <Button variant="ghost" size="sm" onClick={() => setDraft(defaultLadder)} title={tr("Torna alla scala predefinita")}>
          <RotateCcw />{" "}{tr("Predefinita")}</Button>
        <Button size="sm" disabled={!dirty || saving || noCap} title={noCap ? tr("Imposta un tetto di spesa per usare il cloud senza conferma.") : undefined} className={cn("ml-auto", !dirty && "opacity-60")} onClick={save}>{tr("Salva")}</Button>
      </div>
      {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}

      {optimized ? (
        <div className="rounded-lg border border-primary/40 bg-primary/[0.06] px-3 py-2 text-xs" aria-label={tr("Proposta di Ottimizza")}>
          {optimized.error ? (
            <p className="text-destructive">{optimized.error}</p>
          ) : (
            <>
              <p className="font-medium">
                {dirty ? tr("Proposta di «Ottimizza» nella lista: rivedila e premi Salva.") : tr("La scala è salvata.")}
              </p>
              <ul className="mt-1 list-disc pl-4 text-muted-foreground">
                {optimized.notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            </>
          )}
        </div>
      ) : null}

      <ol className="flex flex-col gap-1.5" onDragEnd={() => { setDragging(null); setOver(null); }}>
        {draft.map((entry, index) => {
          const { model, think } = parse(entry);
          const info = byName.get(model);
          const caps = info?.capabilities ?? [];
          return (
            <li
              key={`${entry}-${index}`}
              draggable
              onDragStart={(e) => {
                setDragging(index);
                e.dataTransfer.effectAllowed = "move";
                e.dataTransfer.setData("text/plain", entry);
              }}
              onDragOver={(e) => {
                if (dragging === null) return;
                e.preventDefault();
                e.dataTransfer.dropEffect = "move";
                if (over !== index) setOver(index);
              }}
              onDrop={(e) => {
                e.preventDefault();
                if (dragging !== null) moveTo(dragging, index);
                setDragging(null);
                setOver(null);
              }}
              className={cn(
                "flex items-center gap-3 rounded-lg border border-border bg-card px-3 py-2 text-sm transition-colors",
                dragging === index && "opacity-50",
                over === index && dragging !== null && dragging !== index && "border-primary bg-primary/[0.06]",
              )}
            >
              <GripVertical className="size-4 shrink-0 cursor-grab text-muted-foreground active:cursor-grabbing" aria-hidden />
              <span className="w-5 text-right font-mono text-xs text-muted-foreground">{index + 1}</span>
              <span className="min-w-0 flex-1 truncate font-mono text-[0.8rem]">{model}</span>
              {think ? (
                <span className="flex items-center gap-1 text-xs text-agent">
                  <Brain className="size-3" />{" "}{tr("ragionamento")}</span>
              ) : null}
              <SuccessRate stats={settings.stats[entry]} />
              {info ? (
                <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  {info.remote ? <Cloud className="size-3 text-amber-400" /> : null}
                  {["tools", "vision"].filter((c) => caps.includes(c)).map((c) => (c === "tools" ? tr("strumenti") : tr("immagini"))).join(" · ") || tr("solo chat")}
                </span>
              ) : (
                <span className="flex items-center gap-1 text-xs text-amber-400" title={tr("Non installato o provider disattivato: viene saltato")}>
                  <TriangleAlert className="size-3" />{" "}{tr("non disponibile")}</span>
              )}
              <div className="flex">
                <Button variant="ghost" size="icon-xs" disabled={index === 0} onClick={() => moveTo(index, index - 1)} title={tr("Su")}>
                  <ArrowUp />
                </Button>
                <Button variant="ghost" size="icon-xs" disabled={index === draft.length - 1} onClick={() => moveTo(index, index + 1)} title={tr("Giù")}>
                  <ArrowDown />
                </Button>
                <Button variant="ghost" size="icon-xs" disabled={draft.length === 1} onClick={() => setDraft(draft.filter((_, i) => i !== index))} title={tr("Togli")}>
                  <X />
                </Button>
              </div>
            </li>
          );
        })}
      </ol>

      <div className="flex flex-wrap items-center gap-2">
        <Select
          value={providerSlug}
          onValueChange={(v) => {
            setProviderSlug(String(v ?? ""));
            setAdding("");
            setWithThink(false);
          }}
        >
          <SelectTrigger className="w-48" aria-label="Provider">
            <SelectValue placeholder="Provider…">{(v: string) => providerNames[v] ?? v}</SelectValue>
          </SelectTrigger>
          <SelectContent className="max-h-[60vh]">
            {providerSlugs.map((slug) => (
              <SelectItem key={slug} value={slug}>
                {models.some((m) => m.provider === slug && m.remote) ? <Cloud className="text-amber-400" /> : null}
                {providerNames[slug] ?? slug}
                <span className="text-xs text-muted-foreground">{models.filter((m) => m.provider === slug).length}</span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={adding} onValueChange={(v) => setAdding(String(v ?? ""))}>
          <SelectTrigger className="w-72" aria-label={tr("Modello da aggiungere")}>
            <SelectValue placeholder={tr("Modello da aggiungere…")}>{(v: string) => (v ? shortModel(v) : null)}</SelectValue>
          </SelectTrigger>
          <SelectContent className="max-h-[60vh]">
            {providerModels.map((m) => (
              <SelectItem key={m.name} value={m.name} disabled={fullyIn(m)}>
                {shortModel(m.name)}
                {fullyIn(m) ? <span className="text-xs text-muted-foreground">{tr("già nella scala")}</span> : null}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {addingInfo?.capabilities.includes("thinking") ? (
          <label className="flex items-center gap-1.5 text-sm">
            <input type="checkbox" className="accent-[var(--primary)]" checked={withThink} onChange={(e) => setWithThink(e.target.checked)} />{tr("con ragionamento")}</label>
        ) : null}
        <Button
          variant="secondary"
          size="sm"
          disabled={!adding || alreadyIn}
          title={alreadyIn ? tr("Questo modello è già nella scala") : undefined}
          onClick={() => {
            setDraft([...draft, addingEntry]);
            setAdding("");
            setWithThink(false);
          }}
        >
          <Plus />{" "}{tr("Aggiungi")}</Button>
        {alreadyIn ? <span className="text-xs text-muted-foreground">{tr("Già nella scala")}</span> : null}
      </div>

      <div className="grid gap-3 rounded-lg border border-border bg-card p-3 text-sm sm:grid-cols-2">
        <CloudBudget draft={cloud} saved={settings} onChange={setCloud} />
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1 accent-[var(--primary)]"
            checked={verify}
            onChange={(e) => setVerify(e.target.checked)}
          />
          <span>
            <span className="font-medium">{tr("Verifica le risposte")}</span>
            <span className="block text-xs text-muted-foreground">{tr("Il modello del gradino successivo (solo locale) controlla ogni risposta; se la giudica insufficiente si sale. Più affidabile ma più lento: carica un secondo modello.")}</span>
          </span>
        </label>
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1 accent-[var(--primary)]"
            checked={judgeGoal}
            onChange={(e) => setJudgeGoal(e.target.checked)}
          />
          <span>
            <span className="font-medium">{tr("Controlla l’obiettivo")}</span>
            <span className="block text-xs text-muted-foreground">{tr("Quando la chat ha modificato del codice, lo stesso modello lo confronta frase per frase con la richiesta e con il README; se trova qualcosa riprende il lavoro. Aggiunge circa un minuto con un modello locale. Dove le modifiche si applicano da sole il controllo c’è sempre.")}</span>
          </span>
        </label>
      </div>
    </section>
  );
}
