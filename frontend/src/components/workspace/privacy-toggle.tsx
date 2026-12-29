"use client";

import { Cloud, Lock } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { Hint } from "@/components/ui/hint";
import { api, type Workspace } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

/** Solo locale / anche cloud per il workspace: un clic per cambiare (verso il cloud con conferma). */
export function PrivacyToggle({
  workspace,
  onUpdated,
  labelled,
}: {
  workspace: Workspace;
  onUpdated: (w: Workspace) => void;
  /** Con la scritta accanto all'icona (dove c'è spazio). */
  labelled?: boolean;
}) {
  const { confirm } = useConfirm();
  const local = workspace.privacy_policy === "local_only";

  return (
    <Hint
      label={
        local
          ? tr("Solo locale: il codice non lascia questa macchina. Clic per ammettere anche i modelli cloud.")
          : tr("Anche cloud: i modelli remoti possono leggere file e conversazioni. Clic per tornare solo locale.")
      }
    >
      <Button
        variant={labelled ? "outline" : "ghost"}
        size={labelled ? "default" : "icon-sm"}
        aria-label={local ? tr("Workspace solo locale") : tr("Workspace aperto al cloud")}
        className={cn(local ? "text-primary" : "text-muted-foreground")}
        onClick={async () => {
          if (local) {
            const ok = await confirm({
              title: tr("Ammettere i modelli cloud?"),
              description: (
                <>{tr("In «")}{workspace.name}{tr("» anche i modelli remoti (Claude, Gemini, :cloud…) potranno leggere i file e le conversazioni. Si può tornare solo locale in qualsiasi momento.")}</>
              ),
              confirmLabel: tr("Ammetti il cloud"),
            });
            if (!ok) return;
          }
          onUpdated(await api.updateWorkspace(workspace.id, { privacy_policy: local ? "cloud_allowed" : "local_only" }));
        }}
      >
        {local ? <Lock /> : <Cloud />}
        {labelled ? <span className="text-foreground">{local ? tr("Locale") : "Cloud"}</span> : null}
      </Button>
    </Hint>
  );
}
