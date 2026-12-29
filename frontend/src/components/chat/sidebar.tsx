"use client";

import {
  Activity,
  Brain,
  CalendarClock,
  ChevronRight,
  Gauge,
  LayoutDashboard,
  type LucideIcon,
  MessageSquarePlus,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Search,
  Settings,
  Trash2,
  Users,
  Waypoints,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import { AppLogo } from "@/components/brand/app-logo";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { EmergencyStopButton } from "@/components/ui/emergency-stop";
import { Hint } from "@/components/ui/hint";
import { ScrollArea } from "@/components/ui/scroll-area";
import { openPalette } from "@/components/shell/command-palette";
import { ModeSwitch } from "@/components/shell/mode-switch";
import type { ConversationSummary, Workspace } from "@/lib/api";
import { useMode } from "@/lib/mode";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

type Props = {
  conversations: ConversationSummary[];
  /** I progetti (workspace) e quello scelto: le chat si raggruppano per progetto. */
  workspaces: Workspace[];
  workspaceId: string | null;
  /** Riferimento per "Oggi"/"Ieri": aggiornato a ogni caricamento della lista. */
  now: Date;
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
  /** Contenuto sopra le conversazioni (selettore del workspace): solo a sidebar aperta. */
  top?: ReactNode;
};

/** Le sezioni dell'app, come voci di menu (icona ed etichetta; solo icona a sidebar chiusa).
 *  Quelle `expert` compaiono solo in modalità «Esperto» (lib/mode). */
const SECTIONS: { href: string; label: string; hint: string; icon: LucideIcon; expert?: boolean }[] = [
  { href: "/dashboard", label: "Dashboard", hint: tr("Cosa fa il sistema, cosa aspetta te, errori e costi"), icon: LayoutDashboard },
  { href: "/team", label: tr("Tavolo di lavoro"), hint: tr("Un team di agenti su un compito"), icon: Users },
  { href: "/activity", label: tr("Attività"), hint: tr("Lavori in corso, da approvare, modifiche recenti"), icon: Activity },
  { href: "/routines", label: tr("Routine"), hint: tr("Agenti che lavorano da soli, a orario o a evento"), icon: CalendarClock, expert: true },
  { href: "/memory", label: tr("Memoria"), hint: tr("Ricordi, profilo e knowledge graph"), icon: Brain },
  { href: "/monitor", label: "Monitor", hint: tr("GPU, modelli in memoria, velocità, costi e registro"), icon: Gauge },
  { href: "/trace", label: tr("Traccia"), hint: tr("Ogni passo di una richiesta, con token e tempi"), icon: Waypoints, expert: true },
];

const WIDTH_KEY = "aiorch.sidebar.width";
const COLLAPSED_KEY = "aiorch.sidebar.collapsed";
const CLOSED_KEY = "aiorch.sidebar.closed-projects";
/** Quante chat per progetto prima di «Mostra tutte». */
const PER_PROJECT = 5;
const GENERAL = "generale";
const MIN_WIDTH = 220;
const MAX_WIDTH = 440;
const DEFAULT_WIDTH = 272;

const clamp = (value: number) => Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, Math.round(value)));

function groupLabel(iso: string, now: Date): string {
  const date = new Date(iso);
  const days = Math.floor(
    (new Date(now.toDateString()).getTime() - new Date(date.toDateString()).getTime()) / 86_400_000,
  );
  if (days <= 0) return tr("Oggi");
  if (days === 1) return tr("Ieri");
  if (days < 7) return tr("Ultimi 7 giorni");
  if (days < 30) return tr("Ultimi 30 giorni");
  return date.toLocaleDateString(LOCALE, { month: "long", year: "numeric" });
}

