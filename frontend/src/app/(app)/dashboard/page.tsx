import { DashboardApp } from "@/components/dashboard/dashboard-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Dashboard · ORKUZIO");

export default function DashboardPage() {
  return <DashboardApp />;
}
