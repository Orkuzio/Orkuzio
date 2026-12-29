"use client";

import {
  Cloud,
  HardDrive,
  KeyRound,
  LoaderCircle,
  Pencil,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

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
import {
  AGENT_KINDS,
  api,
  type DiscoveredModel,
  type Provider,
  type ProviderKind,
  type ProviderModel,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { useConfirm } from "@/components/ui/confirm";
import { tr } from "@/i18n";

type Preset = {
  label: string;
  name: string;
  kind: ProviderKind;
  base_url: string;
  remote: boolean;
  hint: string;
};

export const PRESETS: Preset[] = [
  { label: "Ollama", name: "Ollama", kind: "ollama", base_url: "http://127.0.0.1:11434", remote: false,
    hint: tr("Server Ollama (API nativa: ragionamento, contesto e immagini). I modelli :cloud sono marcati come remoti.") },
  { label: "Ollama Cloud", name: "Ollama Cloud", kind: "ollama", base_url: "https://ollama.com", remote: true,
    hint: tr("Modelli cloud di Ollama (kimi, glm, deepseek, gpt-oss…): chiave da ollama.com/settings/keys.") },
  { label: "Claude Code", name: "Claude Code", kind: "claude_code", base_url: "claude", remote: true,
    hint: tr("Usa il tuo Claude Code e il tuo abbonamento. Nei workspace legge e cerca nei file, senza modificarli. Se 'claude' non è nel PATH usa quello dell'app desktop.") },
  { label: "Copilot CLI", name: "Copilot", kind: "copilot", base_url: "copilot", remote: true,
    hint: tr("Usa GitHub Copilot CLI con il tuo abbonamento: installala (npm i -g @github/copilot) e accedi con 'copilot' in un terminale. Nei workspace può leggere ma non scrivere né eseguire comandi.") },
  { label: "ComfyUI", name: "ComfyUI", kind: "comfyui", base_url: "http://127.0.0.1:8188", remote: false,
    hint: tr("Genera immagini in locale con i modelli installati in ComfyUI (SDXL, Flux, Z-Image).") },
  { label: "OpenAI", name: "OpenAI", kind: "openai", base_url: "https://api.openai.com/v1", remote: true,
    hint: tr("Chiave da platform.openai.com (non inclusa nell'abbonamento ChatGPT).") },
  { label: "Google Gemini", name: "Gemini", kind: "openai", base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
    remote: true, hint: tr("Chiave da aistudio.google.com: endpoint OpenAI-compatibile ufficiale.") },
  { label: "OpenRouter", name: "OpenRouter", kind: "openai", base_url: "https://openrouter.ai/api/v1", remote: true,
    hint: tr("Una chiave per Claude, GPT, Gemini, DeepSeek… Le capability dei modelli vengono rilevate.") },
  { label: "Groq", name: "Groq", kind: "openai", base_url: "https://api.groq.com/openai/v1", remote: true,
    hint: tr("Chiave da console.groq.com. Modelli veloci (gpt-oss, qwen, llama): l'elenco non dice chi usa gli strumenti, spunta tu «strumenti».") },
  { label: "Cerebras", name: "Cerebras", kind: "openai", base_url: "https://api.cerebras.ai/v1", remote: true,
    hint: tr("Chiave da cloud.cerebras.ai. Elenco da /v1/models; le capability le imposti tu.") },
  { label: "Mistral", name: "Mistral", kind: "openai", base_url: "https://api.mistral.ai/v1", remote: true,
    hint: tr("Chiave da console.mistral.ai. Elenco da /v1/models; le capability le imposti tu.") },
  { label: "Anthropic", name: "Anthropic", kind: "openai", base_url: "https://api.anthropic.com/v1", remote: true,
    hint: tr("Chiave da console.anthropic.com, con il livello di compatibilità OpenAI di Anthropic (non provato qui). Se l'elenco dei modelli non si legge, aggiungili a mano. Con l'abbonamento usa invece Claude Code.") },
  { label: "LM Studio", name: "LM Studio", kind: "openai", base_url: "http://127.0.0.1:1234/v1", remote: false,
    hint: tr("Server locale: i dati non escono dalla macchina.") },
  { label: "vLLM", name: "vLLM", kind: "openai", base_url: "http://127.0.0.1:8000/v1", remote: false,
    hint: tr("Server vLLM compatibile OpenAI: elenco da /v1/models.") },
  { label: tr("Personalizzato"), name: "", kind: "openai", base_url: "http://127.0.0.1:8000/v1", remote: true,
    hint: tr("Qualsiasi endpoint /v1/chat/completions, ad esempio un proxy per Antigravity (non ufficiale).") },
]; // prettier-ignore

const KIND_LABELS: Record<ProviderKind, string> = {
  ollama: "Ollama",
  openai: tr("OpenAI-compatibile"),
  comfyui: tr("Immagini (ComfyUI)"),
  claude_code: tr("Agente CLI"),
  copilot: tr("Agente CLI"),
};

const KEY_LABELS: Record<ProviderKind, string> = {
  ollama: tr("Chiave API"),
  openai: tr("Chiave API"),
  comfyui: tr("Chiave API"),
  claude_code: tr("Chiave o token Claude"),
  copilot: tr("Token GitHub"),
};

const KEY_PLACEHOLDERS: Record<ProviderKind, string> = {
  ollama: tr("solo per Ollama Cloud"),
  openai: tr("facoltativa per i server locali"),
  comfyui: tr("non serve per un ComfyUI locale"),
  claude_code: tr("sk-ant-api… oppure sk-ant-oat…"),
  copilot: "github_pat_…",
};

const KEY_HINTS: Partial<Record<ProviderKind, string>> = {
  claude_code:
    tr("Chiave API Anthropic (sk-ant-api…, a consumo) oppure token del tuo abbonamento creato con «claude setup-token» (sk-ant-oat…). Vuoto: usa l'accesso già fatto nel terminale."),
  copilot:
    tr("Token GitHub fine-grained (github_pat_…) con il permesso «Copilot Requests»: i token classici ghp_… non funzionano. Vuoto: usa l'accesso fatto con «copilot» nel terminale."),
};

/** Modelli disponibili mostrati per volta: niente seconda barra di scorrimento nella modale. */
const PAGE = 40;

const CAPABILITIES: [string, string][] = [
  ["image_generation", tr("genera immagini")],
  ["tools", tr("strumenti")],
  ["vision", tr("vede immagini")],
  ["thinking", tr("ragionamento")],
];

type FormState = {
  id?: string;
  name: string;
  kind: ProviderKind;
  base_url: string;
  api_key: string;
  hasKey: boolean;
  /** Togliere la chiave salvata (es. Claude Code: si usa l'accesso fatto nel terminale). */
  clearKey?: boolean;
  remote: boolean;
  enabled: boolean;
  models: ProviderModel[];
  hint?: string;
  /** Elenco dei modelli se non è quello predefinito ("" = predefinito). */
  models_url: string;
};

export function emptyForm(preset: Preset): FormState {
  return { ...preset, api_key: "", hasKey: false, enabled: true, models: [], models_url: "" };
}

/** Dove l'app legge l'elenco dei modelli, per mostrarlo nel dialogo. */
function modelsEndpoint(form: FormState): string {
  if (form.kind === "ollama") return `${form.base_url.replace(/\/+$/, "")}/api/tags`;
  const base = form.base_url.replace(/\/models\/?$/, "").replace(/\/+$/, "");
  const custom = form.models_url.trim();
  if (!custom) return `${base}/models`;
  if (custom.includes("://")) return custom;
  if (custom.startsWith("/")) {
    try {
      return `${new URL(base).origin}${custom}`;
    } catch {
      return custom;
    }
  }
  return `${base}/${custom}`;
}

export function ProvidersSection({
  providers,
  onChanged,
}: {
  providers: Provider[];
  onChanged: () => Promise<void>;
}) {
  const { confirm } = useConfirm();
  const [form, setForm] = useState<FormState | null>(null);

  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-end justify-between gap-4">
        <div>
          <p className="text-sm text-muted-foreground">{tr("Server Ollama (locali o in rete) e servizi compatibili con l'API OpenAI: cloud, server locali o proxy. Per ognuno scegli quali modelli usare.")}</p>
        </div>
        <Button
          onClick={() =>
            setForm(
              emptyForm(
                PRESETS[providers.some((p) => p.kind === "ollama") ? 1 : 0],
              ),
            )
          }
        >
          <Plus />{" "}{tr("Aggiungi")}</Button>
      </div>

      {providers.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-muted-foreground">{tr("Nessun provider configurato: aggiungine uno, ad esempio Ollama, per avere dei modelli.")}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {providers.map((p) => (
            <li
              key={p.id}
              className={cn(
                "flex items-center gap-3 rounded-lg border border-border bg-card px-4 py-3",
                !p.enabled && "opacity-60",
              )}
            >
              {p.remote ? (
                <Cloud className="size-4 text-amber-400" />
              ) : (
                <HardDrive className="size-4 text-emerald-400" />
              )}
              <div className="min-w-0 flex-1">
                <p className="flex min-w-0 items-center gap-2 text-sm font-medium">
                  <span className="truncate" title={p.name}>
                    {p.name}
                  </span>
                  <span className="truncate font-mono text-xs text-muted-foreground">
                    @{p.slug}
                  </span>
                  <span className="shrink-0 rounded border border-border px-1.5 text-[0.74rem] text-muted-foreground">
                    {KIND_LABELS[p.kind]}
                  </span>
                  {!p.enabled ? (
                    <span className="text-xs text-muted-foreground">{tr("disattivato")}</span>
                  ) : null}
                </p>
                <p className="truncate font-mono text-xs text-muted-foreground">
                  {p.base_url} · {p.models.length}{" "}{tr("modelli")}{p.from_server ? (" " + tr("· dal server")) : p.has_key ? (" " + tr("· chiave impostata")) : (" " + tr("· nessuna chiave"))}
                </p>
              </div>
              {p.from_server ? (
                <Link href="/settings/nodo" className="shrink-0 text-xs text-primary hover:underline">{tr("Gestisci in «Server e host»")}</Link>
              ) : (
                <>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    title={tr("Modifica")}
                    onClick={() =>
                      setForm({
                        id: p.id,
                        name: p.name,
                        kind: p.kind,
                        base_url: p.base_url,
                        api_key: "",
                        hasKey: p.has_key,
                        remote: p.remote,
                        enabled: p.enabled,
                        models: p.models,
                        models_url: p.models_url ?? "",
                      })
                    }
                  >
                    <Pencil />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    title={tr("Elimina")}
                    onClick={async () => {
                      const ok = await confirm({
                        title: tr("Eliminare il provider?"),
                        description: <>{tr("«")}{p.name}{tr("», la sua chiave e i suoi modelli spariranno dall'elenco.")}</>,
                        confirmLabel: tr("Elimina"),
                        destructive: true,
                      });
                      if (!ok) return;
                      await api.removeProvider(p.id);
                      await onChanged();
                    }}
                  >
                    <Trash2 />
                  </Button>
                </>
              )}
            </li>
          ))}
        </ul>
      )}

      {form ? (
        <ProviderDialog
          initial={form}
          onClose={() => setForm(null)}
          onSaved={async () => {
            setForm(null);
            await onChanged();
          }}
        />
      ) : null}
    </section>
  );
}

