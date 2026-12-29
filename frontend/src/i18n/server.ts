import type { Metadata } from "next";
import { cookies, headers } from "next/headers";

import { LANG_COOKIE, pickLang, translate } from "@/i18n";

export async function serverLang() {
  return pickLang((await cookies()).get(LANG_COOKIE)?.value, (await headers()).get("accept-language"));
}

/** Il titolo della scheda del browser nella lingua di chi guarda. */
export async function pageTitle(text: string): Promise<Metadata> {
  return { title: translate(await serverLang(), text) };
}
