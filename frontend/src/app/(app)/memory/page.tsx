import { MemoryApp } from "@/components/memory/memory-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Memoria · ORKUZIO");

export default function MemoryPage() {
  return <MemoryApp />;
}
