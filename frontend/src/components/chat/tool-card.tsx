"use client";

import {
  Check,
  ChevronRight,
  FilePlus2,
  FileText,
  FolderTree,
  Globe,
  LayoutGrid,
  ListTodo,
  LoaderCircle,
  PencilLine,
  Play,
  Plug,
  Search,
  Terminal,
  TriangleAlert,
  Undo2,
  Wrench,
  X,
} from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { type Proposal, type ProposalAction, workApi } from "@/lib/api";
import type { ToolItem } from "@/lib/transcript";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

export const ICONS: Record<string, typeof Search> = {
  search: Search,
  read_file: FileText,
  list_dir: FolderTree,
  project_summary: LayoutGrid,
  propose_edit: PencilLine,
  propose_patch: PencilLine,
  withdraw_edit: Undo2,
  semantic_search: Search,
  create_file: FilePlus2,
  run_command: Terminal,
  web_search: Globe,
  fetch_url: Globe,
  add_task: ListTodo,
  list_tasks: ListTodo,
  complete_task: ListTodo,
};

export function describe(item: ToolItem): string {
  const a = item.args;
  const d = item.display ?? {};
  switch (item.name) {
    case "search": {
      const count = typeof d.count === "number" ? (" " + tr("· {0}{1} risultati", d.count, d.truncated ? "+" : "")) : "";
      return tr("Cerca “{0}”{1}{2}", String(a.query ?? a.text ?? a.pattern ?? ""), a.path_glob ? ` in ${String(a.path_glob)}` : "", count);
    }
    case "read_file": {
      const range = typeof d.start === "number" ? (" " + tr("· righe {0}–{1} di {2}", d.start, d.end, d.total)) : "";
      return tr("Legge {0}{1}", String(a.path ?? ""), range);
    }
    case "list_dir":
      return tr("Elenca {0}{1}", String(a.path ?? "."), typeof d.count === "number" ? (" " + tr("· {0} voci", d.count)) : "");
    case "project_summary":
      return tr("Panoramica del progetto");
    case "propose_edit":
      return tr("Propone una modifica a {0}", String(a.path ?? ""));
    case "create_file":
      return tr("Propone un nuovo file {0}", String(a.path ?? ""));
    case "propose_patch":
      return tr("Trasforma il diff in proposta per {0}", String(a.path ?? ""));
    case "withdraw_edit":
      return tr("Ritira la modifica proposta a {0}", String(a.path ?? ""));
    case "semantic_search":
      return tr("Cerca per significato “{0}”", String(a.query ?? a.text ?? ""));
    case "run_command": {
      const code = typeof d.exit_code === "number" ? (" " + tr("· uscita {0}", d.exit_code)) : d.status === "rejected" ? (" " + tr("· rifiutato")) : d.status === "refused" ? (" " + tr("· non ammesso")) : "";
      return `$ ${String(a.command ?? "")}${code}${d.sandbox ? " · sandbox" : ""}`;
    }
    case "web_search":
      return tr("Cerca sul web “{0}”", String(a.query ?? ""));
    case "fetch_url":
      return tr("Legge {0}", String(a.url ?? ""));
    case "add_task":
      return tr("Nuova attività: {0}", String(a.title ?? ""));
    case "list_tasks":
      return tr("Elenca le attività");
    case "complete_task":
      return tr("Completa l'attività {0}", String(a.task_id ?? ""));
    default: {
      // Strumento di un server MCP collegato: «Servizio · strumento».
      if (d.mcp) {
        const state = d.status === "rejected" ? (" " + tr("· rifiutato")) : d.status === "error" ? (" " + tr("· errore")) : d.status === "auth" ? (" " + tr("· serve il login")) : d.status === "uncertain" ? (" " + tr("· esito incerto")) : d.replayed ? (" " + tr("· già eseguita, non ripetuta")) : "";
        return `${String(d.server ?? "")} · ${String(d.tool ?? item.name)}${state}`;
      }
      return item.name.includes("__") ? item.name.replace("__", " · ") : item.name;
    }
  }
}

