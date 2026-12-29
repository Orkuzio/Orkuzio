import type { Attachment, ChatEvent, ContextSources, ContextWindow, GenerationStats, Message } from "@/lib/api";
import { tr } from "@/i18n";

/** Elementi mostrati nella conversazione: testo, messaggi utente e chiamate a strumenti. */
export type UserItem = { kind: "user"; id: string; content: string; attachments: Attachment[] };

/** Cambio automatico di modello (modalità Auto). */
export type NoticeItem = { kind: "notice"; id: string; text: string; detail?: string };

/** Riassunto della chat: da qui in poi il modello riceve questo, non i messaggi sopra. */
export type SummaryItem = { kind: "summary"; id: string; content: string; model?: string | null };

/** La modalità Auto chiede il permesso di passare a un modello remoto. */
export type EscalationItem = {
  kind: "escalation";
  id: string;
  from: string;
  to: string;
  toLabel: string;
  reason: string;
  status: "pending" | "accepted" | "declined";
};

export type TextItem = {
  kind: "text";
  id: string;
  content: string;
  thinking?: string;
  model?: string | null;
  /** Totali della richiesta: valorizzati sull'ultimo testo di ogni turno. */
  stats?: GenerationStats;
  /** Pezzi del progetto e conversazioni passate messi nel prompt. */
  context?: ContextSources;
  /** Contesto occupato dopo questa risposta. */
  window?: ContextWindow;
  /** Modifiche applicate da sole dopo i test: si annullano insieme. */
  autoApplied?: string[];
  /** Immagini generate (modalità Immagine) e generazione in corso. */
  images?: Attachment[];
  generating?: number;
  generatingVideo?: boolean;
  steps?: number;
  streaming?: boolean;
  error?: string;
  stopped?: boolean;
};

export type ToolItem = {
  kind: "tool";
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: "running" | "ok" | "error";
  preview?: string;
  display?: Record<string, unknown>;
  proposalId?: string;
  /** Comando chiesto dall'agente: da approvare, in esecuzione o deciso. */
  command?: { id: string; command: string; reason: string; state: "pending" | "running" | "decided"; sandbox?: boolean; kind?: "command" | "mcp" };
};

export type Item = UserItem | TextItem | ToolItem | NoticeItem | EscalationItem | SummaryItem;

const PROPOSAL_ID = /Proposta ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/;

let counter = 0;
const localId = (prefix: string) => `${prefix}-${Date.now()}-${counter++}`;

/** Ricostruisce gli elementi da una conversazione salvata. */
const SUM_KEYS = ["tokens_in", "tokens_out", "duration_ms", "gen_ms", "prompt_ms", "load_ms", "cost_usd"] as const;

