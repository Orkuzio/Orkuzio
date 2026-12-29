"use client";

import { Check, Cloud, Download as DownloadIcon, HardDrive, LoaderCircle, RefreshCw, X } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";

import { emptyForm, PRESETS, ProviderDialog } from "@/components/settings/providers-section";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { tr } from "@/i18n";
import { type Setup, setupApi } from "@/lib/api";
import { cn } from "@/lib/utils";

export type Download = { pct: number | null; error?: string };

const CLOUD_PRESET = PRESETS.find((p) => p.label === "OpenRouter") ?? PRESETS[0];
const short = (name: string) => name.replace(/^@[^/]+\//, "");

function Card({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4 text-sm [&_svg]:shrink-0">
      <h2 className="flex items-center gap-2 text-base font-semibold">{icon} {title}</h2>
      {children}
    </section>
  );
}

/** Primo passo: modelli su questo computer (Ollama), cloud, o tutti e due. */
export function ModelsStep({
  setup,
  downloads,
  model,
  onModel,
  onDownload,
  onCancel,
  onChanged,
}: {
  setup: Setup;
  downloads: Record<string, Download>;
  /** Il modello locale da cui parte Auto (null: sceglie ORKUZIO). */
  model: string | null;
  onModel: (name: string | null) => void;
  onDownload: (tag: string) => void;
  onCancel: (tag: string) => void;
  onChanged: () => Promise<void>;
}) {
  const [address, setAddress] = useState(setup.ollama.url);
  const [checking, setChecking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const { ollama, local_models: local, memory_model: memory } = setup;

  async function retry() {
    setChecking(true);
    setProblem(null);
    try {
      await setupApi.connectOllama(address.trim());
      await onChanged();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setChecking(false);
    }
  }

  const row = (tag: string, size: number, installed: boolean, note: string, main = false) => {
    const state = downloads[tag];
    return (
      <li key={tag} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
        <div className="min-w-0 flex-1">
          <p className="font-mono font-medium">{tag}</p>
          <p className="text-xs text-muted-foreground">{note}</p>
          {state?.error ? <p role="alert" className="text-xs text-destructive">{state.error}</p> : null}
        </div>
        {installed ? (
          <span className="flex items-center gap-1 text-xs text-emerald-400"><Check className="size-3.5" /> {tr("Installato")}</span>
        ) : state && !state.error ? (
          <span className="flex items-center gap-1.5 text-xs text-agent">
            <LoaderCircle className="size-3.5 animate-spin" /> {state.pct != null ? `${state.pct}%` : tr("Avvio…")}
            <Button variant="ghost" size="icon-xs" aria-label={tr("Annulla il download di {0}", tag)} onClick={() => onCancel(tag)}><X /></Button>
          </span>
        ) : (
          <Button size="sm" variant={main ? "default" : "secondary"} aria-label={tr("Scarica {0}", tag)} onClick={() => onDownload(tag)}>
            <DownloadIcon /> {tr("Scarica {0} GB", size)}
          </Button>
        )}
      </li>
    );
  };

  const installed = new Set(local.map(short));
  return (
    <div className="flex flex-col gap-4">
      <p className="text-muted-foreground">{tr("Puoi usare modelli su questo computer, nel cloud o tutti e due. Non si scarica niente senza il tuo clic.")}</p>
      <Card icon={<HardDrive className="size-4 text-emerald-400" />} title={tr("Su questo computer")}>
        <p className="text-muted-foreground">
          {tr("Gratis e privati: le conversazioni non escono da qui. Li fa funzionare Ollama, un programma a parte.")}{" "}
          {setup.vram_gb ? tr("La tua scheda grafica ha {0} GB di memoria.", setup.vram_gb) : tr("Non vedo una scheda NVIDIA: con {0} GB di memoria possono essere lenti.", setup.ram_gb)}
        </p>
        {ollama.reachable ? (
          <>
            {local.length ? (
              <label className="flex flex-wrap items-center gap-2">
                <span>{tr("Modello da cui partire")}</span>
                <select
                  className="h-9 min-w-0 flex-1 rounded-lg border border-border bg-background px-2 font-mono text-sm"
                  value={model ?? ""}
                  onChange={(e) => onModel(e.target.value || null)}
                >
                  <option value="">{tr("Sceglie ORKUZIO")}</option>
                  {local.map((name) => <option key={name} value={name}>{short(name)}</option>)}
                </select>
              </label>
            ) : null}
            <ul className="divide-y divide-border/60">
              {setup.starters
                .filter((s) => s.recommended || !local.length)
                .map((s) => row(s.tag, s.size_gb, installed.has(s.tag), s.recommended ? tr("Consigliato per questo computer") : s.size_gb < 5 ? tr("Più leggero e veloce, meno capace") : tr("Più capace, ma qui può essere lento"), s.recommended && !local.length))}
              {row(memory.tag, memory.size_gb, memory.installed, tr("Serve per cercare nei progetti e nella memoria: si aggiunge a un modello che risponde"))}
            </ul>
          </>
        ) : (
          <div className="flex flex-col gap-2">
            <p>{tr("Ollama non risponde. Installalo, avvialo e poi premi «Riprova».")}{" "}
              <a href="https://ollama.com/download" target="_blank" rel="noreferrer" className="text-primary underline underline-offset-2">{tr("Scarica Ollama")}</a>
            </p>
            <div className="flex gap-2">
              <Input aria-label={tr("Indirizzo di Ollama")} className="font-mono" value={address} onChange={(e) => setAddress(e.target.value)} />
              <Button variant="secondary" disabled={checking || !address.trim()} onClick={() => void retry()}>
                <RefreshCw className={cn(checking && "animate-spin")} /> {tr("Riprova")}
              </Button>
            </div>
            {problem ? <p role="alert" className="text-xs text-destructive">{problem}</p> : null}
          </div>
        )}
      </Card>
      <Card icon={<Cloud className="size-4 text-amber-400" />} title={tr("Nel cloud")}>
        <p className="text-muted-foreground">{tr("Più capaci, senza bisogno di un computer potente. Serve la chiave di un servizio, che di solito si paga a consumo. Auto chiede conferma prima di usarli.")}</p>
        {setup.cloud_models.length ? (
          <p className="flex items-center gap-1.5 text-emerald-400"><Check className="size-4" /> {setup.cloud_models.length === 1 ? tr("1 modello cloud pronto") : tr("{0} modelli cloud pronti", setup.cloud_models.length)}</p>
        ) : null}
        <Button variant="secondary" className="self-start" onClick={() => setAdding(true)}>{tr("Aggiungi un servizio cloud")}</Button>
      </Card>
      <p className="text-xs text-muted-foreground">
        {tr("Hai già ORKUZIO su un altro computer?")}{" "}
        <Link href="/settings/nodo" className="text-primary underline underline-offset-2">{tr("Usa i suoi modelli")}</Link>
      </p>
      {adding ? (
        <ProviderDialog
          initial={emptyForm(CLOUD_PRESET)}
          onClose={() => setAdding(false)}
          onSaved={async () => {
            setAdding(false);
            await onChanged();
          }}
        />
      ) : null}
    </div>
  );
}
