"use client";

import { Box, Clapperboard, Cloud, Image as ImageIcon, Images, Sparkles, Timer, Wand2 } from "lucide-react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Segmented } from "@/components/ui/segmented";
import { useMode } from "@/lib/mode";
import { VIDEO_CAPABILITY, type ImageQuality, type ModelInfo } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

export const SIZE_PRESETS = [
  { key: "1:1", label: tr("Quadrata"), width: 1024, height: 1024 },
  { key: "3:2", label: tr("Orizzontale 3:2"), width: 1216, height: 832 },
  { key: "2:3", label: tr("Verticale 2:3"), width: 832, height: 1216 },
  { key: "16:9", label: tr("Panoramica 16:9"), width: 1344, height: 768 },
  { key: "9:16", label: tr("Verticale 9:16"), width: 768, height: 1344 },
  { key: "1536x1024", label: tr("OpenAI orizzontale"), width: 1536, height: 1024 },
  { key: "1024x1536", label: tr("OpenAI verticale"), width: 1024, height: 1536 },
] as const;

export const QUALITY_LABELS: Record<ImageQuality, string> = {
  low: tr("Bassa"),
  medium: tr("Media"),
  high: tr("Alta"),
};

export type ImageSettings = {
  model: string;
  width: number;
  height: number;
  quality: ImageQuality;
  n: number;
  enhance?: boolean;
  /** Durata del video in secondi. */
  seconds?: number;
  /** Quanto cambiare l'immagine da modificare (0.05-1). */
  strength?: number;
  /** Maschera caricata (allegato): solo quella zona viene ridisegnata. */
  maskId?: string;
  maskUrl?: string;
};

export const STRENGTHS = [
  { value: 0.4, label: tr("Ritocco"), hint: tr("Cambia poco: colori, luce, dettagli") },
  {
    value: 0.7,
    label: tr("Medio"),
    hint: tr("Mantiene la composizione, cambia lo stile o gli elementi"),
  },
  { value: 0.9, label: tr("Forte"), hint: tr("Riprende solo l'idea generale") },
] as const;

/** Nome leggibile: senza "@provider/" né l'estensione del file (modelli ComfyUI). */
export const shortName = (name: string) =>
  (name.startsWith("@") ? name.slice(name.indexOf("/") + 1) : name).replace(
    /\.(safetensors|gguf|ckpt)$/,
    "",
  );

/** Modello proposto se l'utente non ne ha scelto uno: prima i più rapidi su una GPU da 16 GB
 * (Z-Image Turbo, poi SDXL), Flux per ultimo perché pesa più della VRAM. */
export const isVideoModel = (model?: ModelInfo) => Boolean(model?.capabilities.includes(VIDEO_CAPABILITY));

export function preferredImageModel(
  models: ModelInfo[],
  saved?: string | null,
): string {
  if (saved && models.some((m) => m.name === saved)) return saved;
  const rank = (name: string) => {
    const lower = name.toLowerCase();
    if (isVideoModel(models.find((m) => m.name === name))) return 9; // mai per caso: ci mette minuti
    if (lower.includes("z_image") || lower.includes("z-image")) return 0;
    if (lower.includes("flux")) return 3;
    return lower.includes("@comfyui/") ? 1 : 2;
  };
  return [...models].sort((a, b) => rank(a.name) - rank(b.name))[0]?.name ?? "";
}

export function presetFor(width: number, height: number): string {
  return (
    SIZE_PRESETS.find((p) => p.width === width && p.height === height)?.key ??
    "custom"
  );
}

