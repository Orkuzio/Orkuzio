"use client";

import { Cpu, Gauge, HardDrive, LoaderCircle, MemoryStick, Zap } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Choice } from "@/components/ui/choice";
import { shortName } from "@/components/chat/image-controls";
import { JobsPanel } from "@/components/monitor/jobs-panel";
import { OutcomesPanel } from "@/components/monitor/outcomes-panel";
import { SafetyPanel } from "@/components/monitor/safety-panel";
import { LimitsSection } from "@/components/settings/limits-section";
import { formatUsd, monitorApi, type MonitorLive, type MonitorUsage } from "@/lib/api";
import { formatTokens } from "@/lib/usage";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

const LIVE_MS = 3000;

function Bar({ value, max, warn = 0.85 }: { value: number; max: number; warn?: number }) {
  const share = max ? Math.min(1, value / max) : 0;
  return (
    <div className="h-1.5 overflow-hidden rounded-full bg-muted">
      <div
        className={cn("h-full rounded-full transition-[width] duration-500", share >= warn ? "bg-amber-400" : "bg-primary")}
        style={{ width: `${share * 100}%` }}
      />
    </div>
  );
}

function Meter({ icon, label, value, detail, share }: { icon: React.ReactNode; label: string; value: string; detail?: string; share: number }) {
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-border bg-card p-4">
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        {icon} {label}
      </div>
      <div className="text-xl font-semibold whitespace-nowrap tabular-nums">{value}</div>
      <Bar value={share} max={1} />
      {detail ? <div className="text-xs text-muted-foreground">{detail}</div> : null}
    </div>
  );
}

const gb = (mb: number) => `${(mb / 1024).toFixed(1)} GB`;

function expiresIn(iso: string | null): string {
  if (!iso) return "";
  const seconds = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
  if (seconds <= 0) return tr("in scarico");
  return seconds < 90 ? tr("scarica tra {0}s", seconds) : tr("scarica tra {0} min", Math.round(seconds / 60));
}

