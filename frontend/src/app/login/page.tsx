import { Suspense } from "react";

import { LoginForm } from "@/components/settings/login-form";
import { pageTitle } from "@/i18n/server";

export const generateMetadata = () => pageTitle("Accesso · ORKUZIO");

export default function LoginPage() {
  return (
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}
