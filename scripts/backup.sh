#!/usr/bin/env bash
# Backup completo dell'orchestratore (piano, fase 6):
#   - Postgres (pg_dump compresso) dal container di docker compose;
#   - Qdrant: uno snapshot per collezione (vettori di indice, conversazioni, ricordi, commit);
#   - data/: allegati, chiave di cifratura delle API key e chiave delle sessioni.
# Il backup contiene segreti (data/secret.key decifra le chiavi): resta in backups/ con
# permessi 700/600 e fuori da git. Tiene gli ultimi $BACKUP_KEEP backup (default 7).
#
# Uso: ./scripts/backup.sh   (oppure: make backup)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[ -f .env ] && set -a && . ./.env && set +a

POSTGRES_USER="${POSTGRES_USER:-aiorch}"
POSTGRES_DB="${POSTGRES_DB:-aiorch}"
QDRANT_URL="${AIORCH_QDRANT_URL:-http://127.0.0.1:${QDRANT_PORT:-6333}}"
KEEP="${BACKUP_KEEP:-7}"
STAMP="$(date +%Y-%m-%d_%H%M%S)"
DEST="$ROOT/backups/$STAMP"

umask 077
mkdir -p "$DEST"
echo "Backup in $DEST"

echo "- Postgres"
# Righe per tabella e versione delle migrazioni: la prova di ripristino le confronta.
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -F $'\t' -c "
  SELECT table_name, (xpath('/row/c/text()', query_to_xml(
    format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text
  FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
  UNION ALL SELECT '#alembic', version_num FROM alembic_version" > "$DEST/.pg-counts.tsv"
docker compose exec -T postgres pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner \
  | gzip > "$DEST/postgres.sql.gz"

echo "- Qdrant"
mkdir -p "$DEST/qdrant"
collections="$(curl -fsS "$QDRANT_URL/collections" | python3 -c \
  'import json,sys; print(" ".join(c["name"] for c in json.load(sys.stdin)["result"]["collections"]))')"
: > "$DEST/.qdrant-counts.tsv"
for name in $collections; do
  printf '%s\t%s\n' "$name" "$(curl -fsS "$QDRANT_URL/collections/$name" | python3 -c \
    'import json,sys; print(json.load(sys.stdin)["result"].get("points_count") or 0)')" \
    >> "$DEST/.qdrant-counts.tsv"
  snapshot="$(curl -fsS -X POST "$QDRANT_URL/collections/$name/snapshots" | python3 -c \
    'import json,sys; print(json.load(sys.stdin)["result"]["name"])')"
  curl -fsS "$QDRANT_URL/collections/$name/snapshots/$snapshot" -o "$DEST/qdrant/$name.snapshot"
  # Lo snapshot resta anche dentro Qdrant: lo si toglie per non riempire il disco.
  curl -fsS -X DELETE "$QDRANT_URL/collections/$name/snapshots/$snapshot" > /dev/null
  echo "  $name"
done

echo "- data/"
if [ -d data ]; then
  tar -czf "$DEST/data.tar.gz" data
fi

python3 - "$DEST" <<'PY'
import json, sys
from pathlib import Path
dest = Path(sys.argv[1])
tables, version = {}, None
for line in (dest / ".pg-counts.tsv").read_text().splitlines():
    name, value = line.split("\t")
    if name == "#alembic":
        version = value
    else:
        tables[name] = int(value)
qdrant = {}
for line in (dest / ".qdrant-counts.tsv").read_text().splitlines():
    name, value = line.split("\t")
    qdrant[name] = int(value)
(dest / "counts.json").write_text(json.dumps(
    {"tables": tables, "alembic_version": version, "qdrant": qdrant}, indent=2))
for f in (".pg-counts.tsv", ".qdrant-counts.tsv"):
    (dest / f).unlink()
PY

# Integrità: checksum di ogni file (la prova di ripristino li verifica per primi).
(cd "$DEST" && find . -type f ! -name SHA256SUMS -printf '%P\n' | sort | xargs sha256sum > SHA256SUMS)

cat > "$DEST/LEGGIMI.txt" <<EOF
Backup ORKUZIO del $STAMP.
Contiene segreti (data/secret.key decifra le chiavi API salvate): non condividerlo.
Ripristino: vedi la sezione «Backup e ripristino» del README.
Prova che si ripristina davvero (container separati, niente tocca l'app): make restore-test
EOF

# Solo gli ultimi $KEEP backup.
ls -1d "$ROOT"/backups/*/ 2>/dev/null | sort | head -n -"$KEEP" | while read -r old; do
  rm -r -- "$old"
  echo "Tolto il backup vecchio $(basename "$old")"
done

du -sh "$DEST" | cut -f1 | xargs -I{} echo "Fatto: {}"
