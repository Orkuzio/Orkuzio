#!/usr/bin/env bash
# Copia cifrata della chiave dei segreti (data/secret.key), da conservare FUORI da questa
# macchina (chiavetta, password manager, altro disco). Senza questa chiave le chiavi API, i
# token dei servizi MCP e delle forge salvati nel database non si decifrano: andrebbero
# reinseriti a mano. La copia è cifrata con gpg (AES256) con una passphrase che sceglie chi
# esegue lo script: senza passphrase il file non serve a nessuno.
#
# Ripristino della chiave:  gpg -d secret.key.gpg > data/secret.key && chmod 600 data/secret.key
#
# Uso: ./scripts/export-key.sh [cartella di destinazione]   (oppure: make export-key)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KEY="$ROOT/data/secret.key"
DEST="${1:-$HOME}"
[ -f "$KEY" ] || { echo "Manca $KEY" >&2; exit 1; }
command -v gpg > /dev/null || { echo "Serve gpg" >&2; exit 1; }
OUT="$DEST/aiorch-secret.key.$(date +%Y-%m-%d).gpg"
umask 077
gpg --symmetric --cipher-algo AES256 --output "$OUT" "$KEY"
echo "Copia cifrata: $OUT"
echo "Spostala fuori da questa macchina e ricorda la passphrase (gpg -d per ripristinarla)."
