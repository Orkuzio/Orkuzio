"use client";

import { Download, X } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { tr } from "@/i18n";
import { updatesApi } from "@/lib/api";

const HIDDEN_KEY = "orkuzio.update-hidden";
const EVERY_MS = 6 * 3600 * 1000;

/** Avviso di versione nuova, in cima a ogni pagina. Chiuso, torna solo con la versione dopo. */
export function UpdateNotice() {
  const [version, setVersion] = useState<string | null>(null);
  const here = usePathname() === "/settings/aggiornamenti";
  useEffect(() => {
    const look = () =>
      updatesApi.get().then(
        (u) => setVersion(u.check && u.available && u.latest !== window.localStorage.getItem(HIDDEN_KEY) ? u.latest : null),
        () => {},
      );
    void look();
    const timer = window.setInterval(look, EVERY_MS);
    return () => window.clearInterval(timer);
  }, []);
  if (!version || here) return null;
  return (
    <div role="status" className="flex shrink-0 items-center gap-3 border-b border-border/60 bg-primary/10 px-4 py-1.5 text-sm">
      <Download className="size-4 shrink-0 text-primary" />
      <span className="min-w-0 truncate">{tr("È disponibile ORKUZIO {0}", version)}</span>
      <Link href="/settings/aggiornamenti" className="shrink-0 text-primary underline underline-offset-2">{tr("Novità e aggiornamento")}</Link>
      <Button
        variant="ghost"
        size="icon-xs"
        className="ml-auto"
        aria-label={tr("Nascondi l'avviso")}
        onClick={() => {
          window.localStorage.setItem(HIDDEN_KEY, version);
          setVersion(null);
        }}
      >
        <X />
      </Button>
    </div>
  );
}
