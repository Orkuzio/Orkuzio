"use client";

import { Copy, FileText, History, LoaderCircle, Pencil, Plus, Trash2, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/choice";
import { useConfirm } from "@/components/ui/confirm";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  api,
  type BaseProfile,
  cachedSpecialists,
  type ContextDocument,
  type Skill,
  type Specialist,
  specialistApi,
  type SpecialistIn,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr, trServer } from "@/i18n";

const BASES: Record<BaseProfile, string> = {
  general: tr("Generale · legge, non modifica"),
  coding: tr("Coding · modifiche da approvare e comandi"),
  debug: tr("Debug · legge e lancia test, non modifica"),
  research: tr("Research · ricerca web"),
  devops: tr("DevOps · comandi, build e git"),
};

const toInput = (s: Specialist): SpecialistIn => ({
  name: s.name,
  description: s.description,
  base_profile: s.base_profile,
  instructions: s.instructions,
  model: s.model,
  stacks: s.stacks,
  skills: s.skills,
  notes: s.notes,
  enabled: s.enabled,
});

/** Specialisti: configurazioni versionate sopra i profili di base, con skill e note curate. */
/** Una sola forma per tutte le etichette delle schede. */
const BADGE = "inline-flex h-5.5 shrink-0 items-center rounded-md border border-transparent px-1.5 text-xs font-normal";

export function SpecialistsSection() {
  const { confirm } = useConfirm();
  const [list, setList] = useState<Specialist[] | null>(null);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [editing, setEditing] = useState<{ spec?: Specialist; cloneOf?: Specialist; body: SpecialistIn } | null>(null);

  const reload = useCallback(async () => {
    setList(await specialistApi.list());
    void cachedSpecialists(true);
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
    void specialistApi.skills().then(setSkills);
  }, [reload]);

  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-start gap-3">
        <div>
          <p className="text-sm text-muted-foreground">{tr("Competenze verticali riutilizzabili tra progetti: istruzioni, skill e note curate sopra un profilo di base, che fissa strumenti e permessi (uno specialista non può ampliarli). Li usano gli agenti del tavolo e la chat, dove si sceglie dall'header o arriva dallo stack del progetto. Ogni modifica crea una nuova versione.")}</p>
        </div>
        <Button
          size="sm"
          className="ml-auto shrink-0"
          onClick={() =>
            setEditing({
              body: { name: "", description: "", base_profile: "coding", instructions: "", model: "auto", stacks: [], skills: [], notes: "", enabled: true },
            })
          }
        >
          <Plus />{" "}{tr("Nuovo")}</Button>
      </div>

      {list === null ? (
        <LoaderCircle className="size-4 animate-spin text-muted-foreground" />
      ) : (
        <ul className="grid gap-2 sm:grid-cols-2">
          {list.map((s) => (
            <li key={s.id} className={cn("flex flex-col gap-2 rounded-xl border border-border bg-card p-3 text-sm", !s.enabled && "opacity-55")}>
              <div className="flex items-start gap-2">
                <div className="min-w-0 flex-1">
                  <p className="flex h-6 items-center gap-1.5 font-medium whitespace-nowrap">
                    <span className="truncate">{s.name}</span>
                    {s.version > 1 ? (
                      <span className={cn(BADGE, "bg-secondary text-muted-foreground")} title={`${s.slug}@${s.version}`}>{tr("versione")}{" "}{s.version}
                      </span>
                    ) : null}
                    {s.builtin ? <span className={cn(BADGE, "border-border text-muted-foreground")}>{tr("predefinito")}</span> : null}
                  </p>
                  <p className="line-clamp-2 min-h-[2lh] text-xs text-muted-foreground">{trServer(s.description)}</p>
                </div>
                <div className="flex shrink-0">
                  <Button size="icon-sm" variant="ghost" title={tr("Modifica")} onClick={() => setEditing({ spec: s, body: toInput(s) })}>
                    <Pencil />
                  </Button>
                  <Button size="icon-sm" variant="ghost" title={tr("Clona")} onClick={() => setEditing({ cloneOf: s, body: { ...toInput(s), name: tr("{0} (copia)", s.name) } })}>
                    <Copy />
                  </Button>
                  {!s.builtin ? (
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      title={tr("Elimina")}
                      onClick={async () => {
                        const ok = await confirm({
                          title: tr("Eliminare lo specialista?"),
                          description: <>{tr("«")}{s.name}{tr("» e i suoi documenti di riferimento verranno eliminati.")}</>,
                          confirmLabel: tr("Elimina"),
                          destructive: true,
                        });
                        if (!ok) return;
                        try {
                          await specialistApi.remove(s.id);
                        } catch (e) {
                          await confirm({ title: tr("Non eliminato"), description: e instanceof Error ? e.message : String(e), confirmLabel: "Ok" });
                        }
                        await reload();
                      }}
                    >
                      <Trash2 />
                    </Button>
                  ) : null}
                </div>
              </div>
              <div className="flex flex-wrap gap-1">
                <span className={cn(BADGE, "border-border text-muted-foreground")}>{BASES[s.base_profile].split(" ·")[0]}</span>
                {s.stacks.map((x) => (
                  <span key={x} className={cn(BADGE, "bg-primary/10 text-primary")}>
                    {x}
                  </span>
                ))}
                {s.skills.map((x) => (
                  <span key={x} className={cn(BADGE, "bg-secondary text-muted-foreground")}>
                    {skills.find((k) => k.id === x)?.name ?? x}
                  </span>
                ))}
              </div>
              <p className="mt-auto pt-1 text-xs text-muted-foreground">
                {s.agents}{" "}{tr("agenti del tavolo ·")}{" "}{s.conversations} chat{s.notes ? (" " + tr("· con note curate")) : ""}
              </p>
            </li>
          ))}
        </ul>
      )}

      {editing ? (
        <SpecialistDialog
          key={editing.spec?.id ?? editing.cloneOf?.id ?? "new"}
          spec={editing.spec}
          cloneOf={editing.cloneOf}
          initial={editing.body}
          skills={skills}
          onClose={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null);
            await reload();
          }}
        />
      ) : null}
    </section>
  );
}

