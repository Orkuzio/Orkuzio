"use client";

import { useState } from "react";

import { ImageControls, type ImageSettings, preferredImageModel } from "@/components/chat/image-controls";
import { Button } from "@/components/ui/button";
import type { ImageDefaults, ModelInfo } from "@/lib/api";
import { tr } from "@/i18n";

/** Valori proposti nella modalità Immagine della chat. */
export function ImagesSection({
  defaults,
  models,
  onSave,
}: {
  defaults: ImageDefaults;
  models: ModelInfo[];
  onSave: (defaults: ImageDefaults) => Promise<void>;
}) {
  const [draft, setDraft] = useState<ImageSettings>({
    ...defaults,
    model: preferredImageModel(models, defaults.model),
  });
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">{tr("Valori proposti quando nella chat attivi «Genera un'immagine»; si possono cambiare a ogni richiesta. La qualità corrisponde ai passi di generazione per i modelli locali (ComfyUI) ed è passata direttamente ai servizi che la supportano (es. OpenAI).")}</p>
      </div>
      <div className="rounded-lg border border-border bg-card">
        <ImageControls value={draft} models={models} onChange={(v) => { setDraft(v); setSaved(false); }} />
      </div>
      <div className="flex items-center justify-end gap-3">
        {saved ? <span className="text-xs text-muted-foreground">{tr("Salvato")}</span> : null}
        <Button
          size="sm"
          disabled={saving || !models.length}
          onClick={async () => {
            setSaving(true);
            try {
              await onSave({ ...draft, model: draft.model || null });
              setSaved(true);
            } finally {
              setSaving(false);
            }
          }}
        >{tr("Salva i valori predefiniti")}</Button>
      </div>
    </section>
  );
}
