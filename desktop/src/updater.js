"use strict";
// Aggiornamento dell'app dalle Releases del repository pubblico (indirizzo in electron-builder.yml).
// Parte solo con un clic. I servizi si fermano prima di installare: l'installer sostituisce i loro file.

/** `updater`: autoUpdater di electron-updater; `stop`: ferma i servizi; `onChange`: nuovo stato. */
function createUpdater({ updater, stop, onChange = () => {} }) {
  let state = { phase: "idle" };
  let running = false;
  const show = (next) => onChange((state = next));
  /** All'interfaccia va un motivo breve («none», «download», «install»), che traduce lei. */
  const fail = (error, reason = state.phase === "installing" ? "install" : "download") => {
    if (!running) return;
    running = false;
    console.error("Aggiornamento non riuscito:", error);
    show({ phase: "error", error: reason });
  };

  updater.autoDownload = false;
  updater.autoInstallOnAppQuit = false;
  updater.on("download-progress", ({ percent }) => {
    if (state.phase === "downloading") show({ phase: "downloading", percent: Math.round(percent) });
  });
  // Gli errori arrivano anche dalle promesse: senza un ascoltatore chiuderebbero l'app.
  updater.on("error", (error) => fail(error));

  async function update() {
    if (running) return;
    running = true;
    try {
      show({ phase: "checking" });
      const found = await updater.checkForUpdates();
      if (!found?.isUpdateAvailable) return fail(new Error("nessuna versione più nuova"), "none");
      show({ phase: "downloading", percent: 0 });
      await updater.downloadUpdate(); // controlla anche l'impronta SHA-512 del file
      show({ phase: "installing" });
      await stop();
      // Senza domande (la cartella resta quella scelta) e poi riapre l'app.
      updater.quitAndInstall(true, true);
    } catch (error) {
      fail(error);
    }
  }

  return { update, state: () => state };
}

module.exports = { createUpdater };
