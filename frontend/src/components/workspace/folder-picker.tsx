"use client";

import { ChevronRight, CornerLeftUp, Folder, FolderGit2, LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type FolderListing } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

/** Sceglie una cartella del server (solo dentro le radici ammesse): clic per entrare, la
 * cartella aperta è quella scelta. */
export function FolderPicker({ value, onChange }: { value: string; onChange: (path: string) => void }) {
  const [listing, setListing] = useState<FolderListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const open = useCallback(
    async (path?: string) => {
      setLoading(true);
      setError(null);
      try {
        const next = await api.folders(path);
        setListing(next);
        onChange(next.path);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setLoading(false);
      }
    },
    [onChange],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void open();
    // Solo all'apertura: poi si naviga con i clic.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const root = listing?.roots.find((r) => listing.path === r || listing.path.startsWith(r + "/"));
  const crumbs = listing && root
    ? [root, ...listing.path.slice(root.length).split("/").filter(Boolean)]
    : [];

  return (
    <div className="flex flex-col overflow-hidden rounded-lg border border-border bg-background/40">
      <div className="flex min-h-9 flex-wrap items-center gap-0.5 border-b border-border/60 px-2 py-1.5 font-mono text-xs">
        {crumbs.map((part, i) => {
          const target = i === 0 ? part : `${root}/${crumbs.slice(1, i + 1).join("/")}`;
          const last = i === crumbs.length - 1;
          return (
            <span key={target} className="flex items-center gap-0.5">
              {i > 0 ? <ChevronRight className="size-3 text-muted-foreground" /> : null}
              <button
                type="button"
                disabled={last}
                onClick={() => void open(target)}
                className={cn("rounded px-1 py-0.5", last ? "font-semibold text-foreground" : "text-muted-foreground hover:bg-accent hover:text-foreground")}
              >
                {i === 0 ? part.replace(/^\/home\/[^/]+/, "~") : part}
              </button>
            </span>
          );
        })}
        {loading ? <LoaderCircle className="ml-auto size-3.5 animate-spin text-muted-foreground" /> : null}
      </div>
      <ul className="thin-scroll max-h-64 overflow-y-auto p-1 text-sm">
        {listing?.parent ? (
          <li>
            <button type="button" onClick={() => void open(listing.parent ?? undefined)} className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-muted-foreground hover:bg-accent hover:text-foreground">
              <CornerLeftUp className="size-4" /> ..
            </button>
          </li>
        ) : null}
        {listing?.folders.map((f) => (
          <li key={f.path}>
            <button type="button" onClick={() => void open(f.path)} className="group flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-accent">
              {f.git ? <FolderGit2 className="size-4 text-primary" /> : <Folder className="size-4 text-muted-foreground" />}
              <span className="min-w-0 flex-1 truncate">{f.name}</span>
              {f.project ? <span className="rounded bg-secondary px-1.5 text-[11.5px] text-muted-foreground">{f.project}</span> : null}
              <ChevronRight className="size-3.5 text-muted-foreground opacity-0 group-hover:opacity-100" />
            </button>
          </li>
        ))}
        {listing && listing.folders.length === 0 ? (
          <li className="px-2 py-3 text-xs text-muted-foreground">{tr("Nessuna sottocartella.")}</li>
        ) : null}
      </ul>
      {error ? <p className="border-t border-border/60 px-3 py-2 text-xs text-destructive">{error}</p> : null}
      <p className="border-t border-border/60 px-3 py-2 text-xs text-muted-foreground">{tr("Scelta:")}{" "}<span className="font-mono text-foreground">{value.replace(/^\/home\/[^/]+/, "~") || "—"}</span>
        {listing?.folders.length ? (" " + tr("· entra in una sottocartella per sceglierla")) : ""}
      </p>
    </div>
  );
}
