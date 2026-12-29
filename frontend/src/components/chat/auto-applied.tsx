"use client";

import { Check, LoaderCircle, Undo2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { api, type Proposal } from "@/lib/api";
import { tr } from "@/i18n";

/** Sotto la risposta: le modifiche applicate da sole, con un solo pulsante per annullarle. */
export function AutoApplied({ proposals, onReverted }: { proposals: Proposal[]; onReverted: (list: Proposal[]) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const applied = proposals.filter((p) => p.status === "applied");
  const files = new Set(proposals.map((p) => p.path)).size;
  const where = files === 1 ? "1 file" : tr("{0} file", files);

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" role="status">
      <Check className="size-3.5 text-primary" />
      <span>
        {applied.length
          ? tr("Modifiche applicate da sole in {0}: i test passano.", where)
          : tr("Modifiche in {0} annullate.", where)}
      </span>
      {applied.length ? (
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setError(null);
            try {
              onReverted(await api.revertProposals(applied.map((p) => p.id)));
            } catch (e) {
              setError(e instanceof Error ? e.message : String(e));
            } finally {
              setBusy(false);
            }
          }}
        >
          {busy ? <LoaderCircle className="animate-spin" /> : <Undo2 />}{" "}{tr("Annulla tutto")}</Button>
      ) : null}
      {error ? <span className="text-destructive">{error}</span> : null}
    </div>
  );
}
