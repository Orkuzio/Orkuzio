import { SetupApp } from "@/components/setup/setup-app";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Benvenuto · ORKUZIO");

export default function WelcomePage() {
  return <SetupApp />;
}