export function fromMessages(messages: Message[], attachments: Attachment[] = []): Item[] {
  const byId = new Map(attachments.map((a) => [a.id, a]));
  const items: Item[] = [];
  // Statistiche del turno in corso: alla fine del turno vanno sull'ultimo testo.
  let turn = { stats: {} as GenerationStats, steps: 0 };
  const closeTurn = () => {
    const index = findLastIndex(items, (i) => i.kind === "text" || i.kind === "user");
    if (turn.steps && index !== -1 && items[index].kind === "text") {
      items[index] = { ...(items[index] as TextItem), stats: turn.stats, steps: turn.steps };
    }
    turn = { stats: {}, steps: 0 };
  };
  for (const m of messages) {
    if (m.role === "user") {
      closeTurn();
      const linked = (m.attachment_ids ?? []).flatMap((id) => byId.get(id) ?? []);
      items.push({ kind: "user", id: m.id, content: m.content, attachments: linked });
    } else if (m.role === "assistant") {
      const calls = m.tool_calls ?? [];
      turn.steps += 1;
      for (const key of SUM_KEYS) turn.stats[key] = (turn.stats[key] ?? 0) + (m[key] ?? 0);
      if (m.request_id) turn.stats.request_id = m.request_id;
      if (m.gpu_percent != null) turn.stats.gpu_percent = m.gpu_percent;
      if (m.gpu) turn.stats.gpu = m.gpu;
      if (m.meta?.image) turn.stats.image = m.meta.image;
      const images = (m.attachment_ids ?? []).flatMap((id) => byId.get(id) ?? []);
      if (m.content || images.length || calls.length === 0) {
        items.push({
          kind: "text",
          id: m.id,
          content: m.content,
          model: m.model,
          ...(images.length ? { images } : {}),
          ...(m.meta?.context ? { context: m.meta.context } : {}),
          ...(m.meta?.window ? { window: m.meta.window } : {}),
          ...(m.meta?.auto_applied ? { autoApplied: m.meta.auto_applied } : {}),
        });
      }
      for (const c of calls) {
        items.push({ kind: "tool", id: c.id, name: c.name, args: c.arguments, status: "running" });
      }
    } else if (m.role === "summary") {
      closeTurn();
      items.push({ kind: "summary", id: m.id, content: m.content, model: m.model });
    } else if (m.role === "tool") {
      const index = findLastIndex(items, (i) => i.kind === "tool" && i.id === m.tool_call_id);
      if (index === -1) continue;
      const tool = items[index] as ToolItem;
      const isError = m.content.startsWith("ERRORE:");
      items[index] = {
        ...tool,
        status: isError ? "error" : "ok",
        preview: m.content,
        proposalId: isError ? undefined : m.content.match(PROPOSAL_ID)?.[1],
      };
    }
  }
  closeTurn();
  // Una chiamata senza risultato salvato è stata interrotta.
  return items.map((i) => (i.kind === "tool" && i.status === "running" ? { ...i, status: "error" } : i));
}

function findLastIndex<T>(list: T[], predicate: (item: T) => boolean): number {
  for (let i = list.length - 1; i >= 0; i--) if (predicate(list[i])) return i;
  return -1;
}

function lastStreamingText(items: Item[]): number {
  const index = items.length - 1;
  const last = items[index];
  return last?.kind === "text" && last.streaming ? index : -1;
}

function updateAt(items: Item[], index: number, patch: Partial<TextItem>): Item[] {
  const copy = items.slice();
  copy[index] = { ...(copy[index] as TextItem), ...patch };
  return copy;
}

/** Elementi da aggiungere quando l'utente invia un messaggio. */
export function startTurn(
  items: Item[],
  content: string,
  model: string,
  attachments: Attachment[] = [],
): Item[] {
  return [
    ...items,
    { kind: "user", id: localId("user"), content, attachments },
    { kind: "text", id: localId("reply"), content: "", model, streaming: true },
  ];
}

/** Ripresa dopo una conferma: solo un nuovo segnaposto per la risposta. */
export function startResume(items: Item[], model: string): Item[] {
  return [...items, { kind: "text", id: localId("reply"), content: "", model, streaming: true }];
}

/** Chiude il segmento di testo in corso: rimosso se vuoto, altrimenti non più "in corso". */
function closeStreaming(items: Item[]): Item[] {
  const index = lastStreamingText(items);
  if (index === -1) return items;
  const current = items[index] as TextItem;
  return current.content || current.thinking
    ? updateAt(items, index, { streaming: false })
    : items.filter((_, i) => i !== index);
}

