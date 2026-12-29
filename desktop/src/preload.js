"use strict";

const { contextBridge, ipcRenderer } = require("electron");

// Il ponte completo va solo alla pagina di stato (un file dell'app).
if (location.protocol === "file:") {
  contextBridge.exposeInMainWorld("desktop", {
    state: () => ipcRenderer.invoke("state"),
    onState: (listener) => ipcRenderer.on("state", (_event, value) => listener(value)),
    retry: () => ipcRenderer.send("retry"),
    // Gli appunti del browser chiedono la finestra in primo piano: si passa dal processo principale.
    copy: (text) => ipcRenderer.invoke("copy", text),
  });
}

// All'interfaccia locale solo l'aggiornamento. main.js ricontrolla da dove arriva la richiesta.
if (location.protocol === "http:" && location.hostname === "127.0.0.1") {
  contextBridge.exposeInMainWorld("orkuzioDesktop", {
    updateState: () => ipcRenderer.invoke("update-state"),
    update: () => ipcRenderer.invoke("update"),
    onUpdate: (listener) => {
      const handler = (_event, value) => listener(value);
      ipcRenderer.on("update", handler);
      return () => ipcRenderer.off("update", handler);
    },
  });
}
