import { MonitorApp } from "@/components/monitor/monitor-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Monitor · ORKUZIO");

export default function MonitorPage() {
  return <MonitorApp />;
}
