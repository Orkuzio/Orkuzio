"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { HostCloud } from "@/components/settings/host-cloud";
import { NoModels } from "@/components/setup/no-models";
import { nodeApi, type NodeInfo, setupApi } from "@/lib/api";
import { tr } from "@/i18n";

const BOX = "flex flex-col gap-3 rounded-lg border border-border bg-card p-3";

/** Server: condivide i modelli di questo computer. Host: usa quelli di un server. */
export function NodeSection() {
  const router = useRouter();
  const [node, setNode] = useState<NodeInfo | null>(null);
  const [profile, setProfile] = useState<"server" | "host" | null>(null);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [fresh, setFresh] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    nodeApi.get().then(setNode, (e: Error) => setError(e.message));
  }, []);

  async function run(action: () => Promise<NodeInfo>, reload = false) {
    setError(null);
    setBusy(true);
    try {
      const result = await action();
      setNode(result);
      if (result.token) setFresh(result.token);
      // Cambiando profilo cambiano le voci delle impostazioni e l'elenco dei modelli.
      if (reload) window.location.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  /** Senza il server può non restare nessun modello: allora si apre la guida per sceglierli. */
  async function disconnect() {
    const result = await nodeApi.disconnect();
    const left = await setupApi.get().catch(() => null);
    if (left && !left.local_models.length && !left.cloud_models.length) router.push("/benvenuto");
    else window.location.reload();
    return result;
  }

  if (!node) return error ? <p className="text-sm text-destructive">{error}</p> : null;
  const shown = node.role === "host" ? "host" : (profile ?? "server");
  return (
    <section className="flex flex-col gap-4 text-sm">
      <div className="flex gap-2" role="group" aria-label={tr("Profilo del nodo")}>
        {(["server", "host"] as const).map((value) => (
          <Button
            key={value}
            size="sm"
            variant={shown === value ? "default" : "outline"}
            aria-pressed={shown === value}
            disabled={node.role === "host" && value === "server"}
            onClick={() => setProfile(value)}
          >
            {value === "server" ? tr("Nodo server") : tr("Nodo host")}
          </Button>
        ))}
      </div>
      {error ? <p className="text-destructive">{error}</p> : null}

      {shown === "server" ? (
        <>
          <p className="text-muted-foreground">{tr("Presta la GPU e i modelli di questo computer ad altri. Gli host usano solo i modelli: non vedono file, chat né impostazioni, e non possono scaricare o cancellare modelli. I modelli cloud restano esclusi finché non li concedi a un host.")}</p>
          <NoModels />
          <div className={BOX}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="mr-auto font-medium">
                {node.sharing ? tr("Condivisione attiva") : tr("Condivisione spenta")}
              </span>
              <Button
                size="sm"
                variant={node.sharing ? "ghost" : "default"}
                disabled={busy}
                onClick={() => void run(() => nodeApi.share(!node.sharing))}
              >
                {node.sharing ? tr("Spegni") : tr("Condividi i modelli")}
              </Button>
            </div>
            {node.sharing ? (
              <>
                <div>
                  <p className="text-muted-foreground">{tr("Endpoint sulla stessa rete o VPN:")}</p>
                  {(node.addresses.length ? node.addresses : [`http://indirizzo-del-server:${node.port}`]).map((a) => (
                    <code key={a} className="block select-all">
                      {a}
                    </code>
                  ))}
                </div>
                <p className="text-muted-foreground">{tr("Da internet serve HTTPS: metti un tunnel (Tailscale Funnel, Cloudflare Tunnel) o un reverse proxy davanti alla porta")}{" "}{node.port}{tr(". Senza, il token viaggia in chiaro.")}</p>
              </>
            ) : null}
          </div>

          <div className={BOX}>
            <p className="font-medium">{tr("Host autorizzati")}</p>
            {node.hosts.length === 0 ? <p className="text-muted-foreground">{tr("Nessuno.")}</p> : null}
            {node.hosts.map((host) => (
              <div key={host.id} className="flex flex-col gap-2 border-t border-border pt-3">
                <div className="flex items-center gap-2">
                  <span className="mr-auto font-medium">{host.name}</span>
                  <Button size="sm" variant="ghost" onClick={() => void run(() => nodeApi.removeHost(host.id))}>{tr("Revoca")}</Button>
                </div>
                <HostCloud
                  host={host}
                  models={node.cloud_models}
                  busy={busy}
                  onSave={(cloud) => void run(() => nodeApi.setCloud(host.id, cloud))}
                />
              </div>
            ))}
            <div className="flex flex-wrap gap-2">
              <Input className="w-56" placeholder={tr("Nome del nuovo host")} aria-label={tr("Nome del nuovo host")} value={name} onChange={(e) => setName(e.target.value)} />
              <Button size="sm" disabled={!name.trim() || busy} onClick={() => void run(() => nodeApi.addHost(name)).then(() => setName(""))}>{tr("Crea il token")}</Button>
            </div>
            {fresh ? (
              <div>
                <p className="font-medium">{tr("Token del nuovo host (si vede solo adesso)")}</p>
                <code className="break-all select-all">{fresh}</code>
              </div>
            ) : null}
          </div>
        </>
      ) : (
        <>
          <p className="text-muted-foreground">{tr("Usa la GPU e i modelli di un nodo server. Workspace, file, chat e memoria restano su questo computer; il testo che il modello deve leggere passa dal server. I modelli cloud si aggiungono qui, con le proprie chiavi, da «Provider di modelli». Se il server ne concede di suoi, compaiono in «Cloud del server»: i workspace «solo locale» non li usano.")}</p>
          {node.role === "host" ? (
            <div className={BOX}>
              <p>{tr("Collegato a")}{" "}<code>{node.server_url}</code>
              </p>
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(nodeApi.refresh, true)}>{tr("Aggiorna i modelli del server")}</Button>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(disconnect)}>{tr("Scollega e torna autonomo")}</Button>
              </div>
            </div>
          ) : null}
          <div className={BOX}>
            <p className="font-medium">{node.role === "host" ? tr("Cambia server o token") : tr("Collega a un server")}</p>
            <Input placeholder="http://192.168.1.20:8020 oppure https://…" aria-label={tr("Endpoint del server")} value={url} onChange={(e) => setUrl(e.target.value)} />
            <Input type="password" autoComplete="off" placeholder={tr("Token di accesso")} aria-label={tr("Token di accesso")} value={token} onChange={(e) => setToken(e.target.value)} />
            <Button size="sm" className="self-start" disabled={!url.trim() || !token.trim() || busy} onClick={() => void run(() => nodeApi.connect(url, token), true)}>{tr("Collega")}</Button>
          </div>
        </>
      )}
    </section>
  );
}