/** Voce di menu: con l'etichetta a sidebar aperta, solo l'icona (e il tooltip) a sidebar chiusa. */
function NavItem({
  collapsed,
  icon: Icon,
  label,
  hint,
  href,
  onClick,
}: {
  collapsed: boolean;
  icon: LucideIcon;
  label: string;
  hint: string;
  href?: string;
  onClick?: () => void;
}) {
  const pathname = usePathname();
  // Le impostazioni sono una sola voce per tutte le loro pagine.
  const active = href !== undefined && pathname.startsWith(href === "/settings/provider" ? "/settings" : href);
  const className = cn(
    "relative flex h-10 items-center gap-3 rounded-lg text-sm font-medium text-sidebar-foreground transition-colors hover:bg-sidebar-accent",
    collapsed ? "w-9 justify-center" : "w-full px-2.5",
    // La sezione aperta: verde, con la barretta a sinistra.
    active && "bg-primary/10 text-primary before:absolute before:inset-y-1.5 before:left-0 before:w-0.5 before:rounded-full before:bg-primary hover:bg-primary/15 [&_svg]:text-primary",
  );
  const content = (
    <>
      <Icon className={cn("size-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
      {collapsed ? null : <span className="truncate">{label}</span>}
    </>
  );
  const control = href ? (
    <Link href={href} className={className} aria-label={label} aria-current={active ? "page" : undefined}>
      {content}
    </Link>
  ) : (
    <button type="button" onClick={onClick} className={className} aria-label={label}>
      {content}
    </button>
  );
  return (
    <Hint label={collapsed ? `${label}: ${hint}` : hint} side="right">
      {control}
    </Hint>
  );
}

export function Sidebar({ conversations, workspaces, workspaceId, now, activeId, onSelect, onNew, onRename, onDelete, top }: Props) {
  const [closed, setClosed] = useState<string[]>([]);
  const [expanded, setExpanded] = useState<string[]>([]);
  const { confirm } = useConfirm();
  const [editing, setEditing] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  const [dragging, setDragging] = useState(false);
  const mode = useMode();
  const pathname = usePathname();
  const drag = useRef<{ x: number; width: number } | null>(null);

  // Larghezza e stato ricordati tra una visita e l'altra (letti dopo il primo render: niente
  // differenze con il server).
  useEffect(() => {
    const stored = Number(window.localStorage.getItem(WIDTH_KEY));
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (stored) setWidth(clamp(stored));
    setCollapsed(window.localStorage.getItem(COLLAPSED_KEY) === "1");
    try {
      setClosed(JSON.parse(window.localStorage.getItem(CLOSED_KEY) ?? "[]") as string[]);
    } catch {
      setClosed([]);
    }
  }, []);

  const toggle = useCallback(() => {
    setCollapsed((value) => {
      window.localStorage.setItem(COLLAPSED_KEY, value ? "0" : "1");
      return !value;
    });
  }, []);

  const resize = useCallback((next: number) => {
    const value = clamp(next);
    setWidth(value);
    window.localStorage.setItem(WIDTH_KEY, String(value));
  }, []);

  // Ctrl/⌘ + B apre e chiude la sidebar, come negli editor.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "b") {
        event.preventDefault();
        toggle();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [toggle]);

  // La pagina aperta resta nel menu anche se è da esperti (ci si arriva da un link).
  const sections = SECTIONS.filter((s) => mode === "expert" || !s.expert || pathname.startsWith(s.href));

  // Con chat di più progetti si raggruppa per progetto (quello scelto per primo, poi dal più
  // recente); altrimenti per data.
  const names = new Map(workspaces.map((w) => [w.id, w.name]));
  const projectOf = (c: ConversationSummary) => (c.workspace_id && names.has(c.workspace_id) ? c.workspace_id : GENERAL);
  const byProject = conversations.some((c) => projectOf(c) !== GENERAL);
  const groups = new Map<string, ConversationSummary[]>();
  for (const c of conversations) {
    const key = byProject ? projectOf(c) : groupLabel(c.updated_at, now);
    groups.set(key, [...(groups.get(key) ?? []), c]);
  }
  const current = workspaceId ?? GENERAL;
  const ordered = byProject ? [...groups].sort(([a], [b]) => Number(b === current) - Number(a === current)) : [...groups];

  const toggleProject = (key: string) => {
    const next = closed.includes(key) ? closed.filter((k) => k !== key) : [...closed, key];
    setClosed(next);
    window.localStorage.setItem(CLOSED_KEY, JSON.stringify(next));
  };

  if (collapsed) {
    return (
      <aside
        aria-label={tr("Barra laterale")}
        className="flex h-full w-14 shrink-0 flex-col items-center gap-1 border-r border-border/60 bg-sidebar py-3"
      >
        <Hint label={tr("Apri la barra laterale (Ctrl+B)")} side="right">
          <Button variant="ghost" size="icon" aria-label={tr("Apri la barra laterale")} onClick={toggle} className="group mb-2">
            <AppLogo size={30} className="size-7.5 group-hover:hidden" />
            <PanelLeftOpen className="hidden size-5 group-hover:block" />
          </Button>
        </Hint>
        <NavItem collapsed icon={MessageSquarePlus} label={tr("Nuova chat")} hint={tr("una conversazione nuova")} onClick={onNew} />
        <NavItem collapsed icon={Search} label={tr("Cerca")} hint={tr("chat, progetti, sezioni (Ctrl+K)")} onClick={openPalette} />
        {sections.map((s) => (
          <NavItem key={s.href} collapsed href={s.href} label={s.label} hint={s.hint} icon={s.icon} />
        ))}
        <div className="mt-auto flex flex-col items-center gap-1">
          <EmergencyStopButton />
          <NavItem collapsed icon={Settings} label={tr("Impostazioni")} hint={tr("modelli, modalità Auto, servizi collegati (MCP), privacy")} href="/settings/provider" />
        </div>
      </aside>
    );
  }

  return (
    <aside
      aria-label={tr("Barra laterale")}
      style={{ width }}
      className={cn("relative flex h-full shrink-0 flex-col border-r border-border/60 bg-sidebar", dragging && "select-none")}
    >
      <div className="flex items-center justify-between gap-2 px-3 pt-3 pb-2">
        <button type="button" className="flex min-w-0 items-center gap-2 rounded-md px-1 py-1" onClick={onNew} title={tr("Nuova chat")}>
          <AppLogo size={32} />
          <span className="truncate text-sm font-semibold tracking-wide">ORKUZIO</span>
        </button>
        <Hint label={tr("Chiudi la barra laterale (Ctrl+B)")} side="right">
          <Button variant="ghost" size="icon-sm" aria-label={tr("Chiudi la barra laterale")} onClick={toggle}>
            <PanelLeftClose />
          </Button>
        </Hint>
      </div>

      <nav aria-label={tr("Sezioni")} className="flex flex-col gap-0.5 px-2 pb-2">
        <NavItem collapsed={false} icon={MessageSquarePlus} label={tr("Nuova chat")} hint={tr("Una conversazione nuova")} onClick={onNew} />
        <NavItem collapsed={false} icon={Search} label={tr("Cerca")} hint={tr("Chat, progetti, sezioni (Ctrl+K)")} onClick={openPalette} />
        {sections.map((s) => (
          <NavItem key={s.href} collapsed={false} href={s.href} label={s.label} hint={s.hint} icon={s.icon} />
        ))}
      </nav>

      <div className="border-t border-border/60 pt-2">{top}</div>

      <ScrollArea className="min-h-0 flex-1">
        <nav aria-label={tr("Conversazioni")} className="flex flex-col gap-4 px-2 pb-4">
          {conversations.length === 0 ? (
            <p className="px-2 pt-2 text-sm text-muted-foreground">{tr("Nessuna conversazione.")}</p>
          ) : null}
          {ordered.map(([key, all]) => {
            const open = !byProject || !closed.includes(key);
            const whole = !byProject || expanded.includes(key);
            // La chat aperta si vede sempre, anche se è oltre le prime.
            const items = !open ? [] : whole ? all : all.filter((c, i) => i < PER_PROJECT || c.id === activeId);
            return (
            <div key={key} className="flex flex-col gap-0.5">
              {byProject ? (
                <button
                  type="button"
                  aria-expanded={open}
                  onClick={() => toggleProject(key)}
                  className="flex items-center gap-1.5 rounded-md px-2 py-1 text-left text-[0.76rem] font-medium text-muted-foreground hover:text-foreground"
                >
                  <ChevronRight className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} />
                  <span className="truncate">{names.get(key) ?? tr("Generale")}</span>
                  <span className="ml-auto tabular-nums text-muted-foreground/70">{all.length}</span>
                </button>
              ) : (
                <p className="px-2 pb-1 text-[0.76rem] font-medium text-muted-foreground">{key}</p>
              )}
              {items.map((c) =>
                editing === c.id ? (
                  <input
                    key={c.id}
                    autoFocus
                    defaultValue={c.title}
                    className="rounded-xl border border-ring bg-background px-2.5 py-2 text-sm outline-none"
                    onBlur={(e) => {
                      const title = e.currentTarget.value.trim();
                      if (title && title !== c.title) onRename(c.id, title);
                      setEditing(null);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") e.currentTarget.blur();
                      if (e.key === "Escape") setEditing(null);
                    }}
                  />
                ) : (
                  <div
                    key={c.id}
                    className={cn(
                      "group flex items-center rounded-xl text-sm text-muted-foreground transition-colors hover:bg-sidebar-accent hover:text-foreground",
                      c.id === activeId && "bg-sidebar-accent text-sidebar-accent-foreground",
                    )}
                  >
                    <button
                      className="min-w-0 flex-1 truncate px-2.5 py-2 text-left"
                      onClick={() => onSelect(c.id)}
                      title={c.title}
                    >
                      {c.title}
                    </button>
                    <div className="hidden shrink-0 pr-1 group-hover:flex">
                      <Button variant="ghost" size="icon-xs" title={tr("Rinomina")} onClick={() => setEditing(c.id)}>
                        <Pencil />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        title={tr("Elimina")}
                        onClick={async () => {
                          const ok = await confirm({
                            title: tr("Eliminare la conversazione?"),
                            description: <>{tr("«")}{c.title}{tr("» e i suoi messaggi verranno eliminati definitivamente.")}</>,
                            confirmLabel: tr("Elimina"),
                            destructive: true,
                          });
                          if (ok) onDelete(c.id);
                        }}
                      >
                        <Trash2 />
                      </Button>
                    </div>
                  </div>
                ),
              )}
              {open && !whole && all.length > items.length ? (
                <button type="button" onClick={() => setExpanded((e) => [...e, key])} className="self-start rounded-md px-2.5 py-1 text-xs text-muted-foreground hover:text-foreground">{tr("Mostra tutte (")}{all.length})
                </button>
              ) : null}
            </div>
            );
          })}
        </nav>
      </ScrollArea>

      <div className="flex flex-col gap-2 border-t border-border/60 p-2">
        <ModeSwitch />
        <div className="flex items-center gap-1">
          <div className="min-w-0 flex-1">
            <NavItem collapsed={false} icon={Settings} label={tr("Impostazioni")} hint={tr("Modelli, modalità Auto, servizi collegati (MCP), privacy")} href="/settings/provider" />
          </div>
          <EmergencyStopButton />
        </div>
      </div>

      {/* Bordo trascinabile: cambia la larghezza (doppio clic: quella iniziale; frecce da tastiera). */}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={tr("Larghezza della barra laterale")}
        aria-valuemin={MIN_WIDTH}
        aria-valuemax={MAX_WIDTH}
        aria-valuenow={width}
        tabIndex={0}
        title={tr("Trascina per cambiare la larghezza · doppio clic per tornare a quella iniziale")}
        className={cn(
          "absolute inset-y-0 -right-1 z-10 w-2 cursor-col-resize outline-none after:absolute after:inset-y-0 after:left-[3px] after:w-0.5 after:transition-colors hover:after:bg-primary/50 focus-visible:after:bg-primary",
          dragging && "after:bg-primary/70",
        )}
        onPointerDown={(e) => {
          e.preventDefault();
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current = { x: e.clientX, width };
          setDragging(true);
        }}
        onPointerMove={(e) => {
          if (drag.current) setWidth(clamp(drag.current.width + e.clientX - drag.current.x));
        }}
        onPointerUp={(e) => {
          if (!drag.current) return;
          resize(drag.current.width + e.clientX - drag.current.x);
          drag.current = null;
          setDragging(false);
        }}
        onPointerCancel={() => {
          drag.current = null;
          setDragging(false);
        }}
        onDoubleClick={() => resize(DEFAULT_WIDTH)}
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft") resize(width - 16);
          if (e.key === "ArrowRight") resize(width + 16);
        }}
      />
    </aside>
  );
}
