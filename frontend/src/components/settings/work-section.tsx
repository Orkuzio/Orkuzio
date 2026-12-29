"use client";

import { Box, Globe } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type CommandSettings, type WebSettings, workApi } from "@/lib/api";
import { tr } from "@/i18n";

const PROVIDERS: [WebSettings["provider"], string, string][] = [
  ["none", tr("Spenta"), tr("Gli agenti Research non hanno strumenti web.")],
  ["searxng", "SearXNG", tr("Il tuo SearXNG (anche in locale), con il formato JSON attivo.")],
  ["brave", "Brave Search", tr("Chiave da api-dashboard.search.brave.com.")],
  ["tavily", "Tavily", tr("Chiave da app.tavily.com.")],
];

export function WorkSection() {
  const [commands, setCommands] = useState<CommandSettings | null>(null);
  const [allowText, setAllowText] = useState("");
  const [web, setWeb] = useState<WebSettings | null>(null);
  const [webDraft, setWebDraft] = useState<{ provider: WebSettings["provider"]; url: string; key: string }>({
    provider: "none",
    url: "",
    key: "",
  });
  const [saved, setSaved] = useState<string | null>(null);

  useEffect(() => {
    void workApi.commandSettings().then((c) => {
      setCommands(c);
      setAllowText(c.allowlist.join("\n"));
    });
    void workApi.webSettings().then((w) => {
      setWeb(w);
      setWebDraft({ provider: w.provider, url: w.url, key: "" });
    });
  }, []);

  if (!commands || !web) return null;
  const provider = PROVIDERS.find(([p]) => p === webDraft.provider);

  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">{tr("Gli agenti Coding, Debug e DevOps possono lanciare test e comandi sul workspace. Con la sandbox girano in un container Docker su una copia del progetto, con le modifiche proposte già applicate e senza rete: quelli della lista partono da soli, gli altri aspettano la tua approvazione. Senza sandbox girano sui tuoi file: solo quelli della lista, e solo dopo che li approvi. Pipe, redirezioni e «&&» funzionano solo con la shell nella sandbox, se la permetti.")}</p>
      </div>

      <div className="grid gap-4 rounded-lg border border-border bg-card p-3 text-sm sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="allowlist" className="font-medium">{tr("Comandi ammessi")}{" "}<span className="font-normal text-muted-foreground">{tr("(uno per riga, «*» = una parola qualsiasi)")}</span>
          </label>
          <textarea
            id="allowlist"
            className="min-h-40 rounded-md border border-border bg-background p-2 font-mono text-xs"
            value={allowText}
            onChange={(e) => setAllowText(e.target.value)}
          />
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1 accent-[var(--primary)]"
              checked={commands.sandbox}
              onChange={(e) => setCommands({ ...commands, sandbox: e.target.checked })}
            />
            <span>
              <span className="flex items-center gap-1.5">
                <Box className="size-3.5" />{" "}{tr("Esegui nella sandbox Docker")}<span
                  className={`rounded px-1.5 py-0.5 text-[11.5px] ${
                    commands.sandbox_available ? "bg-primary/15 text-primary" : "bg-muted text-muted-foreground"
                  }`}
                >
                  {commands.sandbox_available ? tr("Docker attivo") : tr("Docker non raggiungibile")}
                </span>
              </span>
              <span className="block text-xs text-muted-foreground">
                {commands.sandbox_available
                  ? tr("Copia isolata, senza rete, con limiti di CPU e memoria. Le dipendenze si installano una volta.")
                  : tr("Senza Docker i comandi girano direttamente nel workspace, con lista e approvazione.")}
              </span>
            </span>
          </label>
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1 accent-[var(--primary)]"
              checked={commands.sandbox_all ?? true}
              onChange={(e) => setCommands({ ...commands, sandbox_all: e.target.checked })}
            />
            <span>{tr("Nella sandbox esegui tutti i comandi senza chiedere")}<span className="block text-xs text-muted-foreground">{tr("Girano su una copia del progetto, senza rete e con limiti: i tuoi file non cambiano. Spento, chiede per quelli fuori dalla lista.")}</span>
            </span>
          </label>
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1 accent-[var(--primary)]"
              disabled={!commands.sandbox}
              checked={commands.sandbox_shell ?? false}
              onChange={(e) => setCommands({ ...commands, sandbox_shell: e.target.checked })}
            />
            <span>{tr("Permetti una shell nella sandbox")}<span className="block text-xs text-muted-foreground">{tr("L’agente può combinare comandi e fare piccoli esperimenti sulla copia. I file che scrive così non arrivano al progetto. Senza Docker resta spenta.")}</span>
            </span>
          </label>
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1 accent-[var(--primary)]"
              checked={commands.auto_approve}
              onChange={(e) => setCommands({ ...commands, auto_approve: e.target.checked })}
            />
            <span>{tr("Approva da sé i comandi ammessi anche fuori dalla sandbox")}<span className="block text-xs text-muted-foreground">{tr("Più veloce, ma girano sui tuoi file senza chiederti.")}</span>
            </span>
          </label>
          <Button
            size="sm"
            className="self-start"
            onClick={async () => {
              const next = await workApi.saveCommandSettings({
                allowlist: allowText.split("\n").map((l) => l.trim()).filter(Boolean),
                auto_approve: commands.auto_approve,
                sandbox: commands.sandbox,
                sandbox_all: commands.sandbox_all ?? true,
                sandbox_shell: commands.sandbox_shell ?? false,
              });
              setCommands(next);
              setAllowText(next.allowlist.join("\n"));
              setSaved(tr("Comandi salvati"));
            }}
          >{tr("Salva i comandi")}</Button>
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="flex items-center gap-1.5 font-medium">
            <Globe className="size-3.5" />{" "}{tr("Ricerca web (agenti Research)")}</span>
          <select
            className="h-8 rounded-md border border-border bg-background px-2"
            value={webDraft.provider}
            onChange={(e) => setWebDraft({ ...webDraft, provider: e.target.value as WebSettings["provider"] })}
            aria-label={tr("Servizio di ricerca")}
          >
            {PROVIDERS.map(([p, label]) => (
              <option key={p} value={p}>
                {label}
              </option>
            ))}
          </select>
          <p className="text-xs text-muted-foreground">{provider?.[2]}</p>
          {webDraft.provider === "searxng" ? (
            <Input placeholder="http://127.0.0.1:8888" value={webDraft.url} onChange={(e) => setWebDraft({ ...webDraft, url: e.target.value })} />
          ) : null}
          {webDraft.provider === "brave" || webDraft.provider === "tavily" ? (
            <Input
              type="password"
              autoComplete="off"
              placeholder={web.has_key ? tr("chiave impostata — lascia vuoto per non cambiarla") : tr("chiave API")}
              value={webDraft.key}
              onChange={(e) => setWebDraft({ ...webDraft, key: e.target.value })}
            />
          ) : null}
          <p className="text-xs text-muted-foreground">{tr("Gli agenti leggono solo pagine pubbliche: indirizzi locali e della rete di casa sono bloccati.")}</p>
          <Button
            size="sm"
            className="self-start"
            onClick={async () => {
              const next = await workApi.saveWebSettings({
                provider: webDraft.provider,
                url: webDraft.url,
                ...(webDraft.key ? { api_key: webDraft.key } : {}),
              });
              setWeb(next);
              setWebDraft({ ...webDraft, key: "" });
              setSaved(tr("Ricerca web salvata"));
            }}
          >{tr("Salva la ricerca web")}</Button>
        </div>
      </div>
      {saved ? <p className="-mt-2 text-xs text-emerald-400">{saved}</p> : null}
    </section>
  );
}
