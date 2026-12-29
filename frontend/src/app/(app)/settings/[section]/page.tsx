import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { SettingsApp } from "@/components/settings/settings-app";
import { translate } from "@/i18n";
import { serverLang } from "@/i18n/server";
import { SECTIONS, type SettingsSection } from "@/components/settings/sections";

export function generateStaticParams() {
  return SECTIONS.map(({ id }) => ({ section: id }));
}

export async function generateMetadata({ params }: { params: Promise<{ section: string }> }): Promise<Metadata> {
  const { section } = await params;
  const found = SECTIONS.find((s) => s.id === section);
  return { title: `${translate(await serverLang(), found?.label ?? "Impostazioni")} · ORKUZIO` };
}

export default async function SettingsSectionPage({ params }: { params: Promise<{ section: string }> }) {
  const { section } = await params;
  if (!SECTIONS.some((s) => s.id === section)) notFound();
  return <SettingsApp section={section as SettingsSection} />;
}
