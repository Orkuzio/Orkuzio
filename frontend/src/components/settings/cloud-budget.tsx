"use client";

import { TriangleAlert } from "lucide-react";

import { Input } from "@/components/ui/input";
import { tr } from "@/i18n";
import { type AutoSettings, formatUsd } from "@/lib/api";
import { formatTokens } from "@/lib/usage";
import { cn } from "@/lib/utils";

/** I limiti del cloud come si scrivono nei campi. */
export type CloudDraft = { budget: string; unlimited: boolean; limit: string };

export const cloudDraft = (s: AutoSettings): CloudDraft => ({
  budget: String(s.cloud_budget_tokens || ""),
  unlimited: Boolean(s.cloud_unlimited),
  limit: s.monthly_limit_usd ? String(s.monthly_limit_usd) : "",
});

export const cloudValues = (d: CloudDraft) => ({
  cloud_budget_tokens: Math.max(0, Math.floor(Number(d.budget) || 0)),
  cloud_unlimited: d.unlimited,
  monthly_limit_usd: Math.max(0, Number(d.limit.replace(",", ".")) || 0),
});

/** Come `cloud_needs_cap` del backend: per far partire il cloud da solo (o dargli più spazio) serve
 *  un tetto di spesa. Chi lo usava già senza tetto può salvare il resto. */
export function needsCap(d: CloudDraft, saved: AutoSettings): boolean {
  const next = cloudValues(d);
  if (next.monthly_limit_usd > 0 || !(next.cloud_unlimited || next.cloud_budget_tokens > 0)) return false;
  if (saved.monthly_limit_usd > 0) return true;
  return !saved.cloud_unlimited && (next.cloud_unlimited || next.cloud_budget_tokens > saved.cloud_budget_tokens);
}

/** Budget del giorno e tetto del mese: gli stessi campi in Base e in Esperto. */
export function CloudBudget({ draft, saved, onChange }: { draft: CloudDraft; saved: AutoSettings; onChange: (draft: CloudDraft) => void }) {
  const { budget, unlimited, limit } = draft;
  const values = cloudValues(draft);
  const automatic = unlimited || values.cloud_budget_tokens > 0;
  const missing = needsCap(draft, saved);
  return (
    <>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="auto-budget" className="font-medium">{tr("Budget cloud al giorno")}</label>
        <div className="flex items-center gap-2">
          <Input
            id="auto-budget"
            inputMode="numeric"
            className="w-32"
            placeholder="0"
            disabled={unlimited}
            value={unlimited ? "" : budget}
            onChange={(e) => onChange({ ...draft, budget: e.target.value.replace(/[^0-9]/g, "") })}
          />
          <span className="text-xs text-muted-foreground">{tr("token")}</span>
          <label className="ml-2 flex items-center gap-2 text-sm">
            <input type="checkbox" className="accent-[var(--primary)]" checked={unlimited} onChange={(e) => onChange({ ...draft, unlimited: e.target.checked })} />{tr("Senza limite")}</label>
        </div>
        <p className="text-xs text-muted-foreground">
          {unlimited
            ? tr("Auto sale al cloud quando serve, senza chiederti conferma e senza tetto di token (anche al tavolo di lavoro). Restano la privacy del workspace e il tetto di spesa del mese.")
            : tr("Entro questa soglia Auto sale al cloud senza chiederti conferma (anche al tavolo di lavoro). 0 = chiede sempre.")}{" "}{tr("Oggi usati:")}{" "}<span className="tabular-nums text-primary">{formatTokens(saved.cloud_used_today)}</span>
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="auto-limit" className="font-medium">{tr("Tetto di spesa del mese")}</label>
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground">$</span>
          <Input
            id="auto-limit"
            inputMode="decimal"
            className="w-32"
            placeholder={tr("nessuno")}
            aria-invalid={missing || undefined}
            value={limit}
            onChange={(e) => onChange({ ...draft, limit: e.target.value.replace(/[^0-9.,]/g, "") })}
          />
        </div>
        {automatic && !values.monthly_limit_usd ? (
          <p role="status" className="flex items-start gap-1.5 text-xs text-amber-400">
            <TriangleAlert className="mt-0.5 size-3 shrink-0" />
            {missing
              ? tr("Imposta un tetto di spesa per usare il cloud senza conferma.")
              : tr("Il cloud parte senza conferma e non c'è un tetto di spesa: conviene impostarlo.")}
          </p>
        ) : null}
        <p className="text-xs text-muted-foreground">{tr("Raggiunto, i modelli a pagamento non si usano più fino al mese dopo (Auto resta in locale). Questo mese:")}{" "}
          <span className={cn("tabular-nums", values.monthly_limit_usd && saved.spent_month_usd >= values.monthly_limit_usd ? "text-destructive" : "text-primary")}>
            {formatUsd(saved.spent_month_usd)}
          </span>
          {values.monthly_limit_usd ? (" " + tr("di {0}", formatUsd(values.monthly_limit_usd))) : ""}{" "}{tr("· oggi")}{" "}{formatUsd(saved.spent_today_usd)}
        </p>
      </div>
    </>
  );
}
