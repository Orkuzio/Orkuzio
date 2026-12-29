"use client";

import { FileCheck2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { Hint } from "@/components/ui/hint";
import { api, type Workspace } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

/** Applica da sé le modifiche della chat quando i test passano (accenderlo chiede conferma). */
export function AutoApplyToggle({ workspace, onUpdated }: { workspace: Workspace; onUpdated: (w: Workspace) => void }) {
  const { confirm } = useConfirm();
  const on = workspace.auto_apply ?? false;

  return (
    <Hint
      label={
        on
          ? tr("Le modifiche si applicano da sole se i test passano. Clic per tornare ad approvarle.")
          : tr("Le modifiche aspettano la tua approvazione. Clic per applicarle da sole se i test passano.")
      }
    >
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={tr("Applica da sé le modifiche se i test passano")}
        aria-pressed={on}
        className={cn(on ? "text-primary" : "text-muted-foreground")}
        onClick={async () => {
          if (!on) {
            const ok = await confirm({
              title: tr("Applicare le modifiche da sole?"),
              description: (
                <>{tr("In «")}{workspace.name}{tr("» le modifiche della chat finiranno nei file senza chiederti, ma solo se tutti i test passano nella sandbox e il controllo sull’obiettivo non trova niente. Restano da approvare se la chat ha letto pagine web o servizi esterni, se cambiano test che c’erano già o file nascosti. Potrai annullarle insieme.")}</>
              ),
              confirmLabel: tr("Applica da sole"),
            });
            if (!ok) return;
          }
          onUpdated(await api.updateWorkspace(workspace.id, { auto_apply: !on }));
        }}
      >
        <FileCheck2 />
      </Button>
    </Hint>
  );
}
