"use client";

import { Sparkles, UserCog } from "lucide-react";
import { useEffect, useState } from "react";

import { Hint } from "@/components/ui/hint";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cachedSpecialists, type Specialist } from "@/lib/api";
import { tr } from "@/i18n";

const AUTO = "auto";

export type ActiveSpecialist = {
  ref: string;
  reason: string;
  skills: string[];
  /** Più specialisti adatti allo stack e la richiesta non ha scelto: da indicare. */
  candidates?: { slug: string; name: string }[];
};

/** Specialista della chat: automatico (progetto o stack) oppure scelto; vale dal prossimo messaggio. */
export function SpecialistPicker({
  value,
  active,
  onChange,
}: {
  /** "" = automatico; altrimenti lo slug scelto. */
  value: string;
  active: ActiveSpecialist | null;
  onChange: (slug: string) => void;
}) {
  const [specialists, setSpecialists] = useState<Specialist[]>([]);
  useEffect(() => {
    void cachedSpecialists().then((list) => setSpecialists(list.filter((s) => s.enabled)));
  }, []);
  const activeSlug = active?.ref.split("@")[0] ?? "";
  const shown = specialists.find((s) => s.slug === (value || activeSlug));
  const candidates = value ? [] : (active?.candidates ?? []);
  const label = value
    ? (shown?.name ?? value)
    : candidates.length
      ? tr("Scegli lo specialista")
      : shown
        ? `${shown.name} (auto)`
        : tr("Specialista: auto");
  const hint = (
    <span className="flex flex-col gap-0.5">
      <span>
        {candidates.length ? (
          <>{tr("Il progetto ha più stack (")}{candidates.map((c) => c.name).join(", ")}{tr(") e la richiesta non diceva quale: ho risposto senza specialista. Scegline uno.")}</>
        ) : active?.ref ? (
          <>{tr("In uso:")}{" "}<strong>{active.ref}</strong> — {active.reason}
          </>
        ) : (
          tr("Specialista: scelto dal progetto o dallo stack, oppure da te.")
        )}
      </span>
      {active?.skills.length ? (
        <span className="text-muted-foreground">{tr("Skill per questa richiesta:")}{" "}{active.skills.join(", ")}</span>
      ) : active?.ref ? (
        <span className="text-muted-foreground">{tr("Nessuna skill necessaria per questa richiesta.")}</span>
      ) : null}
      <span className="text-muted-foreground">{tr("Il cambio vale dal prossimo messaggio.")}</span>
    </span>
  );

  const others = specialists.filter((s) => !candidates.some((c) => c.slug === s.slug));

  return (
    <Select value={value || AUTO} onValueChange={(v) => v && onChange(v === AUTO ? "" : String(v))}>
      <Hint label={hint}>
        <SelectTrigger className="min-w-0 shrink @max-3xl:*:data-[slot=select-value]:hidden" aria-label={tr("Specialista")}>
          <span className="relative">
            <UserCog className="text-agent" />
            {candidates.length ? (
              <span className="absolute -top-0.5 -right-0.5 size-2 animate-pulse rounded-full bg-agent" />
            ) : null}
          </span>
          <SelectValue>{label}</SelectValue>
        </SelectTrigger>
      </Hint>
      <SelectContent className="max-h-[70vh] min-w-72" alignItemWithTrigger={false} align="start">
        {candidates.length ? (
          <>
            <SelectGroup className="p-0">
              <SelectLabel className="px-3">{tr("Adatti a questo progetto")}</SelectLabel>
              {candidates.map((c) => (
                <SelectItem key={c.slug} value={c.slug}>
                  <UserCog className="text-agent" />
                  {c.name}
                </SelectItem>
              ))}
            </SelectGroup>
            <SelectSeparator />
          </>
        ) : null}
        <SelectItem value={AUTO}>
          <Sparkles className="text-agent" />
          {tr("Automatico")}
          <span className="text-muted-foreground">{tr("dal progetto o dallo stack")}</span>
        </SelectItem>
        {others.map((s) => (
          <SelectItem key={s.slug} value={s.slug}>
            <UserCog />
            {s.name}
            {s.stacks.length ? <span className="text-muted-foreground">{s.stacks.join(", ")}</span> : null}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
