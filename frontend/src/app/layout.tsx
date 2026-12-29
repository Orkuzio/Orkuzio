import type { Metadata } from "next";
import { Geist_Mono, Instrument_Sans } from "next/font/google";
import { ConfirmProvider } from "@/components/ui/confirm";
import { EmergencyBanner } from "@/components/ui/emergency-banner";
import { translate } from "@/i18n";
import { LanguageGate } from "@/i18n/gate";
import { serverLang } from "@/i18n/server";

import "./globals.css";

const sans = Instrument_Sans({
  variable: "--font-instrument",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

// La lingua si legge dalla richiesta: niente guscio statico, il server risponde in locale.
export const instant = false;

export async function generateMetadata(): Promise<Metadata> {
  return {
    title: "ORKUZIO",
    description: translate(await serverLang(), "Assistente AI personale con memoria e modelli locali"),
  };
}

export default async function RootLayout({ children }: LayoutProps<"/">) {
  const lang = await serverLang();
  const app = (
    <ConfirmProvider>
      <EmergencyBanner />
      {children}
    </ConfirmProvider>
  );
  return (
    <html lang={lang} className={`dark ${sans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="h-full">
        {lang === "it" ? app : <LanguageGate>{app}</LanguageGate>}
      </body>
    </html>
  );
}
