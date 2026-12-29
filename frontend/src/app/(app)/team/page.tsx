import { TeamApp } from "@/components/team/team-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Tavolo di lavoro · ORKUZIO");

export default function TeamPage() {
  return <TeamApp />;
}
