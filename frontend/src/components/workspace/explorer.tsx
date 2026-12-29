"use client";

import { ChevronRight, File, Folder, FolderCog, FolderOpen, GitPullRequest, LoaderCircle, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { IndexBadge } from "@/components/workspace/index-badge";
import { ProjectDialog } from "@/components/workspace/project-dialog";
import { api, type FileContent, type TreeEntry } from "@/lib/api";
import { cn } from "@/lib/utils";

import { PullRequestDialog } from "./pull-request-dialog";
import { tr } from "@/i18n";

const name = (path: string) => path.split("/").pop() ?? path;

function TreeNode({
  workspaceId,
  entry,
  depth,
  selected,
  onOpenFile,
}: {
  workspaceId: string;
  entry: TreeEntry;
  depth: number;
  selected: string | null;
  onOpenFile: (path: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [children, setChildren] = useState<TreeEntry[] | null>(null);

  async function toggle() {
    if (entry.type === "file") return onOpenFile(entry.path);
    const next = !open;
    setOpen(next);
    if (next && children === null) setChildren(await api.tree(workspaceId, entry.path));
  }

  const Icon = entry.type === "file" ? File : open ? FolderOpen : Folder;
  return (
    <li>
      <button
        onClick={() => void toggle()}
        className={cn(
          "flex w-full items-center gap-1.5 rounded px-1.5 py-0.5 text-left text-[0.8rem] hover:bg-sidebar-accent",
          selected === entry.path && "bg-sidebar-accent text-foreground",
        )}
        style={{ paddingLeft: `${depth * 12 + 6}px` }}
        title={entry.path}
      >
        {entry.type === "dir" ? (
          <ChevronRight className={cn("size-3 shrink-0 transition-transform", open && "rotate-90")} />
        ) : (
          <span className="w-3 shrink-0" />
        )}
        <Icon className={cn("size-3.5 shrink-0", entry.type === "dir" ? "text-primary/80" : "text-muted-foreground")} />
        <span className="truncate">{name(entry.path)}</span>
      </button>
      {open ? (
        children === null ? (
          <LoaderCircle className="ml-8 size-3 animate-spin text-muted-foreground" />
        ) : (
          <ul>
            {children.map((c) => (
              <TreeNode key={c.path} workspaceId={workspaceId} entry={c} depth={depth + 1} selected={selected} onOpenFile={onOpenFile} />
            ))}
          </ul>
        )
      ) : null}
    </li>
  );
}

const WIDTH_KEY = "aiorch.explorer.width";
const MIN_WIDTH = 360;
/** Spazio che resta sempre alla chat (36rem). */
const CHAT_WIDTH = 576;

/** Larghezza del pannello, trascinabile dal bordo sinistro; `null` è quella iniziale. */
function useResizable() {
  const ref = useRef<HTMLElement>(null);
  const drag = useRef<{ x: number; width: number } | null>(null);
  const [width, setWidth] = useState<number | null>(null);

  useEffect(() => {
    const stored = Number(window.localStorage.getItem(WIDTH_KEY));
    // eslint-disable-next-line react-hooks/set-state-in-effect -- si legge dal browser dopo il primo disegno
    if (stored) setWidth(stored);
  }, []);

  const current = () => ref.current?.getBoundingClientRect().width ?? MIN_WIDTH;
  const clamp = (value: number) => {
    const room = (ref.current?.parentElement?.clientWidth ?? window.innerWidth) - CHAT_WIDTH;
    return Math.round(Math.max(MIN_WIDTH, Math.min(value, room)));
  };
  const save = (value: number | null) => {
    setWidth(value);
    if (value === null) window.localStorage.removeItem(WIDTH_KEY);
    else window.localStorage.setItem(WIDTH_KEY, String(value));
  };

  const handle = {
    onPointerDown: (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      e.currentTarget.setPointerCapture(e.pointerId);
      drag.current = { x: e.clientX, width: current() };
    },
    onPointerMove: (e: React.PointerEvent) => {
      if (drag.current) setWidth(clamp(drag.current.width + drag.current.x - e.clientX));
    },
    onPointerUp: (e: React.PointerEvent) => {
      if (!drag.current) return;
      save(clamp(drag.current.width + drag.current.x - e.clientX));
      drag.current = null;
    },
    onPointerCancel: () => {
      drag.current = null;
    },
    onDoubleClick: () => save(null),
    onKeyDown: (e: React.KeyboardEvent) => {
      if (e.key === "ArrowLeft") save(clamp(current() + 16));
      if (e.key === "ArrowRight") save(clamp(current() - 16));
    },
  };
  return { ref, width, handle };
}

export function Explorer({
  workspaceId,
  workspaceName,
  openPath,
  version,
  onOpenFile,
  onClose,
}: {
  workspaceId: string;
  workspaceName: string;
  openPath: string | null;
  /** Cambia quando il file aperto potrebbe essere stato modificato (proposta applicata). */
  version: number;
  onOpenFile: (path: string | null) => void;
  onClose: () => void;
}) {
  const [root, setRoot] = useState<TreeEntry[] | null>(null);
  const [file, setFile] = useState<FileContent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [prOpen, setPrOpen] = useState(false);
  const [projectOpen, setProjectOpen] = useState(false);
  const { ref, width, handle } = useResizable();

  useEffect(() => {
    let cancelled = false;
    api
      .tree(workspaceId)
      .then((entries) => !cancelled && setRoot(entries))
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  useEffect(() => {
    if (!openPath) return;
    let cancelled = false;
    api
      .file(workspaceId, openPath)
      .then((content) => {
        if (cancelled) return;
        setError(null);
        setFile(content);
      })
      .catch((e: Error) => {
        if (cancelled) return;
        setFile(null);
        setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, openPath, version]);

  return (
    <aside
      ref={ref}
      aria-label={tr("File del progetto")}
      style={width === null ? undefined : { width }}
      className="relative flex h-full w-[min(44rem,45vw)] max-w-[calc(100%-36rem)] min-w-[22.5rem] shrink-0 flex-col border-l border-border/60 bg-sidebar"
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={tr("Larghezza del pannello File")}
        tabIndex={0}
        title={tr("Trascina per cambiare la larghezza · doppio clic per tornare a quella iniziale")}
        className="absolute inset-y-0 -left-1 z-30 w-2 cursor-col-resize touch-none outline-none after:absolute after:inset-y-0 after:left-[3px] after:w-0.5 after:transition-colors hover:after:bg-primary/50 focus-visible:after:bg-primary active:after:bg-primary/70"
        {...handle}
      />
      <div className="flex h-14 shrink-0 items-center gap-2 border-b border-border/60 px-3">
        <span className="min-w-0 truncate text-sm font-medium">{workspaceName}</span>
        {file ? (
          <span className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground">/ {file.path}</span>
        ) : (
          <span className="flex-1" />
        )}
        <Button variant="ghost" size="sm" onClick={() => setProjectOpen(true)} title={tr("Stack, specialista predefinito, convenzioni e documenti del progetto")}>
          <FolderCog />{" "}{tr("Progetto")}</Button>
        <Button variant="ghost" size="sm" onClick={() => setPrOpen(true)} title={tr("Crea una pull request con i file modificati")}>
          <GitPullRequest /> Pull request
        </Button>
        <Button variant="ghost" size="icon-sm" onClick={onClose} title={tr("Chiudi")}>
          <X />
        </Button>
      </div>
      <div className="flex items-center gap-2 border-b border-border/60 px-2 py-1">
        <IndexBadge workspaceId={workspaceId} />
      </div>
      <ProjectDialog workspaceId={workspaceId} workspaceName={workspaceName} open={projectOpen} onClose={() => setProjectOpen(false)} />
      {prOpen ? <PullRequestDialog workspaceId={workspaceId} onClose={() => setPrOpen(false)} /> : null}
      <div className="flex min-h-0 flex-1">
        <nav className="w-[min(14rem,40%)] shrink-0 overflow-auto border-r border-border/60 py-2">
          {root === null ? (
            <LoaderCircle className="m-3 size-4 animate-spin text-muted-foreground" />
          ) : (
            <ul>
              {root.map((e) => (
                <TreeNode key={e.path} workspaceId={workspaceId} entry={e} depth={0} selected={openPath} onOpenFile={(p) => onOpenFile(p)} />
              ))}
            </ul>
          )}
        </nav>
        <div className="min-w-0 flex-1 overflow-auto">
          {error ? <p className="p-4 text-sm text-destructive">{error}</p> : null}
          {file ? (
            <pre className="py-2 font-mono text-[0.75rem] leading-[1.6]">
              {file.text.split("\n").map((line, i) => (
                <div key={i} className="flex hover:bg-white/[0.03]">
                  <span className="w-12 shrink-0 pr-3 text-right text-muted-foreground/70 select-none">
                    {file.start_line + i}
                  </span>
                  <span className="whitespace-pre pr-4">{line || " "}</span>
                </div>
              ))}
            </pre>
          ) : !error ? (
            <p className="p-4 text-sm text-muted-foreground">{tr("Seleziona un file per vederlo.")}</p>
          ) : null}
        </div>
      </div>
    </aside>
  );
}
