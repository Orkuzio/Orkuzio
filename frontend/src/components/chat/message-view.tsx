"use client";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { ArrowUpRight, Cloud, Download, FileText, ImageIcon, Library, Pencil, RotateCcw, Sparkles, Wand2 } from "lucide-react";

import Link from "next/link";

import { Button } from "@/components/ui/button";
import { shortName } from "@/components/chat/image-controls";
import { api, type Attachment, type ContextSources, formatUsd } from "@/lib/api";
import type { EscalationItem, NoticeItem, SummaryItem, TextItem, UserItem } from "@/lib/transcript";
import { cn } from "@/lib/utils";
import { LOCALE, tr } from "@/i18n";

const number = new Intl.NumberFormat(LOCALE);
const QUALITY_NAMES: Record<string, string> = { low: tr("bassa"), medium: tr("media"), high: tr("alta") };
const seconds = (ms: number) => `${(ms / 1000).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} s`;
const rate = (tokens: number, ms: number) =>
  `${((tokens / ms) * 1000).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} tok/s`;

/** Riga sotto la risposta: token della richiesta, velocità e su cosa ha girato il modello. */
function StatsLine({ item, remote }: { item: TextItem; remote?: boolean }) {
  const s = item.stats;
  const isRemote = s?.remote ?? remote ?? false;
  const tokensIn = s?.tokens_in ?? 0;
  const tokensOut = s?.tokens_out ?? 0;
  // Velocità sulla sola generazione; senza quel dato (alcuni servizi) è una stima sul totale.
  const speedMs = s?.gen_ms || s?.duration_ms || 0;
  const estimated = !s?.gen_ms;
  const parts: React.ReactNode[] = [];
  if (item.model) parts.push(shortName(item.model));
  const image = s?.image;
  if (image) {
    // Immagini: dimensioni, qualità, passi di diffusione e famiglia del modello.
    if (image.width && image.height) parts.push(`${image.width}×${image.height}`);
    if (image.edit)
      parts.push(
        image.instruct
          ? tr("modifica su istruzione{0}", image.masked ? (" " + tr("nella zona")) : "")
          : tr("modifica{0}{1}", image.strength ? ` ${Math.round(image.strength * 100)}%` : "", image.masked ? (" " + tr("nella zona")) : ""),
      );
    if (image.quality) parts.push(tr("qualità {0}", QUALITY_NAMES[image.quality] ?? image.quality));
    if (image.video && image.seconds) parts.push(tr("video di {0} s", image.seconds));
    if (image.steps) parts.push(tr("{0} passi", image.steps));
    if (image.n && image.n > 1) parts.push(tr("{0} immagini", image.n));
    if (image.family) parts.push(image.family);
  }
  if (!image && (tokensIn || tokensOut)) parts.push(tr("{0} → {1} token", number.format(tokensIn), number.format(tokensOut)));
  if (!image && tokensOut && speedMs) parts.push(`${estimated ? "~" : ""}${rate(tokensOut, speedMs)}`);
  if (isRemote) {
    parts.push(
      <span key="cloud" className="inline-flex items-center gap-1 text-amber-400/80">
        <Cloud className="size-3" /> cloud
      </span>,
    );
  } else if (s?.gpu_percent != null || s?.gpu) {
    const share = s?.gpu_percent;
    parts.push(
      <span key="gpu" className={cn(share != null && share < 100 && "text-amber-400")}>
        {share != null ? `GPU ${share}%` : "GPU"}
        {s?.gpu ? ` · ${s.gpu}` : ""}
        {share != null && share < 100 ? (" " + tr("· resto su CPU")) : ""}
      </span>,
    );
  }
  if (s?.duration_ms) parts.push(seconds(s.duration_ms));
  if (s?.cost_usd) {
    parts.push(
      <span key="cost" className="text-amber-400/80" title={tr("Costo della risposta (per Claude Code con abbonamento è una stima)")}>
        {formatUsd(s.cost_usd)}
      </span>,
    );
  }
  if (!image && item.steps && item.steps > 1) parts.push(tr("{0} passi", item.steps));
  if (item.stopped) parts.push(tr("interrotta"));
  if (s?.request_id) {
    parts.push(
      <Link key="trace" href={`/trace?r=${s.request_id}`} className="hover:text-foreground hover:underline" title={tr("Traccia: passi, strumenti, tempi e lavori di questa richiesta")}>{tr("traccia")}</Link>,
    );
  }
  if (!parts.length) return null;

  const details = [
    tokensIn ? tr("Token in ingresso (prompt e contesto, tutti i passi): {0}", number.format(tokensIn)) : null,
    tokensOut ? tr("Token generati: {0}", number.format(tokensOut)) : null,
    s?.prompt_ms && tokensIn ? tr("Lettura del prompt: {0} ({1})", seconds(s.prompt_ms), rate(tokensIn, s.prompt_ms)) : null,
    s?.gen_ms && tokensOut ? tr("Generazione: {0} ({1})", seconds(s.gen_ms), rate(tokensOut, s.gen_ms)) : null,
    s?.load_ms && s.load_ms > 50 ? tr("Caricamento del modello in memoria: {0}", seconds(s.load_ms)) : null,
    estimated && tokensOut && !image ? tr("Velocità stimata sul tempo totale: il servizio non indica il tempo di generazione.") : null,
    image?.seed != null ? `Seed: ${image.seed}` : null,
  ].filter(Boolean);

  return (
    <p className="flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground" title={details.join("\n")}>
      {parts.map((part, i) => (
        <span key={i} className="inline-flex items-center gap-1.5">
          {i > 0 ? <span aria-hidden>·</span> : null}
          {part}
        </span>
      ))}
    </p>
  );
}

