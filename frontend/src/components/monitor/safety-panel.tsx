"use client";

import { OctagonX, Play, ScrollText, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { useEmergencyStop } from "@/components/ui/emergency-stop";
import { type AuditEvent, type EmergencyStop, policyApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const FILTERS = [
  ["", tr("Tutto")],
  ["blocked", tr("Bloccati")],
  ["approval", tr("Approvazioni")],
  ["admin", tr("Amministrazione")],
] as const;

const OUTCOME: Record<string, string> = {
  ok: "text-emerald-400",
  error: "text-destructive",
  blocked: "text-destructive",
  rejected: "text-amber-400",
  approved: "text-emerald-400",
  done: "text-muted-foreground",
  timeout: "text-amber-400",
  uncertain: "text-amber-400",
};

/** Arresto di emergenza e registro unico delle azioni. */
export function SafetyPanel() {
  const askStop = useEmergencyStop();
  const [stop, setStop] = useState<EmergencyStop | null>(null);
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [filter, setFilter] = useState<(typeof FILTERS)[number][0]>("");
  const [open, setOpen] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const params = filter === "blocked" ? { outcome: "blocked" } : filter ? { kind: filter } : {};
    const [s, e] = await Promise.all([policyApi.stop(), policyApi.audit({ ...params, limit: 60 })]);
    setStop(s);
    setEvents(e);
  }, [filter]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
    const onChange = () => void refresh();
    const timer = setInterval(onChange, 5000);
    window.addEventListener("aiorch:emergency", onChange);
    return () => {
      clearInterval(timer);
      window.removeEventListener("aiorch:emergency", onChange);
    };
  }, [refresh]);

  async function toggle() {
    if (!stop?.active) {
      if (!(await askStop())) return;
    } else {
      await policyApi.setStop(false);
      window.dispatchEvent(new Event("aiorch:emergency"));
    }
    await refresh();
  }

  return (
    <section className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
          <ShieldAlert className="size-3.5" />{" "}{tr("Controllo e registro delle azioni")}</h2>
        <Button
          size="sm"
          className={cn("ml-auto", stop?.active ? "" : "bg-destructive text-white hover:bg-destructive/85")}
          variant={stop?.active ? "secondary" : "default"}
          onClick={() => void toggle()}
        >
          {stop?.active ? <Play /> : <OctagonX />} {stop?.active ? tr("Riprendi") : tr("Arresto di emergenza")}
        </Button>
      </div>
      <div className="rounded-xl border border-border bg-card p-3 text-sm">
        <div className="mb-2 flex flex-wrap items-center gap-1">
          <ScrollText className="mr-1 size-3.5 text-muted-foreground" />
          {FILTERS.map(([value, label]) => (
            <button
              key={value}
              type="button"
              onClick={() => setFilter(value)}
              className={cn("rounded-full px-2.5 py-0.5 text-xs", filter === value ? "bg-primary/15 text-foreground" : "text-muted-foreground hover:text-foreground")}
            >
              {label}
            </button>
          ))}
          <span className="ml-auto text-xs text-muted-foreground">{tr("ultimi")}{" "}{events.length}</span>
        </div>
        {events.length === 0 ? (
          <p className="py-2 text-xs text-muted-foreground">{tr("Ancora nessuna azione registrata.")}</p>
        ) : (
          <ul className="thin-scroll flex max-h-80 flex-col divide-y divide-border/60 overflow-y-auto">
            {events.map((e) => (
              <li key={e.id} className="py-1.5 text-xs">
                <button type="button" onClick={() => setOpen(open === e.id ? null : e.id)} className="flex w-full items-center gap-3 text-left">
                  <span className="w-28 shrink-0 tabular-nums text-muted-foreground">
                    {new Date(e.at).toLocaleString(LOCALE, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })}
                  </span>
                  <span className="w-32 shrink-0 truncate text-muted-foreground" title={e.specialist ? `${e.specialist}${e.skills?.length ? ` · ${e.skills.join(", ")}` : ""}` : ""}>
                    {e.actor || "—"}
                    {e.specialist ? ` · ${e.specialist.split("@")[0]}` : ""}
                  </span>
                  <span className="min-w-0 flex-1 truncate font-mono">{e.name}</span>
                  <span className={cn("shrink-0", OUTCOME[e.outcome] ?? "text-muted-foreground")}>{e.outcome}</span>
                </button>
                {open === e.id ? (
                  <div className="mt-1 flex flex-col gap-1 rounded-md bg-background/60 p-2 font-mono text-xs text-muted-foreground">
                    {e.detail ? <span className="whitespace-pre-wrap text-foreground">{e.detail}</span> : null}
                    {Object.keys(e.args).length ? <span className="break-all">{JSON.stringify(e.args)}</span> : null}
                    <span>{tr("richiesta")}{" "}
                      {e.request_id ? (
                        <Link href={`/trace?r=${e.request_id}`} className="hover:underline" title={tr("Apri la traccia della richiesta")}>
                          {e.request_id}
                        </Link>
                      ) : (
                        "—"
                      )}
                      {e.specialist ? (" " + tr("· specialista {0}", e.specialist)) : ""}
                      {e.skills?.length ? ` · skill ${e.skills.join(", ")}` : ""}
                    </span>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
