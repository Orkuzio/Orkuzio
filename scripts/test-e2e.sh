#!/usr/bin/env bash
# Test nel browser su un'installazione a parte: database, indice, dati e interfaccia compilata
# tutti temporanei, con due progetti di esempio. I dati dell'applicazione non vengono toccati.
# Serve Docker; Ollama, se c'è, permette di creare anche una chat e un lavoro al tavolo.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d -t aiorch-e2e.XXXXXX)"
pg="aiorch-e2e-pg-$$" qdrant="aiorch-e2e-qdrant-$$"
pids=()
cleanup() {
  for p in "${pids[@]}"; do kill -- "-$p" 2>/dev/null || true; done
  docker rm -f "$pg" "$qdrant" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

docker run -d --rm --name "$pg" -e POSTGRES_PASSWORD=test -p 127.0.0.1::5432 \
  --tmpfs /var/lib/postgresql/data postgres:17 >/dev/null
docker run -d --rm --name "$qdrant" -p 127.0.0.1::6333 qdrant/qdrant:latest >/dev/null
for _ in $(seq 60); do
  docker exec "$pg" pg_isready -q -h 127.0.0.1 -U postgres && break
  sleep 0.5
done
port_of() { docker port "$1" "$2/tcp" | head -1 | sed 's/.*://'; }
free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("", 0)); print(s.getsockname()[1])'; }
api="$(free_port)" ui="$(free_port)"

mkdir -p "$tmp/data" "$tmp/progetti" "$tmp/frontend"
cp -a "$repo/examples/energy-demo" "$repo/examples/sandbox-demo" "$tmp/progetti/"
tar -C "$repo/frontend" --exclude=.next --exclude='.env*' --exclude=e2e/.auth \
  --exclude=test-results -cf - . | tar -C "$tmp/frontend" -xf -

export AIORCH_DATABASE_URL="postgresql+asyncpg://postgres:test@127.0.0.1:$(port_of "$pg" 5432)/postgres"
export AIORCH_QDRANT_URL="http://127.0.0.1:$(port_of "$qdrant" 6333)"
export AIORCH_DATA_DIR="$tmp/data"
export AIORCH_WORKSPACE_ROOTS="[\"$tmp/progetti\"]"
export AIORCH_API_TOKEN="" BACKEND_API_TOKEN=""
export AIORCH_CORS_ORIGINS="[\"http://localhost:$ui\"]"

(cd "$repo/backend" && .venv/bin/alembic upgrade head >/dev/null 2>&1)
(cd "$tmp/frontend" && npm run build >"$tmp/build.log" 2>&1) || { tail -30 "$tmp/build.log"; exit 1; }

# setsid: ognuno nel suo gruppo, per chiudere anche i processi figli.
cd "$repo/backend"
setsid .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$api" --no-access-log \
  >"$tmp/backend.log" 2>&1 &
pids+=($!)
cd "$tmp/frontend"
# `npm run start` (server.mjs), non `next start`: è lui che chiude l'app alla rete senza password.
BACKEND_URL="http://127.0.0.1:$api" PORT="$ui" setsid npm run start >"$tmp/frontend.log" 2>&1 &
pids+=($!)
curl -sf --retry 60 --retry-delay 1 --retry-all-errors -o /dev/null "http://127.0.0.1:$api/health"
curl -sf --retry 60 --retry-delay 1 --retry-all-errors -o /dev/null "http://127.0.0.1:$ui/"

python3 "$repo/scripts/e2e-seed.py" "http://127.0.0.1:$ui/api" "$tmp/progetti"
E2E_BASE_URL="http://localhost:$ui" npx playwright test "$@"
