"use client";

import { Languages } from "lucide-react";

import { LANG, LANGUAGES, setLang, type Lang } from "@/i18n";
import { cn } from "@/lib/utils";

export function LanguageSelect({ className }: { className?: string }) {
  return (
    <label className={cn("flex h-9 items-center gap-3 rounded-md px-2.5 text-sm text-muted-foreground", className)}>
      <Languages className="size-4 shrink-0" aria-hidden />
      <span className="sr-only">Lingua / Language</span>
      <select
        value={LANG}
        onChange={(e) => setLang(e.target.value as Lang)}
        className="min-w-0 flex-1 cursor-pointer rounded-md bg-transparent py-1 text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50 [&>option]:bg-popover"
      >
        {Object.entries(LANGUAGES).map(([id, name]) => (
          <option key={id} value={id}>
            {name}
          </option>
        ))}
      </select>
    </label>
  );
}
