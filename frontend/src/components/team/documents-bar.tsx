"use client";

import { FileText, ImageIcon, LoaderCircle, Paperclip, X } from "lucide-react";
import { useRef, useState } from "react";

import { api, type Attachment, teamApi } from "@/lib/api";
import { useConfirm } from "@/components/ui/confirm";
import { tr } from "@/i18n";

/** Documenti del tavolo: restano legati al team e servono da contesto a ogni richiesta. */
export function DocumentsBar({
  teamId,
  documents,
  onChanged,
}: {
  teamId: string;
  documents: Attachment[];
  onChanged: () => Promise<void>;
}) {
  const { confirm } = useConfirm();
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(0);
  const [error, setError] = useState<string | null>(null);

  async function add(files: File[]) {
    setError(null);
    setUploading((n) => n + files.length);
    for (const file of files) {
      try {
        const attachment = await api.upload(file);
        await teamApi.addDocument(teamId, attachment.id);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setUploading((n) => n - 1);
      }
    }
    await onChanged();
  }

  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded-xl border border-dashed border-border/70 px-3 py-2"
      onDragOver={(e) => e.dataTransfer.types.includes("Files") && e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        void add(Array.from(e.dataTransfer.files));
      }}
    >
      <span className="text-xs font-medium text-muted-foreground" title={tr("Contesto condiviso da tutto il tavolo, per ogni richiesta")}>{tr("Documenti del tavolo")}</span>
      {documents.map((d) => (
        <span key={d.id} className="group flex items-center gap-1.5 rounded-md border border-border bg-background/70 px-2 py-1 text-xs">
          {d.kind === "image" ? <ImageIcon className="size-3.5 text-muted-foreground" /> : <FileText className="size-3.5 text-muted-foreground" />}
          <a href={api.attachmentUrl(d.id)} target="_blank" rel="noreferrer" className="max-w-48 truncate hover:underline">
            {d.filename}
          </a>
          <button
            onClick={async () => {
              const ok = await confirm({
                title: tr("Togliere il documento?"),
                description: <>{tr("«")}{d.filename}{tr("» non sarà più tra i documenti del tavolo.")}</>,
                confirmLabel: tr("Togli"),
                destructive: true,
              });
              if (!ok) return;
              await teamApi.removeDocument(teamId, d.id);
              await onChanged();
            }}
            className="text-muted-foreground hover:text-foreground"
            title={tr("Togli")}
          >
            <X className="size-3" />
          </button>
        </span>
      ))}
      {uploading ? <LoaderCircle className="size-3.5 animate-spin text-muted-foreground" /> : null}
      <input
        ref={input}
        type="file"
        multiple
        className="hidden"
        accept="image/*,.pdf,.txt,.md,.json,.yaml,.yml,.csv,.log,.ts,.tsx,.js,.jsx,.py,.php,.sql,.html,.css,.scss,.xml"
        onChange={(e) => {
          void add(Array.from(e.target.files ?? []));
          e.target.value = "";
        }}
      />
      <button
        onClick={() => input.current?.click()}
        className="flex items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
      >
        <Paperclip className="size-3.5" />{" "}{tr("Aggiungi")}</button>
      {!documents.length && !uploading ? (
        <span className="text-[0.76rem] text-muted-foreground">{tr("specifiche, linee guida, note: valgono per ogni richiesta")}</span>
      ) : null}
      {error ? <span className="w-full text-xs text-destructive">{error}</span> : null}
    </div>
  );
}
