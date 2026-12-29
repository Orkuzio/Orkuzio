"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { tr } from "@/i18n";
import { type Setup, setupApi } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Senza modelli ORKUZIO non può rispondere: dice cosa scaricare su questo computer e porta alla
 *  guida (su un host, al collegamento col server). Se un modello c'è, non mostra niente. */
export function NoModels({ className }: { className?: string }) {
  const router = useRouter();
  const [setup, setSetup] = useState<Setup | null>(null);
  useEffect(() => {
    setupApi.get().then(setSetup, () => {});
  }, []);
  if (!setup || setup.local_models.length + setup.cloud_models.length) return null;
  const best = setup.starters.find((s) => s.recommended);
  return (
    <section aria-label={tr("Nessun modello")} className={cn("flex flex-col items-start gap-3 rounded-xl border border-amber-400/40 bg-amber-400/5 p-4 text-sm", className)}>
      <p className="text-base font-medium">{tr("Manca un modello: senza, ORKUZIO non può rispondere")}</p>
      {setup.host ? (
        <>
          <p className="text-muted-foreground">{tr("Il server a cui sei collegato non offre modelli. Aggiungili sul server e poi aggiorna l'elenco, oppure scollegati per usare quelli di questo computer.")}</p>
          <Button onClick={() => router.push("/settings/nodo")}>{tr("Apri il collegamento al server")}</Button>
        </>
      ) : (
        <>
          <p className="text-muted-foreground">
            {best ? tr("Per questo computer consigliamo {0} ({1} GB): gratis e privato.", best.tag, best.size_gb) : null}{" "}
            {setup.ollama.reachable ? null : tr("Serve Ollama, che ora non risponde: la guida ti aiuta a installarlo.")}{" "}
            {tr("In alternativa puoi collegare un servizio cloud.")}
          </p>
          <Button onClick={() => router.push("/benvenuto")}>{tr("Scegli i modelli")}</Button>
        </>
      )}
    </section>
  );
}
