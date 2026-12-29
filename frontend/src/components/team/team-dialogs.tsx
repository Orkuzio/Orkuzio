"use client";

import { Armchair, LoaderCircle, Sparkles, Trash2, UserMinus, UserPlus } from "lucide-react";
import { useEffect, useState } from "react";

import { ModelPicker } from "@/components/chat/model-picker";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { type AgentSuggestion, cachedSpecialists, type ModelInfo, PROFILE_LABELS, type Specialist, type SectionColor, type TeamAgent, type TeamSection, type Workspace } from "@/lib/api";
import { cn } from "@/lib/utils";

import { COLORS } from "./work-table";
import { useConfirm } from "@/components/ui/confirm";
import { tr, trServer } from "@/i18n";

type ModelProps = {
  models: ModelInfo[];
  providerNames: Record<string, string>;
  workspace: Workspace | null;
  preferred: string[];
};

function unavailable(model: ModelInfo, workspace: Workspace | null): string | null {
  if (!workspace) return null;
  if (model.remote && workspace.privacy_policy === "local_only") return tr("workspace solo locale");
  if (!model.capabilities.some((c) => c === "tools" || c === "agent")) return tr("senza strumenti");
  return null;
}

function Field({ label, htmlFor, children }: { label: string; htmlFor?: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={htmlFor}>{label}</Label>
      {children}
    </div>
  );
}

// Se gli specialisti non sono ancora caricati: i profili storici.
/** Chi rivede, quando non è un modello preciso. */
const REVIEWERS: Record<string, string> = {
  "auto-diverso": "Diverso dall'autore, se privacy, capacità e budget lo permettono",
  agent: "Quello dell'agente che rivede",
};

