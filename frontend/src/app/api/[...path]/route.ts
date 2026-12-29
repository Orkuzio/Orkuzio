// Proxy verso il backend FastAPI. Il browser parla solo con Next.js, così il backend resta
// su 127.0.0.1 e l'UI funziona anche aperta da un'altra macchina della LAN.
// È un route handler e non un rewrite perché il rewrite bufferizza lo stream SSE di /chat.

const BACKEND_URL = process.env.BACKEND_URL ?? "http://127.0.0.1:8010";
// Token lato server: non finisce nel bundle del browser.
const BACKEND_TOKEN = process.env.BACKEND_API_TOKEN ?? "";

// "cookie": la sessione dell'accesso con password (fase 6).
const FORWARDED_REQUEST = ["content-type", "accept", "last-event-id", "cookie"];
// "content-disposition": i file da scaricare (esportazione della memoria).
const FORWARDED_RESPONSE = ["content-type", "cache-control", "x-accel-buffering", "content-disposition"];

async function proxy(request: Request, ctx: RouteContext<"/api/[...path]">): Promise<Response> {
  const { path } = await ctx.params;
  const target = new URL(`${BACKEND_URL}/${path.map(encodeURIComponent).join("/")}`);
  target.search = new URL(request.url).search;

  const headers = new Headers();
  for (const name of FORWARDED_REQUEST) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  const auth = BACKEND_TOKEN ? `Bearer ${BACKEND_TOKEN}` : request.headers.get("authorization");
  if (auth) headers.set("authorization", auth);
  // Il backend sa che la richiesta arriva da un browser: con la password impostata serve la sessione.
  headers.set("x-aiorch-proxy", "1");
  const proto = request.headers.get("x-forwarded-proto") ?? new URL(request.url).protocol.replace(":", "");
  headers.set("x-forwarded-proto", proto);

  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      // Se il browser interrompe (pulsante Stop) chiudiamo anche la richiesta al backend.
      signal: request.signal,
      cache: "no-store",
    });
  } catch {
    return Response.json(
      { detail: `Backend non raggiungibile su ${BACKEND_URL}` },
      { status: 502 },
    );
  }

  const responseHeaders = new Headers();
  for (const name of FORWARDED_RESPONSE) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders.set(name, value);
  }
  for (const cookie of upstream.headers.getSetCookie()) responseHeaders.append("set-cookie", cookie);
  if (responseHeaders.get("content-type")?.startsWith("text/event-stream")) {
    // "no-transform" impedisce la compressione, che tratterrebbe gli eventi.
    responseHeaders.set("cache-control", "no-cache, no-transform");
  }
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
}

export { proxy as DELETE, proxy as GET, proxy as PATCH, proxy as POST, proxy as PUT };
