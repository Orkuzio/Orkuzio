"use client";

import { CalendarClock, LoaderCircle, MessageSquareText, Pencil, Play, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/choice";
import { useConfirm } from "@/components/ui/confirm";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { api, type Routine, routineApi, type RoutineIn, type RoutineTemplate, type Team, teamApi, type Workspace } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const EMPTY: RoutineIn = {
  name: "",
  prompt: "",
  schedule: "weekdays",
  at_time: "18:00",
  every_hours: 6,
  workspace_id: null,
  model: "auto",
  team_id: null,
  enabled: true,
};

function when(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const today = new Date();
  const tomorrow = new Date(today.getTime() + 86_400_000);
  const time = d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === today.toDateString()) return tr("oggi alle {0}", time);
  if (d.toDateString() === tomorrow.toDateString()) return tr("domani alle {0}", time);
  return tr("{0} alle {1}", d.toLocaleDateString(LOCALE, { weekday: "short", day: "numeric", month: "short" }), time);
}

function frequency(r: Pick<Routine, "schedule" | "at_time" | "every_hours">): string {
  if (r.schedule === "commit") return tr("a ogni nuovo commit");
  if (r.schedule === "changes") return tr("quando cambiano i file (dopo 10 minuti di calma)");
  if (r.schedule === "hourly") return tr("ogni {0} {1}", r.every_hours, r.every_hours === 1 ? tr("ora") : tr("ore"));
  return tr("{0} alle {1}", r.schedule === "weekdays" ? tr("dal lunedì al venerdì") : tr("ogni giorno"), r.at_time);
}

const STATUS: Record<Routine["last_status"], [string, string]> = {
  "": [tr("Mai eseguita"), "bg-muted-foreground"],
  ok: [tr("Ultima riuscita"), "bg-emerald-400"],
  error: [tr("Ultima con errore"), "bg-destructive"],
  running: [tr("In corso"), "bg-agent animate-pulse"],
  queued: [tr("In coda"), "bg-amber-400"],
  waiting: [tr("In attesa della GPU"), "bg-amber-400"],
};