export function MonitorApp() {
  const [live, setLive] = useState<MonitorLive | null>(null);
  const [usage, setUsage] = useState<MonitorUsage | null>(null);
  const [days, setDays] = useState(7);
  const [error, setError] = useState<string | null>(null);

  const refreshLive = useCallback(async () => {
    try {
      setLive(await monitorApi.live());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refreshLive();
    const timer = setInterval(() => void refreshLive(), LIVE_MS);
    return () => clearInterval(timer);
  }, [refreshLive]);

  useEffect(() => {
    void monitorApi.usage(days).then(setUsage, (e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [days]);

  const gpus = live?.system.gpus ?? [];
  const maxDaily = Math.max(0, ...(usage?.daily.map((d) => d.cost_usd) ?? [0]));

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-8">
        <header className="flex items-center gap-3">
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <Gauge className="size-5 text-primary" /> Monitor
          </h1>
          <span className="text-sm text-muted-foreground">{tr("aggiornato ogni")}{" "}{LIVE_MS / 1000} s</span>
        </header>

        {error ? <p className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</p> : null}
        {!live ? <LoaderCircle className="size-5 animate-spin text-muted-foreground" /> : null}

        {live ? (
          <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {gpus.map((g) => (
              <Meter
                key={`gpu-${g.index}`}
                icon={<Zap className="size-3.5" />}
                label={`GPU · ${g.name}`}
                value={`${g.utilization}%`}
                share={g.utilization / 100}
                detail={[g.temperature_c != null ? `${g.temperature_c} °C` : "", g.power_w != null ? `${g.power_w} W` : ""].filter(Boolean).join(" · ")}
              />
            ))}
            {gpus.map((g) => (
              <Meter
                key={`vram-${g.index}`}
                icon={<HardDrive className="size-3.5" />}
                label="VRAM"
                value={`${gb(g.memory_used_mb)} / ${gb(g.memory_total_mb)}`}
                share={g.memory_used_mb / g.memory_total_mb}
              />
            ))}
            <Meter
              icon={<Cpu className="size-3.5" />}
              label={tr("CPU · {0} thread", live.system.cpu_count)}
              value={`${Math.round(live.system.cpu_percent)}%`}
              share={live.system.cpu_percent / 100}
            />
            <Meter
              icon={<MemoryStick className="size-3.5" />}
              label="RAM"
              value={`${gb(live.system.ram_used_mb)} / ${gb(live.system.ram_total_mb)}`}
              share={live.system.ram_used_mb / live.system.ram_total_mb}
            />
          </section>
        ) : null}

        <OutcomesPanel />

        <SafetyPanel />

        <JobsPanel />

        <section className="flex flex-col gap-2">
          <h2 className="flex items-center text-sm font-semibold text-muted-foreground">{tr("Consumi per provider")}<Link href="/settings/limiti" className="ml-auto text-xs font-normal normal-case tracking-normal hover:underline">{tr("Limiti e soglie")}</Link>
          </h2>
          <LimitsSection compact />
        </section>

        {live ? (
          <section className="flex flex-col gap-2">
            <h2 className="text-sm font-semibold text-muted-foreground">{tr("Modelli in memoria")}</h2>
            {live.ollama.map((server) => (
              <div key={server.provider} className="rounded-xl border border-border bg-card p-4 text-sm">
                <p className="mb-2 text-xs text-muted-foreground">
                  @{server.provider} · <span className="font-mono">{server.base_url}</span>
                  {server.this_machine ? (" " + tr("· questa macchina")) : (" " + tr("· altra macchina (la GPU qui sopra non è la sua)"))}
                </p>
                {server.models.length ? (
                  <ul className="flex flex-col gap-2">
                    {server.models.map((m) => (
                      <li key={m.name} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1">
                        <span className="truncate font-mono text-[0.8rem]">{m.name}</span>
                        <span className={cn("text-xs tabular-nums", m.gpu_percent != null && m.gpu_percent < 100 ? "text-amber-400" : "text-muted-foreground")}>
                          {gb(m.size_mb)} · GPU {m.gpu_percent ?? "?"}%{m.gpu_percent != null && m.gpu_percent < 100 ? (" " + tr("(resto su CPU)")) : ""}
                          {m.context_length ? (" " + tr("· contesto {0}", formatTokens(m.context_length))) : ""}
                          {m.expires_at ? ` · ${expiresIn(m.expires_at)}` : ""}
                        </span>
                        <div className="col-span-2">
                          <Bar value={m.vram_mb} max={m.size_mb} warn={1.01} />
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-muted-foreground">{tr("Nessun modello caricato in questo momento.")}</p>
                )}
              </div>
            ))}
            {!live.ollama.length ? <p className="text-sm text-muted-foreground">{tr("Nessun server Ollama locale configurato.")}</p> : null}
          </section>
        ) : null}

        {usage ? (
          <section className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]">
            <div className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
              <h2 className="text-sm font-semibold text-muted-foreground">{tr("Spesa")}</h2>
              <div className="flex items-baseline gap-2">
                <span className="text-2xl font-semibold tabular-nums">{formatUsd(usage.spent_month_usd)}</span>
                <span className="text-sm text-muted-foreground">{tr("questo mese")}{usage.monthly_limit_usd ? (" " + tr("di {0}", formatUsd(usage.monthly_limit_usd))) : ""}{" "}{tr("· oggi")}{" "}{formatUsd(usage.spent_today_usd)}
                </span>
              </div>
              {usage.monthly_limit_usd ? <Bar value={usage.spent_month_usd} max={usage.monthly_limit_usd} warn={0.8} /> : null}
              <div className="flex h-24 items-end gap-0.5" role="img" aria-label={tr("Spesa degli ultimi 30 giorni")}>
                {usage.daily.map((d) => (
                  <div
                    key={d.day}
                    className={cn("flex-1 rounded-t-sm", d.cost_usd ? "bg-primary/80" : "bg-muted")}
                    style={{ height: `${maxDaily ? Math.max(4, (d.cost_usd / maxDaily) * 100) : 4}%` }}
                    title={`${d.day}: ${formatUsd(d.cost_usd)}`}
                  />
                ))}
              </div>
              <p className="text-xs text-muted-foreground">{tr("Ultimi 30 giorni. Il tetto di spesa si imposta in Impostazioni → Modalità Auto; i prezzi dei modelli nei provider (OpenRouter li fornisce da sé). Per Claude Code con abbonamento il costo è una stima.")}</p>
            </div>

            <div className="flex min-w-0 flex-col gap-2 rounded-xl border border-border bg-card p-4">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-muted-foreground">{tr("Modelli")}</h2>
                <Choice
                  size="sm"
                  className="ml-auto"
                  label={tr("Periodo")}
                  value={String(days)}
                  options={[
                    { value: "1", label: tr("oggi") },
                    { value: "7", label: tr("7 giorni") },
                    { value: "30", label: tr("30 giorni") },
                  ]}
                  onChange={(d) => setDays(Number(d))}
                />
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-left text-xs text-muted-foreground">
                    <tr>
                      <th className="py-1 pr-3 font-normal">{tr("Modello")}</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Risposte")}</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Token in → out")}</th>
                      <th className="py-1 pr-3 text-right font-normal">tok/s</th>
                      <th className="py-1 pr-3 text-right font-normal">{tr("Tempo medio")}</th>
                      <th className="py-1 text-right font-normal">{tr("Costo")}</th>
                    </tr>
                  </thead>
                  <tbody className="tabular-nums">
                    {usage.models.map((m) => (
                      <tr key={m.model} className="border-t border-border/60">
                        <td className="max-w-56 truncate py-1.5 pr-3 font-mono text-[0.8rem]" title={m.model}>
                          {shortName(m.model)}
                        </td>
                        <td className="py-1.5 pr-3 text-right">{m.answers}</td>
                        <td className="py-1.5 pr-3 text-right">
                          {formatTokens(m.tokens_in)} → {formatTokens(m.tokens_out)}
                        </td>
                        <td className="py-1.5 pr-3 text-right">{m.tokens_per_s ?? "—"}</td>
                        <td className="py-1.5 pr-3 text-right">{m.avg_duration_ms ? `${(m.avg_duration_ms / 1000).toFixed(1)} s` : "—"}</td>
                        <td className={cn("py-1.5 text-right", m.cost_usd ? "text-primary" : "text-muted-foreground")}>
                          {m.cost_usd ? formatUsd(m.cost_usd) : tr("gratis")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!usage.models.length ? <p className="py-2 text-sm text-muted-foreground">{tr("Nessuna risposta nel periodo.")}</p> : null}
              </div>
            </div>
          </section>
        ) : null}
      </div>
    </div>
  );
}
