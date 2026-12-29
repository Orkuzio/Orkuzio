"use client";

import { ListTodo, Plus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Input } from "@/components/ui/input";
import { type TaskPriority, type WorkTask, workApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const PRIORITIES: { value: TaskPriority; label: string; dot: string }[] = [
  { value: "critical", label: tr("Critica"), dot: "bg-destructive" },
  { value: "high", label: tr("Alta"), dot: "bg-amber-400" },
  { value: "normal", label: tr("Normale"), dot: "bg-muted-foreground/60" },
  { value: "low", label: tr("Bassa"), dot: "bg-muted-foreground/25" },
];

function PrioritySelect({ value, label, onChange }: { value: TaskPriority; label: string; onChange: (value: TaskPriority) => void }) {
  return (
    <span className="flex items-center gap-1.5">
      <span aria-hidden className={cn("size-2 shrink-0 rounded-full", PRIORITIES.find((p) => p.value === value)?.dot)} />
      <select
        className="h-7 rounded-md border border-border bg-background px-1.5 text-xs"
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value as TaskPriority)}
      >
        {PRIORITIES.map((p) => (
          <option key={p.value} value={p.value}>
            {p.label}
          </option>
        ))}
      </select>
    </span>
  );
}

const DATE_INPUT = "h-7 rounded-md border border-border bg-background px-1.5 text-xs [color-scheme:dark]";

/** Attività aperte del workspace (e generali): restano nel contesto delle conversazioni. */
export function TasksButton({
  workspaceId,
  refreshKey,
  compact = false,
}: {
  workspaceId: string | null;
  refreshKey?: unknown;
  /** Solo icona e numero (header della chat). */
  compact?: boolean;
}) {
  const [tasks, setTasks] = useState<WorkTask[]>([]);
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [priority, setPriority] = useState<TaskPriority>("normal");
  const [due, setDue] = useState("");

  const change = async (id: string, body: Parameters<typeof workApi.updateTask>[1]) => {
    await workApi.updateTask(id, body);
    await refresh();
  };

  const refresh = useCallback(async () => {
    try {
      setTasks(await workApi.tasks(workspaceId));
    } catch {
      setTasks([]);
    }
  }, [workspaceId]);

  useEffect(() => {
    void refresh();
  }, [refresh, refreshKey]);

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className={cn(
          "flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground",
          tasks.length && "text-foreground",
        )}
        title={tr("Attività aperte: gli agenti le vedono e possono aggiungerne o completarle")}
      >
        <ListTodo className={compact ? "size-4" : "size-3.5"} />
        {compact ? (
          tasks.length ? <span className="tabular-nums">{tasks.length}</span> : null
        ) : (
          <>{tr("Attività")}{tasks.length ? ` ${tasks.length}` : ""}</>
        )}
      </button>
      {open ? (
        <div className="absolute top-full right-0 z-30 mt-1.5 flex w-96 max-w-[calc(100vw-2rem)] flex-col gap-3 rounded-lg border border-border bg-popover p-3 text-sm shadow-lg">
          {tasks.length ? (
            <ul className="flex max-h-80 flex-col gap-3 overflow-y-auto">
              {tasks.map((t) => (
                <li key={t.id} className="flex items-start gap-2">
                  <input
                    type="checkbox"
                    className="mt-1 accent-[var(--primary)]"
                    aria-label={tr("Segna come fatta: {0}", t.title)}
                    onChange={() => void change(t.id, { status: "done" })}
                  />
                  <span className="min-w-0 flex-1">
                    {t.title}
                    {t.detail ? <span className="block text-xs text-muted-foreground">{t.detail}</span> : null}
                    <span className="block text-xs text-muted-foreground">
                      {t.source === "agent" ? tr("da un agente") : tr("tua")}
                      {t.workspace_id ? "" : (" " + tr("· generale"))}
                      {t.due_label ? <span className={cn(/^scad(uta|e oggi)/.test(t.due_label) && "text-destructive")}> · {t.due_label}</span> : null}
                    </span>
                    <span className="mt-1 flex flex-wrap items-center gap-2">
                      <PrioritySelect value={t.priority} label={tr("Priorità di: {0}", t.title)} onChange={(value) => void change(t.id, { priority: value })} />
                      <input
                        type="date"
                        className={DATE_INPUT}
                        aria-label={tr("Scadenza di: {0}", t.title)}
                        value={t.due_on ?? ""}
                        onChange={(e) => void change(t.id, { due_on: e.target.value || null })}
                      />
                    </span>
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted-foreground">{tr("Nessuna attività aperta.")}</p>
          )}
          <form
            className="flex flex-col gap-2 border-t border-border/60 pt-3"
            onSubmit={async (e) => {
              e.preventDefault();
              if (title.trim().length < 3) return;
              await workApi.addTask(title.trim(), workspaceId, priority, due || null);
              setTitle("");
              setPriority("normal");
              setDue("");
              await refresh();
            }}
          >
            <div className="flex gap-1.5">
              <Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder={tr("Nuova attività…")} className="h-8" />
              <button type="submit" className="rounded-md px-2 text-muted-foreground hover:bg-accent hover:text-foreground" aria-label={tr("Aggiungi attività")}>
                <Plus className="size-4" />
              </button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <PrioritySelect value={priority} label={tr("Priorità della nuova attività")} onChange={setPriority} />
              <input type="date" className={DATE_INPUT} aria-label={tr("Scadenza della nuova attività")} value={due} onChange={(e) => setDue(e.target.value)} />
            </div>
          </form>
        </div>
      ) : null}
    </div>
  );
}
