"use client";

import { ExternalLink, GitPullRequest, LoaderCircle } from "lucide-react";
import { useEffect, useState } from "react";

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
import { type GitStatus, gitApi, type PullRequestResult } from "@/lib/api";
import { tr } from "@/i18n";

const slug = (text: string) =>
  text
    .toLowerCase()
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")
    .slice(0, 40);

/** Ramo + commit dei file scelti + push + pull request (GitHub) o merge request (GitLab). */
export function PullRequestDialog({ workspaceId, onClose }: { workspaceId: string; onClose: () => void }) {
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [title, setTitle] = useState("");
  const [branch, setBranch] = useState("");
  const [body, setBody] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<PullRequestResult | null>(null);

  useEffect(() => {
    void gitApi.status(workspaceId).then((s) => {
      setStatus(s);
      setSelected(new Set());  // nessun file preselezionato: si sceglie cosa inviare
    }, (e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [workspaceId]);

  const label = status?.forge === "gitlab" ? "merge request" : "pull request";

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      if (!status?.has_token) {
        setStatus(await gitApi.setForge(workspaceId, { token }));
      }
      setCreated(
        await gitApi.pullRequest(workspaceId, {
          title: title.trim(),
          branch: branch.trim() || `aiorch/${slug(title)}`,
          body,
          files: [...selected],
        }),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[90vh] flex-col overflow-hidden sm:max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <GitPullRequest className="size-4 text-primary" />{" "}{tr("Crea")}{" "}{label}
          </DialogTitle>
          <DialogDescription>{tr("Crea un ramo dal punto attuale, fa il commit dei file scelti, li invia a «origin» con le tue credenziali git e apre la")}{" "}{label}{tr(". Resti sul ramo nuovo.")}</DialogDescription>
        </DialogHeader>

        <div className="thin-scroll -mx-4 flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 text-sm">
          {status === null && !error ? <LoaderCircle className="size-4 animate-spin" /> : null}
          {status && !status.is_repo ? <p className="text-muted-foreground">{tr("Il workspace non è un repository git.")}</p> : null}
          {status?.is_repo && !status.forge ? (
            <p className="text-amber-400">{tr("«origin» (")}{status.remote ?? tr("nessuno")}{tr(") non è un repository GitHub o GitLab: la")}{" "}{label}{" "}{tr("non si può aprire da qui.")}</p>
          ) : null}
          {created ? (
            <p className="flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3">{tr("Fatto: ramo")}{" "}<code className="font-mono">{created.branch}</code>{" "}{tr("verso")}{" "}
              <code className="font-mono">{created.base}</code>.
              <a href={created.url} target="_blank" rel="noreferrer" className="ml-auto flex items-center gap-1 text-primary hover:underline">{tr("Apri")}{" "}<ExternalLink className="size-3.5" />
              </a>
            </p>
          ) : status?.is_repo && status.forge ? (
            <>
              <p className="text-xs text-muted-foreground">{tr("Ramo attuale")}{" "}<code className="font-mono">{status.branch}</code> · {status.remote}
              </p>
              <div className="flex flex-col gap-1">
                <span className="font-medium">{tr("File da inviare")}</span>
                {status.changed.length ? (
                  <ul className="max-h-48 overflow-y-auto rounded-md border border-border p-2 font-mono text-xs">
                    {status.changed.map((f) => (
                      <li key={f}>
                        <label className="flex items-center gap-2">
                          <input
                            type="checkbox"
                            className="accent-[var(--primary)]"
                            checked={selected.has(f)}
                            onChange={(e) => {
                              const next = new Set(selected);
                              if (e.target.checked) next.add(f);
                              else next.delete(f);
                              setSelected(next);
                            }}
                          />
                          {f}
                        </label>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-muted-foreground">{tr("Nessun file modificato: applica prima le modifiche proposte.")}</p>
                )}
              </div>
              <Input placeholder={tr("Titolo (diventa anche il messaggio del commit)")} value={title} onChange={(e) => setTitle(e.target.value)} />
              <Input placeholder={tr("Ramo (vuoto: aiorch/{0})", slug(title) || "…")} value={branch} onChange={(e) => setBranch(e.target.value)} className="font-mono text-xs" />
              <textarea
                className="min-h-20 rounded-md border border-border bg-background p-2"
                placeholder={tr("Descrizione (facoltativa)")}
                value={body}
                onChange={(e) => setBody(e.target.value)}
              />
              {!status.has_token ? (
                <div className="flex flex-col gap-1">
                  <Input
                    type="password"
                    autoComplete="off"
                    placeholder={status.forge === "gitlab" ? tr("Token GitLab (scope api)") : tr("Token GitHub (permesso Pull requests: scrittura)")}
                    value={token}
                    onChange={(e) => setToken(e.target.value)}
                  />
                  <p className="text-xs text-muted-foreground">{tr("Si salva cifrato per questo workspace.")}</p>
                </div>
              ) : null}
            </>
          ) : null}
          {error ? <p className="text-destructive">{error}</p> : null}
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            {created ? tr("Chiudi") : tr("Annulla")}
          </Button>
          {!created && status?.forge ? (
            <Button
              disabled={busy || title.trim().length < 3 || !selected.size || (!status.has_token && !token)}
              onClick={() => void submit()}
            >
              {busy ? <LoaderCircle className="animate-spin" /> : <GitPullRequest />}{" "}{tr("Crea")}{" "}{label}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
