"use client";

import { Popover } from "@base-ui/react/popover";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { ContextState } from "@/lib/usage";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const number = new Intl.NumberFormat(LOCALE);
const WARN = 70;
const FULL = 90;

/**
 * Quanto è pieno il contesto del modello, sotto il campo della chat. Da lì si riassume la
 * conversazione: i messaggi restano visibili, il modello riparte dal riassunto.
 */
export function ContextMeter({
  state,
  disabled,
  onSummarize,
}: {
  state: ContextState;
  disabled?: boolean;
  onSummarize: () => void;
}) {
  const [open, setOpen] = useState(false);
  const percent = state.window ? Math.round((state.window.used / state.window.size) * 100) : null;
  if (percent === null && !state.summarized && !state.canSummarize) return null;
  const level = percent === null ? "ok" : percent >= FULL ? "full" : percent >= WARN ? "warn" : "ok";

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger
        openOnHover
        delay={100}
        className={cn(
          "flex h-8 items-center gap-2 rounded-md px-2 text-xs whitespace-nowrap text-muted-foreground tabular-nums hover:bg-accent",
          level === "warn" && "text-amber-400",
          level === "full" && "text-destructive",
        )}
        aria-label={percent === null ? tr("Contesto della chat") : tr("Contesto pieno al {0}%", percent)}
      >
        <span className="h-1.5 w-10 overflow-hidden rounded-full bg-foreground/15" aria-hidden>
          <span
            className={cn(
              "block h-full rounded-full transition-[width] duration-500",
              level === "ok" && "bg-emerald-400",
              level === "warn" && "bg-amber-400",
              level === "full" && "bg-destructive",
            )}
            style={{ width: `${Math.min(100, percent ?? 0)}%` }}
          />
        </span>
        {percent === null ? tr("Contesto") : `${percent}%`}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner side="top" align="end" sideOffset={6} collisionPadding={8} className="z-50">
          <Popover.Popup className="w-80 max-w-[calc(100vw-1rem)] rounded-lg border border-border bg-popover p-3 text-xs leading-relaxed text-popover-foreground shadow-lg outline-none">
            <p className="font-medium">{tr("Contesto della chat")}</p>
            <p className="mt-1 text-muted-foreground">
              {state.window
                ? tr("{0} token occupati su {1} con l'ultimo modello usato.", number.format(state.window.used), number.format(state.window.size))
                : state.summarized
                  ? tr("Il modello riparte dal riassunto. La misura torna con la prossima risposta.")
                  : tr("La misura arriva con la prossima risposta.")}
              {level === "full" ? (" " + tr("La prossima risposta può rallentare o interrompersi.")) : null}
            </p>
            {state.canSummarize ? (
              <>
                <p className="mt-2 text-muted-foreground">{tr("Il riassunto libera spazio: i messaggi restano qui, ma il modello non li rilegge più per intero.")}</p>
                <Button
                  size="sm"
                  className="mt-3 w-full"
                  variant={level === "ok" ? "secondary" : "default"}
                  disabled={disabled}
                  onClick={() => {
                    setOpen(false);
                    onSummarize();
                  }}
                >{tr("Riassumi e riparti")}</Button>
              </>
            ) : null}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}
