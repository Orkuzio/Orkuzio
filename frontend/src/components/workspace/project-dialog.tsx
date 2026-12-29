"use client";

import { FileText, LoaderCircle, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { api, cachedSpecialists, type ContextDocument, projectApi, type ProjectInfo, type Specialist } from "@/lib/api";
import { tr } from "@/i18n";

/** Contesto di progetto del workspace: stack, specialista predefinito, convenzioni, documenti. */
export function ProjectDialog({
  workspaceId,
  workspaceName,
  open,
  onClose,
}: {
  workspaceId: string;
  workspaceName: string;
  open: boolean;
  onClose: () => void;
}) {
  const [info, setInfo] = useState<ProjectInfo | null>(null);
  const [stackText, setStackText] = useState("");
  const [specialist, setSpecialist] = useState("");
  const [conventions, setConventions] = useState("");
  const [docs, setDocs] = useState<ContextDocument[]>([]);
  const [specialists, setSpecialists] = useState<Specialist[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    void Promise.all([projectApi.get(workspaceId), projectApi.documents(workspaceId), cachedSpecialists()]).then(([p, d, s]) => {
      setInfo(p);
      setStackText((p.stack_confirmed ? p.stack : []).join(", "));
      setSpecialist(p.default_specialist);
      setConventions(p.conventions);
      setDocs(d);
      setSpecialists(s.filter((x) => x.enabled));
    });
  }, [open, workspaceId]);

  const suggested = specialists.find((s) => s.slug === info?.suggested_specialist);
  const automatic = `${tr("Automatico")} ${
    suggested
      ? tr("(dallo stack: {0})", suggested.name)
      : info?.candidates.length
        ? tr("(stack misto: {0} — sceglie la richiesta, o chiede)", info.candidates.join(", "))
        : tr("(nessuno adatto allo stack)")
  }`;

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{tr("Progetto ·")}{" "}{workspaceName}</DialogTitle>
          <DialogDescription>{tr("Contesto che lo specialista riceve in questo workspace. Convenzioni e documenti restano in questo progetto: non passano ad altri, nemmeno con lo stesso specialista.")}</DialogDescription>
        </DialogHeader>
        {info === null ? (
          <LoaderCircle className="size-4 animate-spin text-muted-foreground" />
        ) : (
          <div className="flex flex-col gap-3 text-sm">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{tr("Stack · rilevato:")}{" "}{info.stack_detected.join(", ") || tr("niente")}{" "}{tr("· confermato (vuoto = usa quello rilevato)")}</span>
              <Input value={stackText} onChange={(e) => setStackText(e.target.value)} placeholder={info.stack_detected.join(", ")} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{tr("Specialista predefinito per le chat")}</span>
              <Select value={specialist || "auto"} onValueChange={(v) => v && setSpecialist(v === "auto" ? "" : String(v))}>
                <SelectTrigger className="w-full" aria-label={tr("Specialista predefinito per le chat")}>
                  <SelectValue>{specialist ? (specialists.find((s) => s.slug === specialist)?.name ?? specialist) : automatic}</SelectValue>
                </SelectTrigger>
                <SelectContent className="max-h-[70vh]">
                  <SelectItem value="auto">{automatic}</SelectItem>
                  {specialists.map((s) => (
                    <SelectItem key={s.slug} value={s.slug}>
                      {s.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{tr("Convenzioni del progetto (sempre nel contesto)")}</span>
              <textarea
                className="min-h-28 rounded-md border border-input bg-transparent p-2"
                value={conventions}
                onChange={(e) => setConventions(e.target.value)}
                placeholder={tr("Es.: componenti standalone, servizi in core/, test accanto al codice, niente any…")}
              />
            </label>
            <div className="flex flex-col gap-1.5">
              <span className="flex items-center gap-2 text-xs font-medium text-muted-foreground">{tr("Documenti del progetto (")}{docs.length}{tr(") · entrano per pertinenza alla richiesta")}<Button size="xs" variant="ghost" onClick={() => fileRef.current?.click()}>
                  <Upload />{" "}{tr("Aggiungi")}</Button>
              </span>
              <input
                ref={fileRef}
                type="file"
                hidden
                accept=".md,.txt,.pdf,.html,.json"
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  if (!file) return;
                  try {
                    const uploaded = await api.upload(file);
                    await projectApi.attach(workspaceId, uploaded.id);
                    setDocs(await projectApi.documents(workspaceId));
                  } catch (err) {
                    setError(err instanceof Error ? err.message : String(err));
                  }
                  e.target.value = "";
                }}
              />
              {docs.map((d) => (
                <span key={d.id} className="flex items-center gap-2 text-xs">
                  <FileText className="size-3.5 text-muted-foreground" /> {d.filename}
                  <button
                    type="button"
                    className="ml-auto text-muted-foreground hover:text-destructive"
                    onClick={async () => {
                      await projectApi.detach(workspaceId, d.id);
                      setDocs(await projectApi.documents(workspaceId));
                    }}
                  >{tr("togli")}</button>
                </span>
              ))}
            </div>
            {error ? <p className="text-xs text-destructive">{error}</p> : null}
          </div>
        )}
        <DialogFooter className="gap-2">
          <Button variant="ghost" onClick={onClose}>{tr("Chiudi")}</Button>
          <Button
            disabled={saving || info === null}
            onClick={async () => {
              setSaving(true);
              try {
                setInfo(
                  await projectApi.save(workspaceId, {
                    stack: stackText.split(",").map((s) => s.trim()).filter(Boolean),
                    default_specialist: specialist,
                    conventions,
                  }),
                );
                onClose();
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e));
              } finally {
                setSaving(false);
              }
            }}
          >
            {saving ? <LoaderCircle className="animate-spin" /> : null}{" "}{tr("Salva")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