export function UserMessage({
  item,
  disabled,
  onEdit,
  onResend,
}: {
  item: UserItem;
  disabled?: boolean;
  onEdit?: () => void;
  onResend?: () => void;
}) {
  const images = item.attachments.filter((a) => a.kind === "image");
  const others = item.attachments.filter((a) => a.kind !== "image");
  return (
    <div className="group flex flex-col items-end gap-2">
      {images.length ? (
        <div className="flex max-w-[85%] flex-wrap justify-end gap-2">
          {images.map((a) => (
            <a key={a.id} href={api.attachmentUrl(a.id)} target="_blank" rel="noreferrer" title={a.filename}>
              {/* eslint-disable-next-line @next/next/no-img-element -- immagini servite dal backend */}
              <img
                src={api.attachmentUrl(a.id)}
                alt={a.filename}
                className="max-h-56 max-w-72 rounded-xl border border-border object-contain"
              />
            </a>
          ))}
        </div>
      ) : null}
      {others.length ? (
        <div className="flex max-w-[85%] flex-wrap justify-end gap-2">
          {others.map((a) => (
            <a
              key={a.id}
              href={api.attachmentUrl(a.id)}
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-1.5 rounded-lg border border-border bg-card px-2.5 py-1.5 text-xs hover:border-ring/60"
            >
              <FileText className="size-3.5 text-muted-foreground" />
              {a.filename}
              <span className="text-muted-foreground">{(a.size / 1024).toFixed(0)} KB</span>
            </a>
          ))}
        </div>
      ) : null}
      {item.content ? (
        <div className="max-w-[85%] whitespace-pre-wrap rounded-3xl rounded-br-lg bg-control px-5 py-3 text-base leading-relaxed">
          {item.content}
        </div>
      ) : null}
      {onEdit || onResend ? (
        // Compaiono passandoci sopra; senza mouse (telefono) restano visibili.
        <div className="-mt-1 flex gap-1 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100">
          {onEdit ? (
            <Button variant="ghost" size="icon-sm" onClick={onEdit} title={tr("Modifica")} aria-label={tr("Modifica il messaggio")}>
              <Pencil />
            </Button>
          ) : null}
          {onResend ? (
            <Button variant="ghost" size="icon-sm" onClick={onResend} disabled={disabled} title={tr("Reinvia")} aria-label={tr("Reinvia il messaggio")}>
              <RotateCcw />
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function Notice({ item }: { item: NoticeItem }) {
  return (
    <div className="flex items-center gap-2 text-xs text-muted-foreground" title={item.detail}>
      <Sparkles className="size-3.5 text-agent" />
      <span className="font-medium text-foreground/80">{item.text}</span>
      {item.detail ? <span className="truncate">— {item.detail}</span> : null}
    </div>
  );
}

/** Punto da cui il modello riparte: il riassunto si apre per controllarlo. */
export function SummaryCard({ item }: { item: SummaryItem }) {
  return (
    <details className="rounded-lg border border-border/60 bg-card/40 px-3 py-2 text-sm">
      <summary className="cursor-pointer text-xs text-muted-foreground select-none hover:text-foreground">{tr("Chat riassunta: il modello riparte da qui. Leggi il riassunto")}</summary>
      <div className="md mt-2">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{item.content}</ReactMarkdown>
      </div>
    </details>
  );
}

export function EscalationCard({
  item,
  disabled,
  onDecide,
}: {
  item: EscalationItem;
  disabled?: boolean;
  onDecide: (item: EscalationItem, accept: boolean) => void;
}) {
  return (
    <div className="rounded-xl border border-amber-400/40 bg-amber-400/5 px-4 py-3">
      <p className="text-sm">
        <span className="font-medium">{item.from}</span>{" "}{tr("non ci è riuscito:")}{" "}{item.reason}.
      </p>
      <p className="mt-1 text-sm text-muted-foreground">{tr("Il prossimo modello della scala Auto è")}{" "}<span className="font-mono text-foreground">{item.toLabel}</span>{tr(", che è")}{" "}<span className="text-amber-400">{tr("remoto")}</span>{tr(": la conversazione (e i file letti) verrebbe inviata fuori dalla macchina.")}</p>
      {item.status === "pending" ? (
        <div className="mt-3 flex gap-2">
          <Button size="sm" disabled={disabled} onClick={() => onDecide(item, true)}>
            <ArrowUpRight />{" "}{tr("Continua con")}{" "}{item.toLabel}
          </Button>
          <Button size="sm" variant="ghost" disabled={disabled} onClick={() => onDecide(item, false)}>{tr("No, fermati qui")}</Button>
        </div>
      ) : (
        <p className="mt-2 text-xs text-muted-foreground">
          {item.status === "accepted" ? tr("Proseguito con {0}.", item.toLabel) : tr("Rimasto in locale.")}
        </p>
      )}
    </div>
  );
}

function GeneratedImages({ item, onEdit }: { item: TextItem; onEdit?: (image: Attachment) => void }) {
  if (item.generating) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <ImageIcon className="size-4 animate-pulse text-agent" />
        {item.generatingVideo
          ? tr("Genero il video… ci vogliono alcuni minuti")
          : item.generating > 1
            ? tr("Genero {0} immagini…", item.generating)
            : tr("Genero l'immagine…")}
      </div>
    );
  }
  if (!item.images?.length) return null;
  return (
    <div className={cn("grid gap-2", item.images.length > 1 && "grid-cols-2")}>
      {item.images.map((a) => a.kind === "video" ? (
        <figure key={a.id} className="overflow-hidden rounded-xl border border-border">
          <video src={api.attachmentUrl(a.id)} controls loop autoPlay muted playsInline className="w-full" />
          <a
            href={api.attachmentUrl(a.id)}
            download={a.filename}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-muted-foreground hover:text-foreground"
          >
            <Download className="size-3.5" />{" "}{tr("Scarica il video")}</a>
        </figure>
      ) : (
        <figure key={a.id} className="group relative overflow-hidden rounded-xl border border-border">
          <a href={api.attachmentUrl(a.id)} target="_blank" rel="noreferrer" title={tr("Apri a dimensione piena")}>
            {/* eslint-disable-next-line @next/next/no-img-element -- immagine generata, servita dal backend */}
            <img src={api.attachmentUrl(a.id)} alt={tr("Immagine generata")} className="w-full object-contain" />
          </a>
          <div className="absolute top-2 right-2 hidden gap-1 group-hover:flex">
            {onEdit ? (
              <button
                onClick={() => onEdit(a)}
                className="flex items-center gap-1 rounded-md bg-background/85 px-2 py-1.5 text-xs"
                title={tr("Modifica questa immagine: descrivi cosa cambiare")}
              >
                <Wand2 className="size-4" />{" "}{tr("Modifica")}</button>
            ) : null}
            <a href={api.attachmentUrl(a.id)} download={a.filename} className="rounded-md bg-background/85 p-1.5" title={tr("Scarica")}>
              <Download className="size-4" />
            </a>
          </div>
        </figure>
      ))}
    </div>
  );
}

/** Da dove arriva il contesto della risposta: pezzi del progetto e conversazioni passate. */
function ContextUsed({ context }: { context: ContextSources }) {
  // Il contesto ha forme diverse in chat (file, conversazioni) e al tavolo (colleghi, documenti):
  // ogni campo può mancare. Visto dal vivo: «Dettagli» di un compito del tavolo andava in errore.
  const facts = context.facts ?? [];
  const files = context.files ?? [];
  const conversations = context.conversations ?? [];
  const previous = context.previous ?? [];
  const documents = context.documents ?? [];
  const parts = [
    facts.length ? `${facts.length} ${facts.length === 1 ? tr("ricordo") : tr("ricordi")}` : "",
    files.length ? tr("{0} {1} del progetto", files.length, files.length === 1 ? tr("pezzo") : tr("pezzi")) : "",
    conversations.length
      ? `${conversations.length} ${conversations.length === 1 ? tr("conversazione passata") : tr("conversazioni passate")}`
      : "",
    previous.length ? tr("lavoro di {0}", previous.map((p) => p.agent).join(", ")) : "",
    documents.length ? tr("{0} {1} del tavolo", documents.length, documents.length === 1 ? tr("documento") : tr("documenti")) : "",
  ].filter(Boolean);
  if (!parts.length) return null;
  return (
    <details className="text-xs text-muted-foreground">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 select-none hover:text-foreground">
        <Library className="size-3" />{" "}{tr("Contesto:")}{" "}{parts.join(" · ")}
      </summary>
      <ul className="mt-1.5 flex flex-col gap-0.5 border-l border-border/60 pl-3">
        {facts.map((f) => (
          <li key={f.id} className="truncate" title={f.content}>
            <a className="hover:text-foreground hover:underline" href="/memory">
              <span className="text-muted-foreground">[{f.kind}]</span> {f.content}
            </a>
          </li>
        ))}
        {files.map((f) => (
          <li key={`${f.path}:${f.start}`} className="truncate font-mono">
            {f.path}:{f.start}-{f.end}
            {f.symbol ? <span className="text-muted-foreground"> · {f.symbol}</span> : null}
          </li>
        ))}
        {conversations.map((c) => (
          <li key={c.id} className="truncate">
            <a className="hover:text-foreground hover:underline" href={`/?c=${c.id}`}>{tr("«")}{c.title}{tr("»")}</a>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function AssistantText({
  item,
  remote,
  onEditImage,
}: {
  item: TextItem;
  remote?: boolean;
  onEditImage?: (image: Attachment) => void;
}) {
  const waiting = item.streaming && !item.content && !item.thinking && !item.generating;
  return (
    <div className="group flex flex-col gap-2">
      {item.thinking ? (
        <details className="rounded-lg border border-border/60 bg-card/40 px-3 py-2 text-sm text-muted-foreground">
          <summary className="cursor-pointer select-none text-xs">
            {item.streaming && !item.content ? tr("Sta ragionando…") : tr("Ragionamento")}
          </summary>
          <div className="mt-2 whitespace-pre-wrap font-mono text-xs leading-relaxed">{item.thinking}</div>
        </details>
      ) : null}

      {waiting ? (
        <div className="flex h-6 items-center gap-1" aria-label={tr("In attesa della risposta")}>
          {[0, 1, 2].map((i) => (
            <span
              key={i}
              className="size-1.5 animate-pulse rounded-full bg-agent"
              style={{ animationDelay: `${i * 150}ms` }}
            />
          ))}
        </div>
      ) : null}

      <GeneratedImages item={item} onEdit={onEditImage} />

      {item.content ? (
        <div className={cn("md", item.streaming && "md-streaming")}>
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{item.content}</ReactMarkdown>
        </div>
      ) : null}

      {item.error ? (
        <p className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {item.error}
        </p>
      ) : null}

      {item.context ? <ContextUsed context={item.context} /> : null}
      {item.stats?.image?.prompt ? (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer hover:text-foreground">{tr("Prompt migliorato")}</summary>
          <p className="mt-1 select-text">{item.stats.image.prompt}</p>
        </details>
      ) : null}
      {!item.streaming && (item.stats || item.stopped) ? <StatsLine item={item} remote={remote} /> : null}
    </div>
  );
}
