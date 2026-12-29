import en from "./en.json";
import serverEn from "./server.en.json";

/**
 * Le lingue dell'interfaccia. Il testo italiano nel codice fa da chiave: `tr("Salva")`,
 * `tr("{0} file", n)`; l'inglese sta in `en.json`. Una chiave che manca resta in italiano, e
 * `npm run check` la segnala (scripts/i18n.mjs).
 *
 * La lingua la decide il server (cookie, poi il browser) e la scrive in <html lang>: qui si legge
 * una volta sola, al caricamento. Cambiarla ricarica la pagina.
 */
export const LANGUAGES = { it: "Italiano", en: "English" } as const;
export type Lang = keyof typeof LANGUAGES;
export const LANG_COOKIE = "orkuzio_lang";

const DICTIONARIES: Record<Lang, Record<string, string> | null> = { it: null, en };

export const isLang = (value: unknown): value is Lang => typeof value === "string" && value in LANGUAGES;

/** Scelta salvata, altrimenti italiano a chi ha il browser in italiano e inglese a tutti gli altri. */
export function pickLang(saved: string | undefined, accept: string | null): Lang {
  if (isLang(saved)) return saved;
  return !accept || /^\s*it\b/i.test(accept) ? "it" : "en";
}

export function translate(lang: Lang, text: string, ...values: unknown[]): string {
  const dictionary = DICTIONARIES[lang];
  const found = dictionary && Object.hasOwn(dictionary, text) ? dictionary[text] : text;
  return values.length ? found.replace(/\{(\d+)\}/g, (_, i) => String(values[Number(i)])) : found;
}

export const LANG: Lang =
  typeof document !== "undefined" && isLang(document.documentElement.lang) ? document.documentElement.lang : "it";

/** Per date e numeri. */
export const LOCALE = LANG === "it" ? "it-IT" : "en-GB";

export const tr = (text: string, ...values: unknown[]) => translate(LANG, text, ...values);

export function setLang(lang: Lang) {
  document.cookie = `${LANG_COOKIE}=${lang}; path=/; max-age=31536000; samesite=lax`;
  window.location.reload();
}

/** I testi del server sono in italiano: si traducono qui, dove l'interfaccia li riceve. Le chiavi
 *  di `server.en.json` hanno {0}, {1}… al posto dei valori. */
const PATTERNS =
  LANG === "it"
    ? []
    : Object.entries(serverEn)
        .filter(([text]) => text.includes("{0}"))
        .sort(([a], [b]) => b.length - a.length)
        .map(([text, translated]) => ({
          test: new RegExp(`^${text.replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\d+\}/g, "(.*?)")}$`, "s"),
          translated,
        }));
const EXACT: Record<string, string> = serverEn;

export function trServer(text: string): string {
  if (LANG === "it" || !text) return text;
  if (Object.hasOwn(EXACT, text)) return EXACT[text];
  for (const { test, translated } of PATTERNS) {
    const found = test.exec(text);
    if (found) return translated.replace(/\{(\d+)\}/g, (_, i) => trServer(found[Number(i) + 1]));
  }
  for (const separator of [" · ", " — ", "; "]) {
    if (text.includes(separator)) return text.split(separator).map(trServer).join(separator);
  }
  return text;
}

/** Le parole fisse della consegna e dell'esito: il server le cerca in italiano nelle risposte degli
 *  agenti, chi legge le vede nella sua lingua. */
const FORMAT: [RegExp, string][] = [
  [/^(#+\s*)Consegna\b/gim, "$1Handoff"],
  [/^([\s*-]*)Fatto(\**\s*:)/gim, "$1Done$2"],
  [/^([\s*-]*)File(\**\s*:)/gim, "$1Files$2"],
  [/^([\s*-]*)Verifiche(\**\s*:)/gim, "$1Checks$2"],
  [/^([\s*-]*)Da fare(\**\s*:)/gim, "$1To do$2"],
  [/\bESITO(:\s*\**\s*)OK\b/g, "OUTCOME$1OK"],
  [/\bESITO(:\s*\**\s*)DA CORREGGERE\b/g, "OUTCOME$1TO FIX"],
];

export const trFormat = (text: string) =>
  LANG === "it" ? text : FORMAT.reduce((out, [from, to]) => out.replace(from, to), text);

/** Solo i campi con le frasi del server: mai i testi delle chat, i file o i nomi. */
const SERVER_FIELDS = new Set([
  "after", "before", "budget", "detail", "error", "evidence", "label", "last_error", "message", "reason", "reasons",
  "short", "stop_reason", "title",
]);

export function localize<T>(value: T, field = ""): T {
  if (LANG === "it") return value;
  if (typeof value === "string") return (SERVER_FIELDS.has(field) ? trServer(value) : value) as T;
  if (Array.isArray(value)) return value.map((item) => localize(item, field)) as T;
  if (value && typeof value === "object") {
    const inner = field === "reasons" ? "reason" : "";
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, localize(v, inner || k)])) as T;
  }
  return value;
}
