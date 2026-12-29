"use client";

import { LoaderCircle } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { AppLogo } from "@/components/brand/app-logo";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { authApi } from "@/lib/api";
import { tr } from "@/i18n";
import { LanguageSelect } from "@/i18n/language-select";

/** Pagina di accesso: serve solo quando nelle impostazioni è stata impostata una password. */
export function LoginForm() {
  const params = useSearchParams();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await authApi.login(password);
      const next = params.get("next");
      // Solo percorsi interni: niente reindirizzamenti verso altri siti.
      window.location.assign(next && next.startsWith("/") && !next.startsWith("//") ? next : "/");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <main className="grid h-dvh place-items-center p-6">
      <form onSubmit={submit} className="flex w-full max-w-xs flex-col gap-3 rounded-2xl border border-border bg-card p-6">
        <h1 className="flex items-center gap-2 text-lg font-semibold">
          <AppLogo size={30} /> ORKUZIO
        </h1>
        <p className="text-sm text-muted-foreground">{tr("Inserisci la password per continuare.")}</p>
        <Input type="password" autoFocus autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} aria-label="Password" />
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        <Button type="submit" disabled={busy || !password}>
          {busy ? <LoaderCircle className="animate-spin" /> : null}{" "}{tr("Accedi")}</Button>
        <LanguageSelect className="-mb-2 px-0" />
      </form>
    </main>
  );
}
