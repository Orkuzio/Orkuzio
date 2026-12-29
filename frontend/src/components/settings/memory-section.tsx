"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { MemorySettings, ModelInfo } from "@/lib/api";
import { tr } from "@/i18n";

const TOGGLES: [keyof MemorySettings, string, string][] = [
  [
    "auto_index",
    tr("Indicizza i workspace da solo"),
    tr("All'apertura e quando i file cambiano (solo quelli cambiati). Rispetta .gitignore; salta node_modules, file generati e lockfile."),
  ],
  [
    "project_context",
    tr("Contesto del progetto nelle risposte"),
    tr("Per ogni domanda nella chat di un workspace mette nel prompt i pezzi di codice pertinenti, con file e righe. Gli agenti hanno anche lo strumento «semantic_search»."),
  ],
  [
    "long_term_memory",
    tr("Memoria a lungo termine"),
    tr("Quando una conversazione resta ferma per un po', un modello locale ne estrae fatti, decisioni, problemi e soluzioni, con entità e relazioni (pagina Memoria). Il profilo e le preferenze sono sempre nel contesto."),
  ],
  [
    "conversation_memory",
    tr("Ricorda le conversazioni passate"),
    tr("Le risposte diventano cercabili e quelle pertinenti tornano nelle nuove chat. Solo dallo stesso workspace o da chat senza workspace: ciò che dici in un workspace solo locale non finisce altrove."),
  ],
];

export function MemorySection({
  settings,
  embeddingModels,
  chatModels,
  onSave,
}: {
  settings: MemorySettings;
  embeddingModels: ModelInfo[];
  /** Modelli per l'estrazione dei ricordi (solo locali: leggono le conversazioni). */
  chatModels: ModelInfo[];
  onSave: (body: MemorySettings) => Promise<void>;
}) {
  const [draft, setDraft] = useState(settings);
  const [saving, setSaving] = useState(false);
  const dirty = JSON.stringify(draft) !== JSON.stringify(settings);
  const options = [...new Set([settings.embedding_model, ...embeddingModels.map((m) => m.name)])];
  const remote = embeddingModels.find((m) => m.name === draft.embedding_model)?.remote;

  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">{tr("Il codice dei workspace e le conversazioni diventano cercabili per significato (embedding in Qdrant) e per parole esatte. Così le risposte trovano i file giusti senza che tu li nomini.")}</p>
      </div>

      <div className="flex flex-col gap-3 rounded-lg border border-border bg-card p-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{tr("Modello di embedding")}</span>
          <Select value={draft.embedding_model} onValueChange={(v) => setDraft({ ...draft, embedding_model: String(v) })}>
            <SelectTrigger className="w-72" aria-label={tr("Modello di embedding")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {options.map((name) => (
                <SelectItem key={name} value={name}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {remote ? (
            <span className="text-xs text-amber-400">{tr("remoto: non usato nei workspace solo locali")}</span>
          ) : null}
        </div>
        <p className="-mt-1 text-xs text-muted-foreground">{tr("Cambiandolo, l'indice di ogni workspace viene rifatto da capo. Compaiono qui i modelli con capability «embedding» scelti tra i provider (es. bge-m3 di Ollama).")}</p>
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{tr("Modello per estrarre i ricordi")}</span>
          <Select value={draft.extraction_model} onValueChange={(v) => setDraft({ ...draft, extraction_model: String(v) })}>
            <SelectTrigger className="w-72" aria-label={tr("Modello per estrarre i ricordi")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[...new Set([settings.extraction_model, ...chatModels.filter((m) => !m.remote).map((m) => m.name)])].map((name) => (
                <SelectItem key={name} value={name}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{tr("Ricordi nuovi")}</span>
          <Select value={draft.review_mode ?? "confirm"} onValueChange={(v) => setDraft({ ...draft, review_mode: v as typeof draft.review_mode })}>
            <SelectTrigger className="w-80" aria-label={tr("Revisione dei ricordi nuovi")}>
              <SelectValue>
                {{ confirm: tr("Da confermare prima di usarli"), use: tr("Usati subito, ma da rivedere"), off: tr("Usati subito, senza revisione") }[draft.review_mode ?? "confirm"]}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="confirm">{tr("Da confermare prima di usarli")}</SelectItem>
              <SelectItem value="use">{tr("Usati subito, ma da rivedere")}</SelectItem>
              <SelectItem value="off">{tr("Usati subito, senza revisione")}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <p className="-mt-1 text-xs text-muted-foreground">{tr("Vale per i ricordi estratti dalle conversazioni e per quelli salvati dagli agenti: si rivedono nella pagina Memoria. Ogni giorno un controllo li verifica col codice dei workspace, unisce i doppioni e archivia quelli mai usati.")}</p>
        {TOGGLES.map(([key, label, hint]) => (
          <label key={key} className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1 accent-[var(--primary)]"
              checked={Boolean(draft[key])}
              onChange={(e) => setDraft({ ...draft, [key]: e.target.checked })}
            />
            <span>
              <span className="font-medium">{label}</span>
              <span className="block text-xs text-muted-foreground">{hint}</span>
            </span>
          </label>
        ))}
        <div className="flex justify-end">
          <Button
            size="sm"
            disabled={!dirty || saving}
            onClick={async () => {
              setSaving(true);
              try {
                await onSave(draft);
              } finally {
                setSaving(false);
              }
            }}
          >{tr("Salva")}</Button>
        </div>
      </div>
    </section>
  );
}
