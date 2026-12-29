"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type AuthStatus, authApi } from "@/lib/api";
import { tr } from "@/i18n";

/** Password per usare l'orchestratore da altri dispositivi (telefono, altro PC, Tailscale). */
export function AccessSection() {
  const router = useRouter();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    void authApi.status().then(setStatus);
  }, []);

  async function run(action: () => Promise<AuthStatus>, ok: string) {
    setMessage(null);
    try {
      setStatus(await action());
      setCurrent("");
      setNext("");
      setMessage({ ok: true, text: ok });
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    }
  }

  if (!status) return null;
  return (
    <section className="flex flex-col gap-4">
      <div>
        <p className="text-sm text-muted-foreground">
          {status.enabled
            ? tr("Protetto da password: chi apre l'orchestratore da un altro dispositivo deve accedere. La sessione dura 30 giorni.")
            : tr("Senza password ORKUZIO si apre solo da questo computer. Impostala per usarlo anche da altri dispositivi: servirà anche qui.")}
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-2 rounded-lg border border-border bg-card p-3 text-sm">
        {status.enabled ? (
          <Input type="password" autoComplete="current-password" placeholder={tr("Password attuale")} className="w-52" value={current} onChange={(e) => setCurrent(e.target.value)} aria-label={tr("Password attuale")} />
        ) : null}
        <Input type="password" autoComplete="new-password" placeholder={status.enabled ? tr("Nuova password") : tr("Password (almeno 8 caratteri)")} className="w-56" value={next} onChange={(e) => setNext(e.target.value)} aria-label={tr("Nuova password")} />
        <Button
          size="sm"
          disabled={next.length < 8 || (status.enabled && !current)}
          onClick={() => void run(() => authApi.setPassword(next, status.enabled ? current : undefined), status.enabled ? tr("Password cambiata: le altre sessioni sono chiuse.") : tr("Password impostata."))}
        >
          {status.enabled ? tr("Cambia password") : tr("Imposta la password")}
        </Button>
        {status.enabled ? (
          <>
            <Button size="sm" variant="ghost" disabled={!current} onClick={() => void run(() => authApi.disable(current), tr("Password tolta."))}>{tr("Togli la password")}</Button>
            <Button
              size="sm"
              variant="ghost"
              className="ml-auto"
              onClick={async () => {
                await authApi.logout();
                router.push("/login");
              }}
            >{tr("Esci")}</Button>
          </>
        ) : null}
      </div>
      {message ? <p className={message.ok ? "-mt-2 text-xs text-emerald-400" : "-mt-2 text-xs text-destructive"}>{message.text}</p> : null}
    </section>
  );
}
