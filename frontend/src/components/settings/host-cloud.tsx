"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { NodeInfo, SharedHost } from "@/lib/api";
import { LOCALE, tr } from "@/i18n";

type Cloud = Pick<SharedHost, "cloud_models" | "monthly_usd" | "monthly_tokens">;

const usd = (value: number) => value.toLocaleString(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function price(model: NodeInfo["cloud_models"][number]): string {
  if (!model.priced) return tr("prezzo sconosciuto");
  if (!model.price_in && !model.price_out) return tr("gratis");
  return tr("{0} $ / {1} $ per milione di token", model.price_in ?? 0, model.price_out ?? 0);
}

/** Quali modelli cloud del server può usare un host, e fino a quanto al mese. */
export function HostCloud({ host, models, busy, onSave }: {
  host: SharedHost;
  models: NodeInfo["cloud_models"];
  busy: boolean;
  onSave: (cloud: Cloud) => void;
}) {
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState(host.cloud_models);
  const [money, setMoney] = useState(String(host.monthly_usd));
  const [tokens, setTokens] = useState(String(host.monthly_tokens));
  const count = host.cloud_models.length;
  const maxUsd = Number(money.replace(",", "."));
  const maxTokens = Number(tokens);
  const valid = money.trim() !== "" && maxUsd >= 0 && tokens.trim() !== "" && Number.isInteger(maxTokens) && maxTokens >= 0;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
        <span className="mr-auto">
          {count === 0 ? tr("Solo modelli locali") : tr("{0} {1} cloud", count, count === 1 ? tr("modello") : tr("modelli"))}
          {count > 0 || host.used_usd > 0 ? tr(", {0} $ su {1} $ questo mese", usd(host.used_usd), usd(host.monthly_usd)) : ""}
          {host.used_tokens > 0 ? tr(", {0} token senza prezzo", host.used_tokens.toLocaleString(LOCALE)) : ""}
        </span>
        <Button size="sm" variant="outline" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? tr("Chiudi") : tr("Modelli cloud")}
        </Button>
      </div>
      {open ? (
        <div className="flex flex-col gap-3 border-t border-border pt-3">
          <p className="text-muted-foreground">
            {host.name}{" "}{tr("userà i modelli scelti con le chiavi di questo server, senza riceverle. I testi delle sue richieste vanno al servizio cloud e la spesa è tua.")}</p>
          {models.length === 0 ? <p>{tr("Nessun modello cloud configurato su questo server.")}</p> : null}
          <div className="flex max-h-72 flex-col gap-1 overflow-y-auto">
            {models.map((model) => (
              <label key={model.name} className="flex items-start gap-2 py-1">
                <input
                  type="checkbox"
                  className="mt-0.5 shrink-0"
                  checked={chosen.includes(model.name)}
                  onChange={(e) =>
                    setChosen(e.target.checked ? [...chosen, model.name] : chosen.filter((n) => n !== model.name))
                  }
                />
                <span className="min-w-0 break-words">
                  {model.name.slice(1)} <span className="text-muted-foreground">({price(model)})</span>
                </span>
              </label>
            ))}
          </div>
          <div className="flex flex-wrap gap-3">
            <label className="flex flex-col gap-1">{tr("Tetto di spesa al mese, in dollari")}<Input className="w-56" inputMode="decimal" value={money} onChange={(e) => setMoney(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1">{tr("Token al mese, per i modelli senza prezzo")}<Input className="w-56" inputMode="numeric" value={tokens} onChange={(e) => setTokens(e.target.value)} />
            </label>
          </div>
          <p className="text-muted-foreground">{tr("Raggiunto il tetto, le richieste nuove vengono rifiutate; quelle già partite finiscono, quindi si può superare di poco.")}</p>
          <Button
            size="sm"
            className="self-start"
            disabled={busy || !valid}
            onClick={() => onSave({ cloud_models: chosen, monthly_usd: maxUsd, monthly_tokens: maxTokens })}
          >{tr("Salva")}</Button>
        </div>
      ) : null}
    </div>
  );
}
