"use client";

import { Bug, FolderPlus, ListChecks, ScanSearch } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { AddWorkspaceDialog } from "@/components/workspace/workspace-switcher";
import { tr } from "@/i18n";
import type { Workspace } from "@/lib/api";

const STARTERS = [
  {
    label: tr("Analizza il progetto"),
    icon: ScanSearch,
    prompt: tr("Analizza questo progetto: a cosa serve, com'è organizzato, che tecnologie usa e da dove conviene partire per capirlo."),
  },
  {
    label: tr("Trova problemi"),
    icon: Bug,
    prompt: tr("Cerca problemi in questo progetto: errori, casi non gestiti e rischi di sicurezza. Elenca i più importanti con file e riga, senza modificare niente."),
  },
  {
    label: tr("Pianifica una modifica"),
    icon: ListChecks,
    prompt: tr("Prepara un piano, senza ancora toccare i file, per questa modifica:") + " ",
  },
];

/** Da dove cominciare in una chat vuota: la richiesta finisce nel campo, da rivedere e inviare.
 *  Senza un progetto, l'unico passo utile è aprirne uno. */
export function Starters({
  workspace,
  onPrompt,
  onWorkspace,
}: {
  workspace: Workspace | null;
  onPrompt: (text: string) => void;
  onWorkspace: (workspace: Workspace) => void;
}) {
  const [adding, setAdding] = useState(false);
  return (
    <div className="mt-4 flex flex-wrap gap-2">
      {workspace ? (
        STARTERS.map(({ label, icon: Icon, prompt }) => (
          <Button key={label} variant="secondary" onClick={() => onPrompt(prompt)}>
            <Icon /> {label}
          </Button>
        ))
      ) : (
        <Button variant="secondary" onClick={() => setAdding(true)}>
          <FolderPlus /> {tr("Apri un progetto")}
        </Button>
      )}
      <AddWorkspaceDialog
        open={adding}
        onOpenChange={setAdding}
        onCreated={(w) => {
          setAdding(false);
          onWorkspace(w);
        }}
      />
    </div>
  );
}
