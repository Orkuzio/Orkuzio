"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { integrationsApi, type McpAccess } from "@/lib/api";
import { tr } from "@/i18n";

const PLACEHOLDER = tr("IL_TUO_TOKEN");

function vsCodeConfig(url: string, token: string) {
  const server = { type: "http", url, headers: { Authorization: `Bearer ${token}` }, tools: ["*"] };
  return JSON.stringify({ mcpServers: { aiorch: server } }, null, 2);
}

function Snippet({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col items-start gap-1.5">
      <pre aria-label={label} className="w-full overflow-x-auto rounded-lg border border-border bg-background p-3 text-xs select-all">
        {text}
      </pre>
      {/* Senza HTTPS su un altro computer gli appunti non ci sono: si seleziona il testo. */}
      <Button
        size="sm"
        variant="ghost"
        onClick={() => void navigator.clipboard?.writeText(text).then(() => setCopied(true))}
      >
        {copied ? tr("Copiato") : tr("Copia")}
      </Button>
    </div>
  );
}

/** Abilita il server MCP e spiega come collegarlo a VS Code (e a Claude Code). */
export function VsCodeSection() {
  const [access, setAccess] = useState<McpAccess | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    integrationsApi.mcp().then(setAccess, (e: Error) => setError(e.message));
  }, []);

  async function run(action: () => Promise<McpAccess>) {
    setError(null);
    try {
      const result = await action();
      setAccess(result);
      if (result.token) setToken(result.token);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  if (!access) return error ? <p className="text-sm text-destructive">{error}</p> : null;
  const shown = token ?? PLACEHOLDER;
  return (
    <section className="flex flex-col gap-4 text-sm">
      <p className="text-muted-foreground">{tr("Permette agli assistenti di VS Code di cercare nel codice, leggere file e usare i ricordi dell'orchestratore. Ciò che leggono va al loro modello nel cloud: i workspace «solo locale» restano esclusi.")}</p>
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-card p-3">
        <span className="mr-auto font-medium">{access.enabled ? tr("Integrazione attiva") : tr("Integrazione spenta")}</span>
        {access.enabled ? (
          <>
            <Button size="sm" variant="ghost" onClick={() => void run(integrationsApi.newMcpToken)}>{tr("Nuovo token")}</Button>
            <Button size="sm" variant="ghost" onClick={() => void run(() => integrationsApi.setMcp(false))}>{tr("Spegni")}</Button>
          </>
        ) : (
          <Button size="sm" onClick={() => void run(() => integrationsApi.setMcp(true))}>{tr("Abilita")}</Button>
        )}
      </div>
      {error ? <p className="text-destructive">{error}</p> : null}

      {access.enabled ? (
        <>
          {token ? (
            <div className="flex flex-col gap-1">
              <p className="font-medium">{tr("Il tuo token (si vede solo adesso)")}</p>
              <Snippet label={tr("Token")} text={token} />
            </div>
          ) : (
            <p className="text-muted-foreground">{tr("Il token è già stato generato e non si può rileggere. Se l'hai perso, premi «Nuovo token»: quello di prima smette di valere.")}</p>
          )}

          <h3 className="font-medium">{tr("Guida: VS Code")}</h3>
          <ol className="flex list-decimal flex-col gap-3 pl-5">
            <li>{tr("Apri (o crea) il file")}{" "}<code>~/.copilot/mcp-config.json</code>{tr(", su Windows")}{" "}
              <code>%USERPROFILE%\.copilot\mcp-config.json</code>{tr(". Vale per tutti i progetti e resta fuori dai repository.")}</li>
            <li>{tr("Incolla questa configurazione. Se il file ha già altri server, aggiungi solo il blocco")}{" "}
              <code>aiorch</code>.
              <Snippet label={tr("Configurazione per VS Code")} text={vsCodeConfig(access.url, shown)} />
            </li>
            <li>{tr("Riavvia VS Code, apri la chat in modalità agente e, se lo chiede, avvia il server")}{" "}
              <code>aiorch</code>.
            </li>
            <li>{tr("Scrivi «elenca i workspace di aiorch»: devono comparire quelli non «solo locale».")}</li>
          </ol>

          <h3 className="font-medium">Claude Code</h3>
          <Snippet
            label={tr("Comando per Claude Code")}
            text={`claude mcp add --transport http --scope user aiorch ${access.url} --header "Authorization: Bearer ${shown}"`}
          />

          <h3 className="font-medium">{tr("Se non funziona")}</h3>
          <ul className="list-disc pl-5 text-muted-foreground">
            <li>{tr("401: il token non è quello attuale.")}</li>
            <li>{tr("403: l'integrazione è spenta.")}</li>
            <li>{tr("Connessione rifiutata: ORKUZIO non è avviato su questo computer.")}</li>
          </ul>
        </>
      ) : null}
    </section>
  );
}