function SpecialistDialog({
  spec,
  cloneOf,
  initial,
  skills,
  onClose,
  onSaved,
}: {
  spec?: Specialist;
  cloneOf?: Specialist;
  initial: SpecialistIn;
  skills: Skill[];
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [body, setBody] = useState<SpecialistIn>(initial);
  const [stacksText, setStacksText] = useState(initial.stacks.join(", "));
  const [docs, setDocs] = useState<ContextDocument[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [current, setCurrent] = useState<Specialist | undefined>(spec);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const set = (patch: Partial<SpecialistIn>) => setBody((b) => ({ ...b, ...patch }));

  useEffect(() => {
    if (spec) void specialistApi.documents(spec.id).then(setDocs);
  }, [spec]);

  async function save() {
    setSaving(true);
    setError(null);
    const payload = { ...body, stacks: stacksText.split(",").map((x) => x.trim()).filter(Boolean) };
    try {
      if (spec) await specialistApi.update(spec.id, payload);
      else await specialistApi.create(payload, cloneOf?.id);
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setSaving(false);
    }
  }

  const field = "rounded-md border border-input bg-transparent p-2 text-sm";
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{spec ? tr("{0} · versione {1}", spec.name, current?.version ?? spec.version) : cloneOf ? tr("Copia di {0}", cloneOf.name) : tr("Nuovo specialista")}</DialogTitle>
          <DialogDescription>{tr("Le istruzioni e le skill si aggiungono a quelle del profilo di base. Salvare crea una nuova versione.")}</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2">
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Nome")}</span>
            <Input value={body.name} onChange={(e) => set({ name: e.target.value })} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Profilo di base (strumenti e permessi)")}</span>
            <Choice
              label={tr("Profilo di base (strumenti e permessi)")}
              className="w-full"
              value={body.base_profile}
              options={(Object.keys(BASES) as BaseProfile[]).map((b) => ({ value: b, label: BASES[b] }))}
              onChange={(base_profile) => set({ base_profile })}
            />
          </label>
          <label className="flex flex-col gap-1 sm:col-span-2">
            <span className="text-xs font-medium text-muted-foreground">{tr("Descrizione")}</span>
            <Input value={body.description} onChange={(e) => set({ description: e.target.value })} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Stack (separati da virgola)")}</span>
            <Input value={stacksText} onChange={(e) => setStacksText(e.target.value)} placeholder="Angular, WordPress…" />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Modello per il tavolo")}</span>
            <Input value={body.model} onChange={(e) => set({ model: e.target.value })} className="font-mono text-xs" />
          </label>
          <label className="flex flex-col gap-1 sm:col-span-2">
            <span className="text-xs font-medium text-muted-foreground">{tr("Istruzioni")}</span>
            <textarea className={cn(field, "min-h-28")} value={body.instructions} onChange={(e) => set({ instructions: e.target.value })} />
          </label>
          <fieldset className="flex flex-col gap-1.5 sm:col-span-2">
            <legend className="mb-1 text-xs font-medium text-muted-foreground">{tr("Skill (file in skills/, versionati in git)")}</legend>
            <div className="grid gap-1.5 sm:grid-cols-3">
              {skills.map((k) => (
                <label key={k.id} className="flex items-start gap-2 rounded-md border border-border p-2" title={k.description}>
                  <input
                    type="checkbox"
                    className="mt-0.5 accent-[var(--primary)]"
                    checked={body.skills.includes(k.id)}
                    onChange={(e) => set({ skills: e.target.checked ? [...body.skills, k.id] : body.skills.filter((x) => x !== k.id) })}
                  />
                  <span>
                    <span className="block text-xs font-medium">{k.name}</span>
                    <span className="font-mono text-[11.5px] text-muted-foreground">
                      {k.id}@{k.version}
                      {k.commit ? ` · ${k.commit}` : ""}
                    </span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <label className="flex flex-col gap-1 sm:col-span-2">
            <span className="text-xs font-medium text-muted-foreground">{tr("Note dello specialista (memoria curata: conoscenze generali, niente dati di progetto o segreti)")}</span>
            <textarea className={cn(field, "min-h-20")} value={body.notes} onChange={(e) => set({ notes: e.target.value })} />
          </label>
          {spec ? (
            <div className="flex flex-col gap-1.5 sm:col-span-2">
              <span className="flex items-center gap-2 text-xs font-medium text-muted-foreground">{tr("Documenti di riferimento (")}{docs.length}{tr(") · entrano nel contesto per pertinenza")}<Button size="xs" variant="ghost" onClick={() => fileRef.current?.click()}>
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
                    await specialistApi.attach(spec.id, uploaded.id);
                    setDocs(await specialistApi.documents(spec.id));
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
                      await specialistApi.detach(spec.id, d.id);
                      setDocs(await specialistApi.documents(spec.id));
                    }}
                  >{tr("togli")}</button>
                </span>
              ))}
            </div>
          ) : null}
          {current && current.history.some((h) => h.version) ? (
            <div className="flex flex-col gap-1 sm:col-span-2">
              <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                <History className="size-3.5" />{" "}{tr("Versioni precedenti")}</span>
              {current.history
                .filter((h) => h.version)
                .slice(0, 8)
                .map((h) => (
                  <span key={h.version} className="flex items-center gap-2 text-xs">
                    <span className="font-mono">v{h.version}</span>
                    <span className="min-w-0 flex-1 truncate text-muted-foreground">{h.instructions?.slice(0, 90) || h.description}</span>
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={async () => {
                        const restored = await specialistApi.restore(current.id, h.version!);
                        setCurrent(restored);
                        setBody(toInput(restored));
                        setStacksText(restored.stacks.join(", "));
                      }}
                    >{tr("Ripristina")}</Button>
                  </span>
                ))}
            </div>
          ) : null}
          <label className="flex items-center gap-2 sm:col-span-2">
            <input type="checkbox" className="accent-[var(--primary)]" checked={body.enabled} onChange={(e) => set({ enabled: e.target.checked })} />{tr("Attivo")}</label>
        </div>
        {error ? <p className="text-xs text-destructive">{error}</p> : null}
        <DialogFooter className="gap-2">
          <Button variant="ghost" onClick={onClose}>{tr("Annulla")}</Button>
          <Button onClick={() => void save()} disabled={saving || !body.name.trim()}>
            {saving ? <LoaderCircle className="animate-spin" /> : null} {spec ? tr("Salva nuova versione") : tr("Crea")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
