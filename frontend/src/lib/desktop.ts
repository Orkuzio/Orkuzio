/** Avanzamento dell'aggiornamento nell'app desktop. */
export type DesktopUpdate = { phase: "idle" | "checking" | "downloading" | "installing" | "error"; percent?: number; error?: "none" | "download" | "install" };

type Bridge = {
  updateState: () => Promise<DesktopUpdate>;
  onUpdate: (listener: (state: DesktopUpdate) => void) => () => void;
  update: () => Promise<void>;
};

declare global {
  interface Window {
    /** C'è solo nella finestra dell'app desktop (desktop/src/preload.js). */
    orkuzioDesktop?: Bridge;
  }
}

export const desktop = () => (typeof window === "undefined" ? undefined : window.orkuzioDesktop);
