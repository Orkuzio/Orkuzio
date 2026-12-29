"use client";

import { LoaderCircle, Users } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Hint } from "@/components/ui/hint";
import { Textarea } from "@/components/ui/textarea";
import { type Team, teamApi } from "@/lib/api";
import { tr, trServer } from "@/i18n";

const AUTO = "";

/** «Affida al tavolo»: la richiesta della chat diventa un lavoro del tavolo (piano, agenti,
 * revisione); la sintesi torna in questa chat. */
export function DelegateButton({
  conversationId,
  workspaceId,
  lastRequest,
  disabled,
  onDelegated,
}: {
  conversationId: string | null;
  workspaceId: string | null;
  lastRequest: string;
  disabled: boolean;
  onDelegated: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [teams, setTeams] = useState<Team[]>([]);
  const [teamId, setTeamId] = useState(AUTO);
  const [request, setRequest] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    void teamApi
      .list()
      .then((list) => setTeams(workspaceId ? list.filter((t) => t.workspace_id === workspaceId) : list))
      .catch(() => setTeams([]));
  }, [open, workspaceId]);

  if (!conversationId) return null;
  return (
    <>
      <Hint label={tr("Affida al tavolo: un team di agenti pianifica, lavora in parallelo e rivede. La sintesi torna qui.")}>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={tr("Affida al tavolo")}
          disabled={disabled}
          onClick={() => {
            setRequest(lastRequest);
            setTeamId(AUTO);
            setError(null);
            setOpen(true);
          }}
        >
          <Users />
        </Button>
      </Hint>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{tr("Affida al tavolo")}</DialogTitle>
            <DialogDescription>{tr("Il coordinatore fa un piano con le dipendenze, gli agenti lavorano (in parallelo quando possono) e uno rivede. La sintesi arriva in questa chat; il lavoro si segue dalla pagina del tavolo.")}</DialogDescription>
          </DialogHeader>
          <form
            className="flex flex-col gap-3 text-sm"
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              setError(null);
              try {
                await teamApi.delegate({ conversation_id: conversationId, team_id: teamId || null, request });
                setOpen(false);
                onDelegated();
              } catch (err) {
                setError(err instanceof Error ? err.message : String(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{tr("Tavolo")}</span>
              <select
                aria-label={tr("Tavolo")}
                className="h-9 rounded-md border border-input bg-transparent px-2 text-sm"
                value={teamId}
                onChange={(e) => setTeamId(e.target.value)}
              >
                <option value={AUTO}>
                  {teams.length ? tr("Il primo del {0} ({1})", workspaceId ? "workspace" : tr("senza workspace"), teams[0].name) : tr("Un tavolo nuovo con gli agenti predefiniti")}
                </option>
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>
                    {trServer(t.name)} · {t.agents.length}{" "}{tr("agenti")}</option>
                ))}
              </select>
              {workspaceId ? (
                <span className="text-xs text-muted-foreground">{tr("Solo i tavoli di questo workspace: la chat non passa a un altro progetto.")}</span>
              ) : null}
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{tr("Richiesta")}</span>
              <Textarea value={request} onChange={(e) => setRequest(e.target.value)} rows={5} placeholder={tr("L'ultimo messaggio della chat")} />
              <span className="text-xs text-muted-foreground">{tr("Con l'ultima risposta della chat come contesto.")}</span>
            </label>
            {error ? <p className="text-xs text-destructive">{error}</p> : null}
            <DialogFooter className="gap-2">
              <Button type="button" variant="ghost" onClick={() => setOpen(false)}>{tr("Annulla")}</Button>
              <Button type="submit" disabled={busy || !request.trim()}>
                {busy ? <LoaderCircle className="animate-spin" /> : <Users />}{" "}{tr("Affida")}</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
