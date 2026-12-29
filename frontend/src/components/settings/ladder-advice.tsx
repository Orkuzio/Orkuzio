"use client";

import { Lightbulb, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { type LadderHealth, ladderApi } from "@/lib/api";
import { tr } from "@/i18n";

const DISMISSED_KEY = "aiorch.ladder-advice.dismissed";
const short = (entry: string) => entry.replace(/^@[^/]+\//, "").replace("+think", " · ragiona");

/** L'app controlla da sola la scala Auto (modelli che non fanno chat, non installati, superati
 *  da altri, primo gradino lento) e propone la correzione: si applica con un clic. «Non ora»
 *  nasconde questa proposta finché la scala o la proposta non cambiano. */
export function LadderAdvice({ onApplied, className }: { onApplied?: () => void | Promise<void>; className?: string }) {
  const { confirm } = useConfirm();
  const [health, setHealth] = useState<LadderHealth | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(() =>
    typeof window === "undefined" ? null : window.localStorage.getItem(DISMISSED_KEY),
  );

  const load = useCallback(async () => {
    try {
      setHealth(await ladderApi.health());
    } catch {
      setHealth(null); // il controllo non è disponibile: nessun avviso, niente di rotto
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  if (!health || health.healthy) return null;
  // La proposta conta solo se c'è una correzione da applicare; altrimenti basta il testo dei
  // consigli: cambiare la scala non deve far ricomparire un avviso già chiuso.
  const proposal = health.ladder.join() !== health.current.join() ? health.ladder : null;
  const key = JSON.stringify([proposal, health.hints]);
  if (dismissed === key) return null;

  async function apply() {
    if (!health) return;
    const ok = await confirm({
      title: tr("Applicare la scala proposta?"),
      description: tr("Nuova scala Auto: {0}. I modelli tolti restano installati.", health.ladder.map(short).join(" → ")),
      confirmLabel: tr("Applica"),
    });
    if (!ok) return;
    try {
      await ladderApi.apply(health.current);
      setError(null);
      await onApplied?.();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      await load();
    }
  }

  return (
    <div
      role="status"
      aria-label={tr("Scala Auto da migliorare")}
      className={`flex flex-col gap-2 rounded-xl border border-amber-400/40 bg-amber-400/[0.06] px-3 py-2.5 text-sm ${className ?? ""}`}
    >
      <div className="flex items-start gap-2">
        <Lightbulb className="mt-0.5 size-4 shrink-0 text-amber-300" />
        <div className="min-w-0 flex-1">
          <p className="font-medium">{health.changed ? tr("La scala Auto si può migliorare") : tr("Suggerimenti sulla scala Auto")}</p>
          {health.changed ? (
            <>
              <ul className="mt-1 list-disc pl-4 text-xs text-muted-foreground">
                {health.issues.slice(0, 6).map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
                {health.issues.length > 6 ? <li>{tr("e altri")}{" "}{health.issues.length - 6}</li> : null}
              </ul>
              <p className="mt-1.5 text-xs">{tr("Proposta:")}{" "}<span className="font-mono">{health.ladder.map(short).join(" → ")}</span>
              </p>
            </>
          ) : null}
          {health.hints.length ? (
            <ul className="mt-1.5 list-disc pl-4 text-xs text-muted-foreground" aria-label={tr("Da decidere")}>
              {health.hints.map((hint) => (
                <li key={hint}>{hint}</li>
              ))}
              <li className="list-none">
                <Link href="/settings/provider" className="text-primary hover:underline">{tr("Provider di modelli")}</Link>{" "}
                ·{" "}
                <Link href="/settings/auto" className="text-primary hover:underline">{tr("Scala Auto")}</Link>
              </li>
            </ul>
          ) : null}
          {error ? <p className="mt-1 text-xs text-destructive">{error}</p> : null}
        </div>
        <button
          className="text-muted-foreground hover:text-foreground"
          aria-label={tr("Non ora")}
          title={tr("Non ora: torna se la scala o la proposta cambiano")}
          onClick={() => {
            window.localStorage.setItem(DISMISSED_KEY, key);
            setDismissed(key);
          }}
        >
          <X className="size-4" />
        </button>
      </div>
      {health.changed ? (
        <div className="pl-6">
          <Button size="sm" variant="secondary" onClick={() => void apply()}>{tr("Applica la proposta")}</Button>
        </div>
      ) : null}
    </div>
  );
}
