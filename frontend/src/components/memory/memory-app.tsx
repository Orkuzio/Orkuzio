"use client";

import { Globe, Brain, History, LoaderCircle, Pencil, Pin, PinOff, Plus, Search, Sparkles, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type Fact, type FactKind, type GraphEdge, type GraphNode, type MemoryStatus, memoryApi, type Workspace } from "@/lib/api";
import { cn } from "@/lib/utils";

import { KIND_COLORS, MemoryGraph } from "./memory-graph";
import { DecisionDetails, ReviewPanel } from "@/components/memory/review-panel";
import { LOCALE, tr } from "@/i18n";

const KINDS: [FactKind, string][] = [
  ["profile", tr("profilo")],
  ["preference", tr("preferenza")],
  ["decision", tr("decisione")],
  ["problem", tr("problema")],
  ["solution", tr("soluzione")],
  ["project", tr("progetto")],
  ["fact", tr("fatto")],
];
const KIND_LABEL = Object.fromEntries(KINDS) as Record<FactKind, string>;
const SOURCE_LABEL = { conversation: tr("da una conversazione"), agent: tr("da un agente"), user: tr("scritto da te") };


/** Ambito «globale» nel modulo dei nuovi ricordi (vale anche dentro i workspace). */
const GLOBAL = "__global__";
function FactRow({
  fact,
  workspaces,
  onChanged,
}: {
  fact: Fact;
  workspaces: Workspace[];
  onChanged: () => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(fact.content);
  const [history, setHistory] = useState<Fact[] | null>(null);
  const [busy, setBusy] = useState(false);
  const workspace = workspaces.find((w) => w.id === fact.workspace_id);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    try {
      await action();
      await onChanged();
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="group flex flex-col gap-1.5 rounded-lg border border-border bg-card px-3 py-2 text-sm">
      <div className="flex items-start gap-2">
        <span className="mt-0.5 shrink-0 rounded-full border border-border px-1.5 text-[0.74rem] text-muted-foreground">
          {KIND_LABEL[fact.kind] ?? fact.kind}
        </span>
        {editing ? (
          <textarea
            className="min-h-16 flex-1 rounded-md border border-border bg-background p-2 text-sm"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            aria-label={tr("Testo del ricordo")}
          />
        ) : (
          <div className="min-w-0 flex-1">
            <p>
              {fact.subject ? <span className="text-muted-foreground">{fact.subject}: </span> : null}
              {fact.content}
            </p>
            {fact.kind === "decision" && fact.details ? <DecisionDetails details={fact.details} /> : null}
          </div>
        )}
        <div className={cn("flex shrink-0 opacity-0 transition-opacity group-hover:opacity-100", (editing || busy) && "opacity-100")}>
          {editing ? (
            <>
              <Button
                size="xs"
                disabled={busy || draft.trim().length < 8}
                onClick={() =>
                  void run(async () => {
                    await memoryApi.update(fact.id, { content: draft.trim() });
                    setEditing(false);
                  })
                }
              >{tr("Salva")}</Button>
              <Button size="icon-xs" variant="ghost" onClick={() => setEditing(false)} title={tr("Annulla")}>
                <X />
              </Button>
            </>
          ) : (
            <>
              <Button size="icon-xs" variant="ghost" title={tr("Modifica (la versione vecchia resta nello storico)")} onClick={() => setEditing(true)}>
                <Pencil />
              </Button>
              <Button
                size="icon-xs"
                variant="ghost"
                title={fact.pinned ? tr("Togli dal profilo") : tr("Metti nel profilo (sempre nel contesto)")}
                onClick={() => void run(() => memoryApi.update(fact.id, { pinned: !fact.pinned }))}
              >
                {fact.pinned ? <PinOff /> : <Pin />}
              </Button>
              {!fact.workspace_id ? (
                <Button
                  size="icon-xs"
                  variant="ghost"
                  title={fact.is_global ? tr("Togli «globale»: varrà solo fuori dai workspace") : tr("Rendi globale: varrà anche dentro i workspace")}
                  aria-pressed={fact.is_global}
                  onClick={() => void run(() => memoryApi.update(fact.id, { is_global: !fact.is_global }))}
                >
                  <Globe className={fact.is_global ? "text-primary" : undefined} />
                </Button>
              ) : null}
              <Button
                size="icon-xs"
                variant="ghost"
                title={tr("Versioni precedenti")}
                onClick={async () => setHistory(history ? null : await memoryApi.history(fact.id))}
              >
                <History />
              </Button>
              <Button size="icon-xs" variant="ghost" title={tr("Dimentica")} onClick={() => void run(() => memoryApi.remove(fact.id))}>
                <Trash2 />
              </Button>
            </>
          )}
        </div>
      </div>
      <p className="text-[0.76rem] text-muted-foreground">
        {SOURCE_LABEL[fact.source] ?? fact.source}{" "}{tr("· fiducia")}{" "}{Math.round(fact.confidence * 100)}% ·{" "}
        {workspace ? `workspace ${workspace.name}` : fact.is_global ? tr("globale: ovunque") : tr("solo fuori dai workspace")} · {new Date(fact.updated_at).toLocaleDateString(LOCALE)}
        {fact.conversation_id ? (
          <>
            {" · "}
            <a className="hover:text-foreground hover:underline" href={`/?c=${fact.conversation_id}`}>{tr("conversazione")}</a>
          </>
        ) : null}
      </p>
      {history ? (
        history.length ? (
          <ul className="border-l border-border/60 pl-3 text-xs text-muted-foreground">
            {history.map((h) => (
              <li key={h.id} className="line-through decoration-muted-foreground/40">
                {h.content} <span className="no-underline">({new Date(h.created_at).toLocaleDateString(LOCALE)})</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-muted-foreground">{tr("Nessuna versione precedente.")}</p>
        )
      ) : null}
    </li>
  );
}

function AddFact({ workspaces, onAdded }: { workspaces: Workspace[]; onAdded: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [content, setContent] = useState("");
  const [kind, setKind] = useState<FactKind>("preference");
  const [workspaceId, setWorkspaceId] = useState(GLOBAL); // come prima: un ricordo scritto a mano vale ovunque, ora per scelta esplicita
  const [error, setError] = useState<string | null>(null);
  if (!open)
    return (
      <Button size="sm" variant="secondary" onClick={() => setOpen(true)}>
        <Plus />{" "}{tr("Aggiungi un ricordo")}</Button>
    );
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border bg-card p-3 text-sm">
      <textarea
        className="min-h-16 rounded-md border border-border bg-background p-2"
        placeholder={tr("Es. Uso Linux Mint e preferisco risposte brevi con esempi di codice.")}
        value={content}
        onChange={(e) => setContent(e.target.value)}
        aria-label={tr("Nuovo ricordo")}
      />
      <div className="flex flex-wrap items-center gap-2">
        <select className="h-8 rounded-md border border-border bg-background px-2" value={kind} onChange={(e) => setKind(e.target.value as FactKind)} aria-label={tr("Tipo")}>
          {KINDS.map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </select>
        <select className="h-8 rounded-md border border-border bg-background px-2" value={workspaceId} onChange={(e) => setWorkspaceId(e.target.value)} aria-label={tr("Ambito")}>
          <option value={GLOBAL}>{tr("Globale: vale ovunque")}</option>
          <option value="">{tr("Solo fuori dai workspace")}</option>
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>{tr("Solo in")}{" "}{w.name}
            </option>
          ))}
        </select>
        <div className="ml-auto flex gap-2">
          <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>{tr("Annulla")}</Button>
          <Button
            size="sm"
            disabled={content.trim().length < 8}
            onClick={async () => {
              setError(null);
              try {
                await memoryApi.create({
                  content: content.trim(),
                  kind,
                  workspace_id: workspaceId && workspaceId !== GLOBAL ? workspaceId : null,
                  is_global: workspaceId === GLOBAL,
                });
                setContent("");
                setOpen(false);
                await onAdded();
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e));
              }
            }}
          >{tr("Ricorda")}</Button>
        </div>
      </div>
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
    </div>
  );
}

