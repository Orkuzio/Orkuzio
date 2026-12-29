"use client";

import { Segmented } from "@/components/ui/segmented";
import { tr } from "@/i18n";
import { setMode, useMode } from "@/lib/mode";

/** Base / Esperto, in fondo alla barra laterale e al menu delle impostazioni. */
export function ModeSwitch() {
  return (
    <Segmented
      label={tr("Quanto mostrare")}
      value={useMode()}
      onChange={setMode}
      className="flex w-full text-sm *:flex-1 *:justify-center"
      options={[
        { value: "base", label: tr("Base"), hint: tr("Solo le funzioni di tutti i giorni") },
        { value: "expert", label: tr("Esperto"), hint: tr("Anche routine, traccia, video e impostazioni avanzate") },
      ]}
    />
  );
}
