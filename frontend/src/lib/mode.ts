import { useSyncExternalStore } from "react";

/** Quanto mostra l'interfaccia: «Base» le funzioni di tutti i giorni, «Esperto» anche quelle
 *  sperimentali e tecniche. Cambia solo cosa si vede: niente smette di funzionare, e un link diretto
 *  apre comunque la pagina. Resta nel browser. */
export type Mode = "base" | "expert";

const KEY = "aiorch.sidebar.mode";
const CHANGED = "aiorch:mode";

const read = (): Mode => (window.localStorage.getItem(KEY) === "expert" ? "expert" : "base");

function subscribe(notify: () => void) {
  window.addEventListener(CHANGED, notify);
  window.addEventListener("storage", notify); // cambiata in un'altra scheda
  return () => {
    window.removeEventListener(CHANGED, notify);
    window.removeEventListener("storage", notify);
  };
}

export const useMode = (): Mode => useSyncExternalStore(subscribe, read, () => "base");

export function setMode(mode: Mode) {
  window.localStorage.setItem(KEY, mode);
  window.dispatchEvent(new Event(CHANGED));
}
