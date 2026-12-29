"use client";

import { Popover } from "@base-ui/react/popover";
import { Check, ChevronDown, Sparkles, UserCog } from "lucide-react";
import { useEffect, useState } from "react";

import { Hint } from "@/components/ui/hint";
import { cachedSpecialists, type Specialist } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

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

  const [open, setOpen] = useState(false);
  const choose = (slug: string) => {
    onChange(slug);
    setOpen(false);
  };
  const others = specialists.filter((s) => !candidates.some((c) => c.slug === s.slug));

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Hint label={hint}>
        <Popover.Trigger
          aria-label={tr("Specialista")}
          className="flex h-8 items-center gap-1.5 rounded-full px-2.5 text-sm text-foreground transition-colors hover:bg-white/8 data-[popup-open]:bg-white/10"
        >
          <span className="relative">
            <UserCog className="size-4 text-agent" />
            {candidates.length ? (
              <span className="absolute -top-0.5 -right-0.5 size-2 animate-pulse rounded-full bg-agent" />
            ) : null}
          </span>
          <span className="whitespace-nowrap @max-3xl:hidden">{label}</span>
          <ChevronDown className="size-3.5 text-muted-foreground" />
        </Popover.Trigger>
      </Hint>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align="start" sideOffset={6} className="z-50">
          <Popover.Popup
            role="menu"
            aria-label={tr("Scegli lo specialista")}
            className="flex max-h-[min(32rem,var(--available-height))] w-80 origin-(--transform-origin) flex-col gap-0.5 overflow-y-auto rounded-2xl bg-black p-1.5 text-sm text-white shadow-[0_16px_40px_-12px_rgb(0_0_0/0.9)] ring-1 ring-white/10 transition-[opacity,transform] duration-100 data-[ending-style]:scale-95 data-[ending-style]:opacity-0 data-[starting-style]:scale-95 data-[starting-style]:opacity-0"
          >
            {candidates.length ? (
              <>
                <p className="px-3 pt-1.5 pb-1 text-xs text-white/50">{tr("Adatti a questo progetto")}</p>
                {candidates.map((c) => (
                  <Option key={`c-${c.slug}`} icon={<UserCog />} title={c.name} selected={false} highlight onClick={() => choose(c.slug)} />
                ))}
                <div className="mx-2 my-1 h-px bg-white/10" />
              </>
            ) : null}
            <Option
              icon={<Sparkles />}
              title={tr("Automatico")}
              subtitle={tr("Dal progetto o dallo stack")}
              selected={!value}
              onClick={() => choose("")}
            />
            <div className="mx-2 my-1 h-px bg-white/10" />
            {others.map((s) => (
              <Option
                key={s.slug}
                icon={<UserCog />}
                title={s.name}
                subtitle={s.stacks.length ? s.stacks.join(", ") : undefined}
                selected={value === s.slug}
                onClick={() => choose(s.slug)}
              />
            ))}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

/** Una voce del pannello: un pulsante intero, icona tonda (stile Material), testo senza tagli. */
function Option({
  icon,
  title,
  subtitle,
  selected,
  highlight,
  onClick,
}: {
  icon: React.ReactNode;
  title: string;
  subtitle?: string;
  selected: boolean;
  highlight?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      role="menuitemradio"
      aria-checked={selected}
      onClick={onClick}
      className={cn(
        "flex w-full items-center gap-3 rounded-xl px-2 py-2 text-left transition-colors hover:bg-white/8 focus-visible:bg-white/10 focus-visible:outline-none",
        selected && "bg-white/6",
      )}
    >
      <span
        className={cn(
          "grid size-8 shrink-0 place-items-center rounded-full bg-white/8 [&_svg]:size-4",
          (selected || highlight) && "bg-primary/20 text-primary",
        )}
      >
        {icon}
      </span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="break-words">{title}</span>
        {subtitle ? <span className="text-xs break-words text-white/50">{subtitle}</span> : null}
      </span>
      {selected ? <Check className="size-4 shrink-0 text-primary" /> : null}
    </button>
  );
}
