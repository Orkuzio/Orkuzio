"use client";

import { ArrowLeft, ArrowRight, Check, LoaderCircle } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { AppLogo } from "@/components/brand/app-logo";
import { Orco } from "@/components/brand/orco";
import { AccessSection } from "@/components/settings/access-section";
import { type Download, ModelsStep } from "@/components/setup/models-step";
import { ProjectStep } from "@/components/setup/project-step";
import { Button } from "@/components/ui/button";
import { tr } from "@/i18n";
import { LanguageSelect } from "@/i18n/language-select";
import { libraryApi, type Setup, setupApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const STEPS = [
  { id: "modelli", label: tr("Modelli"), title: tr("Con quali modelli vuoi lavorare?") },
  { id: "progetto", label: tr("Progetto"), title: tr("Su quale progetto lavori?") },
  { id: "accesso", label: tr("Accesso"), title: tr("Vuoi usare ORKUZIO da altri dispositivi?") },
  { id: "pronto", label: tr("Pronto"), title: tr("Tutto pronto") },
] as const;

/** Configurazione iniziale: si apre da sola in un'installazione nuova e si può saltare. Niente si
 *  scarica senza un clic; ogni scelta si cambia poi dalle impostazioni. */
export function SetupApp() {
  const router = useRouter();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [step, setStep] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  // I download stanno qui: continuano passando da un passo all'altro.
  const [downloads, setDownloads] = useState<Record<string, Download>>({});
  const aborts = useRef<Record<string, AbortController>>({});
  const [model, setModel] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setSetup(await setupApi.get());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        let current = await setupApi.get();
        // Ollama installato o avviato dopo ORKUZIO: i suoi modelli si leggono adesso.
        if (current.ollama.reachable && !current.local_models.length) {
          await setupApi.connectOllama().catch(() => {});
          current = await setupApi.get();
        }
        setSetup(current);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    })();
    const running = aborts.current;
    return () => Object.values(running).forEach((a) => a.abort());
  }, []);

  async function download(tag: string) {
    const abort = new AbortController();
    aborts.current[tag] = abort;
    const update = (value: Download) => setDownloads((d) => ({ ...d, [tag]: value }));
    update({ pct: null });
    let failed: string | null = null;
    let done = false;
    try {
      await libraryApi.pull(
        tag,
        (event) => {
          if (event.event === "progress") {
            const { completed, total } = event.data;
            if (completed && total) update({ pct: Math.round((completed / total) * 100) });
          } else if (event.event === "error") failed = event.data.message;
          else done = true;
        },
        abort.signal,
        false,
      );
      if (!done && !failed) failed = tr("Il download si è interrotto: riprova, riparte da dove era arrivato.");
    } catch (e) {
      if (!abort.signal.aborted) failed = e instanceof Error ? e.message : String(e);
    }
    delete aborts.current[tag];
    setDownloads((d) => {
      const next = { ...d };
      delete next[tag];
      return failed ? { ...next, [tag]: { pct: null, error: failed } } : next;
    });
    await load();
  }

  async function leave() {
    setLeaving(true);
    setError(null);
    try {
      await setupApi.finish(model);
      router.replace("/");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setLeaving(false);
    }
  }

  const running = Object.entries(downloads).filter(([, d]) => !d.error);
  const current = STEPS[step];
  const ready = Boolean(setup && setup.local_models.length + setup.cloud_models.length);

  return (
    <div className="flex h-dvh flex-col overflow-y-auto">
      <header className="flex items-center gap-3 px-6 py-4">
        <AppLogo className="size-8" />
        <span className="font-semibold tracking-wide">ORKUZIO</span>
        <LanguageSelect className="ml-auto w-36" />
        <Button variant="ghost" size="sm" disabled={leaving || !setup} onClick={() => void leave()}>{tr("Salta")}</Button>
      </header>
      <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-6 px-6 pt-4 pb-10">
        <ol className="flex flex-wrap gap-x-6 gap-y-2 text-sm" aria-label={tr("Passi")}>
          {STEPS.map((s, i) => (
            <li key={s.id} aria-current={i === step ? "step" : undefined} className={cn("flex items-center gap-2", i === step ? "font-medium" : "text-muted-foreground")}>
              <span className={cn("grid size-6 place-items-center rounded-full text-xs tabular-nums", i <= step ? "bg-primary text-primary-foreground" : "bg-muted")}>
                {i < step ? <Check className="size-3.5" /> : i + 1}
              </span>
              {s.label}
            </li>
          ))}
        </ol>
        <h1 className="text-2xl font-semibold tracking-tight">{current.title}</h1>
        {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
        {!setup ? (
          error ? <Button variant="secondary" className="self-start" onClick={() => void load()}>{tr("Riprova")}</Button> : <LoaderCircle className="size-5 animate-spin text-muted-foreground" />
        ) : current.id === "modelli" ? (
          <ModelsStep setup={setup} downloads={downloads} model={model} onModel={setModel} onDownload={(tag) => void download(tag)} onCancel={(tag) => aborts.current[tag]?.abort()} onChanged={load} />
        ) : current.id === "progetto" ? (
          <ProjectStep />
        ) : current.id === "accesso" ? (
          <>
            <p className="text-muted-foreground">{tr("È facoltativo: puoi farlo anche dopo, dalle Impostazioni.")}</p>
            <AccessSection />
          </>
        ) : (
          <div className="flex flex-col items-start gap-4">
            <Orco pose="coordina" className="h-44 w-auto max-w-full" />
            {ready ? (
              <p className="text-muted-foreground">{tr("Da qui in poi scrivi quello che ti serve: ORKUZIO sceglie il modello adatto. Trovi queste e altre scelte nelle Impostazioni.")}</p>
            ) : (
              <p className="text-amber-400">{tr("Non c'è ancora nessun modello: senza, ORKUZIO non può rispondere. Torna al primo passo o aggiungilo dopo dalle Impostazioni.")}</p>
            )}
          </div>
        )}
        {step > 0 && running.length ? (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <LoaderCircle className="size-4 animate-spin" />
            {running.map(([tag, d]) => `${tag}${d.pct != null ? ` ${d.pct}%` : ""}`).join(" · ")}
            {current.id === "pronto" ? <span>{tr("Aspetta la fine del download: uscendo si interrompe.")}</span> : null}
          </p>
        ) : null}
        <div className="mt-auto flex items-center gap-2 pt-4">
          {step > 0 ? <Button variant="ghost" onClick={() => setStep(step - 1)}><ArrowLeft /> {tr("Indietro")}</Button> : null}
          {step < STEPS.length - 1 ? (
            <Button className="ml-auto" disabled={!setup} onClick={() => setStep(step + 1)}>{tr("Avanti")} <ArrowRight /></Button>
          ) : (
            <Button className="ml-auto" disabled={leaving || running.length > 0} onClick={() => void leave()}>{tr("Inizia a usare ORKUZIO")}</Button>
          )}
        </div>
      </main>
    </div>
  );
}
