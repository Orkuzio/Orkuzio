"use client";

import { BellRing, LoaderCircle, Play, RefreshCw, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { type AssistantSettings, assistantApi, type Briefing, type BriefingItem } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const DOT: Record<BriefingItem["priority"], string> = {
  alta: "bg-destructive",
  media: "bg-amber-400",
  bassa: "bg-sky-400",
  info: "bg-muted-foreground",
};

/** Briefing dell'assistente proattivo: compare solo se è acceso (o se ne hai chiesto uno). */
export function AssistantPanel({ onChanged }: { onChanged: () => void }) {
  const [settings, setSettings] = useState<AssistantSettings | null>(null);
  const [briefing, setBriefing] = useState<Briefing | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const data = await assistantApi.get();
    setSettings(data.settings);
    setBriefing(data.briefing);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load().catch(() => setSettings(null));
  }, [load]);

  async function act(key: string, action: () => Promise<unknown>) {
    setBusy(key);
    setError(null);
    try {
      await action();
      setBriefing(await assistantApi.generate());
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  if (!settings || (!settings.enabled && !briefing)) return null;
  return (
    <section className="flex flex-col gap-2" aria-label={tr("Assistente")}>
      <h2 className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
        <BellRing className="size-4 text-primary" />{" "}{tr("Assistente")}{briefing?.items.length ? (
          <span className="rounded-full bg-primary/15 px-2 text-xs text-primary">{briefing.items.length}</span>
        ) : null}
        <span className="ml-auto flex items-center gap-2 text-xs font-normal">
          {briefing ? (
            <span>{new Date(briefing.generated_at).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" })}</span>
          ) : null}
          <Button size="xs" variant="ghost" disabled={busy !== null} onClick={() => void act("refresh", async () => {})}>
            {busy === "refresh" ? <LoaderCircle className="animate-spin" /> : <RefreshCw />}{" "}{tr("Aggiorna")}</Button>
        </span>
      </h2>
      {!settings.enabled ? (
        <p className="text-xs text-muted-foreground">{tr("Assistente spento: questo è l'ultimo briefing chiesto a mano.")}{" "}
          <Link href="/settings/assistente" className="hover:underline">{tr("Accendilo")}</Link>
        </p>
      ) : null}
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
      {!briefing ? (
        <p className="rounded-xl border border-dashed border-border/60 px-4 py-3 text-sm text-muted-foreground">{tr("Nessun briefing ancora: arriva all'ora scelta, o premi «Aggiorna».")}</p>
      ) : briefing.items.length === 0 ? (
        <p className="rounded-xl border border-dashed border-border/60 px-4 py-3 text-sm text-muted-foreground">{tr("Niente che richieda attenzione.")}</p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {briefing.items.map((item, i) => (
            <li key={`${item.kind}-${i}`} className="flex items-start gap-3 rounded-xl border border-border/60 bg-card/60 px-4 py-2.5 text-sm">
              <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", DOT[item.priority])} title={tr("Priorità {0}", item.priority)} />
              <span className="flex min-w-0 flex-1 flex-col">
                {item.link ? (
                  <Link href={item.link} className="font-medium hover:underline">
                    {item.title}
                  </Link>
                ) : (
                  <span className="font-medium">{item.title}</span>
                )}
                {item.detail ? <span className="text-xs break-words text-muted-foreground">{item.detail}</span> : null}
              </span>
              {item.action?.kind === "resume_run" ? (
                <span className="flex shrink-0 gap-1">
                  <Button
                    size="xs"
                    variant="secondary"
                    disabled={busy !== null}
                    onClick={() => void act(`r${i}`, () => assistantApi.resumeRun(item.action!.team_id, item.action!.run_id))}
                  >
                    {busy === `r${i}` ? <LoaderCircle className="animate-spin" /> : <Play />}{" "}{tr("Riprendi")}</Button>
                  <Button
                    size="xs"
                    variant="ghost"
                    title={tr("Non mostrarlo più")}
                    disabled={busy !== null}
                    onClick={() => void act(`d${i}`, () => assistantApi.dismiss(item.action!.run_id))}
                  >
                    <X />{" "}{tr("Ignora")}</Button>
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
