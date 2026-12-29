"use client";

import { Check, LoaderCircle, Plus, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { AppLogo } from "@/components/brand/app-logo";
import { Orco } from "@/components/brand/orco";
import { shortName } from "@/components/chat/image-controls";

// Nome corto dello specialista sotto l'agente (gli altri slug si mostrano come sono).
const SPECIALIST_SHORT: Record<string, string> = {
  general: tr("Generale"),
  coding: "Coding",
  debug: "Debug",
  research: "Research",
  devops: "DevOps",
  angular: "Angular",
  wordpress: "WordPress",
  react: "React",
  java: "Java",
};
import type { SectionColor, Team, TeamAgent, TeamSection } from "@/lib/api";
import { cn } from "@/lib/utils";

import { AgentFace } from "./agent-face";
import { tr, trServer } from "@/i18n";

export type SeatStatus = "idle" | "queued" | "working" | "done" | "error";

export const COLORS: Record<SectionColor, { zone: string; seat: string; text: string; dot: string }> = {
  violet: { zone: "border-violet-400/40 bg-violet-400/[0.04]", seat: "bg-violet-500/80", text: "text-violet-300", dot: "bg-violet-400" },
  sky: { zone: "border-sky-400/40 bg-sky-400/[0.04]", seat: "bg-sky-500/80", text: "text-sky-300", dot: "bg-sky-400" },
  emerald: { zone: "border-emerald-400/40 bg-emerald-400/[0.04]", seat: "bg-emerald-500/80", text: "text-emerald-300", dot: "bg-emerald-400" },
  amber: { zone: "border-amber-400/40 bg-amber-400/[0.04]", seat: "bg-amber-500/80", text: "text-amber-300", dot: "bg-amber-400" },
  rose: { zone: "border-rose-400/40 bg-rose-400/[0.04]", seat: "bg-rose-500/80", text: "text-rose-300", dot: "bg-rose-400" },
  slate: { zone: "border-slate-400/40 bg-slate-400/[0.04]", seat: "bg-slate-500/80", text: "text-slate-300", dot: "bg-slate-400" },
};

/** Colore di sezione per la maglia e l'anello del volto. */
const TINT: Record<SectionColor, string> = {
  violet: "#8b5cf6",
  sky: "#06b6d4",
  emerald: "#10b981",
  amber: "#f59e0b",
  rose: "#f43f5e",
  slate: "#64748b",
};

export function Avatar({ name, color, size = "md" }: { name: string; color: SectionColor; size?: "sm" | "md" }) {
  return (
    <span
      className={cn("block shrink-0 overflow-hidden rounded-full border-2", size === "md" ? "size-11" : "size-6 border")}
      style={{ borderColor: TINT[color] }}
      aria-hidden
    >
      <AgentFace name={name} shirt={TINT[color]} />
    </span>
  );
}

/** Posto numero `index` di `total` intorno all'ovale, in senso orario dall'alto (percentuali). */
function position(index: number, total: number): { x: number; y: number } {
  const angle = (index / total) * 2 * Math.PI - Math.PI / 2;
  // Un po' «squadrato» rispetto all'ellisse: con molti agenti i posti in alto e in basso
  // restano più distanti tra loro.
  const spread = (v: number) => Math.sign(v) * Math.abs(v) ** 0.8;
  return { x: 50 + 39 * spread(Math.cos(angle)), y: 50 + 38 * spread(Math.sin(angle)) };
}

function around(index: number, total: number): React.CSSProperties {
  const { x, y } = position(index, total);
  return { "--x": `${x}%`, "--y": `${y}%` } as React.CSSProperties;
}

const SEAT_PLACE =
  "@3xl:absolute @3xl:top-(--y) @3xl:left-(--x) @3xl:-translate-x-1/2 @3xl:-translate-y-1/2";

/** Il riquadro di un posto: vetro scuro, tondo a sinistra, nome e stato. */
function Plaque({
  title,
  subtitle,
  avatar,
  active,
  dimmed,
  dashed,
  lead,
  tooltip,
  onClick,
}: {
  title: React.ReactNode;
  subtitle: React.ReactNode;
  avatar: React.ReactNode;
  active?: boolean;
  dimmed?: boolean;
  dashed?: boolean;
  /** Il posto di chi coordina. */
  lead?: boolean;
  tooltip: string;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      title={tooltip}
      className={cn(
        "relative z-10 flex w-48 items-center gap-3 overflow-hidden rounded-xl border border-border bg-card/90 py-2.5 pr-3 pl-2.5 text-left backdrop-blur-md",
        "shadow-[0_12px_28px_-8px_rgb(0_0_0/0.8),inset_0_1px_0_rgb(255_255_255/0.07)] transition hover:-translate-y-0.5 hover:border-white/25",
        active && "border-agent/60 shadow-[0_12px_32px_-8px_rgb(0_0_0/0.8),0_0_28px_-6px_var(--agent)] hover:border-agent",
        lead && "border-primary/70",
        dimmed && "opacity-55",
        dashed && "border-dashed",
      )}
    >
      <span className="relative shrink-0">{avatar}</span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium tracking-tight text-white">{title}</span>
        <span className={cn("block truncate text-[0.76rem]", active ? "text-agent" : "text-muted-foreground")}>{subtitle}</span>
      </span>
      {active ? (
        <span className="absolute inset-x-4 bottom-0 h-px animate-pulse bg-gradient-to-r from-transparent via-agent to-transparent" aria-hidden />
      ) : null}
    </button>
  );
}

function StatusBadge({ status }: { status: SeatStatus }) {
  const base = "absolute -right-1 -bottom-1 grid size-4 place-items-center rounded-full ring-2 ring-card";
  if (status === "working")
    return (
      <span className={cn(base, "bg-card")}>
        <LoaderCircle className="size-3.5 animate-spin text-agent" />
      </span>
    );
  if (status === "done")
    return (
      <span className={cn(base, "bg-emerald-500")}>
        <Check className="size-2.5 text-white" />
      </span>
    );
  if (status === "error")
    return (
      <span className={cn(base, "bg-destructive")}>
        <TriangleAlert className="size-2.5 text-white" />
      </span>
    );
  return null;
}

function Seat({
  agent,
  color,
  status,
  bench,
  style,
  onEdit,
}: {
  agent: TeamAgent;
  color: SectionColor;
  status: SeatStatus;
  /** C'è una richiesta aperta e questo agente non ne fa parte. */
  bench: boolean;
  style: React.CSSProperties;
  onEdit: () => void;
}) {
  const out = agent.seated === false;
  const model = agent.model === "auto" ? "Auto" : shortName(agent.model);
  const role = SPECIALIST_SHORT[agent.profile] ?? agent.profile;
  return (
    <div className={cn("relative", SEAT_PLACE)} style={style}>
      <Plaque
        title={agent.name}
        subtitle={out ? tr("Fuori dal tavolo") : bench ? tr("Non in questa richiesta") : status === "working" ? tr("Al lavoro…") : status === "queued" ? tr("In attesa") : `${role} · ${model}`}
        tooltip={
          out
            ? tr("Fuori dal tavolo: non partecipa ai lavori. Aprilo per rimetterlo.")
            : `${role} · ${model}${agent.can_edit ? (" " + tr("· propone modifiche")) : ""}${agent.persona ? `\n${trServer(agent.persona)}` : ""}`
        }
        active={status === "working"}
        dimmed={out || bench}
        dashed={out}
        onClick={onEdit}
        avatar={
          <>
            <Avatar name={agent.name} color={color} />
            <StatusBadge status={status} />
          </>
        }
      />
    </div>
  );
}

/** Il tavolo: un ovale visto di tre quarti, col coordinatore a capotavola, gli agenti seduti
 * intorno (vicini quelli della stessa sezione) e al centro lo stato del lavoro. */
export function WorkTable({
  team,
  statuses,
  coordinatorBusy,
  onEditCoordinator,
  onEditSection,
  onAddSection,
  onEditAgent,
  onAddAgent,
  children,
}: {
  team: Team;
  statuses: Record<string, SeatStatus>;
  coordinatorBusy: "planning" | "summary" | null;
  onEditCoordinator: () => void;
  onEditSection: (section: TeamSection) => void;
  onAddSection: () => void;
  onEditAgent: (agent: TeamAgent) => void;
  onAddAgent: (section: TeamSection) => void;
  children?: React.ReactNode;
}) {
  const sections = [...team.sections].sort((a, b) => a.position - b.position);
  const [showAll, setShowAll] = useState(false);
  const everyone = sections.flatMap((section) =>
    team.agents.filter((a) => a.section_id === section.id).map((agent) => ({ agent, color: section.color })),
  );
  // Solo chi serve: con una richiesta aperta chi ne fa parte, altrimenti chi siede al tavolo.
  const requested = Object.keys(statuses).length > 0;
  const seats = showAll
    ? everyone
    : everyone.filter(({ agent }) => (requested ? agent.id in statuses : agent.seated !== false));
  const hidden = everyone.length - seats.length;
  const playing = seats.filter(({ agent }) => (statuses[agent.id] ?? "idle") !== "idle");
  const working = playing.filter(({ agent }) => statuses[agent.id] === "working");
  const done = playing.filter(({ agent }) => statuses[agent.id] === "done");
  const headline =
    coordinatorBusy === "planning"
      ? tr("Il coordinatore divide il lavoro…")
      : coordinatorBusy === "summary"
        ? tr("Il coordinatore scrive la sintesi…")
        : working.length
          ? tr("Al lavoro: {0}", working.map(({ agent }) => agent.name).join(", "))
          : playing.length
            ? tr("Hanno finito: {0} di {1}", done.length, playing.length)
            : tr("Tavolo pronto");

  return (
    <div className="relative rounded-[2rem] border border-border/70 bg-[radial-gradient(ellipse_at_50%_0%,_#292a31,_#17181d_70%)] p-5 shadow-2xl shadow-black/30">
      {hidden > 0 || showAll ? (
        <button
          type="button"
          onClick={() => setShowAll((v) => !v)}
          className="absolute top-3 right-5 z-10 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-white/5 hover:text-foreground"
        >
          {showAll ? tr("Solo chi serve") : tr("Mostra anche gli altri ({0})", hidden)}
        </button>
      ) : null}
      <div className="@container">
        <div
          className={cn(
            "relative flex flex-wrap items-center justify-center gap-x-3 gap-y-5 py-2",
            "@3xl:block @3xl:py-0",
            seats.length > 7 ? "@3xl:h-[34rem]" : "@3xl:h-[31rem]",
          )}
        >
          {/* Il tavolo: ombra, spessore, profilo metallico e piano scuro con un riflesso. */}
          <div className="absolute inset-x-[10%] inset-y-[14%] hidden @3xl:block" aria-hidden>
            <div className="absolute inset-x-[6%] top-[30%] -bottom-10 rounded-[50%] bg-black/70 blur-2xl" />
            <div className="absolute inset-0 translate-y-3 rounded-[50%] bg-gradient-to-b from-[#34353e] to-[#0c0d10]" />
            <div className="absolute inset-0 rounded-[50%] bg-gradient-to-b from-white/35 via-white/10 to-white/5" />
            <div className="absolute inset-px rounded-[50%] bg-[radial-gradient(ellipse_at_50%_0%,_#41424d,_#292a31_55%,_#1b1c21)]" />
            <div className="absolute inset-6 rounded-[50%] border border-primary/20 bg-[radial-gradient(ellipse_at_50%_50%,_color-mix(in_oklab,var(--primary)_9%,transparent),_transparent_65%)]" />
          </div>

          {/* Collegamenti dal coordinatore agli agenti coinvolti (al lavoro, finito, in errore):
              passano sotto il centro del tavolo. Chi è fermo o in attesa non ha la linea. */}
          <svg className="pointer-events-none absolute inset-0 hidden size-full @3xl:block" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden>
            {seats.map(({ agent }, index) => {
              const status = statuses[agent.id] ?? "idle";
              if (status === "idle" || status === "queued") return null;
              const from = position(0, seats.length + 1);
              const to = position(index + 1, seats.length + 1);
              return (
                <line
                  key={agent.id}
                  x1={from.x}
                  y1={from.y}
                  x2={to.x}
                  y2={to.y}
                  vectorEffect="non-scaling-stroke"
                  strokeWidth={2}
                  strokeDasharray={status === "working" ? "6 5" : undefined}
                  className={cn(
                    status === "working" ? "animate-pulse stroke-agent" : status === "done" ? "stroke-emerald-400/70" : "stroke-destructive/70",
                  )}
                />
              );
            })}
          </svg>

          <div className={cn("relative", SEAT_PLACE)} style={around(0, seats.length + 1)}>
            <Plaque
              lead
              title={tr("Coordinatore")}
              subtitle={coordinatorBusy ? tr("Al lavoro…") : team.coordinator_model === "auto" ? "Auto" : shortName(team.coordinator_model)}
              tooltip={tr("Il coordinatore divide la richiesta tra gli agenti e scrive la sintesi finale")}
              active={coordinatorBusy !== null}
              onClick={onEditCoordinator}
              avatar={
                <span className="relative block">
                  <span className="grid size-11 place-items-center rounded-full border-2 border-primary bg-background" aria-hidden>
                    <AppLogo size={32} />
                  </span>
                  {coordinatorBusy ? <StatusBadge status="working" /> : null}
                </span>
              }
            />
          </div>

          {seats.map(({ agent, color }, index) => (
            <Seat
              key={agent.id}
              agent={agent}
              color={color}
              status={statuses[agent.id] ?? "idle"}
              bench={Object.keys(statuses).length > 0 && !(agent.id in statuses)}
              style={around(index + 1, seats.length + 1)}
              onEdit={() => onEditAgent(agent)}
            />
          ))}

          <div className="relative z-0 flex w-full flex-col items-center gap-2 rounded-2xl bg-white/[0.03] p-3 @3xl:absolute @3xl:top-1/2 @3xl:left-1/2 @3xl:w-[44%] @3xl:-translate-x-1/2 @3xl:-translate-y-1/2 @3xl:bg-[#292a31]/95 @3xl:py-3 @3xl:shadow-xl @3xl:shadow-black/30">
            <div className="flex max-w-full items-center gap-3">
              <Orco pose={coordinatorBusy ? "coordina" : working.length ? "lavora" : "dorme"} className="h-12 w-auto shrink-0" />
              <span className="min-w-0 truncate text-sm font-medium tracking-tight text-white" aria-live="polite">
                {headline}
              </span>
            </div>
            {playing.length ? (
              // Avanzamento: un segmento per ogni agente coinvolto.
              <div className="flex w-40 max-w-full gap-1" aria-hidden>
                {playing.map(({ agent }) => (
                  <span
                    key={agent.id}
                    title={agent.name}
                    className={cn(
                      "h-1 flex-1 rounded-full",
                      statuses[agent.id] === "done"
                        ? "bg-emerald-400"
                        : statuses[agent.id] === "working"
                          ? "animate-pulse bg-agent"
                          : statuses[agent.id] === "error"
                            ? "bg-destructive"
                            : "bg-white/15",
                    )}
                  />
                ))}
              </div>
            ) : null}
            <div className="flex max-w-md flex-wrap justify-center gap-2">
              {sections.map((section) => {
                const color = COLORS[section.color] ?? COLORS.slate;
                return (
                  <span key={section.id} className="flex items-center overflow-hidden rounded-full border border-white/10 bg-white/[0.04] text-[0.76rem]">
                    <button
                      onClick={() => onEditSection(section)}
                      className="flex items-center gap-1.5 py-1 pr-1.5 pl-2.5 text-slate-300 hover:text-white"
                      title={trServer(section.description) || tr("Modifica la sezione")}
                    >
                      <span className={cn("size-1.5 rounded-full", color.dot)} />
                      {trServer(section.name)}
                    </button>
                    <button
                      onClick={() => onAddAgent(section)}
                      className="py-1 pr-2 pl-1 text-white/60 hover:text-white"
                      title={tr("Aggiungi un agente a {0}", trServer(section.name))}
                      aria-label={tr("Aggiungi un agente a {0}", trServer(section.name))}
                    >
                      <Plus className="size-3" />
                    </button>
                  </span>
                );
              })}
              <button
                onClick={onAddSection}
                className="flex items-center gap-1 rounded-full border border-dashed border-white/15 px-2.5 py-1 text-[0.76rem] text-muted-foreground hover:border-white/40 hover:text-white"
              >
                <Plus className="size-3" />{" "}{tr("Nuova sezione")}</button>
            </div>
          </div>
        </div>
      </div>

      {children ? <div className="mt-5">{children}</div> : null}
    </div>
  );
}