/** Gradino della scala Auto, senza provider: "qwen3:8b · ragiona". */
const rungName = (rung: string) => rung.replace(/^@[^/]+\//, "").replace("+think", " · ragiona");

const FALLBACK = (Object.keys(PROFILE_LABELS) as string[]).map((slug) => ({
  slug,
  name: PROFILE_LABELS[slug as keyof typeof PROFILE_LABELS],
  stacks: [] as string[],
  enabled: true,
  description: "",
}));

export type AgentDraft = Omit<TeamAgent, "id" | "position"> & { id?: string };

export function AgentDialog({
  initial,
  sections,
  onClose,
  onSave,
  onDelete,
  onSeat,
  suggestions = [],
  onGenerate,
  ...modelProps
}: ModelProps & {
  initial: AgentDraft;
  sections: TeamSection[];
  onClose: () => void;
  onSave: (agent: AgentDraft) => Promise<void>;
  onDelete?: () => Promise<void>;
  /** Toglie dal tavolo (false) o rimette (true): l'agente resta. */
  onSeat?: (seated: boolean) => Promise<void>;
  /** Agenti di sistema che il tavolo non ha (solo per un agente nuovo). */
  suggestions?: AgentSuggestion[];
  /** Agente nuovo da una descrizione (modello locale). */
  onGenerate?: (description: string) => Promise<AgentSuggestion>;
}) {
  const { confirm } = useConfirm();
  const [draft, setDraft] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [description, setDescription] = useState("");
  const [generating, setGenerating] = useState(false);
  const apply = (s: AgentSuggestion) =>
    setDraft((d) => ({ ...d, name: s.name, persona: s.persona, profile: s.profile, can_edit: s.can_edit }));
  async function generate() {
    if (!onGenerate) return;
    setGenerating(true);
    setError(null);
    try {
      apply(await onGenerate(description.trim()));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setGenerating(false);
    }
  }
  const [specialists, setSpecialists] = useState<Specialist[]>([]);
  useEffect(() => {
    void cachedSpecialists().then(setSpecialists);
  }, []);
  const update = (patch: Partial<AgentDraft>) => setDraft((d) => ({ ...d, ...patch }));
  const section = sections.find((s) => s.id === draft.section_id);
  const choices = specialists.length ? specialists : FALLBACK;

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{initial.id ? tr("Modifica {0}", initial.name) : tr("Nuovo agente")}</DialogTitle>
          <DialogDescription>{tr("Si siede nella sezione scelta: il coordinatore gli assegna i compiti adatti al suo ruolo.")}</DialogDescription>
        </DialogHeader>
        {!initial.id && (suggestions.length || onGenerate) ? (
          <div className="flex flex-col gap-2 rounded-lg border border-border/60 bg-muted/30 p-3">
            {suggestions.length ? (
              <div className="flex flex-col gap-1.5">
                <span className="text-xs font-medium text-muted-foreground">{tr("Agenti di sistema che il tavolo non ha")}</span>
                <div className="flex flex-wrap gap-1.5">
                  {suggestions.map((s) => (
                    <Button
                      key={s.name}
                      size="sm"
                      variant={draft.name === s.name ? "secondary" : "outline"}
                      onClick={() => apply(s)}
                      title={s.persona}
                    >
                      <UserPlus /> {s.name}
                      {s.section ? <span className="text-muted-foreground">· {s.section}</span> : null}
                    </Button>
                  ))}
                </div>
              </div>
            ) : null}
            {onGenerate ? (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="a-describe" className="text-xs text-muted-foreground">{tr("Oppure descrivi l'agente: nome, personalità, competenze e specialista li propone un modello locale")}</Label>
                <div className="flex gap-2">
                  <Input
                    id="a-describe"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && description.trim().length >= 3) void generate();
                    }}
                    placeholder={tr("es. esperto di sicurezza WordPress: nonce, escape, permessi")}
                  />
                  <Button size="sm" variant="secondary" disabled={generating || description.trim().length < 3} onClick={() => void generate()}>
                    {generating ? <LoaderCircle className="animate-spin" /> : <Sparkles />}{" "}{tr("Genera")}</Button>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
        <div className="grid grid-cols-2 gap-3">
          <Field label={tr("Nome")} htmlFor="a-name">
            <Input id="a-name" value={draft.name} onChange={(e) => update({ name: e.target.value })} placeholder={tr("es. Ada")} autoFocus />
          </Field>
          <Field label={tr("Sezione")} htmlFor="a-section">
            <Select value={draft.section_id} onValueChange={(v) => v && update({ section_id: String(v) })}>
              <SelectTrigger id="a-section" className="w-full">
                <SelectValue>{section ? trServer(section.name) : ""}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {sections.map((s) => (
                  <SelectItem key={s.id} value={s.id}>
                    {trServer(s.name)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </div>
        <Field label={tr("Specialista")} htmlFor="a-profile">
          <Select value={draft.profile ?? "general"} onValueChange={(v) => v && update({ profile: String(v) })}>
            <SelectTrigger id="a-profile" className="w-full">
              <SelectValue>{choices.find((s) => s.slug === (draft.profile ?? "general"))?.name ?? draft.profile}</SelectValue>
            </SelectTrigger>
            <SelectContent className="max-h-[70vh]">
              {choices.map((s) => (
                <SelectItem key={s.slug} value={s.slug} disabled={!s.enabled}>
                  {s.name}
                  {s.stacks.length ? <span className="text-muted-foreground">{s.stacks.join(", ")}</span> : null}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <p className="text-xs text-muted-foreground">
            {specialists.find((s) => s.slug === (draft.profile ?? "general"))?.description ?? ""}{" "}{tr("Si configurano in Impostazioni → Specialisti. I comandi partono solo se ammessi e approvati.")}</p>
        </Field>
        <Field label={tr("Modello")}>
          <ModelPicker
          wrap
            value={draft.model}
            models={modelProps.models}
            providerNames={modelProps.providerNames}
            preferred={modelProps.preferred}
            cloudDisabledReason={modelProps.workspace?.privacy_policy === "local_only" ? tr("workspace solo locale") : null}
            unavailableReason={(m) => unavailable(m, modelProps.workspace)}
            onChange={(model) => update({ model })}
          />
        </Field>
        {draft.model === "auto" && modelProps.preferred?.length ? (
          <Field label={tr("Auto: parti da")} htmlFor="a-auto-start">
            <Select value={draft.auto_start || "auto"} onValueChange={(v) => v && update({ auto_start: v === "auto" ? "" : String(v) })}>
              <SelectTrigger id="a-auto-start" className="w-full">
                <SelectValue>{draft.auto_start ? rungName(draft.auto_start) : tr("Stima automatica (dalla difficoltà della richiesta)")}</SelectValue>
              </SelectTrigger>
              <SelectContent className="max-h-[70vh]">
                <SelectItem value="auto">{tr("Stima automatica (dalla difficoltà della richiesta)")}</SelectItem>
                {modelProps.preferred.map((rung) => (
                  <SelectItem key={rung} value={rung}>
                    {rungName(rung)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p className="mt-1 text-xs text-muted-foreground">{tr("Da quale gradino della scala Auto parte questo agente; se serve, sale ancora.")}</p>
          </Field>
        ) : null}
        <Field label={tr("Personalità e competenze")} htmlFor="a-persona">
          <Textarea
            id="a-persona"
            value={draft.persona}
            onChange={(e) => update({ persona: e.target.value })}
            placeholder={tr("es. Esperta di {0}, preferisce soluzioni semplici e spiega le scelte.", section?.name.toLowerCase() ?? "…")}
            className="min-h-20"
          />
        </Field>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1 accent-[var(--primary)]" checked={draft.can_edit} onChange={(e) => update({ can_edit: e.target.checked })} />
          <span>{tr("Può proporre modifiche ai file")}{" "}
            <span className="text-muted-foreground">{tr("— nei workspace: diff da approvare con «Applica». Senza, legge e cerca soltanto.")}</span>
          </span>
        </label>
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        <DialogFooter className="sm:justify-between">
          {initial.id ? (
            <div className="flex flex-wrap gap-1">
              {onSeat ? (
                initial.seated === false ? (
                  <Button variant="secondary" onClick={() => void onSeat(true)}>
                    <Armchair />{" "}{tr("Rimetti al tavolo")}</Button>
                ) : (
                  <Button variant="ghost" onClick={() => void onSeat(false)} title={tr("Non partecipa ai lavori; lo rimetti quando vuoi")}>
                    <UserMinus />{" "}{tr("Togli dal tavolo")}</Button>
                )
              ) : null}
              {onDelete ? (
                <Button
                  variant="ghost"
                  className="text-destructive"
                  onClick={async () => {
                    const ok = await confirm({
                      title: tr("Eliminare {0}?", initial.name),
                      description:
                        tr("L'agente, con nome, personalità e impostazioni, sparisce e non si può annullare (lo storico dei lavori resta). Per tenerlo da parte usa «Togli dal tavolo»."),
                      confirmLabel: tr("Elimina"),
                      destructive: true,
                    });
                    if (ok) await onDelete();
                  }}
                >
                  <Trash2 />{" "}{tr("Elimina")}</Button>
              ) : null}
            </div>
          ) : (
            <span />
          )}
          <Button
            disabled={!draft.name.trim()}
            onClick={async () => {
              try {
                await onSave(draft);
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e));
              }
            }}
          >{tr("Salva")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export type SectionDraft = { id?: string; name: string; description: string; color: SectionColor };

export function SectionDialog({
  initial,
  agentCount,
  onClose,
  onSave,
  onDelete,
}: {
  initial: SectionDraft;
  agentCount: number;
  onClose: () => void;
  onSave: (section: SectionDraft) => Promise<void>;
  onDelete?: () => Promise<void>;
}) {
  const { confirm } = useConfirm();
  const [draft, setDraft] = useState(initial);
  const update = (patch: Partial<SectionDraft>) => setDraft((d) => ({ ...d, ...patch }));
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{initial.id ? tr("Sezione {0}", initial.name) : tr("Nuova sezione")}</DialogTitle>
          <DialogDescription>{tr("Il ruolo della sezione entra nelle istruzioni dei suoi agenti e del coordinatore.")}</DialogDescription>
        </DialogHeader>
        <Field label={tr("Nome")} htmlFor="s-name">
          <Input id="s-name" value={draft.name} onChange={(e) => update({ name: e.target.value })} placeholder={tr("es. Test")} autoFocus />
        </Field>
        <Field label={tr("Di cosa si occupa")} htmlFor="s-desc">
          <Textarea id="s-desc" value={draft.description} onChange={(e) => update({ description: e.target.value })} placeholder={tr("es. Scrive e controlla i test automatici.")} />
        </Field>
        <Field label={tr("Colore")}>
          <div className="flex gap-2">
            {(Object.keys(COLORS) as SectionColor[]).map((color) => (
              <button
                key={color}
                onClick={() => update({ color })}
                aria-label={color}
                className={cn("size-7 rounded-full", COLORS[color].seat, draft.color === color && "ring-2 ring-foreground ring-offset-2 ring-offset-background")}
              />
            ))}
          </div>
        </Field>
        <DialogFooter className="sm:justify-between">
          {onDelete ? (
            <Button
              variant="ghost"
              className="text-destructive"
              onClick={async () => {
                const extra = agentCount
                  ? (" " + tr("e i suoi {0} agenti verranno eliminati, senza poterli recuperare. Per tenere un agente, spostalo prima in un'altra sezione.", agentCount))
                  : (" " + tr("verrà eliminata."));
                const ok = await confirm({
                  title: tr("Eliminare la sezione?"),
                  description: `«${initial.name}»${extra}`,
                  confirmLabel: tr("Elimina"),
                  destructive: true,
                });
                if (ok) await onDelete();
              }}
            >
              <Trash2 />{" "}{tr("Elimina")}</Button>
          ) : (
            <span />
          )}
          <Button disabled={!draft.name.trim()} onClick={() => void onSave(draft)}>{tr("Salva")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function CoordinatorDialog({
  model,
  onClose,
  onSave,
  reviewModel = "auto-diverso",
  ...modelProps
}: ModelProps & {
  model: string;
  reviewModel?: string;
  onClose: () => void;
  onSave: (model: string, reviewModel: string) => Promise<void>;
}) {
  const [value, setValue] = useState(model);
  const [review, setReview] = useState(reviewModel);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{tr("Coordinatore")}</DialogTitle>
          <DialogDescription>{tr("Divide ogni richiesta tra gli agenti e scrive la sintesi finale. Non usa strumenti: basta un modello di ragionamento veloce.")}</DialogDescription>
        </DialogHeader>
        <ModelPicker
          wrap
          value={value}
          models={modelProps.models}
          providerNames={modelProps.providerNames}
          preferred={modelProps.preferred}
          cloudDisabledReason={null}
          unavailableReason={() => null}
          onChange={setValue}
        />
        <label className="mt-2 flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-muted-foreground">{tr("Modello della revisione")}</span>
          <Select value={review} onValueChange={(v) => v && setReview(String(v))}>
            <SelectTrigger className="w-full" aria-label={tr("Modello della revisione")}>
              <SelectValue>{REVIEWERS[review] ? tr(REVIEWERS[review]) : review}</SelectValue>
            </SelectTrigger>
            <SelectContent className="max-h-[70vh]">
              {Object.entries(REVIEWERS).map(([key, text]) => (
                <SelectItem key={key} value={key}>
                  {tr(text)}
                </SelectItem>
              ))}
              {modelProps.models.map((m) => (
                <SelectItem key={m.name} value={m.name}>
                  {m.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <span className="text-xs text-muted-foreground">{tr("Il revisore non legge il racconto dell'autore: obiettivo, criteri, consegna, diff e comandi eseguiti. L'esito lo decidono le prove.")}</span>
        </label>
        <DialogFooter>
          <Button onClick={() => void onSave(value, review)}>{tr("Salva")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
