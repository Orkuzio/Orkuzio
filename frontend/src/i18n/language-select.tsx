"use client";

import { Languages } from "lucide-react";

import { Choice } from "@/components/ui/choice";
import { LANG, LANGUAGES, setLang, type Lang } from "@/i18n";
import { cn } from "@/lib/utils";

export function LanguageSelect({ className }: { className?: string }) {
  return (
    <label className={cn("flex h-9 items-center gap-3 rounded-md px-2.5 text-sm text-muted-foreground", className)}>
      <Languages className="size-4 shrink-0" aria-hidden />
      <span className="sr-only">Lingua / Language</span>
      <Choice
        label="Lingua / Language"
        className="flex-1"
        value={LANG}
        options={Object.entries(LANGUAGES).map(([id, name]) => ({ value: id as Lang, label: name }))}
        onChange={setLang}
      />
    </label>
  );
}
