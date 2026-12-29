#!/usr/bin/env bash
# Prova di ripristino di un backup, in un ambiente isolato (roadmap, affidabilità dei dati).
#
# Non tocca l'app né i suoi dati: avvia un Postgres e un Qdrant *separati* (container temporanei
# su porte libere, dati in memoria, immagini già presenti: niente download), ci ripristina il
# backup, estrae data/ in una cartella temporanea e controlla:
#   1. integrità dei file (SHA256SUMS, gzip, tar);
#   2. righe per tabella, punti per collezione e versione delle migrazioni rispetto al backup;
#   3. che la secret.key del backup decifri i segreti salvati nel database (senza mostrarli).
# Misura il tempo e scrive il rapporto in backups/<data>/RESTORE_TEST.md e in
# docs/RESTORE_TEST.md (ultima prova). Alla fine toglie container e file temporanei.
#
# Uso: ./scripts/restore-test.sh [backups/<data>]   (oppure: make restore-test; default l'ultimo)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
BACKUP="${1:-$(ls -1d "$ROOT"/backups/*/ 2>/dev/null | sort | tail -1)}"
BACKUP="${BACKUP%/}"
[ -d "$BACKUP" ] || { echo "Nessun backup da provare (make backup)" >&2; exit 1; }
NAME="$(basename "$BACKUP")"
TAG="aiorch-restore-$$"
WORK="$(mktemp -d)"
PG_IMAGE="postgres:17"
QDRANT_IMAGE="qdrant/qdrant:latest"
started=$(date +%s)

cleanup() {
  docker rm -f "$TAG-pg" "$TAG-qdrant" > /dev/null 2>&1 || true
  rm -rf -- "$WORK"
}
trap cleanup EXIT

free_port() {
  python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}
step() { echo "- $*"; }

echo "Prova di ripristino di $NAME (isolata: l'app non viene toccata)"

# 1. Integrità.
step "integrità dei file"
if [ -f "$BACKUP/SHA256SUMS" ]; then
  (cd "$BACKUP" && sha256sum --quiet -c SHA256SUMS)
  integrity="SHA256 checksums verified"
else
  integrity="backup without SHA256SUMS (made before this check): only gzip and tar"
  echo "  nota: $integrity"
fi
gzip -t "$BACKUP/postgres.sql.gz"
[ -f "$BACKUP/data.tar.gz" ] && tar -tzf "$BACKUP/data.tar.gz" > /dev/null

# 2. Ambiente isolato.
step "Postgres e Qdrant temporanei"
for image in "$PG_IMAGE" "$QDRANT_IMAGE"; do
  docker image inspect "$image" > /dev/null 2>&1 || { echo "Manca l'immagine $image (niente download automatici)" >&2; exit 1; }
done
PG_PORT="$(free_port)"
QDRANT_PORT="$(free_port)"
docker run -d --rm --pull never --name "$TAG-pg" -e POSTGRES_USER=aiorch -e POSTGRES_PASSWORD=restore \
  -e POSTGRES_DB=aiorch -p "127.0.0.1:$PG_PORT:5432" --tmpfs /var/lib/postgresql/data "$PG_IMAGE" > /dev/null
docker run -d --rm --pull never --name "$TAG-qdrant" -p "127.0.0.1:$QDRANT_PORT:6333" \
  --tmpfs /qdrant/storage "$QDRANT_IMAGE" > /dev/null
for _ in $(seq 1 60); do
  docker exec "$TAG-pg" pg_isready -U aiorch -d aiorch > /dev/null 2>&1 && break
  sleep 1
done
for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:$QDRANT_PORT/collections" > /dev/null 2>&1 && break
  sleep 1
done

# 3. Ripristino.
t0=$(date +%s)
step "Postgres: dump"
gunzip -c "$BACKUP/postgres.sql.gz" \
  | docker exec -i "$TAG-pg" psql -q -v ON_ERROR_STOP=1 -U aiorch -d aiorch > /dev/null
pg_s=$(( $(date +%s) - t0 ))

