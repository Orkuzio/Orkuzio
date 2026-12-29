"use client";

import { OctagonX, Play } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { type EmergencyStop, policyApi } from "@/lib/api";
import { tr } from "@/i18n";

/** Striscia rossa in tutta l'app mentre l'arresto di emergenza è attivo, con «Riprendi». */
export function EmergencyBanner() {
  const [stop, setStop] = useState<EmergencyStop | null>(null);
  const refresh = useCallback(async () => {
    try {
      setStop(await policyApi.stop());
    } catch {
      setStop(null);
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
    const timer = setInterval(() => void refresh(), 10_000);
    const onChange = () => void refresh();
    window.addEventListener("aiorch:emergency", onChange);
    return () => {
      clearInterval(timer);
      window.removeEventListener("aiorch:emergency", onChange);
    };
  }, [refresh]);

  if (!stop?.active) return null;
  return (
    <div role="alert" className="fixed inset-x-0 top-0 z-[60] flex items-center justify-center gap-3 bg-destructive px-4 py-1.5 text-sm text-white shadow-lg">
      <OctagonX className="size-4" />
      <span>
        <strong>{tr("Arresto di emergenza attivo")}</strong>{tr(": strumenti, routine, tavolo e lavori in background sono fermi.")}{stop.reason ? ` (${stop.reason})` : ""}
      </span>
      <Button
        size="xs"
        variant="secondary"
        onClick={async () => {
          await policyApi.setStop(false);
          window.dispatchEvent(new Event("aiorch:emergency"));
        }}
      >
        <Play />{" "}{tr("Riprendi")}</Button>
    </div>
  );
}
