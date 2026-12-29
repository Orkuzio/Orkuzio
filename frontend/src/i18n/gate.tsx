"use client";

import { useSyncExternalStore } from "react";

const never = () => () => {};

/**
 * Il server scrive le pagine in italiano: nelle altre lingue si aspetta il browser, che conosce
 * la lingua, invece di mostrare per un attimo i testi sbagliati.
 */
export function LanguageGate({ children }: { children: React.ReactNode }) {
  return useSyncExternalStore(never, () => true, () => false) ? children : null;
}