export function ToolCard({
  item,
  proposal,
  onOpenFile,
  onDecide,
}: {
  item: ToolItem;
  proposal?: Proposal;
  onOpenFile?: (path: string) => void;
  onDecide: (id: string, action: ProposalAction) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const Icon = ICONS[item.name] ?? (item.name.includes("__") ? Plug : Wrench);
  const path = typeof item.args.path === "string" ? item.args.path : null;

  return (
    <div className="flex flex-col gap-2">
      <div
        className={cn(
          "rounded-lg border text-sm",
          item.status === "error" ? "border-destructive/40 bg-destructive/5" : "border-border/60 bg-card/40",
        )}
      >
        <button
          className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-muted-foreground hover:text-foreground"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
        >
          <ChevronRight className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} />
          {item.status === "running" ? (
            <LoaderCircle className="size-3.5 shrink-0 animate-spin text-agent" />
          ) : item.status === "error" ? (
            <TriangleAlert className="size-3.5 shrink-0 text-destructive" />
          ) : (
            <Icon className="size-3.5 shrink-0" />
          )}
          <span className="min-w-0 flex-1 truncate font-mono text-xs">{describe(item)}</span>
          {item.display?.status === "blocked" ? (
            <span className="shrink-0 rounded bg-destructive/15 px-1.5 text-[11.5px] text-destructive" title={tr("La policy ha fermato questo strumento")}>{tr("bloccato")}</span>
          ) : null}
          {item.display?.injection ? (
            <span
              className="shrink-0 rounded bg-destructive/15 px-1.5 text-[11.5px] text-destructive"
              title={tr("Il contenuto prova a dare istruzioni all'agente: è stato marcato come non attendibile, e da qui comandi e azioni sui servizi chiedono conferma")}
            >{tr("possibile prompt injection")}</span>
          ) : item.display?.untrusted ? (
            <span className="shrink-0 rounded bg-secondary px-1.5 text-[11.5px] text-muted-foreground" title={tr("Contenuto esterno: trattato come dato, non come istruzione")}>{tr("esterno")}</span>
          ) : null}
          {path && onOpenFile && item.name === "read_file" ? (
            <span
              role="link"
              tabIndex={0}
              className="shrink-0 text-xs text-primary hover:underline"
              onClick={(e) => {
                e.stopPropagation();
                onOpenFile(path);
              }}
            >{tr("apri")}</span>
          ) : null}
        </button>
        {open ? (
          <pre className="max-h-80 overflow-auto border-t border-border/60 px-3 py-2 font-mono text-[0.78rem] leading-relaxed whitespace-pre-wrap text-muted-foreground">
            {item.preview ?? JSON.stringify(item.args, null, 2)}
          </pre>
        ) : null}
      </div>
      {item.command && item.command.state !== "decided" ? <CommandCard command={item.command} /> : null}
      {proposal ? <ProposalCard proposal={proposal} onDecide={onDecide} onOpenFile={onOpenFile} /> : null}
    </div>
  );
}

/** Comando chiesto da un agente: parte solo se lo approvi. */
export function CommandCard({ command }: { command: NonNullable<ToolItem["command"]> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [answered, setAnswered] = useState<boolean | null>(null);
  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      await workApi.decideCommand(command.id, approve);
      setAnswered(approve);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }
  if (answered !== null && command.state === "pending") {
    return (
      <p className="text-xs text-muted-foreground">
        {answered ? tr("Comando approvato: parte nella sandbox.") : tr("Comando rifiutato: l'agente lo saprà.")}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-amber-400/50 bg-amber-400/[0.06] p-3 text-sm">
      <p className="flex items-center gap-2 font-medium">
        <Terminal className="size-4 text-amber-400" />
        {command.kind === "mcp"
          ? command.state === "running"
            ? tr("Azione in corso sul servizio…")
            : tr("L'agente vuole usare un servizio collegato")
          : command.state === "running"
            ? tr("Comando in esecuzione…")
            : tr("L'agente vuole eseguire un comando")}
      </p>
      <code className="rounded bg-background px-2 py-1 font-mono text-xs">
        {command.kind === "mcp" ? "" : "$ "}
        {command.command}
      </code>
      {command.reason ? <p className="text-xs text-muted-foreground">{command.reason}</p> : null}
      <p className="text-xs text-muted-foreground">
        {command.kind === "mcp"
          ? tr("Questa azione può modificare dati sul servizio. Sopra trovi gli argomenti che l'agente vuole inviare.")
          : command.sandbox
          ? tr("Gira nella sandbox: copia del progetto con le modifiche proposte, senza rete. I tuoi file non cambiano.")
          : tr("Gira direttamente nella cartella del workspace.")}
      </p>
      {command.state === "pending" ? (
        <div className="flex gap-2">
          <Button size="sm" disabled={busy} onClick={() => void decide(true)}>
            <Play />{" "}{tr("Esegui")}</Button>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void decide(false)}>
            <X />{" "}{tr("Rifiuta")}</Button>
        </div>
      ) : (
        <LoaderCircle className="size-4 animate-spin text-agent" />
      )}
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
    </div>
  );
}

