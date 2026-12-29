"use client";

import { Brain, CornerDownLeft, FolderOpen, LayoutDashboard, ListPlus, type LucideIcon, MessageSquare, MessageSquarePlus, Search, Settings, Users } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { api, type ConversationSummary, type Team, teamApi, type Workspace, workApi } from "@/lib/api";
import { useMode } from "@/lib/mode";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const OPEN_EVENT = "aiorch:palette";
const WORKSPACE_KEY = "aiorch.workspace";
/** Quante voci per gruppo senza scrivere niente, e quante cercando. */
const IDLE = 5;
const FOUND = 8;

/** Apre la ricerca rapida da un pulsante. */
export function openPalette() {
  window.dispatchEvent(new Event(OPEN_EVENT));
}

type Command = { id: string; group: string; label: string; hint?: string; icon: LucideIcon; run: () => void };

/** Le ultime (`true`) in modalità Base compaiono solo cercandole. */
const PAGES: [string, string, boolean?][] = [
  ["/dashboard", "Dashboard"],
  ["/team", tr("Tavolo di lavoro")],
  ["/activity", tr("Attività e modifiche da approvare")],
  ["/memory", tr("Memoria")],
  ["/monitor", "Monitor"],
  ["/routines", tr("Routine"), true],
  ["/trace", tr("Traccia"), true],
];

const plain = (text: string) => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();

/** Ctrl+K (⌘K): cercare una chat, aprire un tavolo o una sezione, cambiare workspace, segnare
 *  un'attività, cercare nella memoria. */
