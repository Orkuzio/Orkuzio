#!/usr/bin/env bash
# Test sul Postgres vero: un container usa e getta, in memoria, con le migrazioni applicate.
# Non tocca il database dell'applicazione.
set -euo pipefail
cd "$(dirname "$0")/../backend"

name="aiorch-test-pg-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=test -p 127.0.0.1::5432 \
  --tmpfs /var/lib/postgresql/data postgres:17 >/dev/null

# Con -h: il server provvisorio dell'inizializzazione ascolta solo sul socket.
for _ in $(seq 60); do
  docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres && break
  sleep 0.5
done

port="$(docker port "$name" 5432/tcp | head -1 | sed 's/.*://')"
export AIORCH_DATABASE_URL="postgresql+asyncpg://postgres:test@127.0.0.1:$port/postgres"
export AIORCH_TEST_POSTGRES_URL="$AIORCH_DATABASE_URL"
.venv/bin/alembic upgrade head
.venv/bin/pytest -q -m postgres tests/postgres "$@"
