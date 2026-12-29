"use client";

import { ArrowUp, Brush, FileText, ImagePlus, LoaderCircle, Paperclip, Square, TriangleAlert, X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";

import { ImageControls, type ImageSettings } from "@/components/chat/image-controls";
import { MaskEditor } from "@/components/chat/mask-editor";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { VoiceButton } from "@/components/chat/voice-button";
import { api, type Attachment, type ModelInfo } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

type Pending = {
  key: string;
  name: string;
  /** Anteprima locale per le immagini (object URL). */
  preview?: string;
  attachment?: Attachment;
  error?: string;
};

/** Modalità Immagine: gestita dalla chat (modello e valori predefiniti), mostrata qui. */
export type ImageMode = {
  enabled: boolean;
  settings: ImageSettings;
  /** Immagine della conversazione da modificare (pulsante «Modifica» su un'immagine generata). */
  source?: { id: string; name: string; url: string } | null;
  onClearSource?: () => void;
  models: ModelInfo[];
  onToggle: () => void;
  onChange: (settings: ImageSettings) => void;
  disabledReason?: (model: ModelInfo) => string | null;
};

type Props = {
  streaming: boolean;
  disabled?: boolean;
  image?: ImageMode;
  placeholder?: string;
  onSend: (text: string, attachments: Attachment[], image?: ImageSettings) => void;
  onStop: () => void;
  /** Testo (e allegati) da mettere nel campo, es. «Modifica» di un messaggio già inviato: ogni
   *  nuovo `seq` li sostituisce a quelli correnti. */
  prefill?: { text: string; seq: number; attachments?: Attachment[] };
  /** Il testo cambia (es. il tavolo propone gli specialisti utili alla richiesta). */
  onTextChange?: (text: string) => void;
  /** Accanto all'invio: quanto è pieno il contesto della chat. */
  meter?: ReactNode;
};

let counter = 0;

export function Composer({ streaming, disabled, image, placeholder, onSend, onStop, prefill, onTextChange, meter }: Props) {
  const imageOn = Boolean(image?.enabled);
  const imageBlocked = imageOn && (!image?.settings.model || !image.models.length);
  const [text, setText] = useState("");
  const [prefilled, setPrefilled] = useState(0);
  const [pending, setPending] = useState<Pending[]>([]);
  if (prefill && prefill.seq !== prefilled) {
    setPrefilled(prefill.seq);
    setText(prefill.text);
    if (prefill.attachments) {
      setPending(
        prefill.attachments.map((a) => ({
          key: `r${prefill.seq}-${a.id}`,
          name: a.filename,
          preview: a.kind === "image" ? api.attachmentUrl(a.id) : undefined,
          attachment: a,
        })),
      );
    }
  }
  const textArea = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (prefill?.seq) textArea.current?.focus();
  }, [prefill?.seq]);
  const [dragging, setDragging] = useState(false);
  const [maskOpen, setMaskOpen] = useState(false);
  // Immagine da modificare: quella scelta con «Modifica» o la prima allegata ora.
  const editUrl = image?.source?.url ?? pending.find((p) => p.preview)?.preview ?? null;
  const fileInput = useRef<HTMLInputElement>(null);

  const uploading = pending.some((p) => !p.attachment && !p.error);
  const ready = pending.filter((p) => p.attachment).map((p) => p.attachment!);

  function addFiles(incoming: File[]) {
    let files = incoming;
    if (imageOn) {
      // In modalità Immagine si modifica una sola immagine: la nuova prende il posto delle altre.
      files = incoming.filter((f) => f.type.startsWith("image/")).slice(0, 1);
      if (!files.length) return;
      pending.forEach((p) => p.preview && URL.revokeObjectURL(p.preview));
      setPending([]);
      image?.onClearSource?.();
    }
    for (const file of files) {
      const key = `p${counter++}`;
      const name = file.name || tr("incollata-{0}.png", new Date().toISOString().slice(11, 19));
      const named = file.name ? file : new File([file], name, { type: file.type });
      const preview = file.type.startsWith("image/") ? URL.createObjectURL(file) : undefined;
      setPending((list) => [...list, { key, name, preview }]);
      api
        .upload(named)
        .then((attachment) =>
          setPending((list) => list.map((p) => (p.key === key ? { ...p, attachment } : p))),
        )
        .catch((e: Error) =>
          setPending((list) => list.map((p) => (p.key === key ? { ...p, error: e.message } : p))),
        );
    }
  }

  function remove(key: string) {
    setPending((list) => {
      const item = list.find((p) => p.key === key);
      if (item?.preview) URL.revokeObjectURL(item.preview);
      return list.filter((p) => p.key !== key);
    });
  }

  function submit() {
    const value = text.trim();
    if (imageOn) {
      // In modalità Immagine serve una descrizione; un'immagine allegata è quella da modificare.
      if (!value || streaming || disabled || imageBlocked || uploading) return;
      const picture = ready.find((a) => a.kind === "image");
      onSend(value, picture ? [picture] : [], image?.settings);
      setText("");
      pending.forEach((p) => p.preview && URL.revokeObjectURL(p.preview));
      setPending([]);
      return;
    }
    if ((!value && ready.length === 0) || streaming || disabled || uploading) return;
    onSend(value, ready);
    setText("");
    onTextChange?.("");
    pending.forEach((p) => p.preview && URL.revokeObjectURL(p.preview));
    setPending([]);
  }

  return (
    <div
      className={cn(
        "relative rounded-[1.75rem] border border-border bg-card shadow-[inset_0_1px_0_rgb(255_255_255/0.05),0_24px_60px_-28px_rgb(0_0_0/0.9)] transition-colors focus-within:border-white/25",
        dragging && "border-primary ring-2 ring-primary/30",
      )}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes("Files")) {
          e.preventDefault();
          setDragging(true);
        }
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        addFiles(Array.from(e.dataTransfer.files));
      }}
    >
      {imageOn && image ? (
        <ImageControls
          value={image.settings}
          models={image.models}
          onChange={image.onChange}
          disabledReason={image.disabledReason}
          editing={Boolean(image.source) || pending.some((p) => p.preview)}
        />
      ) : null}
      {imageOn && image && editUrl ? (
        <div className="flex flex-wrap items-center gap-2 px-3 pt-3 text-xs text-muted-foreground">
          <button
            type="button"
            onClick={() => setMaskOpen(true)}
            className={cn(
              "flex items-center gap-1.5 rounded-md border px-2 py-1 transition-colors hover:text-foreground",
              image.settings.maskId ? "border-primary/60 bg-primary/10 text-foreground" : "border-border hover:border-foreground/30",
            )}
            title={tr("Dipingi la parte da cambiare: il resto resta identico")}
          >
            <Brush className="size-3.5 text-primary" />
            {image.settings.maskId ? tr("Zona disegnata · modifica") : tr("Disegna la zona da cambiare")}
          </button>
          {image.settings.maskId ? (
            <button
              type="button"
              className="rounded p-1 hover:bg-accent"
              title={tr("Togli la zona: si modifica tutta l'immagine")}
              onClick={() => image.onChange({ ...image.settings, maskId: undefined, maskUrl: undefined })}
            >
              <X className="size-3.5" />
            </button>
          ) : null}
          <MaskEditor
            key={editUrl}
            imageUrl={editUrl}
            open={maskOpen}
            onClose={() => setMaskOpen(false)}
            onSave={async (blob) => {
              const uploaded = await api.upload(new File([blob], "maschera.png", { type: "image/png" }));
              image.onChange({ ...image.settings, maskId: uploaded.id, maskUrl: URL.createObjectURL(blob) });
              setMaskOpen(false);
            }}
          />
        </div>
      ) : null}
      {imageOn && image?.source ? (
        <div className="flex items-center gap-2 px-3 pt-3 text-xs text-muted-foreground">
          {/* eslint-disable-next-line @next/next/no-img-element -- immagine della conversazione */}
          <img src={image.source.url} alt="" className="size-12 rounded-md border border-border object-cover" />
          <span>{tr("Modifico")}{" "}<span className="text-foreground">{image.source.name}</span>{tr(": scrivi cosa cambiare.")}</span>
          <button className="ml-auto rounded p-1 hover:bg-accent" onClick={image.onClearSource} title={tr("Genera da zero")} aria-label={tr("Togli l'immagine da modificare")}>
            <X className="size-3.5" />
          </button>
        </div>
      ) : null}
      {pending.length && (!imageOn || !image?.source) ? (
        <div className="flex flex-wrap gap-2 px-3 pt-3">
          {pending.map((p) => (
            <div
              key={p.key}
              className={cn(
                "group relative flex h-16 items-center gap-2 overflow-hidden rounded-lg border bg-background/60 text-xs",
                p.error ? "border-destructive/60" : "border-border",
                p.preview ? "w-16" : "max-w-52 px-3",
              )}
              title={p.error ?? p.name}
            >
              {p.preview ? (
                // eslint-disable-next-line @next/next/no-img-element -- anteprima locale (blob:)
                <img src={p.preview} alt={p.name} className="size-full object-cover" />
              ) : (
                <>
                  <FileText className="size-4 shrink-0 text-muted-foreground" />
                  <span className="truncate">{p.name}</span>
                </>
              )}
              {!p.attachment && !p.error ? (
                <span className="absolute inset-0 grid place-items-center bg-background/60">
                  <LoaderCircle className="size-4 animate-spin" />
                </span>
              ) : null}
              {p.error ? (
                <span className="absolute inset-0 grid place-items-center bg-destructive/20">
                  <TriangleAlert className="size-4 text-destructive" />
                </span>
              ) : null}
              <button
                className="absolute top-0.5 right-0.5 hidden rounded-full bg-background/90 p-0.5 group-hover:block"
                onClick={() => remove(p.key)}
                title={tr("Rimuovi")}
              >
                <X className="size-3" />
              </button>
            </div>
          ))}
        </div>
      ) : null}
      {pending.find((p) => p.error) ? (
        <p className="px-4 pt-2 text-xs text-destructive">{pending.find((p) => p.error)?.error}</p>
      ) : null}

      <Textarea
        ref={textArea}
        value={text}
        autoFocus
        placeholder={
          imageOn
            ? image?.source || pending.some((p) => p.preview)
              ? tr("Cosa cambiare nell'immagine? (es. rendila notturna, aggiungi un cappello)")
              : tr("Descrivi cosa vuoi vedere…")
            : (placeholder ?? tr("Scrivi un messaggio…"))
        }
        className="max-h-60 min-h-14 resize-none border-0 bg-transparent px-5 pt-4 pb-2 text-base shadow-none focus-visible:ring-0 md:text-base dark:bg-transparent"
        onChange={(e) => {
          setText(e.target.value);
          onTextChange?.(e.target.value);
        }}
        onPaste={(e) => {
          const files = Array.from(e.clipboardData.files);
          if (files.length) {
            // Immagini (o file) dagli appunti: si allegano invece di incollare testo.
            e.preventDefault();
            addFiles(files);
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          }
        }}
      />
      <div className="flex items-center gap-1 px-2.5 pb-2.5">
        <input
          ref={fileInput}
          type="file"
          className="hidden"
          multiple={!imageOn}
          accept={imageOn ? "image/*" : "image/*,.pdf,.txt,.md,.json,.yaml,.yml,.csv,.log,.ts,.tsx,.js,.jsx,.py,.php,.sql,.html,.css,.scss,.xml"}
          onChange={(e) => {
            addFiles(Array.from(e.target.files ?? []));
            e.target.value = "";
          }}
        />
        <Button
          size="icon"
          variant="ghost"
          onClick={() => fileInput.current?.click()}
          title={
            imageOn
              ? tr("Allega l'immagine da modificare (anche trascinandola o con Ctrl+V)")
              : tr("Allega immagini o file (anche trascinandoli o con Ctrl+V)")
          }
          disabled={disabled}
        >
          <Paperclip />
        </Button>
        <VoiceButton
          disabled={disabled}
          onText={(spoken) => {
            const next = text.trim() ? `${text.trimEnd()} ${spoken}` : spoken;
            setText(next);
            onTextChange?.(next);
            textArea.current?.focus();
          }}
        />
        {image ? (
          <Button
            variant={imageOn ? "secondary" : "ghost"}
            aria-pressed={imageOn}
            onClick={image.onToggle}
            title={imageOn ? tr("Torna alla chat di testo") : tr("Genera un'immagine")}
            className={cn("px-3", !imageOn && "text-muted-foreground")}
          >
            <ImagePlus className={cn(imageOn && "text-primary")} />{tr("Immagine")}</Button>
        ) : null}
        <div className="ml-auto">{imageOn ? null : meter}</div>
        <span className="hidden px-2 text-xs text-muted-foreground sm:block" aria-hidden>{tr("Invio per")}{" "}{imageOn ? tr("generare") : tr("inviare")}
        </span>
        <div>
        {streaming ? (
          <Button size="icon" variant="secondary" onClick={onStop} title={tr("Interrompi")}>
            <Square className="fill-current" />
          </Button>
        ) : (
          <Button
            size={imageOn ? "default" : "icon"}
            onClick={submit}
            disabled={
              imageOn
                ? !text.trim() || disabled || imageBlocked
                : (!text.trim() && ready.length === 0) || disabled || uploading
            }
            title={imageOn ? tr("Genera") : uploading ? tr("Caricamento allegati…") : tr("Invia")}
          >
            {imageOn ? tr("Genera") : null}
            <ArrowUp />
          </Button>
        )}
        </div>
      </div>
    </div>
  );
}
