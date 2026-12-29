"use client";

import type { ReactNode } from "react";

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/utils";

export type ChoiceOption<T extends string> = { value: T; label: ReactNode; hint?: ReactNode };

// Un valore vuoto per il componente sotto vuol dire «niente di scelto»: qui è una voce come le altre.
const EMPTY = "__empty__";

/** La tendina dell'app quando le voci sono un elenco semplice. Nessun `<select>` del browser. */
export function Choice<T extends string>({
  label,
  value,
  options,
  onChange,
  size,
  className,
}: {
  /** Nome per i lettori di schermo. */
  label: string;
  value: T;
  options: ChoiceOption<T>[];
  onChange: (value: T) => void;
  size?: "sm" | "default";
  className?: string;
}) {
  return (
    <Select value={value || EMPTY} onValueChange={(v) => v && onChange((v === EMPTY ? "" : v) as T)}>
      <SelectTrigger size={size} className={cn("min-w-0", className)} aria-label={label}>
        <SelectValue>{options.find((o) => o.value === value)?.label ?? value}</SelectValue>
      </SelectTrigger>
      <SelectContent className="max-h-[70vh]">
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value || EMPTY}>
            {o.label}
            {o.hint ? <span className="text-muted-foreground">{o.hint}</span> : null}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