export function CommandPalette() {
  const router = useRouter();
  const pathname = usePathname();
  const expert = useMode() === "expert";
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [teams, setTeams] = useState<Team[]>([]);
  const [message, setMessage] = useState<string | null>(null);

  const show = useCallback(() => {
    setQuery("");
    setIndex(0);
    setMessage(null);
    setOpen(true);
    // Se una lettura non riesce restano le altre voci.
    void api.conversations().then(setConversations, () => setConversations([]));
    void api.workspaces().then(setWorkspaces, () => setWorkspaces([]));
    void teamApi.list().then(setTeams, () => setTeams([]));
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "k") {
        event.preventDefault();
        show();
      }
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener(OPEN_EVENT, show);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener(OPEN_EVENT, show);
    };
  }, [show]);

  const commands = useMemo(() => {
    // Chat e tavolo leggono l'indirizzo solo all'apertura: se ci si è già, si ricarica la pagina.
    const go = (href: string) => {
      setOpen(false);
      if (href.split("?")[0] === pathname) window.location.assign(href);
      else router.push(href);
    };
    const wanted = query.trim();
    const words = plain(wanted).split(/\s+/).filter(Boolean);
    const pick = (list: Command[]) =>
      list.filter((c) => words.every((w) => plain(`${c.label} ${c.group} ${c.hint ?? ""}`).includes(w))).slice(0, words.length ? FOUND : IDLE);
    const names = new Map(workspaces.map((w) => [w.id, w.name]));
    const pages: Command[] = [
      { id: "new", group: tr("Vai a"), label: tr("Nuova chat"), icon: MessageSquarePlus, run: () => go("/") },
      ...PAGES.filter(([, , advanced]) => expert || words.length > 0 || !advanced).map(([href, label]) => ({ id: href, group: tr("Vai a"), label, icon: LayoutDashboard, run: () => go(href) })),
      { id: "settings", group: tr("Vai a"), label: tr("Impostazioni e modelli"), icon: Settings, run: () => go("/settings/provider") },
      ...(words.length ? [{ id: "setup", group: tr("Vai a"), label: tr("Configurazione iniziale guidata"), icon: Settings, run: () => go("/benvenuto") }] : []),
    ];
    const found = [
      ...pick(teams.map((t) => ({ id: t.id, group: tr("Tavoli"), label: t.name, icon: Users, run: () => go(`/team?team=${t.id}`) }))),
      ...pick(conversations.map((c) => ({ id: c.id, group: "Chat", label: c.title, hint: c.workspace_id ? names.get(c.workspace_id) : undefined, icon: MessageSquare, run: () => go(`/?c=${c.id}`) }))),
      ...pick(
        workspaces.map((w) => ({
          id: w.id,
          group: "Workspace",
          label: tr("Lavora su {0}", w.name),
          icon: FolderOpen,
          run: () => {
            window.localStorage.setItem(WORKSPACE_KEY, w.id);
            setOpen(false);
            // Si ricarica apposta: la chat legge il workspace solo all'apertura.
            // eslint-disable-next-line @next/next/no-location-assign-relative-destination
            window.location.assign("/");
          },
        })),
      ),
      ...(words.length ? pick(pages) : pages),
    ];
    if (!wanted) return found;
    const actions: Command[] = [
      { id: "memory", group: tr("Con quello che hai scritto"), label: tr("Cerca «{0}» nella memoria", wanted), icon: Brain, run: () => go(`/memory?q=${encodeURIComponent(wanted)}`) },
      {
        id: "task",
        group: tr("Con quello che hai scritto"),
        label: tr("Segna l’attività «{0}»", wanted),
        icon: ListPlus,
        run: () =>
          void workApi.addTask(wanted, window.localStorage.getItem(WORKSPACE_KEY)).then(
            () => {
              setQuery("");
              setMessage(tr("Attività «{0}» segnata.", wanted));
            },
            (e: unknown) => setMessage(e instanceof Error ? e.message : String(e)),
          ),
      },
    ];
    return [...found, ...actions];
  }, [query, conversations, workspaces, teams, pathname, router, expert]);

  const selected = Math.min(index, Math.max(commands.length - 1, 0));

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent showCloseButton={false} className="top-[12%] flex max-h-[70dvh] translate-y-0 flex-col gap-0 overflow-hidden p-0 sm:max-w-xl">
        <DialogTitle className="sr-only">{tr("Ricerca rapida")}</DialogTitle>
        <div className="flex items-center gap-3 border-b border-border px-4">
          <Search className="size-4 shrink-0 text-muted-foreground" />
          <input
            autoFocus
            role="combobox"
            aria-expanded
            aria-controls="palette-list"
            aria-activedescendant={commands[selected] ? `palette-${selected}` : undefined}
            aria-label={tr("Cerca chat, tavoli, sezioni")}
            placeholder={tr("Cerca una chat, un tavolo, una sezione…")}
            className="h-12 min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-muted-foreground"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setIndex(0);
              setMessage(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                const step = e.key === "ArrowDown" ? 1 : -1;
                const next = (selected + step + commands.length) % Math.max(commands.length, 1);
                setIndex(next);
                document.getElementById(`palette-${next}`)?.scrollIntoView({ block: "nearest" });
              }
              if (e.key === "Enter") {
                e.preventDefault();
                commands[selected]?.run();
              }
            }}
          />
        </div>
        {message ? <p role="status" className="border-b border-border px-4 py-2 text-sm">{message}</p> : null}
        <ul id="palette-list" role="listbox" aria-label={tr("Risultati")} className="thin-scroll min-h-0 flex-1 overflow-y-auto p-2">
          {commands.map((c, i) => (
            <li key={`${c.group}-${c.id}`} role="presentation">
              {i === 0 || commands[i - 1].group !== c.group ? <p className="px-3 pt-2 pb-1 text-xs font-medium text-muted-foreground">{c.group}</p> : null}
              <button
                type="button"
                id={`palette-${i}`}
                role="option"
                aria-selected={i === selected}
                onMouseMove={() => setIndex(i)}
                onClick={c.run}
                className={cn("flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm", i === selected && "bg-muted")}
              >
                <c.icon className="size-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1 truncate">{c.label}</span>
                {c.hint ? <span className="shrink-0 text-xs text-muted-foreground">{c.hint}</span> : null}
                {i === selected ? <CornerDownLeft className="size-3.5 shrink-0 text-muted-foreground" /> : null}
              </button>
            </li>
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
}
