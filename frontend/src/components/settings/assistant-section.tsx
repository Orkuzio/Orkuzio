"use client";

import { LoaderCircle, Sparkles } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type AssistantSettings, assistantApi } from "@/lib/api";
import { tr } from "@/i18n";

/** Assistente proattivo: spento finché non lo accendi; propone, non agisce da solo. */
export function AssistantSection() {
  const [settings, setSettings] = useState<AssistantSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    void assistantApi.get().then((d) => setSettings(d.settings));
  }, []);

  async function save(change: Partial<AssistantSettings>) {
    setMessage(null);
    try {
      setSettings(await assistantApi.save(change));
    } catch (e) {
      setMessage(e instanceof Error ? e.message : String(e));
    }
  }

  if (!settings) return <LoaderCircle className="size-5 animate-spin text-muted-foreground" />;
  return (
    <section className="flex flex-col gap-4 text-sm">
      <p className="text-muted-foreground">{tr("Se acceso, ogni giorno prepara un briefing di cosa merita attenzione: lavori del tavolo fermi o in errore, azioni esterne con esito incerto, modifiche in attesa, routine e lavori falliti, risultati non verificati, attività ferme e decisioni da rivedere. Non fa niente da solo: le azioni (riprendere un lavoro, applicare una modifica) partono solo da un tuo clic, con le approvazioni di sempre.")}</p>
      <label className="flex items-center gap-3 rounded-lg border border-border bg-card p-3">
        <input
          type="checkbox"
          className="size-4 accent-[var(--primary)]"
          checked={settings.enabled}
          onChange={(e) => void save({ enabled: e.target.checked })}
          aria-label={tr("Assistente proattivo attivo")}
        />
        <span className="flex flex-col">
          <span className="font-medium">{settings.enabled ? tr("Acceso") : tr("Spento")}</span>
          <span className="text-xs text-muted-foreground">
            {settings.enabled ? tr("Briefing ogni giorno alle {0}.", settings.at_time) : tr("Spento per impostazione predefinita.")}
          </span>
        </span>
      </label>
      <div className="flex flex-wrap items-end gap-4">
        <label className="flex flex-col gap-1">
          <span className="text-xs font-medium text-muted-foreground">{tr("Ora del briefing")}</span>
          <Input
            type="time"
            className="w-32"
            value={settings.at_time}
            onChange={(e) => e.target.value && void save({ at_time: e.target.value })}
            aria-label={tr("Ora del briefing")}
          />
        </label>
        <label className="flex items-center gap-2 pb-2">
          <input
            type="checkbox"
            className="size-4 accent-[var(--primary)]"
            checked={settings.post_to_chat}
            onChange={(e) => void save({ post_to_chat: e.target.checked })}
          />{tr("Scrivilo anche nella chat «Assistente · briefing»")}</label>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Button
          size="sm"
          variant="secondary"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setMessage(null);
            try {
              const briefing = await assistantApi.generate();
              setMessage(tr("Briefing pronto: {0} voci. Lo trovi nell'Attività.", briefing.items.length));
            } catch (e) {
              setMessage(e instanceof Error ? e.message : String(e));
            } finally {
              setBusy(false);
            }
          }}
        >
          {busy ? <LoaderCircle className="animate-spin" /> : <Sparkles />}{" "}{tr("Prepara il briefing adesso")}</Button>
        <Link href="/activity" className="text-xs text-muted-foreground hover:underline">{tr("Apri l'Attività")}</Link>
      </div>
      {message ? <p className="text-xs text-muted-foreground">{message}</p> : null}
    </section>
  );
}
