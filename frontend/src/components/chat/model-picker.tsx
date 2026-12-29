"use client";

import { Cloud, HardDrive, Sparkles } from "lucide-react";

import { shortName } from "@/components/chat/image-controls";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { AUTO_MODEL, type ModelInfo } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

export type ModelSource = "auto" | "local" | "cloud";

const SOURCE_LABELS: Record<ModelSource, string> = { auto: "Auto", local: tr("Locale"), cloud: "Cloud" };
const LAST_KEY = (source: ModelSource) => `aiorch.model.${source}`;
const LAST_OF_PROVIDER = (provider: string) => `aiorch.model.provider.${provider}`;

export function sourceOf(model: string, models: ModelInfo[]): ModelSource {
  if (model === AUTO_MODEL) return "auto";
  return models.find((m) => m.name === model)?.remote ? "cloud" : "local";
}

/** Prima da dove (Auto, Locale, Cloud), poi il provider (solo se quella sorgente ne ha più di
 * uno), poi il modello di quel provider. Con Auto il resto non c'è: sceglie il sistema. */
export function ModelPicker({
  value,
  models,
  providerNames,
  cloudDisabledReason,
  unavailableReason,
  preferred = [],
  wrap = false,
  onChange,
}: {
  value: string;
  models: ModelInfo[];
  providerNames: Record<string, string>;
  /** Motivo per cui il cloud non si può usare (es. workspace solo locale). */
  cloudDisabledReason?: string | null;
  unavailableReason: (model: ModelInfo) => string | null;
  /** Ordine di preferenza (la scala di Auto): il primo usabile è la scelta iniziale. */
  preferred?: string[];
  /** Nelle finestre strette le tendine vanno a capo invece di schiacciarsi. */
  wrap?: boolean;
  onChange: (model: string) => void;
}) {
  const source = sourceOf(value, models);
  const inSource = (s: ModelSource) => models.filter((m) => (s === "cloud" ? m.remote : !m.remote));
  const usable = (m: ModelInfo) => unavailableReason(m) === null;

  /** Tra i candidati: l'ultimo usato (chiave data), poi l'ordine della scala Auto, poi il primo. */
  function pickFrom(candidates: ModelInfo[], lastKey: string) {
    const last = window.localStorage.getItem(lastKey);
    const byPreference = preferred
      .map((ref) => candidates.find((m) => m.name === ref.replace(/\+think$/, "") && usable(m)))
      .find(Boolean);
    return candidates.find((m) => m.name === last && usable(m)) ?? byPreference ?? candidates.find(usable) ?? candidates[0];
  }

  function chooseSource(next: ModelSource) {
    if (next === source) return;
    if (next === "auto") return onChange(AUTO_MODEL);
    const pick = pickFrom(inSource(next), LAST_KEY(next));
    if (pick) onChange(pick.name);
  }

  function chooseProvider(slug: string) {
    const pick = pickFrom(models.filter((m) => m.provider === slug), LAST_OF_PROVIDER(slug));
    if (pick) chooseModel(pick.name);
  }

  function chooseModel(name: string) {
    window.localStorage.setItem(LAST_KEY(sourceOf(name, models)), name);
    const provider = models.find((m) => m.name === name)?.provider;
    if (provider) window.localStorage.setItem(LAST_OF_PROVIDER(provider), name);
    onChange(name);
  }

  const providers = source === "auto" ? [] : [...new Set(inSource(source).map((m) => m.provider))];
  const provider = models.find((m) => m.name === value)?.provider ?? providers[0] ?? "";
  const providerModels = models.filter((m) => m.provider === provider);
  const counts = { local: inSource("local").length, cloud: inSource("cloud").length };
  const SourceIcon = source === "cloud" ? Cloud : source === "local" ? HardDrive : Sparkles;

  return (
    <div className={cn("flex min-w-0 items-center gap-2", wrap && "flex-wrap")}>
      <Select value={source} onValueChange={(v) => v && chooseSource(v as ModelSource)}>
        <SelectTrigger className="w-32 shrink-0 @max-3xl:w-auto @max-3xl:*:data-[slot=select-value]:hidden" aria-label={tr("Sorgente del modello")}>
          <SourceIcon className={source === "cloud" ? "text-amber-400" : source === "auto" ? "text-agent" : "text-emerald-400"} />
          <SelectValue>{SOURCE_LABELS[source]}</SelectValue>
        </SelectTrigger>
        <SelectContent className="min-w-72">
          <SelectItem value="auto">
            <Sparkles className="text-agent" />
            Auto
            <span className="text-muted-foreground">{tr("sceglie e scala da solo")}</span>
          </SelectItem>
          <SelectItem value="local" disabled={!counts.local}>
            <HardDrive />{tr("Locale")}<span className="text-muted-foreground">
              {counts.local ? tr("{0} modelli", counts.local) : tr("nessun modello")}
            </span>
          </SelectItem>
          <SelectItem value="cloud" disabled={!counts.cloud || Boolean(cloudDisabledReason)}>
            <Cloud className="text-amber-400" />
            Cloud
            <span className="text-muted-foreground">
              {cloudDisabledReason ?? (counts.cloud ? tr("{0} modelli", counts.cloud) : tr("nessun provider cloud"))}
            </span>
          </SelectItem>
        </SelectContent>
      </Select>

      {source !== "auto" && providers.length > 1 ? (
        <Select value={provider} onValueChange={(v) => v && chooseProvider(String(v))}>
          <SelectTrigger className="w-40 min-w-24 shrink" aria-label="Provider">
            <SelectValue placeholder="Provider">{providerNames[provider] ?? provider}</SelectValue>
          </SelectTrigger>
          <SelectContent className="max-h-[70vh]">
            {providers.map((slug) => (
              <SelectItem key={slug} value={slug}>
                {providerNames[slug] ?? slug}
                <span className="text-muted-foreground">{models.filter((m) => m.provider === slug).length}</span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : null}

      {source !== "auto" ? (
        <Select value={value} onValueChange={(v) => v && chooseModel(String(v))}>
          <SelectTrigger className="w-56 min-w-24 shrink" aria-label={tr("Modello")}>
            <SelectValue placeholder={tr("Modello")}>{shortName(value)}</SelectValue>
          </SelectTrigger>
          <SelectContent className="max-h-[70vh]">
            {providerModels.map((m) => {
              const reason = unavailableReason(m);
              return (
                <SelectItem key={m.name} value={m.name} disabled={reason !== null}>
                  {shortName(m.name)}
                  <span className="text-muted-foreground">{reason ?? m.parameter_size ?? ""}</span>
                </SelectItem>
              );
            })}
          </SelectContent>
        </Select>
      ) : null}
    </div>
  );
}