t0=$(date +%s)
step "Qdrant: snapshot"
for snapshot in "$BACKUP"/qdrant/*.snapshot; do
  [ -e "$snapshot" ] || continue
  collection="$(basename "$snapshot" .snapshot)"
  curl -fsS -X POST "http://127.0.0.1:$QDRANT_PORT/collections/$collection/snapshots/upload?priority=snapshot" \
    -F "snapshot=@$snapshot" > /dev/null
  echo "  $collection"
done
qdrant_s=$(( $(date +%s) - t0 ))

t0=$(date +%s)
step "data/ (allegati e chiavi)"
[ -f "$BACKUP/data.tar.gz" ] && tar -xzf "$BACKUP/data.tar.gz" -C "$WORK"
data_s=$(( $(date +%s) - t0 ))

# 4. Controlli.
step "controlli"
expected=""
[ -f "$BACKUP/counts.json" ] && expected="$BACKUP/counts.json"
set +e
(cd backend && .venv/bin/python -m scripts.restore_check \
  --db "postgresql+asyncpg://aiorch:restore@127.0.0.1:$PG_PORT/aiorch" --data "$WORK/data" \
  --qdrant "http://127.0.0.1:$QDRANT_PORT" ${expected:+--expected "$expected"} --report "$WORK/report.json")
status=$?
set -e
total_s=$(( $(date +%s) - started ))

# 5. Rapporto.
python3 - "$WORK/report.json" "$BACKUP" "$NAME" "$status" "$integrity" "$pg_s" "$qdrant_s" "$data_s" "$total_s" "$expected" <<'PY'
import json, sys
from datetime import datetime
from pathlib import Path
report_path, backup, name, status, integrity, pg_s, qdrant_s, data_s, total_s, expected = sys.argv[1:]
report = json.loads(Path(report_path).read_text()) if Path(report_path).exists() else {"problems": ["checks not run"], "warnings": []}
ok = status == "0"
size = sum(f.stat().st_size for f in Path(backup).rglob("*") if f.is_file()) / 1e6
lines = [
    "# Restore test",
    "",
    f"Last test: {datetime.now():%Y-%m-%d %H:%M}, backup `{name}` ({size:.0f} MB), "
    f"outcome **{'passed' if ok else 'FAILED'}**.",
    "",
    "Done with `make restore-test` in an isolated environment (temporary Postgres and Qdrant, data/ in "
    "a temporary folder): the app and its data are not touched.",
    "",
    "| Step | Outcome |",
    "|---|---|",
    f"| Integrity | {integrity} |",
    f"| Postgres | {len(report.get('tables', {}))} tables, {sum(report.get('tables', {}).values())} rows, migrations `{report.get('alembic_version', '?')}` — {pg_s} s |",
    f"| Qdrant | {len(report.get('qdrant', {}))} collections, {sum(report.get('qdrant', {}).values())} points — {qdrant_s} s |",
    f"| data/ | extracted — {data_s} s |",
    f"| Secrets | {report.get('secrets', {}).get('ok', 0)}/{report.get('secrets', {}).get('total', 0)} decrypted with the backup's secret.key |",
    f"| Comparison with the backup | {'counts recorded by the backup' if expected else 'backup without counts (made before this check): reading only'} |",
    f"| Total time | {total_s} s (containers included) |",
    "",
]
if report.get("problems"):
    lines += ["## Problems", "", *[f"- {p}" for p in report["problems"]], ""]
if report.get("warnings"):
    lines += ["## Notes", "",
              "Small differences are normal if the app was working during the backup (the counts "
              "are taken just before the dump).", "",
              *[f"- {w}" for w in report["warnings"]], ""]
text = "\n".join(lines)
Path(backup, "RESTORE_TEST.md").write_text(text)
Path("docs/RESTORE_TEST.md").write_text(text)
print(f"{'Riuscita' if ok else 'NON riuscita'} in {total_s} s: rapporto in docs/RESTORE_TEST.md")
PY
exit "$status"
