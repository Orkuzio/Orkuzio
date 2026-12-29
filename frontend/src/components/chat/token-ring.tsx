"use client";

import { Popover } from "@base-ui/react/popover";

import { formatTokens, totalOf, type TokenUsage } from "@/lib/usage";
import { tr } from "@/i18n";

const SIZE = 22;
const STROKE = 3.5;
const R = (SIZE - STROKE) / 2;
const CIRCUMFERENCE = 2 * Math.PI * R;

/**
 * Anello compatto (come l'indicatore del contesto di Claude Code): verde la quota di token
 * fatti in locale, ambra quella in cloud. Al passaggio del mouse mostra il dettaglio.
 */
export function TokenRing({
  usage,
  compact = false,
  title = tr("Token di questa chat"),
}: {
  usage: TokenUsage;
  compact?: boolean;
  title?: string;
}) {
  const local = totalOf(usage.local);
  const cloud = totalOf(usage.cloud);
  const total = local + cloud;
  if (total === 0) return null;
  const localShare = local / total;
  const percent = Math.round(localShare * 100);

  // Il dettaglio sta in un portale: dentro barre e pannelli con overflow nascosto veniva
  // tagliato. Si apre al passaggio del mouse e al clic (touch, tastiera).
  return (
    <Popover.Root>
      <Popover.Trigger
        openOnHover
        delay={100}
        className="flex items-center gap-1.5 rounded-md px-1.5 py-1 text-xs text-muted-foreground hover:bg-accent"
        aria-label={tr("Token: {0} in locale, {1} in cloud", formatTokens(local), formatTokens(cloud))}
      >
        <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} className="-rotate-90" aria-hidden>
          <circle cx={SIZE / 2} cy={SIZE / 2} r={R} fill="none" strokeWidth={STROKE} className="stroke-amber-400/80" />
          <circle
            cx={SIZE / 2}
            cy={SIZE / 2}
            r={R}
            fill="none"
            strokeWidth={STROKE}
            strokeDasharray={`${CIRCUMFERENCE * localShare} ${CIRCUMFERENCE}`}
            className="stroke-emerald-400 transition-[stroke-dasharray] duration-500"
          />
        </svg>
        {compact ? null : (
          <span className="tabular-nums">
            <span className="text-emerald-400">{formatTokens(local)}</span>{" "}{tr("risparmiati")}</span>
        )}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align="end" sideOffset={6} collisionPadding={8} className="z-50">
          <Popover.Popup className="w-80 max-w-[calc(100vw-1rem)] rounded-lg border border-border bg-popover p-3 text-xs text-popover-foreground shadow-lg outline-none">
            <p className="mb-2 font-medium">{title}</p>
            <Row color="bg-emerald-400" label={tr("Locale · risparmiati")} split={usage.local} />
            <Row color="bg-amber-400" label={tr("Cloud · usati")} split={usage.cloud} />
            <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-amber-400/80">
              <div className="h-full bg-emerald-400" style={{ width: `${percent}%` }} />
            </div>
            <p className="mt-1.5 leading-relaxed text-muted-foreground">
              {percent}{tr("% del lavoro fatto in locale: token che non hai pagato a un servizio cloud.")}</p>
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

function Row({
  color,
  label,
  split,
}: {
  color: string;
  label: string;
  split: { in: number; out: number };
}) {
  return (
    <div className="flex items-center gap-2 py-0.5">
      <span className={`size-2 shrink-0 rounded-full ${color}`} />
      <span className="min-w-0 flex-1 truncate">{label}</span>
      <span
        className="whitespace-nowrap tabular-nums text-muted-foreground"
        title={tr("in entrata / in uscita")}
      >
        {formatTokens(split.in)} in · {formatTokens(split.out)} out
      </span>
      <span className="w-12 text-right font-medium tabular-nums">
        {formatTokens(split.in + split.out)}
      </span>
    </div>
  );
}