export function MemoryApp() {
  const [status, setStatus] = useState<MemoryStatus | null>(null);
  const [facts, setFacts] = useState<Fact[] | null>(null);
  const [profile, setProfile] = useState<Fact[]>([]);
  const [graph, setGraph] = useState<{ nodes: GraphNode[]; edges: GraphEdge[] }>({ nodes: [], edges: [] });
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<FactKind | "">("");
  const [workspaceId, setWorkspaceId] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [entityFacts, setEntityFacts] = useState<Fact[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Dalla ricerca rapida (Ctrl+K) si arriva con le parole già scritte.
  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get("q");
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (wanted) setQuery(wanted);
  }, []);

  const reload = useCallback(async () => {
    try {
      const [s, f, p, g, w] = await Promise.all([
        memoryApi.status(),
        memoryApi.facts({ q: query.trim(), kind: kind || undefined, workspace_id: workspaceId || undefined }),
        memoryApi.facts({ pinned: true }),
        memoryApi.graph(workspaceId || null),
        api.workspaces(),
      ]);
      setStatus(s);
      setFacts(f.filter((x) => !x.pinned || query.trim()));
      setProfile(p);
      setGraph(g);
      setWorkspaces(w);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [query, kind, workspaceId]);

  useEffect(() => {
    const timer = setTimeout(() => void reload(), query ? 300 : 0);
    return () => clearTimeout(timer);
  }, [reload, query]);

  // Mentre legge le conversazioni passate si aggiorna da sola.
  useEffect(() => {
    if (!status?.extracting) return;
    const timer = setInterval(() => void reload(), 2500);
    return () => clearInterval(timer);
  }, [status?.extracting, reload]);

  useEffect(() => {
    if (!selected) return;
    void memoryApi.entityFacts(selected).then(setEntityFacts);
  }, [selected]);

  const selectedNode = graph.nodes.find((n) => n.id === selected);

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-8">
        <header className="flex flex-wrap items-center gap-3">
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <Brain className="size-5 text-primary" />{" "}{tr("Memoria")}</h1>
          {status ? (
            <span className="text-sm text-muted-foreground">
              {status.facts}{" "}{tr("ricordi ·")}{" "}{status.entities}{" "}{tr("entità ·")}{" "}{status.conversations_read}{" "}{tr("conversazioni lette")}{status.to_review ? (" " + tr("· {0} da rivedere", status.to_review)) : ""}
            </span>
          ) : null}
          <span className="ml-auto flex items-center gap-1 text-sm text-muted-foreground">{tr("Esporta:")}<a className="text-primary hover:underline" href="/api/memory/export?format=json" download>
              JSON
            </a>
            ·
            <a className="text-primary hover:underline" href="/api/memory/export?format=markdown" download>
              Markdown
            </a>
          </span>
          <Button
            size="sm"
            variant="secondary"
            disabled={status?.extracting}
            title={tr("Un modello locale legge le conversazioni non ancora lette ed estrae fatti, entità e relazioni")}
            onClick={async () => setStatus(await memoryApi.extract())}
          >
            {status?.extracting ? <LoaderCircle className="animate-spin" /> : <Sparkles />}
            {status?.extracting ? tr("Sto leggendo le conversazioni…") : tr("Leggi le conversazioni passate")}
          </Button>
        </header>

        {error ? <p className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</p> : null}

        <ReviewPanel workspaces={workspaces} onChanged={reload} />

        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
          <div className="flex min-w-0 flex-col gap-4">
            <section className="flex flex-col gap-2">
              <h2 className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
                <Pin className="size-3.5" />{" "}{tr("Profilo · sempre nel contesto")}</h2>
              {profile.length ? (
                <ul className="flex flex-col gap-1.5">
                  {profile.map((f) => (
                    <FactRow key={f.id} fact={f} workspaces={workspaces} onChanged={reload} />
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-muted-foreground">{tr("Ancora niente: preferenze e profilo (hardware, strumenti, abitudini) finiscono qui.")}</p>
              )}
            </section>

            <section className="flex flex-col gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative min-w-48 flex-1">
                  <Search className="absolute top-2.5 left-2.5 size-3.5 text-muted-foreground" />
                  <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={tr("Cerca nella memoria…")} className="pl-8" />
                </div>
                <select
                  className="h-8 rounded-md border border-border bg-background px-2 text-sm"
                  value={workspaceId}
                  onChange={(e) => setWorkspaceId(e.target.value)}
                  aria-label="Workspace"
                >
                  <option value="">{tr("Tutti")}</option>
                  {workspaces.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-wrap gap-1">
                {[["", tr("tutti")] as [FactKind | "", string], ...KINDS].map(([k, label]) => (
                  <button
                    key={k || "all"}
                    onClick={() => setKind(k)}
                    className={cn(
                      "rounded-full border px-2 py-0.5 text-xs",
                      kind === k ? "border-primary/60 bg-primary/15 text-primary" : "border-border text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <AddFact workspaces={workspaces} onAdded={reload} />
              {facts === null ? (
                <LoaderCircle className="size-4 animate-spin text-muted-foreground" />
              ) : facts.length ? (
                <ul className="flex flex-col gap-1.5">
                  {facts.map((f) => (
                    <FactRow key={f.id} fact={f} workspaces={workspaces} onChanged={reload} />
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-muted-foreground">
                  {query ? tr("Nessun ricordo simile.") : tr("Nessun ricordo: chatta un po' o fai leggere le conversazioni passate.")}
                </p>
              )}
            </section>
          </div>

          <section className="flex min-w-0 flex-col gap-3">
            <h2 className="text-sm font-semibold text-muted-foreground">Knowledge graph</h2>
            <MemoryGraph nodes={graph.nodes} edges={graph.edges} selected={selected} onSelect={setSelected} />
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
              {Object.entries(KIND_COLORS).map(([k, color]) => (
                <span key={k} className="flex items-center gap-1">
                  <span className="size-2 rounded-full" style={{ background: color }} /> {k}
                </span>
              ))}
            </div>
            {selectedNode ? (
              <div className="flex flex-col gap-2 rounded-lg border border-border bg-card p-3 text-sm">
                <div className="flex items-center gap-2">
                  <span className="size-2.5 rounded-full" style={{ background: KIND_COLORS[selectedNode.kind] ?? KIND_COLORS.concept }} />
                  <span className="font-medium">{selectedNode.name}</span>
                  <span className="text-xs text-muted-foreground">{selectedNode.kind}</span>
                  <Button
                    className="ml-auto"
                    size="icon-xs"
                    variant="ghost"
                    title={tr("Togli questa entità dal grafo")}
                    onClick={async () => {
                      await memoryApi.removeEntity(selectedNode.id);
                      setSelected(null);
                      await reload();
                    }}
                  >
                    <Trash2 />
                  </Button>
                </div>
                {selectedNode.description ? <p className="text-muted-foreground">{selectedNode.description}</p> : null}
                <ul className="flex flex-col gap-1 text-xs">
                  {graph.edges
                    .filter((e) => e.source === selectedNode.id || e.target === selectedNode.id)
                    .map((e) => {
                      const other = graph.nodes.find((n) => n.id === (e.source === selectedNode.id ? e.target : e.source));
                      return (
                        <li key={e.id}>
                          <button className="hover:text-primary" onClick={() => setSelected(other?.id ?? null)}>
                            {e.source === selectedNode.id ? `—${e.kind}→ ${other?.name}` : `${other?.name} —${e.kind}→`}
                          </button>
                        </li>
                      );
                    })}
                </ul>
                {entityFacts?.length ? (
                  <ul className="flex flex-col gap-1 border-t border-border/60 pt-2">
                    {entityFacts.map((f) => (
                      <li key={f.id} className="text-xs">
                        <span className="text-muted-foreground">[{KIND_LABEL[f.kind] ?? f.kind}]</span> {f.content}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">{tr("Clicca un nodo per vedere i suoi collegamenti e i ricordi che lo citano.")}</p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
