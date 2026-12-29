"use client";

import {
  ChevronDown,
  Cloud,
  Eye,
  HardDrive,
  KeyRound,
  LoaderCircle,
  LogIn,
  Pencil,
  Plus,
  RefreshCw,
  Terminal,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/choice";
import { useConfirm } from "@/components/ui/confirm";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { mcpApi, type McpServer, type McpServerIn, mcpToInput } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

type Preset = { label: string; hint: string; body: Partial<McpServerIn> };

// Indirizzi ufficiali dei server remoti (Streamable HTTP + OAuth con registrazione dinamica).
const PRESETS: Preset[] = [
  { label: "Notion", hint: tr("Pagine e database"), body: { name: "Notion", transport: "http", url: "https://mcp.notion.com/mcp", auth: "oauth" } },
  { label: "Atlassian", hint: tr("Jira e Confluence (Cloud)"), body: { name: "Atlassian", transport: "http", url: "https://mcp.atlassian.com/v2/mcp", auth: "oauth" } },
  { label: "Slack", hint: tr("Serve l'approvazione dell'admin"), body: { name: "Slack", transport: "http", url: "https://mcp.slack.com/mcp", auth: "oauth" } },
  { label: "Linear", hint: tr("Issue e progetti"), body: { name: "Linear", transport: "http", url: "https://mcp.linear.app/mcp", auth: "oauth" } },
];

const EMPTY: McpServerIn = {
  name: "",
  transport: "http",
  url: "",
  command: "",
  args: [],
  auth: "none",
  approval: "writes",
  enabled: true,
  disabled_tools: [],
};

const STATUS: Record<McpServer["status"], [string, string]> = {
  ok: [tr("Collegato"), "bg-emerald-400"],
  error: [tr("Errore"), "bg-destructive"],
  auth_required: [tr("Serve il login"), "bg-amber-400"],
  unknown: [tr("Non verificato"), "bg-muted-foreground"],
};

const APPROVAL: Record<McpServer["approval"], string> = {
  writes: tr("Chiedi conferma per le azioni che modificano"),
  always: tr("Chiedi sempre conferma"),
  never: tr("Non chiedere mai (fidati del server)"),
};

/** Server MCP esterni: i loro strumenti vanno alla chat e agli agenti del tavolo. */
export function McpSection() {
  const { confirm } = useConfirm();
  const [servers, setServers] = useState<McpServer[] | null>(null);
  const [editing, setEditing] = useState<{ id?: string; body: McpServerIn } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Finestra di login bloccata dal browser: l'indirizzo resta da aprire con un clic.
  const [pendingLogin, setPendingLogin] = useState<{ id: string; url: string } | null>(null);

  const reload = useCallback(async () => setServers(await mcpApi.list()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  const replace = (s: McpServer) => setServers((list) => (list ?? []).map((x) => (x.id === s.id ? s : x)));

  async function login(server: McpServer) {
    // La finestra si apre subito, nel clic: dopo un await il browser la bloccherebbe.
    const popup = window.open("about:blank", "mcp-oauth", "width=560,height=720");
    setBusy(server.id);
    setError(null);
    try {
      const start = await mcpApi.oauthStart(server.id);
      if (start.authorization_url && popup) popup.location.href = start.authorization_url;
      else popup?.close();
      if (start.authorization_url && !popup) setPendingLogin({ id: server.id, url: start.authorization_url });
      for (let i = 0; i < 24; i++) {
        const now = await mcpApi.oauthWait(server.id);
        replace(now);
        if (now.status !== "auth_required" || (popup && popup.closed && i > 0)) break;
      }
    } catch (e) {
      popup?.close();
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
      setPendingLogin(null);
      await reload();
    }
  }

  async function save(body: McpServerIn, id?: string) {
    const saved = id ? await mcpApi.update(id, body) : await mcpApi.create(body);
    setEditing(null);
    await reload();
    setOpen(saved.id); // con OAuth il pulsante «Collega» apre il login (serve un clic)
  }

  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-start gap-3">
        <div>
          <p className="text-sm text-muted-foreground">{tr("Collega server MCP (Notion, Jira, Slack, Linear o i tuoi): i loro strumenti arrivano alla chat, anche senza workspace, e agli agenti Generale, Research e DevOps del tavolo. I servizi remoti non compaiono nei workspace solo locali.")}</p>
        </div>
        <Button size="sm" className="ml-auto shrink-0" onClick={() => setEditing({ body: { ...EMPTY } })}>
          <Plus />{" "}{tr("Aggiungi")}</Button>
      </div>

      <div className="flex flex-wrap gap-2">
        {PRESETS.map((p) => (
          <button
            key={p.label}
            type="button"
            onClick={() => setEditing({ body: { ...EMPTY, ...p.body } })}
            disabled={servers?.some((s) => s.url === p.body.url)}
            className="group flex items-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-left text-sm transition-colors hover:border-primary/50 disabled:opacity-40"
          >
            <Cloud className="size-3.5 text-muted-foreground group-hover:text-primary" />
            <span>
              <span className="font-medium">{p.label}</span>
              <span className="block text-xs text-muted-foreground">{p.hint}</span>
            </span>
          </button>
        ))}
      </div>

      {error ? <p className="text-sm text-destructive">{error}</p> : null}
      {pendingLogin ? (
        <div className="flex items-center gap-3 rounded-lg border border-amber-400/40 bg-amber-400/[0.06] p-3 text-sm">
          <LogIn className="size-4 text-amber-400" />{tr("Il browser ha bloccato la finestra del login.")}<Button size="sm" className="ml-auto" nativeButton={false} render={<a href={pendingLogin.url} target="_blank" rel="noopener" />}>{tr("Apri la pagina di login")}</Button>
        </div>
      ) : null}

      {servers === null ? (
        <LoaderCircle className="size-4 animate-spin text-muted-foreground" />
      ) : servers.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border p-4 text-sm text-muted-foreground">{tr("Nessun servizio collegato. Scegline uno qui sopra o aggiungi un server tuo: un indirizzo HTTP o un comando locale (per esempio")}{" "}<code>examples/mcp-demo/server.py</code>).
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {servers.map((s) => {
            const [label, dot] = STATUS[s.status];
            const expanded = open === s.id;
            const active = s.tools.filter((t) => !s.disabled_tools.includes(t.name)).length;
            return (
              <li key={s.id} className={cn("rounded-xl border border-border bg-card text-sm", !s.enabled && "opacity-60")}>
                <div className="flex flex-wrap items-center gap-3 p-3">
                  <button type="button" className="flex min-w-0 flex-1 items-center gap-3 text-left" onClick={() => setOpen(expanded ? null : s.id)}>
                    <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-secondary">
                      {s.transport === "stdio" ? <Terminal className="size-4" /> : s.remote ? <Cloud className="size-4" /> : <HardDrive className="size-4" />}
                    </span>
                    <span className="min-w-0">
                      <span className="flex items-center gap-2 font-medium">
                        {s.name}
                        <span className="flex items-center gap-1 text-xs font-normal text-muted-foreground">
                          <span className={cn("size-1.5 rounded-full", dot)} /> {label}
                        </span>
                        {s.remote ? <span className="rounded bg-secondary px-1.5 text-[11.5px] text-muted-foreground">{tr("remoto")}</span> : null}
                      </span>
                      <span className="block truncate font-mono text-xs text-muted-foreground">
                        {s.transport === "http" ? s.url : [s.command, ...s.args].join(" ")}
                      </span>
                    </span>
                    <span className="ml-auto shrink-0 text-xs text-muted-foreground tabular-nums">
                      {s.tools.length ? `${active}/${s.tools.length} strumenti` : ""}
                    </span>
                    <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground transition-transform", expanded && "rotate-180")} />
                  </button>
                  <div className="flex items-center gap-1">
                    {s.auth === "oauth" ? (
                      <Button size="sm" variant={s.status === "auth_required" ? "default" : "ghost"} disabled={busy === s.id} onClick={() => void login(s)}>
                        {busy === s.id ? <LoaderCircle className="animate-spin" /> : <LogIn />}
                        {s.has_token ? tr("Rifai il login") : tr("Collega")}
                      </Button>
                    ) : null}
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      title={tr("Ricollega e rileggi gli strumenti")}
                      disabled={busy === s.id}
                      onClick={async () => {
                        setBusy(s.id);
                        try {
                          replace(await mcpApi.refresh(s.id));
                        } finally {
                          setBusy(null);
                        }
                      }}
                    >
                      <RefreshCw className={cn(busy === s.id && "animate-spin")} />
                    </Button>
                    <Button size="icon-sm" variant="ghost" title={tr("Modifica")} onClick={() => setEditing({ id: s.id, body: mcpToInput(s) })}>
                      <Pencil />
                    </Button>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      title={tr("Elimina")}
                      onClick={async () => {
                        const ok = await confirm({
                          title: tr("Scollegare il servizio?"),
                          description: <>{tr("«")}{s.name}{tr("», i suoi token e l'elenco degli strumenti verranno eliminati.")}</>,
                          confirmLabel: tr("Scollega"),
                          destructive: true,
                        });
                        if (!ok) return;
                        await mcpApi.remove(s.id);
                        await reload();
                      }}
                    >
                      <Trash2 />
                    </Button>
                  </div>
                </div>
                {s.last_error ? <p className="border-t border-border/60 px-3 py-2 text-xs text-destructive">{s.last_error}</p> : null}
                {expanded ? (
                  <div className="flex flex-col gap-3 border-t border-border/60 p-3">
                    <p className="text-xs text-muted-foreground">
                      {APPROVAL[s.approval]}{tr(". Gli strumenti spenti non vengono offerti ai modelli. Nomi per i modelli:")}{" "}
                      <code>{s.slug}__…</code>
                    </p>
                    {s.tools.length ? (
                      <ul className="grid gap-1.5 sm:grid-cols-2">
                        {s.tools.map((t) => {
                          const on = !s.disabled_tools.includes(t.name);
                          return (
                            <li key={t.name}>
                              <label className="flex cursor-pointer items-start gap-2 rounded-md p-1.5 hover:bg-accent/50">
                                <input
                                  type="checkbox"
                                  className="mt-0.5 accent-[var(--primary)]"
                                  checked={on}
                                  onChange={async () => {
                                    const disabled = on ? [...s.disabled_tools, t.name] : s.disabled_tools.filter((n) => n !== t.name);
                                    replace(await mcpApi.update(s.id, mcpToInput(s, { disabled_tools: disabled })));
                                  }}
                                />
                                <span className="min-w-0">
                                  <span className="flex items-center gap-1.5 font-mono text-xs">
                                    {t.name}
                                    {t.read_only ? (
                                      <span title={tr("Solo lettura: parte senza conferma")}>
                                        <Eye className="size-3 text-muted-foreground" />
                                      </span>
                                    ) : null}
                                  </span>
                                  <span className="line-clamp-2 text-xs text-muted-foreground">{t.description}</span>
                                </span>
                              </label>
                            </li>
                          );
                        })}
                      </ul>
                    ) : (
                      <p className="text-xs text-muted-foreground">{tr("Nessuno strumento letto: collega o aggiorna il server.")}</p>
                    )}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}

      {editing ? (
        <ServerDialog
          key={editing.id ?? "new"}
          initial={editing.body}
          editing={servers?.find((s) => s.id === editing.id) ?? null}
          onClose={() => setEditing(null)}
          onSave={(body) => save(body, editing.id)}
        />
      ) : null}
    </section>
  );
}

function ServerDialog({
  initial,
  editing,
  onClose,
  onSave,
}: {
  initial: McpServerIn;
  editing: McpServer | null;
  onClose: () => void;
  onSave: (body: McpServerIn) => Promise<void>;
}) {
  const [body, setBody] = useState<McpServerIn>(initial);
  const [argsText, setArgsText] = useState((initial.args ?? []).join("\n"));
  const [token, setToken] = useState("");
  const [envText, setEnvText] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (patch: Partial<McpServerIn>) => setBody((b) => ({ ...b, ...patch }));

  async function submit() {
    setSaving(true);
    setError(null);
    const env = envText.trim()
      ? Object.fromEntries(
          envText
            .split("\n")
            .map((l) => l.trim())
            .filter((l) => l.includes("="))
            .map((l) => [l.slice(0, l.indexOf("=")).trim(), l.slice(l.indexOf("=") + 1).trim()]),
        )
      : null;
    try {
      await onSave({
        ...body,
        args: argsText.split("\n").map((a) => a.trim()).filter(Boolean),
        token: body.auth === "bearer" && token ? token : null,
        env: body.transport === "stdio" ? env : null,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{editing ? tr("Modifica {0}", editing.name) : tr("Collega un server MCP")}</DialogTitle>
          <DialogDescription>
            {body.transport === "http"
              ? tr("Un servizio raggiungibile via HTTP (Streamable HTTP). Con OAuth il login si fa in una finestra del browser.")
              : tr("Un comando avviato su questa macchina, che parla MCP su stdin/stdout. Gira con i tuoi permessi: collega solo server di cui ti fidi.")}
          </DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3 text-sm"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <div className="grid grid-cols-2 gap-1 rounded-lg bg-secondary p-1">
            {(["http", "stdio"] as const).map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => set({ transport: t, auth: t === "stdio" ? "none" : body.auth })}
                className={cn("rounded-md py-1.5 text-xs font-medium transition-colors", body.transport === t ? "bg-background text-foreground shadow-sm" : "text-muted-foreground")}
              >
                {t === "http" ? tr("Servizio HTTP") : tr("Comando locale")}
              </button>
            ))}
          </div>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Nome")}</span>
            <Input autoFocus value={body.name} onChange={(e) => set({ name: e.target.value })} placeholder="Notion" />
          </label>
          {body.transport === "http" ? (
            <>
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Indirizzo")}</span>
                <Input value={body.url} onChange={(e) => set({ url: e.target.value })} placeholder="https://…/mcp" className="font-mono text-xs" />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Accesso")}</span>
                <Choice
                  label={tr("Accesso")}
                  className="w-full"
                  value={body.auth}
                  options={[
                    { value: "oauth", label: tr("OAuth (login nel browser)") },
                    { value: "bearer", label: "Token (Authorization: Bearer)" },
                    { value: "none", label: tr("Nessuno") },
                  ]}
                  onChange={(auth) => set({ auth })}
                />
              </label>
              {body.auth === "bearer" ? (
                <label className="flex flex-col gap-1">
                  <span className="flex items-center gap-1 text-xs font-medium text-muted-foreground">
                    <KeyRound className="size-3" />{" "}{tr("Token")}{" "}{editing?.has_token ? tr("(salvato: lascia vuoto per non cambiarlo)") : ""}
                  </span>
                  <Input type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
                </label>
              ) : null}
            </>
          ) : (
            <>
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Comando")}</span>
                <Input value={body.command} onChange={(e) => set({ command: e.target.value })} placeholder="/percorso/python o npx" className="font-mono text-xs" />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Argomenti (uno per riga)")}</span>
                <textarea className="min-h-16 rounded-md border border-input bg-transparent p-2 font-mono text-xs" value={argsText} onChange={(e) => setArgsText(e.target.value)} />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">{tr("Variabili d'ambiente (NOME=valore, una per riga)")}{editing?.env_keys.length ? (" " + tr("· salvate: {0}", editing.env_keys.join(", "))) : ""}
                </span>
                <textarea className="min-h-12 rounded-md border border-input bg-transparent p-2 font-mono text-xs" value={envText} onChange={(e) => setEnvText(e.target.value)} placeholder={editing?.env_keys.length ? tr("Vuoto = non cambiarle") : "API_KEY=…"} />
              </label>
            </>
          )}
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{tr("Conferme")}</span>
            <Choice
              label={tr("Conferme")}
              className="w-full"
              value={body.approval}
              options={(Object.keys(APPROVAL) as McpServer["approval"][]).map((a) => ({ value: a, label: APPROVAL[a] }))}
              onChange={(approval) => set({ approval })}
            />
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" className="accent-[var(--primary)]" checked={body.enabled} onChange={(e) => set({ enabled: e.target.checked })} />{tr("Attivo (strumenti offerti ai modelli)")}</label>
          {error ? <p className="text-xs text-destructive">{error}</p> : null}
          <DialogFooter className="gap-2">
            <Button type="button" variant="ghost" onClick={onClose}>{tr("Annulla")}</Button>
            <Button type="submit" disabled={saving || !body.name.trim()}>
              {saving ? <LoaderCircle className="animate-spin" /> : null}
              {editing ? tr("Salva") : body.auth === "oauth" ? tr("Aggiungi e collega") : tr("Aggiungi")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
