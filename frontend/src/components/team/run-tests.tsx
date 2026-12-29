"use client";

import { useEffect, useState } from "react";
import { FlaskConical, LoaderCircle, SkipForward, Wrench } from "lucide-react";

import { Button } from "@/components/ui/button";
import { teamApi, type RunTestsState } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

/** A fine lavoro: lanciare i test del progetto con le modifiche proposte, o saltarli. */
export function RunTests({ teamId, runId, onFix }: { teamId: string; runId: string; onFix?: () => Promise<void> }) {
  const [state, setState] = useState<RunTestsState | null>(null);
  const [busy, setBusy] = useState<"run" | "skip" | "fix" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    teamApi.tests(teamId, runId).then(
      (s) => alive && setState(s),
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [teamId, runId]);

  if (!state || (!state.commands.length && !state.result)) return null;
  const result = state.result;
  const command = state.commands.join(" && ");

  async function choose(action: "run" | "skip") {
    setBusy(action);
    setError(null);
    try {
      setState(await teamApi.chooseTests(teamId, runId, action));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="rounded-xl border border-border/60 bg-card/60 p-3 text-sm" aria-label={tr("Test del progetto")}>
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-[1_1_16rem]">
          <p className={cn("font-medium", result?.status === "passed" && "text-emerald-300", result?.status === "failed" && "text-destructive")}>
            {busy === "run"
              ? tr("Test in corso…")
              : result?.status === "passed"
                ? tr("I test passano")
                : result?.status === "failed"
                  ? tr("I test falliscono")
                  : result?.status === "skipped"
                    ? tr("Test saltati")
                    : tr("Test non ancora eseguiti")}
          </p>
          <p className="text-xs text-muted-foreground">
            {state.reason ?? tr("{0}, in una copia isolata del progetto con le modifiche proposte.", command)}
          </p>
        </div>
        <Button size="sm" disabled={busy !== null || !!state.reason} onClick={() => void choose("run")}>
          {busy === "run" ? <LoaderCircle className="animate-spin" /> : <FlaskConical />}
          {result && result.status !== "skipped" ? tr("Riesegui i test") : tr("Esegui i test")}
        </Button>
        {result?.status === "failed" && onFix ? (
          <Button
            size="sm"
            variant="secondary"
            disabled={busy !== null}
            title={tr("Il tavolo riceve l'errore e corregge, partendo dalle modifiche proposte")}
            onClick={async () => {
              setBusy("fix");
              setError(null);
              try {
                await onFix();
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e));
              } finally {
                setBusy(null);
              }
            }}
          >
            {busy === "fix" ? <LoaderCircle className="animate-spin" /> : <Wrench />}{tr("Fai correggere")}</Button>
        ) : null}
        {!result ? (
          <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void choose("skip")}>
            <SkipForward />{" "}{tr("Salta")}</Button>
        ) : null}
      </div>
      {result?.output ? (
        <details className="mt-2" open={result.status === "failed"}>
          <summary className="cursor-pointer text-xs text-muted-foreground">{tr("Risultato (uscita")}{" "}{result.exit_code})</summary>
          <pre className="mt-1 max-h-64 overflow-auto rounded-lg bg-muted/40 p-2 text-xs">{result.output}</pre>
        </details>
      ) : null}
      {error ? <p className="mt-2 text-xs text-destructive">{error}</p> : null}
    </section>
  );
}
