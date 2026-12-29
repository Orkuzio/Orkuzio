"use client";

import { FolderGit2, Lock, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { FolderPicker } from "@/components/workspace/folder-picker";
import { api, type PrivacyPolicy, type Workspace } from "@/lib/api";
import { useConfirm } from "@/components/ui/confirm";
import { tr } from "@/i18n";

const NONE = "__none__";

type Props = {
  workspaces: Workspace[];
  activeId: string | null;
  onSelect: (id: string | null) => void;
  onCreated: (workspace: Workspace) => void;
  onRemoved: (id: string) => void;
};

export function WorkspaceSwitcher({ workspaces, activeId, onSelect, onCreated, onRemoved }: Props) {
  const { confirm } = useConfirm();
  const [dialogOpen, setDialogOpen] = useState(false);
  const active = workspaces.find((w) => w.id === activeId) ?? null;

  return (
    <div className="flex items-center gap-1 px-3 pb-3">
      <Select
        value={activeId ?? NONE}
        onValueChange={(value) => {
          if (value === "__add__") setDialogOpen(true);
          else onSelect(value === NONE || value == null ? null : String(value));
        }}
      >
        <SelectTrigger className="h-9 min-w-0 flex-1" aria-label="Workspace">
          <FolderGit2 className="size-4 text-muted-foreground" />
          <SelectValue>{active ? active.name : tr("Nessun workspace")}</SelectValue>
        </SelectTrigger>
        <SelectContent className="w-auto min-w-(--anchor-width) max-w-[min(22rem,90vw)]" alignItemWithTrigger={false} align="start">
          <SelectItem value={NONE}>{tr("Nessun workspace (solo chat)")}</SelectItem>
          {workspaces.length ? <SelectSeparator /> : null}
          {workspaces.map((w) => (
            <SelectItem key={w.id} value={w.id}>
              {w.name}
              {w.privacy_policy === "local_only" ? <Lock className="text-muted-foreground" /> : null}
            </SelectItem>
          ))}
          <SelectSeparator />
          <SelectItem value="__add__">
            <Plus />{" "}{tr("Aggiungi workspace…")}</SelectItem>
        </SelectContent>
      </Select>
      {active ? (
        <Button
          variant="ghost"
          size="icon-sm"
          title={tr("Rimuovi il workspace (i file restano dove sono)")}
          onClick={async () => {
            const ok = await confirm({
              title: tr("Rimuovere il workspace?"),
              description: <>{tr("«")}{active.name}{tr("» esce dall'elenco con il suo indice. I file su disco non vengono toccati.")}</>,
              confirmLabel: tr("Rimuovi"),
              destructive: true,
            });
            if (!ok) return;
            await api.removeWorkspace(active.id);
            onRemoved(active.id);
          }}
        >
          <Trash2 />
        </Button>
      ) : null}
      <AddWorkspaceDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        onCreated={(w) => {
          setDialogOpen(false);
          onCreated(w);
        }}
      />
    </div>
  );
}

export function AddWorkspaceDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (workspace: Workspace) => void;
}) {
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [policy, setPolicy] = useState<PrivacyPolicy>("local_only");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const workspace = await api.createWorkspace({
        name: name.trim() || path.replace(/\/+$/, "").split("/").pop() || "workspace",
        root_path: path.trim(),
        privacy_policy: policy,
      });
      setName("");
      setPath("");
      onCreated(workspace);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <form onSubmit={submit} className="flex flex-col gap-4">
          <DialogHeader>
            <DialogTitle>{tr("Aggiungi workspace")}</DialogTitle>
            <DialogDescription>{tr("Una cartella di progetto sul server. L'assistente potrà leggerla e proporre modifiche, che applichi tu.")}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-2">
            <Label>{tr("Cartella")}</Label>
            {open ? <FolderPicker value={path} onChange={setPath} /> : null}
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="ws-name">{tr("Nome")}</Label>
            <Input
              id="ws-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={path ? tr("Predefinito: {0}", path.split("/").pop()) : tr("Predefinito: il nome della cartella")}
            />
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="mb-2 text-sm font-medium">{tr("Modelli ammessi")}</legend>
            {(
              [
                ["local_only", tr("Solo locali"), tr("Il codice non lascia mai questa macchina.")],
                ["cloud_allowed", tr("Anche cloud"), tr("Permette i modelli :cloud e, in futuro, Claude/GPT/Gemini.")],
              ] as const
            ).map(([value, label, hint]) => (
              <label key={value} className="flex cursor-pointer items-start gap-2 text-sm">
                <input
                  type="radio"
                  name="policy"
                  value={value}
                  checked={policy === value}
                  onChange={() => setPolicy(value)}
                  className="mt-1 accent-[var(--primary)]"
                />
                <span>
                  {label} <span className="text-muted-foreground">— {hint}</span>
                </span>
              </label>
            ))}
          </fieldset>
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <DialogFooter>
            <Button type="submit" disabled={busy || !path.trim()}>{tr("Aggiungi")}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
