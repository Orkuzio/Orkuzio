import { RoutinesApp } from "@/components/routines/routines-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Routine · ORKUZIO");

export default function RoutinesPage() {
  return <RoutinesApp />;
}
