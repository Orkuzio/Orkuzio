"use client";

import { Wand2 } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { type Team, teamApi, type TableChange } from "@/lib/api";
import { tr } from "@/i18n";

const VERB: Record<TableChange["action"], string> = {
  add: tr("aggiungi"),
  seat: tr("rimetti al tavolo"),
  rest: tr("metti a riposo"),
};

/** Il tavolo non è adatto al progetto (un altro stack): propone come sistemarlo, un clic. */
export function TableProposal({ team, onApplied }: { team: Team; onApplied: (t: Team) => void }) {
  const [changes, setChanges] = useState<TableChange[]>([]);
  const [busy, setBusy] = useState(false);
  const signature = `${team.id}:${team.workspace_id}:${team.agents.map((a) => `${a.id}${a.seated}`).join()}`;

  useEffect(() => {
    let current = true;
    teamApi.tableProposal(team.id).then(
      (found) => current && setChanges(found),
      () => current && setChanges([]),
    );
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);

  if (!changes.length) return null;
  return (
    <div role="status" className="mt-3 flex flex-wrap items-center gap-3 rounded-xl bg-muted/50 px-4 py-3 text-sm">
      <Wand2 className="size-4 shrink-0 text-primary" />
      <p className="min-w-0 flex-1">
        <span className="font-medium">{tr("Il tavolo si può adattare al progetto:")}{" "}</span>
        {changes.map((c) => `${VERB[c.action]} ${c.name} (${c.reason})`).join("; ")}.
      </p>
      <Button
        size="sm"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            onApplied(await teamApi.applyTableProposal(team.id));
            setChanges([]);
          } finally {
            setBusy(false);
          }
        }}
      >{tr("Adatta il tavolo")}</Button>
    </div>
  );
}
