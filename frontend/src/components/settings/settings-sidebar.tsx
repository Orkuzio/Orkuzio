"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { SECTIONS, SERVER_ONLY } from "@/components/settings/sections";
import { ModeSwitch } from "@/components/shell/mode-switch";
import { EmergencyStopButton } from "@/components/ui/emergency-stop";
import { nodeApi } from "@/lib/api";
import { useMode } from "@/lib/mode";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";
import { LanguageSelect } from "@/i18n/language-select";

/** Nelle impostazioni la barra laterale è il loro menu: in alto «Indietro» torna alla chat. */
export function SettingsSidebar() {
  const pathname = usePathname();
  const [host, setHost] = useState(false);
  useEffect(() => {
    nodeApi.get().then((node) => setHost(node.role === "host"), () => {});
  }, []);
  // Una sezione che sull'host non c'è porta al collegamento col server.
  const router = useRouter();
  useEffect(() => {
    if (host && SERVER_ONLY.some((id) => pathname === `/settings/${id}`)) router.replace("/settings/nodo");
  }, [host, pathname, router]);
  // La pagina aperta resta nel menu (ci si arriva da un link); su un host anche il collegamento
  // col server, che lì è l'impostazione principale.
  const expert = useMode() === "expert";
  const sections = SECTIONS.filter(
    (s) =>
      (!host || !SERVER_ONLY.includes(s.id)) &&
      (expert || !("expert" in s) || pathname === `/settings/${s.id}` || (host && s.id === "nodo")),
  );
  return (
    <aside aria-label={tr("Barra laterale")} className="flex h-full w-72 shrink-0 flex-col border-r border-border/60 bg-sidebar">
      <div className="px-3 pt-3 pb-2">
        <Link
          href="/"
          className="flex h-9 items-center gap-2 rounded-md px-2.5 text-sm font-medium text-sidebar-foreground transition-colors hover:bg-sidebar-accent"
        >
          <ArrowLeft className="size-4" />{" "}{tr("Indietro")}</Link>
      </div>
      <p className="px-5 pt-2 pb-2 text-[0.76rem] font-medium text-muted-foreground">{tr("Impostazioni")}</p>
      <nav aria-label={tr("Sezioni delle impostazioni")} className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2 pb-4">
        {sections.map(({ id, label, icon: Icon }) => {
          const active = pathname === `/settings/${id}`;
          return (
            <Link
              key={id}
              href={`/settings/${id}`}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex h-9 items-center gap-3 rounded-md px-2.5 text-sm text-sidebar-foreground transition-colors hover:bg-sidebar-accent",
                active && "bg-sidebar-accent text-sidebar-accent-foreground",
              )}
            >
              <Icon className={cn("size-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
              <span className="truncate">{label}</span>
            </Link>
          );
        })}
      </nav>
      <div className="flex flex-col gap-2 border-t border-border/60 p-2">
        <ModeSwitch />
        <div className="flex items-center gap-1">
          <LanguageSelect className="min-w-0 flex-1" />
          <EmergencyStopButton />
        </div>
      </div>
    </aside>
  );
}
