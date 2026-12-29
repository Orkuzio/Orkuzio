import { TraceApp } from "@/components/trace/trace-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Traccia · ORKUZIO");

export default function TracePage() {
  return <TraceApp />;
}
