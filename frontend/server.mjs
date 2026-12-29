// Server di produzione dell'interfaccia: `next start` con un controllo in più sull'accesso.
//
// Senza password impostata l'app è usabile solo da questa macchina: una richiesta che arriva da
// un altro indirizzo (rete di casa) riceve 403 finché la password non c'è. Il controllo usa
// l'indirizzo della connessione, non intestazioni come x-forwarded-for che il client può
// falsificare. Lo stato della password si chiede al backend (al massimo ogni 5 secondi) e, se il
// backend non risponde, la rete resta chiusa.
import { createServer } from "node:http";

import next from "next";

const port = Number.parseInt(process.env.PORT ?? "3010", 10);
const hostname = process.env.HOST ?? "0.0.0.0";
const BACKEND_URL = process.env.BACKEND_URL ?? "http://127.0.0.1:8010";
const BACKEND_TOKEN = process.env.BACKEND_API_TOKEN ?? "";
const CACHE_MS = 5_000;
// In un container con la sua rete l'indirizzo di chi si collega è sempre quello di Docker. Se la
// porta è pubblicata solo su questo computer (docker/compose.desktop.yaml) chi arriva è locale;
// pubblicata altrove, serve la password a tutti.
const PUBLISHED_LOCALLY = process.env.ORKUZIO_PUBLISHED_ON === "127.0.0.1";

function isLocal(address) {
  if (!address) return false;
  const plain = address.startsWith("::ffff:") ? address.slice(7) : address;
  return plain === "::1" || plain.startsWith("127.");
}

let cached = { at: 0, enabled: false };

async function passwordEnabled() {
  if (Date.now() - cached.at < CACHE_MS) return cached.enabled;
  let enabled = false;
  try {
    const response = await fetch(`${BACKEND_URL}/auth/status`, {
      headers: BACKEND_TOKEN ? { authorization: `Bearer ${BACKEND_TOKEN}` } : {},
      signal: AbortSignal.timeout(3_000),
    });
    enabled = response.ok && (await response.json()).enabled === true;
  } catch {
    enabled = false; // backend giù: meglio chiudere la rete che aprirla
  }
  cached = { at: Date.now(), enabled };
  return enabled;
}

const BLOCKED = `<!doctype html><html lang="it"><head><meta charset="utf-8"><title>Accesso bloccato</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font-family:system-ui,sans-serif;background:#0b0d12;color:#e6e8ee;display:grid;place-items:center;min-height:100vh;margin:0}
main{max-width:32rem;padding:2rem;line-height:1.5}h1{font-size:1.25rem}code{background:#1b1f29;padding:.1rem .3rem;border-radius:.25rem}</style></head>
<body><main><h1>Accesso dalla rete bloccato</h1>
<p>ORKUZIO non ha ancora una password, quindi si può usare solo dal computer su cui gira.</p>
<p>Impostala da lì (<code>http://localhost:${port}</code> → Impostazioni → Accesso), poi ricarica questa pagina.</p>
<hr><h1>Network access blocked</h1>
<p lang="en">ORKUZIO has no password yet, so it can only be used on the computer it runs on. Set one there (<code>http://localhost:${port}</code> → Settings → Access), then reload this page.</p>
</main></body></html>`;

async function allowed(req) {
  return PUBLISHED_LOCALLY || isLocal(req.socket.remoteAddress) || (await passwordEnabled());
}

const app = next({ dev: false, hostname, port, dir: import.meta.dirname });
const handle = app.getRequestHandler();

await app.prepare();
const server = createServer(async (req, res) => {
  if (!(await allowed(req))) {
    res.writeHead(403, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
    res.end(BLOCKED);
    return;
  }
  await handle(req, res);
});
// Nessun upgrade (websocket) dalla rete senza password.
server.on("upgrade", async (req, socket) => {
  if (!(await allowed(req))) socket.destroy();
});
server.listen(port, hostname, () => {
  console.log(`> Interfaccia su http://${hostname}:${port} (dalla rete solo con la password impostata)`);
});
