"use client";

import { useMemo, useState } from "react";

import type { GraphEdge, GraphNode } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const WIDTH = 640;
const HEIGHT = 460;

/** Colore per tipo di entità (pochi: il grafo resta leggibile). */
export const KIND_COLORS: Record<string, string> = {
  project: "#aaeeb1",
  technology: "#38bdf8",
  module: "#2dd4bf",
  file: "#a78bfa",
  problem: "#fb7185",
  person: "#f472b6",
  tool: "#f59e0b",
  concept: "#94a3b8",
};

type Point = { x: number; y: number };

/** Layout a forze semplice e deterministico: repulsione tra nodi, molle sugli archi. */
function layout(nodes: GraphNode[], edges: GraphEdge[]): Map<string, Point> {
  const pos = new Map<string, Point>();
  nodes.forEach((n, i) => {
    const angle = (i / Math.max(1, nodes.length)) * Math.PI * 2;
    const r = 120 + (i % 5) * 25;
    pos.set(n.id, { x: WIDTH / 2 + Math.cos(angle) * r, y: HEIGHT / 2 + Math.sin(angle) * r });
  });
  const ids = nodes.map((n) => n.id);
  for (let step = 0; step < 300; step++) {
    const cool = 1 - step / 300;
    const force = new Map(ids.map((id) => [id, { x: 0, y: 0 }]));
    for (let i = 0; i < ids.length; i++) {
      for (let j = i + 1; j < ids.length; j++) {
        const a = pos.get(ids[i])!;
        const b = pos.get(ids[j])!;
        const dx = a.x - b.x || 0.01;
        const dy = a.y - b.y || 0.01;
        const d2 = Math.max(dx * dx + dy * dy, 25);
        const push = 2600 / d2;
        const d = Math.sqrt(d2);
        force.get(ids[i])!.x += (dx / d) * push;
        force.get(ids[i])!.y += (dy / d) * push;
        force.get(ids[j])!.x -= (dx / d) * push;
        force.get(ids[j])!.y -= (dy / d) * push;
      }
    }
    for (const e of edges) {
      const a = pos.get(e.source);
      const b = pos.get(e.target);
      if (!a || !b) continue;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const pull = (d - 90) * 0.04;
      force.get(e.source)!.x += (dx / d) * pull;
      force.get(e.source)!.y += (dy / d) * pull;
      force.get(e.target)!.x -= (dx / d) * pull;
      force.get(e.target)!.y -= (dy / d) * pull;
    }
    for (const id of ids) {
      const p = pos.get(id)!;
      const f = force.get(id)!;
      // Gravità verso il centro e passo limitato.
      f.x += (WIDTH / 2 - p.x) * 0.01;
      f.y += (HEIGHT / 2 - p.y) * 0.01;
      p.x = Math.min(WIDTH - 30, Math.max(30, p.x + Math.max(-12, Math.min(12, f.x)) * cool));
      p.y = Math.min(HEIGHT - 20, Math.max(20, p.y + Math.max(-12, Math.min(12, f.y)) * cool));
    }
  }
  return pos;
}

export function MemoryGraph({
  nodes,
  edges,
  selected,
  onSelect,
}: {
  nodes: GraphNode[];
  edges: GraphEdge[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  const [hover, setHover] = useState<string | null>(null);
  const pos = useMemo(() => layout(nodes, edges), [nodes, edges]);
  const focus = hover ?? selected;
  const neighbours = useMemo(() => {
    if (!focus) return null;
    const set = new Set([focus]);
    for (const e of edges) {
      if (e.source === focus) set.add(e.target);
      if (e.target === focus) set.add(e.source);
    }
    return set;
  }, [focus, edges]);

  if (!nodes.length) {
    return (
      <div className="grid h-60 place-items-center rounded-xl border border-dashed border-border text-sm text-muted-foreground">{tr("Il grafo si riempie man mano che la memoria legge le conversazioni.")}</div>
    );
  }

  return (
    <svg
      viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
      className="w-full rounded-xl border border-border bg-card/40"
      role="img"
      aria-label={tr("Knowledge graph: {0} entità e {1} relazioni", nodes.length, edges.length)}
      onClick={() => onSelect(null)}
    >
      {edges.map((e) => {
        const a = pos.get(e.source);
        const b = pos.get(e.target);
        if (!a || !b) return null;
        const active = neighbours?.has(e.source) && neighbours?.has(e.target);
        return (
          <g key={e.id} opacity={neighbours && !active ? 0.15 : 0.7}>
            <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke="currentColor" className="text-muted-foreground" strokeWidth={1} />
            {active ? (
              <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2 - 3} textAnchor="middle" fontSize={9} className="fill-muted-foreground">
                {e.kind}
              </text>
            ) : null}
          </g>
        );
      })}
      {nodes.map((n) => {
        const p = pos.get(n.id)!;
        const r = 5 + Math.min(n.facts, 8);
        const dim = neighbours && !neighbours.has(n.id);
        return (
          <g
            key={n.id}
            transform={`translate(${p.x},${p.y})`}
            opacity={dim ? 0.25 : 1}
            className="cursor-pointer"
            onMouseEnter={() => setHover(n.id)}
            onMouseLeave={() => setHover(null)}
            onClick={(ev) => {
              ev.stopPropagation();
              onSelect(n.id === selected ? null : n.id);
            }}
          >
            <circle
              r={r}
              fill={KIND_COLORS[n.kind] ?? KIND_COLORS.concept}
              stroke={n.id === selected ? "white" : "none"}
              strokeWidth={2}
            />
            <text y={r + 11} textAnchor="middle" fontSize={10} className={cn("fill-foreground", dim && "fill-muted-foreground")}>
              {n.name.length > 22 ? `${n.name.slice(0, 21)}…` : n.name}
            </text>
            <title>{tr("{0} ({1}){2} · {3} ricordi", n.name, n.kind, n.description ? ` — ${n.description}` : "", n.facts)}</title>
          </g>
        );
      })}
    </svg>
  );
}