/** Applica un evento dello stream agli elementi correnti (funzione pura). */
export function applyEvent(items: Item[], event: ChatEvent, model: string): Item[] {
  switch (event.event) {
    case "meta": {
      const index = lastStreamingText(items);
      return index === -1 ? items : updateAt(items, index, { model: event.data.model });
    }
    case "image_status": {
      const index = lastStreamingText(items);
      return index === -1
        ? items
        : updateAt(items, index, { generating: event.data.n, generatingVideo: event.data.video });
    }
    case "images": {
      const index = lastStreamingText(items);
      return index === -1
        ? items
        : updateAt(items, index, { images: event.data.attachments, generating: undefined });
    }
    case "escalate":
      return [
        ...closeStreaming(items),
        {
          kind: "notice",
          id: localId("notice"),
          text: tr("Passo a {0}", event.data.to_label),
          detail: `${event.data.from}: ${event.data.reason}`,
        },
        { kind: "text", id: localId("reply"), content: "", model: event.data.to, streaming: true },
      ];
    case "escalation_request":
      return [
        ...closeStreaming(items),
        {
          kind: "escalation",
          id: localId("escalation"),
          from: event.data.from,
          to: event.data.to,
          toLabel: event.data.to_label,
          reason: event.data.reason,
          status: "pending",
        },
      ];
    case "thinking":
    case "token": {
      let index = lastStreamingText(items);
      let next = items;
      if (index === -1) {
        next = [...items, { kind: "text", id: localId("reply"), content: "", model, streaming: true }];
        index = next.length - 1;
      }
      const current = next[index] as TextItem;
      return event.event === "token"
        ? updateAt(next, index, { content: current.content + event.data.text })
        : updateAt(next, index, { thinking: (current.thinking ?? "") + event.data.text });
    }
    case "context": {
      const index = lastStreamingText(items);
      return index === -1 ? items : updateAt(items, index, { context: event.data });
    }
    case "command_request":
      return items.map((i) =>
        i.kind === "tool" && i.id === event.data.call_id
          ? { ...i, command: { id: event.data.id, command: event.data.command, reason: event.data.reason, state: "pending", sandbox: event.data.sandbox, kind: event.data.kind } }
          : i,
      );
    case "command_started":
      return items.map((i) =>
        i.kind === "tool" && i.id === event.data.call_id && i.command ? { ...i, command: { ...i.command, state: "running" } } : i,
      );
    case "notice":
      return [...items, { kind: "notice", id: localId("notice"), text: event.data.text, detail: event.data.detail }];
    case "retract": {
      const index = lastStreamingText(items);
      return index === -1 ? items : updateAt(items, index, { content: "" });
    }
    case "tool_call": {
      return [
        ...closeStreaming(items),
        { kind: "tool", id: event.data.id, name: event.data.name, args: event.data.arguments, status: "running" },
      ];
    }
    case "tool_result":
      return items.map((i) =>
        i.kind === "tool" && i.id === event.data.id
          ? {
              ...i,
              status: event.data.ok ? "ok" : "error",
              preview: event.data.preview,
              display: event.data.display,
              proposalId: (event.data.display.proposal_id as string | undefined) ?? i.proposalId,
              command: i.command ? { ...i.command, state: "decided" } : i.command,
            }
          : i,
      );
    case "done": {
      const index = findLastIndex(items, (i) => i.kind === "text");
      if (index === -1) return items;
      const { message_id, steps, model: finalModel, window, auto_applied: autoApplied, ...stats } = event.data;
      return updateAt(items, index, {
        id: message_id,
        streaming: false,
        stats,
        steps,
        ...(finalModel ? { model: finalModel } : {}),
        ...(window ? { window } : {}),
        ...(autoApplied ? { autoApplied } : {}),
      });
    }
    case "error": {
      const index = lastStreamingText(items);
      if (index !== -1) return updateAt(items, index, { error: event.data.message, streaming: false });
      return [
        ...items,
        { kind: "text", id: localId("error"), content: "", error: event.data.message, model },
      ];
    }
    default:
      return items;
  }
}

/** Chiude lo stream: niente più elementi "in corso". */
export function finishTurn(items: Item[], stopped: boolean, error?: string): Item[] {
  return items
    .filter((i) => !(i.kind === "text" && i.streaming && !i.content && !i.thinking && !error && !stopped))
    .map((i) => {
      if (i.kind === "text" && i.streaming) return { ...i, streaming: false, stopped, error: error ?? i.error };
      if (i.kind === "tool" && i.status === "running") return { ...i, status: "error" as const };
      return i;
    });
}

/** Gli avvisi si riconoscono dal testo, che è già nella lingua dell'interfaccia. */
export const isClimb = (text: string) => text.startsWith(tr("Passo a {0}", ""));
export const isNudge = (text: string) => text.startsWith(tr("Richiamo"));
