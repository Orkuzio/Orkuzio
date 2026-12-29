"use strict";
// Finestra dell'app desktop: controlla i requisiti, avvia i servizi e mostra l'interfaccia.

const fs = require("node:fs");
const path = require("node:path");

const { app, BrowserWindow, clipboard, ipcMain, shell } = require("electron");

const { checkRequirements, missingRequired } = require("./requirements");
const { createUpdater } = require("./updater");
const { Stack, alreadyRunning, dataFolder, settings, withToolPath } = require("./stack");

const STATUS_PAGE = path.join(__dirname, "status.html");
const root = app.isPackaged ? path.join(process.resourcesPath, "app-stage") : path.join(__dirname, "..", "stage");

// Prima di tutto il resto: anche il blocco della seconda istanza sta in questa cartella.
app.setPath("userData", dataFolder(app.getPath("appData")));

let window = null;
let stack = null;
let busy = false;
let quitting = false;
let stopped = false;
let state = { step: "Controllo i requisiti…", requirements: [], error: "" };

function show(changes) {
  state = { ...state, ...changes };
  window?.webContents.send("state", state);
}

/** Per le prove: salva un'immagine della finestra e chiude. */
async function snapshot() {
  const shot = process.env.AIORCH_DESKTOP_SCREENSHOT;
  if (!shot) return;
  await new Promise((resolve) => setTimeout(resolve, 4_000));
  fs.writeFileSync(shot, (await window.webContents.capturePage()).toPNG());
  app.quit();
}

async function open(url) {
  await window.loadURL(url);
  await snapshot();
}

async function start() {
  if (busy) return;
  busy = true;
  try {
    show({ step: "Controllo i requisiti…", requirements: [], error: "" });
    if (await alreadyRunning(settings())) {
      await open(`http://127.0.0.1:${settings().ui}/`);
      return;
    }
    const requirements = await checkRequirements({ env: withToolPath(process.env) });
    if (missingRequired(requirements).length > 0) {
      show({ step: "", requirements });
      await snapshot();
      return;
    }
    if (!fs.existsSync(path.join(root, "frontend", "server.js"))) {
      throw new Error("Mancano i file dell'app: esegui «npm run stage» nella cartella desktop.");
    }
    show({ requirements });
    stack = new Stack({ root, dataDir: app.getPath("userData"), version: app.getVersion(), onStep: (step) => show({ step }) });
    await stack.start();
    if (!quitting) await open(stack.url);
  } catch (error) {
    await stack?.stop();
    stack = null;
    if (!quitting) show({ step: "", error: error.message });
  } finally {
    busy = false;
  }
}

const local = (url) => url.startsWith(`http://127.0.0.1:${settings().ui}/`);

let updater = null;
/** Si crea al primo uso: fuori dal pacchetto (npm start) electron-updater non ha un indirizzo. */
function updates() {
  updater ??= createUpdater({
    updater: require("electron-updater").autoUpdater,
    stop: async () => {
      quitting = true;
      await stack?.stop();
      stopped = true;
    },
    onChange: (value) => {
      // I servizi sono già fermi: se l'installazione non parte, si torna alla pagina di avvio.
      if (value.phase === "error" && stopped) {
        quitting = stopped = false;
        stack = null;
        void window?.loadFile(STATUS_PAGE).then(() => show({ step: "", error: "L'aggiornamento non è riuscito: i tuoi dati sono intatti. Premi «Riprova» per riaprire ORKUZIO." }));
      }
      window?.webContents.send("update", value);
    },
  });
  return updater;
}

/** La finestra resta sull'interfaccia locale; i link esterni si aprono nel browser. */
function guard(contents) {
  const external = (url) => /^https?:\/\//.test(url) && void shell.openExternal(url);
  contents.setWindowOpenHandler(({ url }) => {
    external(url);
    return { action: "deny" };
  });
  contents.on("will-navigate", (event, url) => {
    if (local(url)) return;
    event.preventDefault();
    external(url);
  });
}

function createWindow() {
  window = new BrowserWindow({
    width: 1280,
    height: 820,
    backgroundColor: "#17181d",
    autoHideMenuBar: true,
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true },
  });
  guard(window.webContents);
  window.on("closed", () => (window = null));
  window.webContents.once("did-finish-load", start);
  window.loadFile(STATUS_PAGE);
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (window?.isMinimized()) window.restore();
    window?.focus();
  });
  ipcMain.on("retry", (event) => {
    if (event.senderFrame.url.startsWith("file:")) start();
  });
  ipcMain.handle("state", () => state);
  ipcMain.handle("copy", async (event, text) => {
    if (event.senderFrame.url.startsWith("file:")) await clipboard.writeText(String(text));
  });
  ipcMain.handle("update-state", (event) => (local(event.senderFrame.url) && updater ? updater.state() : { phase: "idle" }));
  ipcMain.handle("update", (event) => {
    // Servizi avviati da altri (installazione dal repository): non sono di questa app.
    if (local(event.senderFrame.url) && app.isPackaged && stack) return updates().update();
  });
  app.whenReady().then(createWindow);
  app.on("window-all-closed", () => app.quit());
  app.on("before-quit", (event) => {
    quitting = true;
    if (stopped || !stack) return;
    // Anche un secondo «chiudi» (finestra e segnale insieme) aspetta la fine dell'arresto.
    event.preventDefault();
    stack.stop().finally(() => {
      stopped = true;
      app.quit();
    });
  });
  for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => app.quit());
}
