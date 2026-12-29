"use client";

import { DatabaseZap, LoaderCircle, RefreshCw, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type IndexStatus } from "@/lib/api";
import { formatTokens } from "@/lib/usage";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

function ago(timestamp: number | null): string {
  if (!timestamp) return tr("mai");
  const minutes = Math.round((Date.now() / 1000 - timestamp) / 60);
  if (minutes < 1) return tr("adesso");
  if (minutes < 60) return tr("{0} min fa", minutes);
  const hours = Math.round(minutes / 60);
  return hours < 48 ? tr("{0} h fa", hours) : tr("{0} giorni fa", Math.round(hours / 24));
}

/**
 * Stato dell'indice del workspace: quanti file e pezzi conosce, se sta aggiornando.
 * Un clic lo aggiorna (solo i file cambiati).
 */
export function IndexBadge({ workspaceId }: { workspaceId: string }) {
  const [status, setStatus] = useState<IndexStatus | null>(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.indexStatus(workspaceId));
    } catch {
      setStatus(null);
    }
  }, [workspaceId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
  }, [refresh]);

  // Mentre indicizza si aggiorna spesso, altrimenti ogni tanto (il watcher lavora da solo).
  useEffect(() => {
    const timer = setInterval(() => void refresh(), status?.state === "indexing" || status?.state === "queued" ? 1500 : 30_000);
    return () => clearInterval(timer);
  }, [refresh, status?.state]);

  if (!status) return null;
  const indexing = status.state === "indexing";
  const failed = status.state === "error";
  const queued = status.state === "queued";
  const partial = !failed && !queued && !indexing && status.skipped > 0;
  const label = queued
    ? tr("Indice in coda")
    : indexing
    ? tr("Indicizzo {0}/{1}", status.done, status.todo)
    : partial
      ? tr("Indice incompleto")
      : status.files
      ? tr("Indice: {0} file", formatTokens(status.files))
      : tr("Non indicizzato");
  const left = status.skipped_in.slice(0, 6).join(", ") + (status.skipped_in.length > 6 ? "…" : "");
  const missing = partial
    ? (tr("Cartella troppo grande: {0} file non sono nell'indice (in {1}). Apri quei progetti come workspace separati.", status.skipped.toLocaleString(LOCALE), left) + " ")
    : "";
  const title = queued
    ? tr("In coda: parte quando la chat è ferma da qualche secondo, per lasciarle la GPU.")
    : failed
    ? tr("Errore: {0}", status.error)
    : tr("{0}{1} file · {2} pezzi{3} · modello {4} · aggiornato {5}. Clic per aggiornare.", missing, status.files, status.chunks, status.commits ? (" " + tr("· {0} commit", status.commits)) : "", status.model ?? "—", ago(status.updated_at));

  return (
    <button
      type="button"
      onClick={async () => {
        setStatus(await api.startIndex(workspaceId));
      }}
      disabled={indexing || queued}
      title={title}
      className={cn(
        "group flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:cursor-default",
        failed && "text-destructive",
        partial && "text-amber-400",
      )}
    >
      {indexing || queued ? (
        <LoaderCircle className="size-3.5 animate-spin text-agent" />
      ) : failed || partial ? (
        <TriangleAlert className="size-3.5" />
      ) : (
        <DatabaseZap className="size-3.5" />
      )}
      {label}
      {!indexing && !queued ? <RefreshCw className="size-3 opacity-0 transition-opacity group-hover:opacity-100" /> : null}
    </button>
  );
}
