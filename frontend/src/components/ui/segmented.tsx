"use client";

import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

type Option<T> = { value: T; label: string; icon?: ReactNode; hint?: string };

/** Scelta fra poche voci: un binario incassato, la voce attiva in rilievo.
 *  Il giallo resta all'unico comando che fa partire qualcosa. */
export function Segmented<T extends string | number>({
  label,
  value,
  options,
  onChange,
  className,
}: {
  label: string;
  value: T;
  options: Option<T>[];
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className={cn("inline-flex h-8 items-center gap-0.5 rounded-lg bg-black/60 p-0.5 ring-1 ring-white/8 ring-inset", className)}
    >
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          title={o.hint}
          onClick={() => onChange(o.value)}
          className={cn(
            "flex h-7 items-center gap-1.5 rounded-lg px-3 font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/70 [&_svg]:size-3.5",
            value === o.value
              ? "bg-control-active text-foreground shadow-[inset_0_1px_0_rgb(255_255_255/0.1),0_1px_3px_rgb(0_0_0/0.5)]"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {o.icon}
          {o.label}
        </button>
      ))}
    </div>
  );
}
