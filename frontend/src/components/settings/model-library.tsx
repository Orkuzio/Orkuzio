"use client";

import { Check, Download, FlaskConical, LoaderCircle, RefreshCw, Sparkles } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { type AutoSettings, type AutoSettingsInput, type LibraryModel, type ModelLibrary, libraryApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const number = new Intl.NumberFormat(LOCALE, { notation: "compact" });

/** Modelli consigliati dalla libreria di Ollama: installarli dall'app, provarli con il benchmark
 *  delle modifiche e aggiungerli alla scala Auto nella posizione suggerita (con il tuo OK). */
export function ModelLibrarySection({
  auto,
  onSaveAuto,
}: {
  auto: AutoSettings;
  onSaveAuto: (body: AutoSettingsInput) => Promise<void>;
}) {
  const { confirm } = useConfirm();
  const [data, setData] = useState<ModelLibrary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pulling, setPulling] = useState<Record<string, { status: string; pct: number | null }>>({});

  const load = useCallback(async (refresh = false) => {
    setLoading(true);
    setError(null);
    try {
      setData(await libraryApi.get(refresh));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // Benchmark in corso: si aggiorna da solo finché non finisce.
  const benchRunning = data?.items.some((i) => i.bench_state === "in corso") ?? false;
  useEffect(() => {
    if (!benchRunning) return;
    const timer = setInterval(() => void load(), 10_000);
    return () => clearInterval(timer);
  }, [benchRunning, load]);

  async function install(item: LibraryModel) {
    if (!item.tag || !item.size_gb) return;
    const ok = await confirm({
      title: tr("Installare {0}?", item.tag),
      description: (
        <>{tr("Scarica circa")}{" "}{item.size_gb}{" "}{tr("GB da ollama.com sul tuo server Ollama. Poi l'app lo prova con il benchmark delle modifiche (qualche minuto di GPU, nessun modello cloud) e ti propone dove metterlo nella scala Auto: la scala non cambia senza il tuo OK.")}</>
      ),
      confirmLabel: tr("Installa"),
    });
    if (!ok) return;
    const tag = item.tag;
    setPulling((p) => ({ ...p, [tag]: { status: "inizio", pct: null } }));
    try {
      await libraryApi.pull(tag, (event) => {
        if (event.event === "progress") {
          const { status, completed, total } = event.data;
          setPulling((p) => ({ ...p, [tag]: { status, pct: completed && total ? Math.round((completed / total) * 100) : p[tag]?.pct ?? null } }));
        } else if (event.event === "error") {
          setError(event.data.message);
        }
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setPulling((p) => {
        const next = { ...p };
        delete next[tag];
        return next;
      });
      await load();
    }
  }

  async function addToLadder(item: LibraryModel) {
    if (!item.tag || item.suggestion?.position == null) return;
    const entry = `@ollama/${item.tag}`;
    const ladder = auto.ladder.filter((e) => e !== entry);
    ladder.splice(Math.min(item.suggestion.position, ladder.length), 0, entry);
    await onSaveAuto({
      ladder,
      cloud_budget_tokens: auto.cloud_budget_tokens,
      verify_answers: auto.verify_answers,
      judge_goal: auto.judge_goal,
      monthly_limit_usd: auto.monthly_limit_usd,
      cloud_unlimited: auto.cloud_unlimited,
    });
    await load();
  }

  const fitting = data?.items.filter((i) => i.fits) ?? [];
  const toTry = fitting.filter((i) => !i.installed);

  return (
    <section className="flex flex-col gap-3" aria-label={tr("Modelli consigliati")}>
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="flex items-center gap-2 font-semibold">
            <Sparkles className="size-4 text-primary" />{" "}{tr("Modelli consigliati dalla libreria di Ollama")}</h3>
          <p className="text-sm text-muted-foreground">{tr("I modelli con strumenti più scaricati su ollama.com, nella variante più grande che sta nella tua GPU")}{data?.vram_gb ? ` (${data.vram_gb} GB)` : ""}{tr(". Popolarità, non qualità: la qualità la dice il benchmark delle modifiche, che parte dopo l'installazione.")}</p>
        </div>
        <Button size="sm" variant="ghost" disabled={loading} onClick={() => void load(true)} title={tr("Rilegge la libreria di Ollama")}>
          {loading ? <LoaderCircle className="animate-spin" /> : <RefreshCw />}{" "}{tr("Aggiorna")}</Button>
      </div>

      {toTry.length ? (
        <p className="rounded-lg border border-primary/40 bg-primary/[0.06] px-3 py-2 text-sm">
          {toTry.length === 1 ? tr("1 modello consigliato sta") : tr("{0} modelli consigliati stanno", toTry.length)}{" "}{tr("nella tua GPU e non")}{" "}
          {toTry.length === 1 ? tr("è installato") : tr("sono installati")}{tr(": provali per migliorare chi modifica il codice.")}</p>
      ) : null}
      {error ? <p className="text-sm text-destructive">{error}</p> : null}
      {data?.error ? <p className="text-sm text-amber-300">{data.error}</p> : null}

      <ul className="flex flex-col gap-2">
        {(data?.items ?? []).map((item) => {
          const progress = item.tag ? pulling[item.tag] : undefined;
          return (
            <li
              key={item.name}
              className={cn("rounded-xl border border-border/60 bg-card/60 p-3 text-sm", !item.fits && "opacity-60")}
            >
              <div className="flex flex-wrap items-start gap-2">
                <div className="min-w-0 flex-1">
                  <p className="flex flex-wrap items-center gap-x-2">
                    <span className="font-mono font-medium">{item.tag ?? item.name}</span>
                    {item.size_gb ? <span className="text-xs text-muted-foreground">{item.size_gb} GB</span> : null}
                    {item.capabilities.map((c) => (
                      <span key={c} className="rounded-full bg-muted px-1.5 py-0.5 text-[0.74rem] text-muted-foreground">
                        {c}
                      </span>
                    ))}
                    <span className="text-xs text-muted-foreground">{number.format(item.downloads)}{" "}{tr("download")}</span>
                  </p>
                  <p className="mt-0.5 text-xs text-muted-foreground">{item.description}</p>
                </div>
                {item.installed ? (
                  <span className="flex items-center gap-1 text-xs text-emerald-400">
                    <Check className="size-3.5" />{" "}{tr("Installato")}{item.in_ladder ? (" " + tr("· nella scala")) : ""}
                  </span>
                ) : !item.fits ? (
                  <span className="text-xs text-muted-foreground">{tr("Non sta nella GPU (almeno")}{" "}{item.smallest_gb} GB)</span>
                ) : progress ? (
                  <span className="flex items-center gap-1.5 text-xs text-agent">
                    <LoaderCircle className="size-3.5 animate-spin" />
                    {progress.status}
                    {progress.pct != null ? ` · ${progress.pct}%` : ""}
                  </span>
                ) : (
                  <Button size="sm" variant="secondary" disabled={!data?.can_install} onClick={() => void install(item)}>
                    <Download />{" "}{tr("Installa (")}{item.size_gb} GB)
                  </Button>
                )}
              </div>
              {item.installed ? <BenchLine item={item} onAdd={() => void addToLadder(item)} onBench={async () => {
                if (item.tag) await libraryApi.bench(item.tag);
                await load();
              }} /> : null}
            </li>
          );
        })}
      </ul>
      {data ? (
        <p className="text-xs text-muted-foreground">{tr("Fonte:")}{" "}{data.source}{" "}{tr("· letta il")}{" "}{new Date(data.fetched_at * 1000).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" })}
        </p>
      ) : null}
    </section>
  );
}

function BenchLine({ item, onAdd, onBench }: { item: LibraryModel; onAdd: () => void; onBench: () => Promise<void> }) {
  if (item.chats === false) {
    return <p className="mt-2 text-xs text-amber-300">{tr("Non fa chat: non serve agli agenti (non entra nella scala).")}</p>;
  }
  if (item.bench_state === "in corso") {
    return (
      <p className="mt-2 flex items-center gap-1.5 text-xs text-agent">
        <LoaderCircle className="size-3.5 animate-spin" />{" "}{tr("Benchmark delle modifiche in corso (qualche minuto)…")}</p>
    );
  }
  if (!item.bench) {
    return (
      <div className="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
        {item.bench_state ? <span className="text-destructive">{item.bench_state}</span> : <span>{tr("Non ancora provato.")}</span>}
        <Button size="sm" variant="ghost" onClick={() => void onBench()}>
          <FlaskConical />{" "}{tr("Prova con il benchmark")}</Button>
      </div>
    );
  }
  const position = item.suggestion?.position;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
      <span>
        Benchmark: <span className="font-medium">{item.bench.passed}/{item.bench.total}</span>{" "}{tr("compiti ·")}{" "}{item.bench.seconds}{" "}{tr("s a compito")}</span>
      {item.suggestion ? (
        <span className="text-muted-foreground">{tr("· posizione suggerita")}{" "}{position != null ? position + 1 : "—"}: {item.suggestion.reason}
        </span>
      ) : null}
      {!item.in_ladder && position != null ? (
        <Button size="sm" variant="secondary" onClick={onAdd}>{tr("Aggiungi alla scala in posizione")}{" "}{position + 1}
        </Button>
      ) : null}
    </div>
  );
}
