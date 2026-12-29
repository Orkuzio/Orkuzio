"use client";

import { LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { AssistantSection } from "@/components/settings/assistant-section";
import { LimitsSection } from "@/components/settings/limits-section";
import { AutoSimple } from "@/components/settings/auto-simple";
import { AutoSection } from "@/components/settings/auto-section";
import { BenchmarkCard } from "@/components/settings/benchmark-card";
import { LadderAdvice } from "@/components/settings/ladder-advice";
import { ModelLibrarySection } from "@/components/settings/model-library";
import { ImagesSection } from "@/components/settings/images-section";
import { MemorySection } from "@/components/settings/memory-section";
import { WorkSection } from "@/components/settings/work-section";
import { AccessSection } from "@/components/settings/access-section";
import { VsCodeSection } from "@/components/settings/vscode-section";
import { NodeSection } from "@/components/settings/node-section";
import { EvalSection } from "@/components/settings/eval-section";
import { McpSection } from "@/components/settings/mcp-section";
import { ProvidersSection } from "@/components/settings/providers-section";
import { ResetSection } from "@/components/settings/reset-section";
import { UpdatesSection } from "@/components/settings/updates-section";
import { SpecialistsSection } from "@/components/settings/specialists-section";
import { SECTIONS, type SettingsSection } from "@/components/settings/sections";
import {
  api,
  type AutoSettings,
  type ImageDefaults,
  type MemorySettings,
  type ModelInfo,
  type Provider,
} from "@/lib/api";
import { useMode } from "@/lib/mode";
import { tr } from "@/i18n";




export function SettingsApp({ section }: { section: SettingsSection }) {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [auto, setAuto] = useState<AutoSettings | null>(null);
  const [imageModels, setImageModels] = useState<ModelInfo[]>([]);
  const [imageDefaults, setImageDefaults] = useState<ImageDefaults | null>(
    null,
  );
  const [memory, setMemory] = useState<MemorySettings | null>(null);
  const [embeddingModels, setEmbeddingModels] = useState<ModelInfo[]>([]);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const [p, m, a, im, id] = await Promise.all([
        api.providers(),
        api.models(),
        api.autoSettings(),
        api.imageModels(),
        api.imageDefaults(),
      ]);
      setProviders(p);
      setModels(m.models);
      setAuto(a);
      setImageModels(im.models);
      setImageDefaults(id);
      setError(null);
      // L'indice può non essere disponibile (Qdrant spento): il resto funziona comunque.
      const [mem, emb] = await Promise.all([
        api.memorySettings(),
        api.embeddingModels(),
      ]).catch(() => [null, null]);
      setMemory(mem);
      setEmbeddingModels(emb?.models ?? []);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    // Caricamento iniziale: i setState avvengono dopo l'await.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  const expert = useMode() === "expert";
  const ready = providers !== null && auto !== null;
  const current = SECTIONS.find((x) => x.id === section) ?? SECTIONS[0];

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-4xl px-6 py-8">
        <div className="flex min-w-0 flex-col gap-10">
          <header className="flex items-center gap-3">
            <div>
              <p className="text-xs font-medium text-muted-foreground">{tr("Impostazioni")}</p>
              <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
                <current.icon className="size-5 text-primary" /> {current.label}
              </h1>
              {"experimental" in current ? <p className="mt-1 text-xs text-amber-400">{tr("Sperimentale: può cambiare o non funzionare sempre.")}</p> : null}
            </div>
          </header>

          {error ? (
            <p className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
              {error}
            </p>
          ) : null}

          {!ready ? (
            <LoaderCircle className="size-5 animate-spin text-muted-foreground" />
          ) : (
            <>
              {section === "provider" ? (
                <div>
                  <ProvidersSection providers={providers} onChanged={reload} />
                </div>
              ) : null}
              {section === "auto" ? (
                <div>
                  {expert ? (
                    <>
                      <AutoSection
                        key={`${auto.ladder.join("|")}|${auto.cloud_budget_tokens}|${auto.verify_answers}|${auto.cloud_unlimited}|${auto.judge_goal}|${auto.monthly_limit_usd}`}
                        settings={auto}
                        models={models}
                        providerNames={Object.fromEntries(providers.map((p) => [p.slug, p.name]))}
                        onSave={async (body) => {
                          setAuto(await api.saveAutoSettings(body));
                        }}
                      />
                      <LadderAdvice
                        key={auto.ladder.join("|")}
                        className="mt-6"
                        onApplied={async () => setAuto(await api.autoSettings())}
                      />
                    </>
                  ) : (
                    <AutoSimple
                      settings={auto}
                      models={models}
                      onSave={async (body) => {
                        setAuto(await api.saveAutoSettings(body));
                      }}
                    />
                  )}
                  <div className="mt-10">
                    <ModelLibrarySection
                      auto={auto}
                      onSaveAuto={async (body) => {
                        setAuto(await api.saveAutoSettings(body));
                      }}
                    />
                  </div>
                  {expert ? (
                    <div className="mt-10">
                      {/* Ricaricata a ogni cambio della scala: l'ordine proposto parte da quella salvata. */}
                      <BenchmarkCard key={auto.ladder.join("|")} onApplied={reload} />
                    </div>
                  ) : null}
                </div>
              ) : null}
              {section === "memoria" ? (
                <div>
                  {memory ? (
                    <MemorySection
                      key={JSON.stringify(memory)}
                      settings={memory}
                      embeddingModels={embeddingModels}
                      chatModels={models}
                      onSave={async (body) => {
                        setMemory(await api.saveMemorySettings(body));
                      }}
                    />
                  ) : null}
                </div>
              ) : null}
              {section === "specialisti" ? (
                <div>
                  <SpecialistsSection />
                </div>
              ) : null}
              {section === "mcp" ? (
                <div>
                  <McpSection />
                </div>
              ) : null}
              {section === "nodo" ? (
                <div>
                  <NodeSection />
                </div>
              ) : null}
              {section === "vscode" ? (
                <div>
                  <VsCodeSection />
                </div>
              ) : null}
              {section === "comandi" ? (
                <div>
                  <WorkSection />
                </div>
              ) : null}
              {section === "limiti" ? (
                <div>
                  <LimitsSection />
                </div>
              ) : null}
              {section === "assistente" ? (
                <div>
                  <AssistantSection />
                </div>
              ) : null}
              {section === "immagini" ? (
                <div>
                  {imageDefaults ? (
                    <ImagesSection
                      key={`${imageModels.map((m) => m.name).join("|")}`}
                      defaults={imageDefaults}
                      models={imageModels}
                      onSave={async (body) => {
                        setImageDefaults(await api.saveImageDefaults(body));
                      }}
                    />
                  ) : null}
                </div>
              ) : null}
              {section === "accesso" ? (
                <div>
                  <AccessSection />
                </div>
              ) : null}
              {section === "aggiornamenti" ? (
                <div className="px-6 py-6">
                  <UpdatesSection />
                </div>
              ) : null}
              {section === "valutazione" ? (
                <div>
                  <EvalSection />
                </div>
              ) : null}
              {section === "reset" ? (
                <div>
                  <ResetSection />
                </div>
              ) : null}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