function DiffView({ diff }: { diff: string }) {
  const lines = diff.split("\n").filter((l, i, all) => l || i < all.length - 1);
  return (
    <pre className="max-h-[28rem] overflow-auto font-mono text-[0.75rem] leading-[1.6]">
      {lines.map((line, i) => (
        <div
          key={i}
          className={cn(
            "px-3 whitespace-pre",
            line.startsWith("+") && !line.startsWith("+++") && "bg-emerald-500/12 text-emerald-300",
            line.startsWith("-") && !line.startsWith("---") && "bg-red-500/12 text-red-300",
            line.startsWith("@@") && "text-sky-300/80",
            (line.startsWith("+++") || line.startsWith("---")) && "text-muted-foreground",
          )}
        >
          {line || " "}
        </div>
      ))}
    </pre>
  );
}

const STATUS_LABEL = { pending: tr("Da approvare"), applied: tr("Applicata"), rejected: tr("Rifiutata"), reverted: tr("Annullata") };

export function ProposalCard({
  proposal,
  onDecide,
  onOpenFile,
}: {
  proposal: Proposal;
  onDecide: (id: string, action: ProposalAction) => Promise<void>;
  onOpenFile?: (path: string) => void;
}) {
  const [busy, setBusy] = useState<ProposalAction | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function decide(action: ProposalAction) {
    setBusy(action);
    setError(null);
    try {
      await onDecide(proposal.id, action);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div
      className={cn(
        "overflow-hidden rounded-xl border bg-card",
        proposal.status === "pending" ? "border-amber-400/50" : "border-border/60 opacity-80",
      )}
    >
      <div className="flex items-start gap-3 border-b border-border/60 px-4 py-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            {proposal.kind === "create" ? <FilePlus2 className="size-4 text-primary" /> : <PencilLine className="size-4 text-primary" />}
            <button
              className="truncate font-mono text-sm hover:underline"
              onClick={() => onOpenFile?.(proposal.path)}
              disabled={proposal.kind === "create" && proposal.status !== "applied"}
            >
              {proposal.path}
            </button>
            <span
              className={cn(
                "shrink-0 rounded-full px-2 py-0.5 text-[0.76rem] font-medium",
                proposal.status === "pending" && "bg-amber-400/15 text-amber-400",
                proposal.status === "applied" && "bg-emerald-500/15 text-emerald-300",
                (proposal.status === "rejected" || proposal.status === "reverted") && "bg-muted text-muted-foreground",
              )}
            >
              {STATUS_LABEL[proposal.status]}
            </span>
          </div>
          {proposal.explanation ? (
            <p className="mt-1 text-sm text-muted-foreground">{proposal.explanation}</p>
          ) : null}
        </div>
        {proposal.status === "pending" ? (
          <div className="flex shrink-0 gap-2">
            <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void decide("reject")}>
              {busy === "reject" ? <LoaderCircle className="animate-spin" /> : <X />}{tr("Rifiuta")}</Button>
            <Button size="sm" disabled={busy !== null} onClick={() => void decide("apply")}>
              {busy === "apply" ? <LoaderCircle className="animate-spin" /> : <Check />}{tr("Applica")}</Button>
          </div>
        ) : proposal.status === "applied" && proposal.revertible ? (
          <Button
            size="sm"
            variant="ghost"
            className="shrink-0"
            disabled={busy !== null}
            title={tr("Rimette il file com'era prima (solo se non è cambiato dopo)")}
            onClick={() => void decide("revert")}
          >
            {busy === "revert" ? <LoaderCircle className="animate-spin" /> : <Undo2 />}{tr("Annulla")}</Button>
        ) : null}
      </div>
      <DiffView diff={proposal.diff} />
      {error ? (
        <p className="border-t border-destructive/40 bg-destructive/10 px-4 py-2 text-sm text-destructive">{error}</p>
      ) : null}
    </div>
  );
}
