#!/usr/bin/env bash
# Servizi di sistema (systemd utente) per l'orchestratore in produzione (piano, evoluzione 2).
#
#   aiorch-stack     Postgres e Qdrant con docker compose
#   aiorch-backend   API su 127.0.0.1:8010 (migrazioni all'avvio, niente --reload)
#   aiorch-frontend  interfaccia compilata su :3010 (next start)
#
# Uso:
#   ./scripts/services.sh install     compila il frontend, scrive e avvia i servizi
#   ./scripts/services.sh update      ricompila il frontend e riavvia (dopo un git pull)
#   ./scripts/services.sh status      stato dei servizi
#   ./scripts/services.sh logs        log del backend e del frontend (segue)
#   ./scripts/services.sh uninstall   ferma e toglie i servizi (i dati restano)
#
# Per farli partire anche senza aver fatto login: `sudo loginctl enable-linger $USER`.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICES=(aiorch-stack aiorch-backend aiorch-frontend)

# Next.js vuole Node ≥ 20: se quello del PATH è più vecchio (es. /usr/bin/node prima di nvm),
# usa la versione di nvm più recente.
use_node() {
  local major
  major="$(node --version 2> /dev/null | sed 's/^v//; s/\..*//')"
  if [[ -n "$major" && "$major" -ge 20 ]]; then return; fi
  local candidate
  candidate="$(ls -d "$HOME"/.nvm/versions/node/v*/bin 2> /dev/null | sort -V | tail -1)"
  if [[ -n "$candidate" ]]; then
    export PATH="$candidate:$PATH"
    echo "- Uso Node $(node --version) da $candidate"
  else
    echo "Serve Node 20 o più recente (trovato: ${major:-nessuno})" >&2
    exit 1
  fi
}

need() { command -v "$1" > /dev/null || { echo "Manca «$1» nel PATH" >&2; exit 1; }; }

write_units() {
  need docker
  need node
  local node_bin docker_bin
  node_bin="$(dirname "$(command -v node)")"
  docker_bin="$(command -v docker)"
  mkdir -p "$UNITS"

  cat > "$UNITS/aiorch-stack.service" << EOF
[Unit]
Description=ORKUZIO · Postgres e Qdrant
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$ROOT
ExecStart=$docker_bin compose up -d --wait
ExecStop=$docker_bin compose stop
TimeoutStartSec=180

[Install]
WantedBy=default.target
EOF

  cat > "$UNITS/aiorch-backend.service" << EOF
[Unit]
Description=ORKUZIO · backend (API, coda dei lavori, MCP)
Requires=aiorch-stack.service
After=aiorch-stack.service

[Service]
WorkingDirectory=$ROOT/backend
Environment=PATH=$node_bin:/usr/local/bin:/usr/bin:/bin
ExecStartPre=$ROOT/backend/.venv/bin/alembic upgrade head
ExecStart=$ROOT/backend/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8010 --no-access-log
Restart=on-failure
RestartSec=5
# Ferma prima la coda: i lavori a metà tornano in coda al prossimo avvio.
TimeoutStopSec=30

[Install]
WantedBy=default.target
EOF

  cat > "$UNITS/aiorch-frontend.service" << EOF
[Unit]
Description=ORKUZIO · interfaccia
Wants=aiorch-backend.service
After=aiorch-backend.service

[Service]
WorkingDirectory=$ROOT/frontend
Environment=PATH=$node_bin:/usr/local/bin:/usr/bin:/bin
Environment=NODE_ENV=production
ExecStart=$node_bin/npm run start
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
}

build_frontend() {
  echo "- Compilo il frontend"
  (cd "$ROOT/frontend" && npm run build)
}

use_node

case "${1:-}" in
  install)
    build_frontend
    write_units
    systemctl --user daemon-reload
    systemctl --user enable --now "${SERVICES[@]}"
    systemctl --user --no-pager status "${SERVICES[@]}" | grep -E "●|Active:" || true
    if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
      echo
      echo "Partono al login. Per farli partire anche all'accensione senza login:"
      echo "  sudo loginctl enable-linger $USER"
    fi
    echo "Interfaccia su http://localhost:3010"
    ;;
  update)
    build_frontend
    systemctl --user restart aiorch-backend aiorch-frontend
    ;;
  status)
    systemctl --user --no-pager status "${SERVICES[@]}" || true
    ;;
  logs)
    journalctl --user -f -u aiorch-backend -u aiorch-frontend
    ;;
  uninstall)
    systemctl --user disable --now "${SERVICES[@]}" 2> /dev/null || true
    for s in "${SERVICES[@]}"; do rm -f "$UNITS/$s.service"; done
    systemctl --user daemon-reload
    echo "Servizi tolti (database, ricordi e allegati restano)."
    ;;
  *)
    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
    ;;
esac