export function ProviderDialog({
  initial,
  onClose,
  onSaved,
}: {
  initial: FormState;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [form, setForm] = useState<FormState>(initial);
  const [discovered, setDiscovered] = useState<DiscoveredModel[] | null>(null);
  const [filter, setFilter] = useState("");
  const [shown, setShown] = useState(PAGE);
  const [busy, setBusy] = useState<"discover" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const editing = Boolean(form.id);
  const isAgent = AGENT_KINDS.includes(form.kind);

  const update = (patch: Partial<FormState>) =>
    setForm((f) => ({ ...f, ...patch }));
  const selected = new Set(form.models.map((m) => m.id));

  function toggleModel(model: ProviderModel) {
    update({
      models: selected.has(model.id)
        ? form.models.filter((m) => m.id !== model.id)
        : [
            ...form.models,
            {
              id: model.id,
              capabilities: model.capabilities,
              context_length: model.context_length,
              remote: model.remote ?? false,
              price_in: model.price_in ?? null,
              price_out: model.price_out ?? null,
            },
          ],
    });
  }

  function setPrice(id: string, key: "price_in" | "price_out", raw: string) {
    const value = raw.trim() === "" ? null : Math.max(0, Number(raw.replace(",", ".")) || 0);
    update({ models: form.models.map((m) => (m.id === id ? { ...m, [key]: value } : m)) });
  }

  function toggleCapability(id: string, capability: string) {
    update({
      models: form.models.map((m) =>
        m.id !== id
          ? m
          : {
              ...m,
              capabilities: m.capabilities.includes(capability)
                ? m.capabilities.filter((c) => c !== capability)
                : [...m.capabilities, capability],
            },
      ),
    });
  }

  const latest = useRef(0);
  const [manual, setManual] = useState("");

  async function discover() {
    const request = ++latest.current;
    setBusy("discover");
    setError(null);
    try {
      const found = await api.discover({
        provider_id: form.id,
        kind: form.kind,
        base_url: form.base_url,
        api_key: form.api_key || undefined,
        models_url: form.kind === "openai" ? form.models_url.trim() : undefined,
      });
      if (request === latest.current) setDiscovered(found);
    } catch (e) {
      if (request === latest.current) {
        setDiscovered(null);
        setError(e instanceof Error ? e.message : String(e));
      }
    } finally {
      if (request === latest.current) setBusy(null);
    }
  }

  // L'elenco dei modelli possibili si carica da solo: all'apertura e quando cambiano
  // tipo, indirizzo/comando o chiave (con una breve attesa mentre si scrive).
  useEffect(() => {
    if (!form.base_url.trim()) return;
    const timer = setTimeout(() => void discover(), 600);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [form.kind, form.base_url, form.api_key, form.models_url]);

  async function save() {
    setBusy("save");
    setError(null);
    const body = {
      name: form.name.trim(),
      kind: form.kind,
      base_url: form.base_url.trim(),
      remote: form.remote,
      enabled: form.enabled,
      models: form.models,
      ...(form.kind === "openai" ? { models_url: form.models_url.trim() } : {}),
      ...(form.api_key ? { api_key: form.api_key } : form.clearKey ? { api_key: "" } : {}),
    };
    try {
      if (form.id) await api.updateProvider(form.id, body);
      else await api.createProvider(body);
      await onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  const visible = (discovered ?? []).filter((m) =>
    m.id.toLowerCase().includes(filter.toLowerCase()),
  );

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[90vh] flex-col overflow-hidden sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>
            {editing ? tr("Modifica {0}", initial.name) : tr("Aggiungi provider")}
          </DialogTitle>
          <DialogDescription>
            {form.kind === "ollama" ? (
              <>{tr("Un server Ollama, locale o in rete, oppure Ollama Cloud (API nativa).")}</>
            ) : isAgent ? (
              <>{tr("Un agente a riga di comando che usa il tuo account: risponde lui, con i suoi strumenti in sola lettura.")}</>
            ) : (
              <>{tr("Qualsiasi servizio che espone")}{" "}
                <span className="font-mono">/v1/chat/completions</span>.
              </>
            )}
          </DialogDescription>
        </DialogHeader>

        {/* Un'unica area che scorre: intestazione e pulsanti restano sempre visibili. */}
        <div className="thin-scroll -mx-4 flex min-h-0 flex-1 flex-col gap-4 overflow-x-hidden overflow-y-auto px-4 pb-1">
          {!editing ? (
            <div className="flex flex-wrap gap-1.5">
              {PRESETS.map((preset) => (
                <Button
                  key={preset.label}
                  size="sm"
                  variant={
                    form.base_url === preset.base_url &&
                    form.name === preset.name
                      ? "secondary"
                      : "ghost"
                  }
                  onClick={() => {
                    setDiscovered(null);
                    setForm(emptyForm(preset));
                  }}
                >
                  {preset.label}
                </Button>
              ))}
            </div>
          ) : null}
          {form.hint ? (
            <p className="text-sm [overflow-wrap:anywhere] text-muted-foreground">
              {form.hint}
            </p>
          ) : null}

          <div className="grid grid-cols-2 gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="p-name">{tr("Nome")}</Label>
              <Input
                id="p-name"
                value={form.name}
                onChange={(e) => update({ name: e.target.value })}
                placeholder={tr("es. Antigravity proxy")}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="p-key">{KEY_LABELS[form.kind]}</Label>
              <Input
                id="p-key"
                type="password"
                autoComplete="off"
                value={form.api_key}
                disabled={form.clearKey}
                onChange={(e) => update({ api_key: e.target.value })}
                placeholder={
                  form.clearKey
                    ? tr("verrà tolta al salvataggio")
                    : form.hasKey
                      ? tr("impostata — lascia vuoto per non cambiarla")
                      : KEY_PLACEHOLDERS[form.kind]
                }
              />
              {form.hasKey ? (
                <label className="flex items-center gap-2 text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    className="accent-[var(--primary)]"
                    checked={Boolean(form.clearKey)}
                    onChange={(e) => update({ clearKey: e.target.checked, api_key: "" })}
                  />{tr("Togli la chiave salvata")}{isAgent ? (" " + tr("(usa l'accesso già fatto nel terminale)")) : ""}
                </label>
              ) : null}
            </div>
            {KEY_HINTS[form.kind] ? (
              <p className="col-span-2 -mt-1 text-xs text-muted-foreground">
                {KEY_HINTS[form.kind]}
              </p>
            ) : null}
            <div className="col-span-2 flex flex-col gap-1.5">
              <Label htmlFor="p-url">{isAgent ? tr("Comando") : "Base URL"}</Label>
              <Input
                id="p-url"
                className="font-mono"
                value={form.base_url}
                onChange={(e) => update({ base_url: e.target.value })}
                placeholder={
                  isAgent ? tr("nome nel PATH o percorso completo") : undefined
                }
              />
              {!isAgent && form.kind !== "comfyui" ? (
                <p className="text-xs text-muted-foreground">{tr("L'indirizzo dell'API, senza «/models»; elenco dei modelli da")}{" "}
                  <span className="font-mono">GET {modelsEndpoint(form)}</span>
                </p>
              ) : null}
            </div>
            {form.kind === "openai" ? (
              <div className="col-span-2 flex flex-col gap-1.5">
                <Label htmlFor="p-models-url">{tr("Endpoint dei modelli (facoltativo)")}</Label>
                <Input
                  id="p-models-url"
                  className="font-mono"
                  value={form.models_url}
                  onChange={(e) => update({ models_url: e.target.value })}
                  placeholder={tr("vuoto = <base>/models · es. /v1beta/models o un indirizzo completo")}
                />
              </div>
            ) : null}
            <label
              className={cn(
                "col-span-2 flex items-start gap-2 text-sm",
                isAgent && "opacity-70",
              )}
            >
              <input
                type="checkbox"
                className="mt-1 accent-[var(--primary)]"
                checked={form.remote || isAgent}
                disabled={isAgent}
                onChange={(e) => update({ remote: e.target.checked })}
              />
              <span>{tr("Remoto")}{" "}
                <span className="text-muted-foreground">{tr("— i dati escono dalla macchina: escluso dai workspace solo locali e, in Auto, usato solo con la tua conferma.")}</span>
              </span>
            </label>
            {editing ? (
              <label className="col-span-2 flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  className="accent-[var(--primary)]"
                  checked={form.enabled}
                  onChange={(e) => update({ enabled: e.target.checked })}
                />{tr("Attivo")}</label>
            ) : null}
          </div>

          <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium">{tr("Modelli (")}{form.models.length})
              </p>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => void discover()}
                disabled={busy !== null || !form.base_url}
              >
                {busy === "discover" ? (
                  <LoaderCircle className="animate-spin" />
                ) : (
                  <KeyRound />
                )}
                {busy === "discover" ? tr("Carico l'elenco…") : tr("Ricarica l'elenco")}
              </Button>
            </div>

            {form.models.length ? (
              <ul className="flex flex-col divide-y divide-border/60 rounded-md border border-border/60">
                {form.models.map((m) => (
                  <li
                    key={m.id}
                    className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2.5 py-1.5 text-sm"
                  >
                    <span
                      className="min-w-0 flex-1 basis-40 truncate font-mono text-xs"
                      title={m.id}
                    >
                      {m.id}
                    </span>
                    {m.remote ? (
                      <span
                        className="flex items-center gap-1 text-[0.76rem] text-amber-400"
                        title={tr("Esce dalla macchina")}
                      >
                        <Cloud className="size-3" /> cloud
                      </span>
                    ) : null}
                    {m.capabilities.includes("agent") ? (
                      <span
                        className="rounded-full border border-primary/60 bg-primary/15 px-2 py-0.5 text-[0.76rem] text-primary"
                        title={tr("Usa i propri strumenti in sola lettura")}
                      >{tr("agente")}</span>
                    ) : null}
                    {(m.capabilities.includes("agent") ? [] : CAPABILITIES).map(
                      ([cap, label]) => (
                        <button
                          key={cap}
                          onClick={() => toggleCapability(m.id, cap)}
                          className={cn(
                            "rounded-full border px-2 py-0.5 text-[0.76rem]",
                            m.capabilities.includes(cap)
                              ? "border-primary/60 bg-primary/15 text-primary"
                              : "border-border text-muted-foreground",
                          )}
                          title={tr("Clicca per attivare/disattivare")}
                        >
                          {label}
                        </button>
                      ),
                    )}
                    {form.remote || m.remote ? (
                      <span className="flex items-center gap-1 text-[0.76rem] text-muted-foreground" title={tr("Dollari per milione di token, in entrata / in uscita: servono per i costi e il tetto di spesa")}>
                        $
                        <input
                          className="h-5 w-12 rounded border border-border bg-background px-1 tabular-nums"
                          inputMode="decimal"
                          placeholder="in"
                          aria-label={tr("Prezzo in entrata di {0}", m.id)}
                          defaultValue={m.price_in ?? ""}
                          onBlur={(e) => setPrice(m.id, "price_in", e.target.value)}
                        />
                        /
                        <input
                          className="h-5 w-12 rounded border border-border bg-background px-1 tabular-nums"
                          inputMode="decimal"
                          placeholder="out"
                          aria-label={tr("Prezzo in uscita di {0}", m.id)}
                          defaultValue={m.price_out ?? ""}
                          onBlur={(e) => setPrice(m.id, "price_out", e.target.value)}
                        />
                      </span>
                    ) : null}
                    <button
                      className="text-muted-foreground hover:text-foreground"
                      onClick={() => toggleModel(m)}
                      title={tr("Rimuovi")}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-muted-foreground">{tr("Nessun modello scelto: selezionali dall'elenco qui sotto. Senza \"strumenti\" un modello non si può usare nei workspace.")}</p>
            )}

            {!isAgent && form.kind !== "comfyui" ? (
              <form
                className="flex gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  const id = manual.trim();
                  if (!id || form.models.some((m) => m.id === id)) return;
                  update({
                    models: [...form.models, { id, capabilities: ["completion"], context_length: null, remote: false, price_in: null, price_out: null }],
                  });
                  setManual("");
                }}
              >
                <Input
                  aria-label={tr("Aggiungi un modello a mano")}
                  value={manual}
                  onChange={(e) => setManual(e.target.value)}
                  placeholder={tr("Aggiungi a mano un modello (es. se l'elenco non si legge)")}
                  className="font-mono text-xs"
                />
                <Button type="submit" size="sm" variant="secondary" disabled={!manual.trim()}>
                  <Plus />{" "}{tr("Aggiungi")}</Button>
              </form>
            ) : null}

            {discovered ? (
              <div className="flex flex-col gap-2">
                <div className="relative">
                  <Search className="absolute top-2.5 left-2.5 size-3.5 text-muted-foreground" />
                  <Input
                    value={filter}
                    onChange={(e) => {
                      setFilter(e.target.value);
                      setShown(PAGE);
                    }}
                    placeholder={tr("Filtra {0} modelli disponibili", discovered.length)}
                    className="pl-8"
                  />
                </div>
                <div className="flex gap-2 text-xs">
                  <button
                    className="text-primary hover:underline"
                    onClick={() =>
                      update({
                        models: [
                          ...form.models,
                          ...visible
                            .filter((m) => !selected.has(m.id))
                            .map((m) => ({
                              id: m.id,
                              capabilities: m.capabilities,
                              context_length: m.context_length,
                              remote: m.remote ?? false,
                              price_in: m.price_in ?? null,
                              price_out: m.price_out ?? null,
                            })),
                        ],
                      })
                    }
                  >{tr("Seleziona tutti i visibili")}</button>
                  <button
                    className="text-muted-foreground hover:text-foreground hover:underline"
                    onClick={() => {
                      const hidden = new Set(visible.map((m) => m.id));
                      update({
                        models: form.models.filter((m) => !hidden.has(m.id)),
                      });
                    }}
                  >{tr("Deseleziona i visibili")}</button>
                </div>
                <ul className="rounded-md border border-border/60">
                  {visible.slice(0, shown).map((m) => (
                    <li key={m.id}>
                      <label className="flex cursor-pointer items-center gap-2 px-2.5 py-1 text-xs hover:bg-accent">
                        <input
                          type="checkbox"
                          className="accent-[var(--primary)]"
                          checked={selected.has(m.id)}
                          onChange={() => toggleModel(m)}
                        />
                        <span
                          className="min-w-0 flex-1 truncate font-mono"
                          title={m.id}
                        >
                          {m.id}
                        </span>
                        {m.remote ? (
                          <Cloud className="size-3 shrink-0 text-amber-400" />
                        ) : null}
                        <span className="max-w-[45%] shrink-0 truncate text-muted-foreground">
                          {m.description ? `${m.description} · ` : ""}
                          {m.capabilities
                            .filter((c) => c !== "completion")
                            .join(" · ")}
                          {m.context_length
                            ? ` · ${Math.round(m.context_length / 1000)}k`
                            : ""}
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
                {visible.length > shown ? (
                  <button
                    className="self-start text-xs text-primary hover:underline"
                    onClick={() => setShown((n) => n + PAGE)}
                  >{tr("Mostra altri")}{" "}{Math.min(PAGE, visible.length - shown)}{" "}{tr("di")}{" "}
                    {visible.length - shown}
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>

          {error ? (
            <p className="text-sm [overflow-wrap:anywhere] text-destructive">
              {error}
            </p>
          ) : null}
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>{tr("Annulla")}</Button>
          <Button
            onClick={() => void save()}
            disabled={
              busy !== null || !form.name.trim() || !form.base_url.trim()
            }
          >
            {busy === "save" ? <LoaderCircle className="animate-spin" /> : null}{tr("Salva")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
