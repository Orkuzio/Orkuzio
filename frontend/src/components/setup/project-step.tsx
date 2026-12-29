"use client";

import { FolderGit2, FolderPlus } from "lucide-react";
import { useEffect, useState } from "react";

import { WORKSPACE_KEY } from "@/components/shell/app-shell";
import { Button } from "@/components/ui/button";
import { AddWorkspaceDialog } from "@/components/workspace/workspace-switcher";
import { tr } from "@/i18n";
import { api, type Workspace } from "@/lib/api";

/** Secondo passo: la cartella di un progetto. Quella aggiunta qui è già aperta nella chat. */
export function ProjectStep() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [adding, setAdding] = useState(false);
  useEffect(() => {
    api.workspaces().then(setWorkspaces, () => {});
  }, []);
  return (
    <div className="flex flex-col items-start gap-4 text-sm">
      <p className="text-base text-muted-foreground">{tr("ORKUZIO legge i file della cartella che scegli e propone modifiche, che applichi tu. Per una semplice chat puoi andare avanti.")}</p>
      {workspaces.length ? (
        <ul className="w-full divide-y divide-border rounded-xl border border-border bg-card" aria-label={tr("Progetti aggiunti")}>
          {workspaces.map((w) => (
            <li key={w.id} className="flex items-center gap-3 px-4 py-3">
              <FolderGit2 className="size-4 shrink-0 text-muted-foreground" />
              <span className="font-medium">{w.name}</span>
              <span className="min-w-0 truncate font-mono text-xs text-muted-foreground">{w.root_path}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <Button variant="secondary" onClick={() => setAdding(true)}><FolderPlus /> {workspaces.length ? tr("Aggiungi un altro progetto") : tr("Scegli la cartella")}</Button>
      <AddWorkspaceDialog
        open={adding}
        onOpenChange={setAdding}
        onCreated={(w) => {
          setAdding(false);
          setWorkspaces((list) => [...list, w]);
          window.localStorage.setItem(WORKSPACE_KEY, w.id);
        }}
      />
    </div>
  );
}
