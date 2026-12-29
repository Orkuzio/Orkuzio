"use client";

import { Archive, Brain, Box, Check, DatabaseZap, ListTodo, LoaderCircle, MessagesSquare, RotateCcw, Users } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { adminApi, type ResetScope } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const SCOPES: { id: ResetScope; label: string; detail: string; icon: React.ElementType; unit?: string }[] = [
  {
    id: "conversations",
    label: tr("Chat e conversazioni"),
    detail: tr("Messaggi, allegati, proposte, comandi eseguiti, storico del tavolo e memoria delle conversazioni."),
    icon: MessagesSquare,
    unit: "chat",
  },
  {
    id: "memory",
    label: tr("Memoria a lungo termine"),
    detail: tr("Ricordi, profilo, preferenze, entità e relazioni del grafo."),
    icon: Brain,
    unit: tr("ricordi"),
  },
  {
    id: "index",
    label: tr("Indice dei progetti"),
    detail: tr("Pezzi di codice e storia git indicizzati. Si rifà da solo, in background."),
    icon: DatabaseZap,
    unit: "file",
  },
  { id: "tasks", label: tr("Attività"), detail: tr("Attività aperte e chiuse di tutti i workspace."), icon: ListTodo, unit: tr("attività") },
  {
    id: "teams",
    label: tr("Tavoli di lavoro"),
    detail: tr("Tavoli, sezioni, agenti e documenti. Resta un tavolo predefinito."),
    icon: Users,
    unit: tr("tavoli"),
  },
  { id: "sandboxes", label: "Sandbox", detail: tr("Copie dei workspace e dipendenze installate per i comandi."), icon: Box },
];

const RESULT_LABELS: Record<string, string> = {
  conversations: tr("conversazioni"),
  attachments: tr("allegati"),
  facts: tr("ricordi"),
  indexed_files: tr("file indicizzati"),
  tasks: tr("attività"),
  teams: tr("tavoli"),
  team_documents: tr("documenti del tavolo"),
  sandboxes: "sandbox",
  collections: tr("collezioni di vettori"),
  jobs: tr("lavori in coda"),
};

/** Reset dei dati per ambiti: provider, chiavi, impostazioni, password e progetti restano. */
export function ResetSection() {
  const { prompt } = useConfirm();
  const [counts, setCounts] = useState<Partial<Record<ResetScope, number>>>({});
  const [chosen, setChosen] = useState<Set<ResetScope>>(new Set());
  const [backup, setBackup] = useState(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void adminApi.resetPreview().then(setCounts, () => undefined);
  }, []);

  const all = chosen.size === SCOPES.length;
  function toggle(id: ResetScope) {
    setChosen((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function run() {
    const labels = SCOPES.filter((s) => chosen.has(s.id)).map((s) => s.label.toLowerCase());
    const typed = await prompt({
      title: all ? tr("Reset completo dei dati") : tr("Reset dei dati"),
      description: (
        <>{tr("Verranno cancellati definitivamente:")}{" "}<strong className="text-foreground">{labels.join(", ")}</strong>.{" "}
          {backup ? tr("Prima viene salvato un backup completo in backups/.") : tr("Senza backup non si torna indietro.")}{" "}{tr("Per confermare scrivi")}{" "}<code className="rounded bg-secondary px-1 font-mono text-destructive">RESET</code>.
        </>
      ),
      label: tr("Conferma"),
      placeholder: "RESET",
      confirmLabel: tr("Cancella"),
      destructive: true,
    });
    if (typed !== "RESET") {
      if (typed !== null) setError(tr("Conferma non valida: scrivi RESET in maiuscolo."));
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const done = await adminApi.reset([...chosen], backup);
      const removed = Object.entries(done.counts)
        .filter(([, n]) => n)
        .map(([k, n]) => `${n} ${RESULT_LABELS[k] ?? k}`)
        .join(" · ");
      setResult(tr("Fatto{0}.{1}", removed ? `: ${removed}` : "", done.backup ? (" " + tr("Backup salvato.")) : ""));
      setCounts(await adminApi.resetPreview());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">{tr("Ricomincia da capo, tutto o in parte. Provider e chiavi, impostazioni, password, workspace registrati e i file dei tuoi progetti non vengono mai toccati.")}</p>
      </div>
      <div className="flex flex-col gap-3 rounded-xl border border-destructive/30 bg-[linear-gradient(180deg,color-mix(in_oklch,var(--destructive)_5%,transparent),transparent_60%)] p-3 text-sm">
        <div className="grid gap-2 sm:grid-cols-2">
          {SCOPES.map(({ id, label, detail, icon: Icon, unit }) => {
            const on = chosen.has(id);
            return (
              <button
                key={id}
                type="button"
                aria-pressed={on}
                onClick={() => toggle(id)}
                className={cn(
                  "flex items-start gap-3 rounded-lg border p-3 text-left transition-colors",
                  on ? "border-destructive/50 bg-destructive/[0.07]" : "border-border bg-card hover:border-foreground/20",
                )}
              >
                <span
                  className={cn(
                    "mt-0.5 grid size-4 shrink-0 place-items-center rounded border",
                    on ? "border-destructive bg-destructive text-white" : "border-input",
                  )}
                >
                  {on ? <Check className="size-3" /> : null}
                </span>
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span className="flex items-center gap-1.5 font-medium">
                    <Icon className="size-3.5 text-muted-foreground" /> {label}
                    {unit && counts[id] != null ? (
                      <span className="ml-1 rounded bg-secondary px-1.5 text-[11.5px] tabular-nums text-muted-foreground">
                        {counts[id]} {unit}
                      </span>
                    ) : null}
                  </span>
                  <span className="text-xs text-muted-foreground">{detail}</span>
                </span>
              </button>
            );
          })}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setChosen(all ? new Set() : new Set(SCOPES.map((s) => s.id)))}
          >
            {all ? tr("Togli tutto") : tr("Seleziona tutto")}
          </Button>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              className="accent-[var(--primary)]"
              checked={backup}
              onChange={(e) => setBackup(e.target.checked)}
            />
            <Archive className="size-3.5 text-muted-foreground" />{" "}{tr("Fai prima un backup (consigliato)")}</label>
          <Button
            size="sm"
            className="ml-auto bg-destructive text-white hover:bg-destructive/85"
            disabled={busy || chosen.size === 0}
            onClick={() => void run()}
          >
            {busy ? <LoaderCircle className="animate-spin" /> : <RotateCcw />}
            {busy ? (backup ? tr("Backup e reset…") : "Reset…") : all ? tr("Reset completo") : tr("Reset dei dati scelti")}
          </Button>
        </div>
        {result ? <p className="text-xs text-emerald-400">{result}</p> : null}
        {error ? <p className="whitespace-pre-wrap text-xs text-destructive">{error}</p> : null}
      </div>
    </section>
  );
}
