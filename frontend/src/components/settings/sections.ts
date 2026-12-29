import { Code, Download, Network, UserCog, Boxes, Brain, BellRing, Gauge, FlaskConical, ImageIcon, Lock, type LucideIcon, Plug, RotateCcw, Sparkles, Terminal } from "lucide-react";
import { tr } from "@/i18n";

type Section = { id: string; label: string; icon: LucideIcon; expert?: boolean; experimental?: boolean };

/** Sezioni delle impostazioni: una pagina ciascuna (/settings/<id>). Quelle `expert` sono nel menu
 *  solo in modalità «Esperto» (lib/mode); un link diretto le apre comunque. */
export const SECTIONS = [
  { id: "nodo", label: tr("Server e host"), icon: Network, expert: true },
  { id: "provider", label: tr("Provider di modelli"), icon: Boxes },
  { id: "auto", label: tr("Modalità Auto"), icon: Sparkles },
  { id: "memoria", label: tr("Indice e memoria"), icon: Brain },
  { id: "specialisti", label: tr("Specialisti"), icon: UserCog },
  { id: "mcp", label: tr("Servizi collegati (MCP)"), icon: Plug },
  { id: "vscode", label: tr("Integrazione VS Code"), icon: Code },
  { id: "comandi", label: tr("Comandi e ricerca web"), icon: Terminal },
  { id: "assistente", label: tr("Assistente proattivo"), icon: BellRing, expert: true, experimental: true },
  { id: "limiti", label: tr("Limiti e consumi"), icon: Gauge },
  { id: "immagini", label: tr("Immagini"), icon: ImageIcon, expert: true },
  { id: "accesso", label: tr("Accesso"), icon: Lock },
  { id: "aggiornamenti", label: tr("Aggiornamenti"), icon: Download },
  { id: "valutazione", label: tr("Valutazione"), icon: FlaskConical, expert: true },
  { id: "reset", label: tr("Reset dei dati"), icon: RotateCcw, expert: true },
] as const satisfies readonly Section[];

/** Sul nodo host le gestisce il server: non compaiono nel menu. */
export const SERVER_ONLY: readonly string[] = ["immagini"];

export type SettingsSection = (typeof SECTIONS)[number]["id"];