/** Agenti che lavorano da soli a intervalli: il rapporto arriva in una chat dedicata. */
export function RoutinesApp() {
  const { confirm } = useConfirm();
  const [list, setList] = useState<Routine[] | null>(null);
  const [templates, setTemplates] = useState<RoutineTemplate[]>([]);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [editing, setEditing] = useState<{ id?: string; body: RoutineIn } | null>(null);

  const reload = useCallback(async () => setList(await routineApi.list()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
    void routineApi.templates().then(setTemplates);
    void api.workspaces().then(setWorkspaces);
  }, [reload]);
  // Mentre una routine gira o è in coda la pagina si aggiorna.
  const busy = list?.some((r) => ["running", "queued", "waiting"].includes(r.last_status));
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void reload(), 3000);
    return () => clearInterval(timer);
  }, [busy, reload]);

  const workspaceName = (id: string | null) => workspaces.find((w) => w.id === id)?.name;

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-4xl flex-col gap-6 px-6 py-8">
        <header className="flex flex-wrap items-center gap-3">
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <CalendarClock className="size-5 text-primary" />{" "}{tr("Routine")}</h1>
          <Button size="sm" className="ml-auto" onClick={() => setEditing({ body: { ...EMPTY } })}>
            <Plus />{" "}{tr("Nuova routine")}</Button>
        </header>
        <p className="-mt-3 text-sm text-muted-foreground">{tr("Compiti che un agente svolge da solo, all'ora che scegli: il rapporto arriva in una chat dedicata. Le routine cedono la GPU alla chat e, senza nessuno davanti, non usano strumenti che chiedono conferma.")}</p>

        {templates.length ? (
          <div className="flex flex-wrap gap-2">
            {templates.map((t) => (
              <button
                key={t.name}
                type="button"
                onClick={() =>
                  setEditing({
                    body: { ...EMPTY, name: t.name, prompt: t.prompt, schedule: t.schedule, at_time: t.at_time, workspace_id: workspaces[0]?.id ?? null },
                  })
                }
                className="rounded-lg border border-border bg-card px-3 py-2 text-left text-sm transition-colors hover:border-primary/50"
              >
                <span className="font-medium">{t.name}</span>
                <span className="block text-xs text-muted-foreground">{frequency({ schedule: t.schedule, at_time: t.at_time, every_hours: 6 })}</span>
              </button>
            ))}
          </div>
        ) : null}

        {list === null ? (
          <LoaderCircle className="size-5 animate-spin text-muted-foreground" />
        ) : list.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">{tr("Nessuna routine. Parti da uno dei modelli qui sopra.")}</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {list.map((r) => {
              const [label, dot] = STATUS[r.last_status] ?? STATUS[""];
              return (
                <li key={r.id} className={cn("flex flex-col gap-2 rounded-xl border border-border bg-card p-4 text-sm", !r.enabled && "opacity-60")}>
                  <div className="flex flex-wrap items-center gap-3">
                    <label className="flex items-center gap-2" title={r.enabled ? tr("Attiva: clic per sospenderla") : tr("Sospesa: clic per attivarla")}>
                      <input
                        type="checkbox"
                        className="accent-[var(--primary)]"
                        checked={r.enabled}
                        onChange={async (e) => {
                          await routineApi.update(r.id, { ...r, enabled: e.target.checked });
                          await reload();
                        }}
                      />
                      <span className="font-semibold">{r.name}</span>
                    </label>
                    <span className="text-xs text-muted-foreground">
                      {frequency(r)}
                      {workspaceName(r.workspace_id) ? ` · ${workspaceName(r.workspace_id)}` : (" " + tr("· senza workspace"))}
                      {r.team_id ? (" " + tr("· eseguita dal tavolo")) : r.model !== "auto" ? ` · ${r.model}` : ""}
                    </span>
                    <div className="ml-auto flex items-center gap-1">
                      {r.conversation_id ? (
                        <Button size="sm" variant="ghost" nativeButton={false} render={<Link href={`/?c=${r.conversation_id}`} />}>
                          <MessageSquareText />{" "}{tr("Rapporti")}</Button>
                      ) : null}
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={["running", "queued"].includes(r.last_status)}
                        onClick={async () => {
                          await routineApi.run(r.id);
                          await reload();
                        }}
                      >
                        <Play />{" "}{tr("Esegui ora")}</Button>
                      <Button size="icon-sm" variant="ghost" title={tr("Modifica")} onClick={() => setEditing({ id: r.id, body: { ...r } })}>
                        <Pencil />
                      </Button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        title={tr("Elimina")}
                        onClick={async () => {
                          const ok = await confirm({
                            title: tr("Eliminare la routine?"),
                            description: <>{tr("«")}{r.name}{tr("» non verrà più eseguita. La chat dei rapporti resta.")}</>,
                            confirmLabel: tr("Elimina"),
                            destructive: true,
                          });
                          if (!ok) return;
                          await routineApi.remove(r.id);
                          await reload();
                        }}
                      >
                        <Trash2 />
                      </Button>
                    </div>
                  </div>
                  <p className="line-clamp-2 text-xs text-muted-foreground">{r.prompt}</p>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
                    <span className="flex items-center gap-1.5">
                      <span className={cn("size-1.5 rounded-full", dot)} /> {label}
                      {r.last_run_at ? ` · ${when(r.last_run_at)}` : ""}
                    </span>
                    {!r.enabled ? (
                      <span>{tr("Sospesa")}</span>
                    ) : r.schedule === "commit" || r.schedule === "changes" ? (
                      <span>{tr("Parte")}{" "}{frequency(r)}</span>
                    ) : (
                      <span>{tr("Prossima:")}{" "}{when(r.next_run_at)}</span>
                    )}
                  </div>
                  {r.last_error ? <p className="rounded-md bg-destructive/10 px-2 py-1 text-xs text-destructive">{r.last_error}</p> : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {editing ? (
        <RoutineDialog
          key={editing.id ?? "new"}
          initial={editing.body}
          workspaces={workspaces}
          onClose={() => setEditing(null)}
          onSave={async (body) => {
            if (editing.id) await routineApi.update(editing.id, body);
            else await routineApi.create(body);
            setEditing(null);
            await reload();
          }}
        />
      ) : null}
    </div>
  );
}

function RoutineDialog({
  initial,
  workspaces,
  onClose,
  onSave,
}: {
  initial: RoutineIn;
  workspaces: Workspace[];
  onClose: () => void;
  onSave: (body: RoutineIn) => Promise<void>;
}) {
  const [body, setBody] = useState<RoutineIn>(initial);
  const [teams, setTeams] = useState<Team[]>([]);
  useEffect(() => {
    void teamApi.list().then(setTeams).catch(() => setTeams([]));
  }, []);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const set = (patch: Partial<RoutineIn>) => setBody((b) => ({ ...b, ...patch }));

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{initial.name ? initial.name : tr("Nuova routine")}</DialogTitle>
          <DialogDescription>{tr("Cosa deve fare l'agente e quando. Il rapporto arriva in una chat dedicata.")}</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3 text-sm"
          onSubmit={async (e) => {
            e.preventDefault();
            setSaving(true);
            setError(null);
            try {
              await onSave(body);
            } catch (err) {
              setError(err instanceof Error ? err.message : String(err));
              setSaving(false);
            }
          }}
        >
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Nome")}</span>
            <Input autoFocus value={body.name} onChange={(e) => set({ name: e.target.value })} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Istruzione")}</span>
            <textarea className="min-h-28 rounded-md border border-input bg-transparent p-2" value={body.prompt} onChange={(e) => set({ prompt: e.target.value })} />
          </label>
          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{tr("Quando")}</span>
              <Choice
                label={tr("Quando")}
                className="w-full"
                value={body.schedule}
                options={[
                  { value: "weekdays", label: tr("Dal lunedì al venerdì") },
                  { value: "daily", label: tr("Ogni giorno") },
                  { value: "hourly", label: tr("Ogni N ore") },
                  { value: "commit", label: tr("A ogni nuovo commit") },
                  { value: "changes", label: tr("Quando cambiano i file") },
                ]}
                onChange={(schedule) => set({ schedule })}
              />
            </label>
            {body.schedule === "commit" || body.schedule === "changes" ? (
              <p className="self-end pb-2 text-xs text-muted-foreground">{tr("Serve un workspace con git.")}{" "}
                {body.schedule === "changes" ? tr("Parte 10 minuti dopo l'ultima modifica.") : tr("Controllo ogni minuto.")}
              </p>
            ) : body.schedule === "hourly" ? (
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Ogni quante ore")}</span>
                <Input type="number" min={1} max={168} value={body.every_hours} onChange={(e) => set({ every_hours: Number(e.target.value) })} />
              </label>
            ) : (
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Ora")}</span>
                <Input type="time" value={body.at_time} onChange={(e) => set({ at_time: e.target.value })} />
              </label>
            )}
          </div>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Chi la esegue")}</span>
            <Choice
              label={tr("Chi esegue la routine")}
              className="w-full"
              value={body.team_id ?? ""}
              options={[
                { value: "", label: tr("Un agente, come una chat") },
                ...teams.map((t) => ({ value: t.id, label: `${tr("Il tavolo «")}${t.name}${tr("»: piano, agenti, revisione")}` })),
              ]}
              onChange={(id) => {
                const team = teams.find((t) => t.id === id);
                set({ team_id: team?.id ?? null, ...(team ? { workspace_id: team.workspace_id } : {}) });
              }}
            />
            {body.team_id ? (
              <span className="text-xs text-muted-foreground">{tr("Lavora sul workspace del tavolo, con i suoi agenti e modelli. Nessuno è davanti allo schermo: il cloud resta spento (salvo il budget del giorno) e ciò che va confermato non parte.")}</span>
            ) : null}
          </label>
          {body.team_id ? null : (
          <>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">Workspace</span>
            <Choice
              label="Workspace"
              className="w-full"
              value={body.workspace_id ?? ""}
              options={[
                { value: "", label: tr("Nessuno (senza file del progetto)") },
                ...workspaces.map((w) => ({ value: w.id, label: w.name, hint: w.privacy_policy === "local_only" ? tr("· solo locale") : undefined })),
              ]}
              onChange={(id) => set({ workspace_id: id || null })}
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Modello")}</span>
            <Input value={body.model} onChange={(e) => set({ model: e.target.value })} placeholder="auto" className="font-mono text-xs" />
          </label>
          </>
          )}
          {error ? <p className="text-xs text-destructive">{error}</p> : null}
          <DialogFooter className="gap-2">
            <Button type="button" variant="ghost" onClick={onClose}>{tr("Annulla")}</Button>
            <Button type="submit" disabled={saving || !body.name.trim() || body.prompt.trim().length < 10}>
              {saving ? <LoaderCircle className="animate-spin" /> : null}{" "}{tr("Salva")}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
