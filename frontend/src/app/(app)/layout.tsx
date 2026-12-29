import { AppShell } from "@/components/shell/app-shell";

/** Tutte le sezioni dell'app (non l'accesso) condividono la barra laterale. */
export default function AppLayout({ children }: LayoutProps<"/">) {
  return <AppShell>{children}</AppShell>;
}
