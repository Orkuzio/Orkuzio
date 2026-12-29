import type { ContextWindow } from "@/lib/api";
import type { Item } from "@/lib/transcript";
import { LOCALE } from "@/i18n";

/** Contesto della chat: quanto ne occupa l'ultima risposta e se c'è qualcosa da riassumere. */
export type ContextState = { window: ContextWindow | null; summarized: boolean; canSummarize: boolean };

export function contextState(items: Item[]): ContextState {
  const last = items.findLastIndex((i) => i.kind === "summary");
  const active = items.slice(last + 1);
  const measured = active.findLast((i) => i.kind === "text" && i.window);
  return {
    window: measured?.kind === "text" ? (measured.window ?? null) : null,
    summarized: last !== -1,
    canSummarize: active.some((i) => i.kind === "text" && !i.streaming && i.content.trim() !== ""),
  };
}

export type TokenSplit = { in: number; out: number };

/** Token della chat divisi tra modelli locali (risparmiati) e cloud (usati e pagati). */
export type TokenUsage = { local: TokenSplit; cloud: TokenSplit };

export const totalOf = (split: TokenSplit) => split.in + split.out;

/**
 * Somma i token di ogni richiesta. I totali stanno sull'ultimo testo del turno; il turno conta
 * come cloud se il suo modello è remoto (anche un modello ":cloud" di un Ollama locale).
 */
export function tokenUsage(
  items: Item[],
  isRemote: (model: string) => boolean,
): TokenUsage {
  const usage: TokenUsage = {
    local: { in: 0, out: 0 },
    cloud: { in: 0, out: 0 },
  };
  for (const item of items) {
    if (item.kind !== "text" || !item.stats || !item.model) continue;
    const bucket = isRemote(item.model) ? usage.cloud : usage.local;
    bucket.in += item.stats.tokens_in ?? 0;
    bucket.out += item.stats.tokens_out ?? 0;
  }
  return usage;
}

const compact = new Intl.NumberFormat(LOCALE, {
  notation: "compact",
  maximumFractionDigits: 1,
});
export const formatTokens = (n: number) => compact.format(n);
