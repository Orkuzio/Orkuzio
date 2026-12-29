"use client";

import { LoaderCircle, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { tr } from "@/i18n";
import { type Updates, updatesApi } from "@/lib/api";
import { desktop, type DesktopUpdate } from "@/lib/desktop";

const BOX = "flex flex-col gap-3 rounded-lg border border-border bg-card p-4";

const FAILED = {
  none: tr("Non c'è ancora un file da installare per questo computer: riprova più tardi."),
  download: tr("Non riesco a scaricare l'aggiornamento. Controlla la connessione e riprova."),
  install: tr("L'aggiornamento non è riuscito: i tuoi dati sono intatti."),
};

/** Versione installata, novità e aggiornamento. Niente si installa senza un clic. */
export function UpdatesSection() {
  const [data, setData] = useState<Updates | null>(null);
  const [busy, setBusy] = useState(false);
  const [asked, setAsked] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<DesktopUpdate>({ phase: "idle" });

  async function run(action: () => Promise<Updates>) {
    setBusy(true);
    setError(null);
    try {
      setData(await action());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    updatesApi.get().then(setData, (e: Error) => setError(e.message));
    const bridge = desktop();
    void bridge?.updateState().then(setProgress);
    return bridge?.onUpdate(setProgress);
  }, []);

  if (!data) return error ? <p role="alert" className="text-sm text-destructive">{error}</p> : <LoaderCircle className="size-5 animate-spin text-muted-foreground" />;
  const bridge = data.kind === "desktop" ? desktop() : undefined;
  const working = progress.phase !== "idle" && progress.phase !== "error";

  async function install() {
    // Il conto dei lavori si rilegge adesso: la pagina può essere aperta da un pezzo.
    const now = await updatesApi.get().catch(() => data);
    setData(now);
    if (now?.busy && !asked) {
      setAsked(true);
      return;
    }
    void bridge?.update();
  }

  return (
    <section className="flex flex-col gap-4 text-sm">
      <div className={BOX}>
        <div className="flex flex-wrap items-center gap-3">
          <p className="mr-auto">
            {tr("Versione installata")}{" "}<span className="font-medium tabular-nums">{data.version ?? tr("sconosciuta")}</span>
          </p>
          <Button size="sm" variant="secondary" disabled={busy || working} onClick={() => void run(updatesApi.checkNow)}>
            <RefreshCw className={busy ? "animate-spin" : undefined} /> {tr("Controlla adesso")}
          </Button>
        </div>
        {error ?? data.error ? <p role="alert" className="text-destructive">{error ?? data.error}</p> : null}
        {!data.available && !data.error && (data.check || data.latest) ? (
          <p className="text-muted-foreground">{data.latest ? tr("Hai l'ultima versione.") : tr("Non ci sono ancora versioni pubblicate.")}</p>
        ) : null}
      </div>

      {data.available && data.latest ? (
        <div className={BOX}>
          <p className="text-base font-medium">{tr("È disponibile ORKUZIO {0}", data.latest)}</p>
          {data.notes ? <p className="max-h-72 overflow-y-auto whitespace-pre-wrap text-muted-foreground">{data.notes}</p> : null}
          {bridge ? (
            <>
              {data.busy && asked ? <p role="alert" className="text-amber-400">{tr("C'è un lavoro al tavolo in corso: aggiornando si interrompe. Puoi aspettare che finisca, o premere di nuovo per procedere.")}</p> : null}
              {progress.error ? <p role="alert" className="text-destructive">{FAILED[progress.error]}</p> : null}
              <Button className="self-start" disabled={working} onClick={() => void install()}>
                {working ? <LoaderCircle className="animate-spin" /> : null}
                {progress.phase === "downloading" ? tr("Scarico… {0}%", progress.percent ?? 0) : progress.phase === "installing" ? tr("Riavvio…") : progress.phase === "checking" ? tr("Avvio…") : tr("Aggiorna e riavvia")}
              </Button>
              <p className="text-xs text-muted-foreground">{tr("Prima di aggiornare i dati se ne salva una copia sul computer.")}</p>
            </>
          ) : data.kind === "docker" ? (
            <>
              <p>{tr("Sul computer dove è installato, apri il terminale e scrivi:")}</p>
              <code className="self-start rounded bg-muted px-2 py-1 select-all">orkuzio update</code>
            </>
          ) : data.kind === "desktop" ? (
            <p>{tr("Per aggiornare apri l'app ORKUZIO sul computer dove è installata.")}</p>
          ) : null}
          {data.url ? <a href={data.url} target="_blank" rel="noreferrer" className="self-start text-primary underline underline-offset-2">{tr("Apri la pagina della versione")}</a> : null}
        </div>
      ) : null}

      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1 accent-[var(--primary)]" checked={data.check} disabled={busy} onChange={(e) => void run(() => updatesApi.set(e.target.checked))} />
        <span>
          {tr("Cerca nuove versioni da solo")}
          <span className="block text-muted-foreground">{tr("ORKUZIO chiede a GitHub qual è l'ultima versione, al massimo ogni 12 ore. Non invia dati tuoi e non installa niente senza un clic.")}</span>
        </span>
      </label>
    </section>
  );
}
