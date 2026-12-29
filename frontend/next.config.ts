import { networkInterfaces } from "node:os";

import type { NextConfig } from "next";

// In dev Next.js blocca HMR e asset per gli host che non conosce: ammette gli IP LAN della macchina.
const lanAddresses = Object.values(networkInterfaces())
  .flat()
  .filter((net) => net && net.family === "IPv4" && !net.internal)
  .map((net) => net!.address);

// L'app desktop (desktop/scripts/stage.js) compila a parte, con un server autonomo.
const desktop = process.env.AIORCH_DESKTOP_BUILD === "1";

const nextConfig: NextConfig = {
  ...(desktop ? { output: "standalone" as const, distDir: ".next-desktop" } : {}),
  cacheComponents: true,
  partialPrefetching: true,
  // La lingua si legge da ogni richiesta: gli avvisi sulla navigazione istantanea non servono.
  experimental: { instantInsights: { validationLevel: "manual-warning" } },
  // Non nel pacchetto desktop: ci finirebbero gli indirizzi di chi lo compila.
  allowedDevOrigins: desktop ? [] : lanAddresses,
  // Le chiamate al backend passano da src/app/api/[...path]/route.ts.
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
