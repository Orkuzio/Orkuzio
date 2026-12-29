import { ActivityApp } from "@/components/activity/activity-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Attività · ORKUZIO");

export default function ActivityPage() {
  return <ActivityApp />;
}