/** Modello, dimensioni, qualità e numero di immagini per la modalità Immagine. */
export function ImageControls({
  value,
  models,
  onChange,
  disabledReason,
  editing = false,
}: {
  value: ImageSettings;
  models: ModelInfo[];
  onChange: (value: ImageSettings) => void;
  disabledReason?: (model: ModelInfo) => string | null;
  /** C'è un'immagine da modificare: le dimensioni vengono da lei, conta quanto cambiarla. */
  editing?: boolean;
}) {
  const preset = presetFor(value.width, value.height);
  const current = models.find((m) => m.name === value.model);
  // Modelli che modificano seguendo l'istruzione (Qwen-Image 2.1), non img2img.
  const instruct = Boolean(current?.capabilities.includes("image_edit"));
  const video = isVideoModel(current);
  const instructModel = video
    ? undefined
    : models.find((m) => m.capabilities.includes("image_edit") && disabledReason?.(m) == null);
  const usable = models.filter((m) => disabledReason?.(m) == null);
  // I video sono sperimentali: in Base non si propongono, ma se il modello scelto ne fa (o è
  // l'unico) i comandi restano.
  const showVideo = useMode() === "expert" || video;
  const videoModel = showVideo ? usable.find(isVideoModel) : undefined;
  const switchTo = (toVideo: boolean) => {
    if (toVideo === video) return;
    const name = toVideo
      ? videoModel?.name
      : preferredImageModel(usable.filter((m) => !isVideoModel(m)));
    if (name) update({ model: name });
  };
  const update = (patch: Partial<ImageSettings>) =>
    onChange({ ...value, ...patch });

  if (!models.length) {
    return (
      <p className="px-4 pt-3 text-xs text-amber-400">{tr("Nessun modello per generare immagini: aggiungi ComfyUI o un provider con un modello «genera immagini» nelle impostazioni.")}</p>
    );
  }

  const strength = value.strength ?? 0.7;
  const enhance = value.enhance ?? true;
  const sized = !editing || video;

  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-2 border-b border-border px-3 py-3 text-xs">
      {videoModel ? (
        <Segmented
          label={tr("Cosa generare")}
          value={video ? "video" : "image"}
          onChange={(v) => switchTo(v === "video")}
          options={[
            { value: "image", label: tr("Immagine"), icon: <ImageIcon /> },
            { value: "video", label: tr("Video (sperimentale)"), icon: <Clapperboard />, hint: tr("Sperimentale. Un video richiede alcuni minuti, di più se supera i 5 secondi") },
          ]}
        />
      ) : null}

      <Select value={value.model} onValueChange={(v) => v && update({ model: String(v) })}>
        <SelectTrigger size="sm" className="max-w-64 font-medium" aria-label={tr("Modello per immagini")}>
          {current?.remote ? <Cloud className="text-amber-400" /> : <Box className="text-muted-foreground" />}
          <SelectValue>{value.model ? shortName(value.model) : tr("Modello")}</SelectValue>
        </SelectTrigger>
        <SelectContent className="w-auto min-w-(--anchor-width)" alignItemWithTrigger={false} side="top">
          {models.filter((m) => showVideo || !isVideoModel(m)).map((m) => {
            const reason = disabledReason?.(m) ?? null;
            return (
              <SelectItem key={m.name} value={m.name} disabled={reason !== null}>
                {m.remote ? <Cloud className="text-amber-400" /> : null}
                {shortName(m.name)}
                <span className="text-muted-foreground">{reason ?? m.provider}</span>
              </SelectItem>
            );
          })}
        </SelectContent>
      </Select>

      {sized ? (
        <Select
          value={preset}
          onValueChange={(key) => {
            const found = SIZE_PRESETS.find((p) => p.key === key);
            if (found) update({ width: found.width, height: found.height });
            else if (key === "custom") update({});
          }}
        >
          <SelectTrigger size="sm" className="font-medium" aria-label={tr("Dimensioni")} title={`${value.width}×${value.height}`}>
            <RatioIcon width={value.width} height={value.height} />
            <SelectValue>
              {preset === "custom" ? `${value.width}×${value.height}` : preset.includes(":") ? preset : preset.replace("x", "×")}
            </SelectValue>
          </SelectTrigger>
          <SelectContent className="w-auto min-w-64" alignItemWithTrigger={false} side="top">
            {SIZE_PRESETS.map((p) => (
              <SelectItem key={p.key} value={p.key}>
                <RatioIcon width={p.width} height={p.height} />
                {p.label}
                <span className="ml-auto text-muted-foreground tabular-nums">
                  {p.width}×{p.height}
                </span>
              </SelectItem>
            ))}
            <SelectItem value="custom">{tr("Personalizzata…")}</SelectItem>
          </SelectContent>
        </Select>
      ) : null}

      {sized && preset === "custom" ? (
        <span className="flex items-center gap-1 text-muted-foreground">
          {(["width", "height"] as const).map((side, i) => (
            <span key={side} className="flex items-center gap-1">
              {i ? "×" : null}
              <input
                type="number"
                min={256}
                max={2048}
                step={64}
                value={value[side]}
                aria-label={side === "width" ? tr("Larghezza") : tr("Altezza")}
                onChange={(e) => update({ [side]: Number(e.target.value) || 1024 })}
                className="h-8 w-20 rounded-full bg-control px-3 text-foreground tabular-nums outline-none focus-visible:ring-2 focus-visible:ring-ring/70"
              />
            </span>
          ))}
        </span>
      ) : null}

      <Segmented
        label={tr("Qualità")}
        value={value.quality}
        onChange={(quality) => update({ quality })}
        options={(Object.keys(QUALITY_LABELS) as ImageQuality[]).map((q) => ({
          value: q,
          label: QUALITY_LABELS[q],
          hint: q === "high" ? tr("Più passi di generazione: più dettaglio, più lenta") : tr("Qualità {0}", QUALITY_LABELS[q].toLowerCase()),
        }))}
      />

      {editing && !instruct && !video ? (
        <Segmented
          label={tr("Quanto cambiarla")}
          value={strength}
          onChange={(v) => update({ strength: v })}
          options={STRENGTHS.map((s) => ({ value: s.value as number, label: s.label, hint: s.hint }))}
        />
      ) : null}

      <Select
        value={String(video ? (value.seconds ?? 3) : value.n)}
        onValueChange={(v) => v && update(video ? { seconds: Number(v) } : { n: Number(v) })}
      >
        <SelectTrigger size="sm" className="font-medium tabular-nums" aria-label={video ? tr("Durata del video") : tr("Numero di immagini")}>
          {video ? <Timer className="text-muted-foreground" /> : <Images className="text-muted-foreground" />}
          <SelectValue>{video ? `${value.seconds ?? 3} s` : `×${value.n}`}</SelectValue>
        </SelectTrigger>
        <SelectContent className="w-auto min-w-40" alignItemWithTrigger={false} side="top">
          {(video ? [2, 3, 4, 5, 10, 15, 20] : [1, 2, 3, 4]).map((n) => (
            <SelectItem key={n} value={String(n)}>
              {video ? (n > 5 ? tr("{0} secondi · {1} segmenti", n, n / 5) : tr("{0} secondi", n)) : n === 1 ? tr("1 immagine") : tr("{0} immagini", n)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      <button
        type="button"
        aria-pressed={enhance}
        onClick={() => update({ enhance: !enhance })}
        title={tr("Un modello locale riscrive la tua richiesta in inglese, più dettagliata, prima di generare. Solo per i modelli di immagini locali.")}
        className={cn(
          "flex h-8 items-center gap-1.5 rounded-full px-3 font-medium ring-1 transition-colors outline-none ring-inset focus-visible:ring-2 focus-visible:ring-ring/70",
          enhance ? "bg-primary/10 text-foreground ring-primary/45" : "text-muted-foreground ring-white/10 hover:text-foreground",
        )}
      >
        <Sparkles className={cn("size-3.5", enhance && "text-primary")} />{tr("Migliora il prompt")}</button>

      {editing && instruct ? (
        <span
          className="flex h-8 items-center gap-1.5 px-1 text-muted-foreground"
          title={tr("Il modello legge l'istruzione e cambia solo quello che chiedi (es. «aggiungi la neve sul tetto»)")}
        >
          <Wand2 className="size-3.5 text-primary" />{" "}{tr("Segue l'istruzione")}</span>
      ) : null}
      {editing && !instruct && instructModel ? (
        <button
          type="button"
          onClick={() => update({ model: instructModel.name })}
          className="flex h-8 items-center gap-1.5 rounded-full px-3 text-muted-foreground ring-1 ring-white/10 transition-colors ring-inset hover:text-foreground"
          title={tr("Questo modello cambia stile e atmosfera; quello su istruzione esegue richieste precise")}
        >
          <Wand2 className="size-3.5 text-primary" />{" "}{tr("Usa")}{" "}{shortName(instructModel.name)}{" "}{tr("(su istruzione)")}</button>
      ) : null}
    </div>
  );
}

/** Il formato disegnato: si sceglie con l'occhio prima che con i numeri. */
function RatioIcon({ width, height }: { width: number; height: number }) {
  const scale = 14 / Math.max(width, height);
  return (
    <span className="grid size-4 shrink-0 place-items-center" aria-hidden>
      <span className="rounded-[3px] border-[1.5px] border-current opacity-70" style={{ width: width * scale, height: height * scale }} />
    </span>
  );
}
