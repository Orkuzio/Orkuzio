"use client";

import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { Hint } from "@/components/ui/hint";
import { tr } from "@/i18n";
import { policyApi } from "@/lib/api";

/** Chiede il motivo e ferma tutto. `false` se l'utente ci ripensa. */
export function useEmergencyStop() {
  const { prompt } = useConfirm();
  return useCallback(async () => {
    const reason = await prompt({
      title: tr("Arresto di emergenza"),
      description: tr("Ferma subito tutti gli strumenti di chat, tavolo e routine e mette in pausa la coda dei lavori. Le chat continuano a rispondere, senza strumenti. Resta attivo anche dopo un riavvio, finché non riprendi."),
      label: tr("Motivo (facoltativo)"),
      initial: tr("Fermato a mano"),
      confirmLabel: tr("Ferma tutto"),
      destructive: true,
    });
    if (reason === null) return false;
    await policyApi.setStop(true, reason);
    window.dispatchEvent(new Event("aiorch:emergency"));
    return true;
  }, [prompt]);
}

/** Il cartello stradale di stop. */
function StopSign() {
  return (
    <svg viewBox="0 0 32 32" aria-hidden className="size-7">
      <path d="M10.2 2h11.6L30 10.2v11.6L21.8 30H10.2L2 21.8V10.2z" className="fill-white" />
      <path d="M10.8 3.5h10.4l7.3 7.3v10.4l-7.3 7.3H10.8l-7.3-7.3V10.8z" className="fill-red-600" />
      <text x="16" y="19.4" textAnchor="middle" textLength="21" lengthAdjust="spacingAndGlyphs" className="fill-white text-[9.5px] font-bold">
        STOP
      </text>
    </svg>
  );
}

const POLL_MS = 2000;

/** C'è qualcosa da fermare? Si chiede solo con la pagina in vista. */
function useWorking() {
  const [working, setWorking] = useState(false);
  useEffect(() => {
    let alive = true;
    const refresh = async () => {
      if (document.hidden) return;
      // Se il server non risponde per un attimo il pulsante resta com'è.
      const state = await policyApi.stop().catch(() => null);
      if (alive && state) setWorking(Boolean(state.working) && !state.active);
    };
    const onChange = () => void refresh();
    onChange();
    const timer = setInterval(onChange, POLL_MS);
    window.addEventListener("aiorch:emergency", onChange);
    document.addEventListener("visibilitychange", onChange);
    return () => {
      alive = false;
      clearInterval(timer);
      window.removeEventListener("aiorch:emergency", onChange);
      document.removeEventListener("visibilitychange", onChange);
    };
  }, []);
  return working;
}

/** Nella barra laterale di ogni pagina, solo mentre c'è un lavoro in corso. Per fermare tutto anche
 *  prima che parta qualcosa c'è il pulsante nel Monitor; per riprendere, la striscia rossa. */
export function EmergencyStopButton() {
  const stop = useEmergencyStop();
  if (!useWorking()) return null;
  return (
    <Hint label={tr("Arresto di emergenza: ferma strumenti, routine, tavolo e lavori in background")} side="right">
      <Button
        variant="ghost"
        size="icon"
        aria-label={tr("Ferma tutto")}
        className="shrink-0 [&_svg]:size-7"
        onClick={() => void stop()}
      >
        <StopSign />
      </Button>
    </Hint>
  );
}
