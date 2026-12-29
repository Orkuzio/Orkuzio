#!/usr/bin/env bash
# Installa o aggiorna ORKUZIO su Linux (anche dentro WSL2). Serve solo Docker: Python, Node.js e i
# database stanno nei container. Rilanciarlo da una versione più nuova aggiorna, tenendo dati e
# configurazione.
#
# Opzioni: ./install.sh --help. Messaggi in italiano o in inglese, secondo la lingua del computer.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DIR="${XDG_DATA_HOME:-$HOME/.local/share}/orkuzio"
PROJECTS="" SANDBOX="" YES="" OPEN=1
ARGS=("$@")

case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in it*) IT=1 ;; *) IT="" ;; esac
t() { if [ -n "$IT" ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; } # italiano, inglese
usage() {
  if [ -n "$IT" ]; then cat << 'END'
Installa o aggiorna ORKUZIO su Linux (anche dentro WSL2). Serve solo Docker.

Uso: ./install.sh [opzioni]
  --projects CARTELLA   dove stanno i tuoi progetti (predefinita: ~/Projects)
  --dir CARTELLA        dove tenere dati e configurazione (predefinita: ~/.local/share/orkuzio)
  --no-sandbox          non dare a ORKUZIO l'uso di Docker (niente prova isolata dei comandi)
  --yes                 nessuna domanda: valori predefiniti
  --no-open             non aprire il browser alla fine
END
  else cat << 'END'
Installs or updates ORKUZIO on Linux (WSL2 included). It only needs Docker.

Usage: ./install.sh [options]
  --projects FOLDER     where your projects are (default: ~/Projects)
  --dir FOLDER          where to keep data and configuration (default: ~/.local/share/orkuzio)
  --no-sandbox          do not let ORKUZIO use Docker (commands are not tried in isolation)
  --yes                 no questions: use the defaults
  --no-open             do not open the browser at the end
END
  fi
}

say() { printf '%s\n' "$*"; }
step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die() { printf '\n\033[31m%s\033[0m %s\n' "$(t "Non posso continuare:" "Cannot continue:")" "$*" >&2; exit 1; }
ask() { # domanda, valore predefinito → risposta
  local answer=""
  if [ -z "$YES" ] && [ -t 0 ]; then read -r -p "  $1 [$2] " answer; fi
  printf '%s' "${answer:-$2}"
}
yes_to() { # domanda: invio vale sì
  case "$(ask "$1 $(t "(s/n)" "(y/n)")" "$(t s y)")" in [sSyY]*) return 0 ;; *) return 1 ;; esac; }

while [ $# -gt 0 ]; do
  case "$1" in
    --projects | --dir) [ $# -ge 2 ] || die "$(t "manca la cartella dopo $1" "folder missing after $1")"
      if [ "$1" = --dir ]; then DIR="$2"; else PROJECTS="$2"; fi; shift ;;
    --no-sandbox) SANDBOX=no ;;
    --yes) YES=1 ;;
    --no-open) OPEN="" ;;
    -h | --help) usage; exit 0 ;;
    *) die "$(t "opzione sconosciuta: $1 (vedi --help)" "unknown option: $1 (see --help)")" ;;
  esac
  shift
done

# ---------------------------------------------------------------- 1. computer
step "$(t "1. Controllo il computer" "1. Checking the computer")"
[ "$(uname -s)" = Linux ] || die "$(t "questo script è per Linux. Su Windows va eseguito dentro WSL2." "this script is for Linux. On Windows, run it inside WSL2.")"
[ "$(id -u)" -ne 0 ] || die "$(t "avvialo con il tuo utente, senza sudo: i progetti devono restare tuoi." "run it as your own user, without sudo: your projects must stay yours.")"
case "$(uname -m)" in x86_64 | aarch64 | arm64) ;; *) die "$(t "processore $(uname -m) non supportato (serve a 64 bit)." "unsupported processor $(uname -m) (64-bit is required).")" ;; esac
[ -f "$SRC/docker/compose.yaml" ] || die "$(t "mancano i file di ORKUZIO accanto allo script: scarica l'intera cartella." "the ORKUZIO files next to this script are missing: download the whole folder.")"
os="$(. /etc/os-release 2> /dev/null && printf '%s' "${PRETTY_NAME:-}")"
ok "${os:-Linux} ($(uname -m))"
ram=$(($(awk '/^MemTotal/ {print $2}' /proc/meminfo) / 1024 / 1024))
if [ "$ram" -lt 4 ]; then warn "$(t "Memoria: ${ram} GB. È poca: ne servono almeno 4, 16 con i modelli locali." "Memory: ${ram} GB. That is not much: you need at least 4, or 16 with local models.")"
else ok "$(t "Memoria: ${ram} GB" "Memory: ${ram} GB")"; fi

# ---------------------------------------------------------------- 2. Docker
step "$(t "2. Controllo Docker" "2. Checking Docker")"
missing=()
command -v docker > /dev/null || missing+=(docker.io)
docker compose version > /dev/null 2>&1 || missing+=(docker-compose-v2)
if [ ${#missing[@]} -gt 0 ]; then
  family="$(. /etc/os-release 2> /dev/null && printf '%s' " ${ID:-} ${ID_LIKE:-} ")"
  if command -v dpkg > /dev/null && dpkg -s docker-ce > /dev/null 2>&1; then
    missing=(docker-compose-plugin) # i pacchetti di docker.com non si mescolano con quelli di Ubuntu
  elif [[ "$family" == *" ubuntu "* ]]; then
    missing+=(docker-buildx)
  else
    die "$(t "manca Docker con Compose. Istruzioni: https://docs.docker.com/engine/install/" "Docker with Compose is missing. Instructions: https://docs.docker.com/engine/install/")"
  fi
  say "$(t "  Mancano: ${missing[*]}" "  Missing: ${missing[*]}")"
  yes_to "$(t "Li installo con apt? Serve la password di amministratore" "Install them with apt? It needs the administrator password")" || die "$(t "senza Docker ORKUZIO non può partire." "ORKUZIO cannot start without Docker.")"
  sudo apt-get update -qq
  sudo apt-get install -y "${missing[@]}"
fi
if ! docker info > /dev/null 2>&1; then
  if ! sudo docker info > /dev/null 2>&1; then
    say "$(t "  Avvio il servizio Docker (serve la password di amministratore)" "  Starting the Docker service (needs the administrator password)")"
    sudo systemctl enable --now docker 2> /dev/null || sudo service docker start || true
  fi
  if ! docker info > /dev/null 2>&1; then
    sudo docker info > /dev/null 2>&1 || die "$(t "Docker non parte. Prova: sudo systemctl status docker" "Docker does not start. Try: sudo systemctl status docker")"
    if [ -z "${ORKUZIO_REGROUPED:-}" ]; then
      say "$(t "  Il tuo utente non può usare Docker. Chi è nel gruppo «docker» può di fatto amministrare il computer." "  Your user cannot use Docker. Members of the “docker” group can in effect administer the computer.")"
      yes_to "$(t "Aggiungo $(id -un) al gruppo docker?" "Add $(id -un) to the docker group?")" || die "$(t "serve l'accesso a Docker." "access to Docker is required.")"
      sudo usermod -aG docker "$(id -un)"
      # Il gruppo nuovo vale dal prossimo accesso: qui si riparte con il gruppo già attivo.
      cmd="$(printf '%q ' env ORKUZIO_REGROUPED=1 bash "$SRC/$(basename "$0")" ${ARGS[@]+"${ARGS[@]}"})"
      exec sg docker -c "$cmd"
    fi
    die "$(t "Docker non è accessibile. Esci dalla sessione, rientra e riprova." "Docker is not accessible. Log out, log back in and try again.")"
  fi
fi
compose="$(docker compose version --short | sed 's/^v//')"
[ "$(printf '%s\n' 2.20 "$compose" | sort -V | head -1)" = 2.20 ] || die "$(t "Docker Compose $compose è vecchio: serve almeno 2.20." "Docker Compose $compose is too old: 2.20 or later is required.")"
case "$(docker info --format '{{.SecurityOptions}}')" in *rootless*) die "$(t "Docker «rootless» non è ancora supportato." "rootless Docker is not supported yet.")" ;; esac
desktop=""; [ "$(docker info --format '{{.OperatingSystem}}')" = "Docker Desktop" ] && desktop=1
ok "Docker $(docker version --format '{{.Server.Version}}'), Compose $compose${desktop:+ (Docker Desktop)}"

root="$(docker info --format '{{.DockerRootDir}}')"
[ -d "$root" ] || root=/
free=$(($(df -Pk "$root" | awk 'NR==2 {print $4}') / 1024 / 1024))
if [ "$free" -lt 8 ]; then die "$(t "servono almeno 8 GB liberi, ce ne sono $free (modelli esclusi)." "at least 8 GB of free space are needed, models excluded; you have $free.")"; fi
ok "$(t "Spazio libero: ${free} GB" "Free space: ${free} GB")"
if gpu="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2> /dev/null | head -1)" && [ -n "$gpu" ]; then ok "$(t "Scheda grafica: $gpu" "Graphics card: $gpu")"
elif [ -d /proc/driver/nvidia ]; then gpu=""; warn "$(t "La scheda NVIDIA c'è ma il suo driver non risponde: prova a riavviare il computer." "There is an NVIDIA card but its driver does not respond: try restarting the computer.")"
else gpu=""; warn "$(t "Nessuna scheda NVIDIA rilevata: i modelli locali possono essere lenti, quelli cloud no." "No NVIDIA card found: local models can be slow, cloud models are not affected.")"; fi
if curl -fsS -m 3 http://127.0.0.1:11434/api/version > /dev/null 2>&1; then ok "$(t "Ollama trovato su questo computer" "Ollama found on this computer")"
else warn "$(t "Ollama non trovato: puoi installarlo dopo (https://ollama.com) o usare modelli cloud." "Ollama not found: you can install it later (https://ollama.com) or use cloud models.")"; fi

# ---------------------------------------------------------------- 3. configurazione
step "$(t "3. Preparo la configurazione" "3. Preparing the configuration")"
mkdir -p "$DIR"; DIR="$(cd "$DIR" && pwd)"
chmod 700 "$DIR"
ENV_FILE="$DIR/.env"
saved() { [ ! -f "$ENV_FILE" ] || sed -n "s/^$1='\(.*\)'\$/\1/p" "$ENV_FILE" | tail -1; }
updating=""; [ ! -f "$ENV_FILE" ] || updating=1

[ -n "$PROJECTS" ] || PROJECTS="$(saved ORKUZIO_PROJECTS)"
[ -n "$PROJECTS" ] || PROJECTS="$(ask "$(t "Cartella dei tuoi progetti (ORKUZIO vede solo quella)" "Your projects folder (ORKUZIO sees only that one)")" "$HOME/Projects")"
PROJECTS="${PROJECTS/#\~/$HOME}"
case "$PROJECTS" in /*) ;; *) PROJECTS="$PWD/$PROJECTS" ;; esac
mkdir -p "$PROJECTS" "$DIR/data/home" "$DIR/docker" "$DIR/backups"
PROJECTS="$(cd "$PROJECTS" && pwd)"
case "$PROJECTS$DIR" in *[\'\":\$\\]*) die "$(t "le cartelle non possono contenere" "folder names cannot contain") ' \" : \$ \\" ;; esac
[ "$PROJECTS" != / ] || die "$(t "scegli una cartella, non l'intero disco." "choose a folder, not the whole disk.")"

[ -n "$SANDBOX" ] || SANDBOX="$(saved ORKUZIO_SANDBOX)"
if [ -z "$SANDBOX" ]; then
  say "$(t "  La sandbox prova i comandi in container isolati, su una copia del progetto." "  The sandbox tries commands in isolated containers, on a copy of the project.")"
  say "$(t "  Per crearli ORKUZIO deve poter usare Docker, che equivale ad amministrare il computer." "  To create them ORKUZIO needs access to Docker, which is equivalent to administering the computer.")"
  if yes_to "$(t "Attivo la sandbox?" "Turn on the sandbox?")"; then SANDBOX=yes; else SANDBOX=no; fi
fi

busy() { (exec 3<> "/dev/tcp/127.0.0.1/$1") 2> /dev/null; }
port_for() { # nome, porta preferita: quella salvata, o la prima libera
  local port; port="$(saved "$1")"
  if [ -z "$port" ]; then port="$2"; while busy "$port"; do port=$((port + 1)); done; fi
  printf '%s' "$port"
}
UI="$(port_for ORKUZIO_UI_PORT 3010)" API="$(port_for ORKUZIO_API_PORT 8010)"
PG="$(port_for ORKUZIO_PG_PORT 5472)" QD="$(port_for ORKUZIO_QDRANT_PORT 6353)"
password="$(saved ORKUZIO_DB_PASSWORD)"
[ -n "$password" ] || password="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
project="$(saved COMPOSE_PROJECT_NAME)"

files=(compose.yaml)
if [ -n "$desktop" ]; then files+=(compose.desktop.yaml); else files+=(compose.linux.yaml); fi
[ "$SANDBOX" = no ] || files+=(compose.sandbox.yaml)
release="$(sed -n 's/^  "version": "\([0-9A-Za-z.-]*\)".*/\1/p' "$SRC/desktop/package.json" | head -1)"
version="$(git -C "$SRC" rev-parse --short HEAD 2> /dev/null || printf '%s' "${release:-local}")"

write_env() {
  local list="" f
  for f in "${files[@]}"; do list="$list${list:+:}docker/$f"; done
  (
    umask 077
    cat > "$ENV_FILE.new" << END
# Configurazione di ORKUZIO, scritta da install.sh. Contiene la password del database.
COMPOSE_PROJECT_NAME='${ORKUZIO_PROJECT:-${project:-orkuzio}}'
COMPOSE_FILE='$list'
COMPOSE_PATH_SEPARATOR=':'
ORKUZIO_VERSION='$version'
ORKUZIO_RELEASE='$release'
ORKUZIO_UID='$(id -u)'
ORKUZIO_GID='$(id -g)'
ORKUZIO_DATA='$DIR/data'
ORKUZIO_PROJECTS='$PROJECTS'
ORKUZIO_SANDBOX='$SANDBOX'
ORKUZIO_DOCKER_GID='${docker_gid:-0}'
ORKUZIO_DB_PASSWORD='$password'
ORKUZIO_UI_PORT='$UI'
ORKUZIO_API_PORT='$API'
ORKUZIO_PG_PORT='$PG'
ORKUZIO_QDRANT_PORT='$QD'
END
  )
  mv "$ENV_FILE.new" "$ENV_FILE"
}
dc() { (cd "$DIR" && docker compose "$@"); }

# Prima di aggiornare: una copia del database, com'era con la versione vecchia.
if [ -n "$updating" ] && [ -n "$(dc ps -q --status running postgres 2> /dev/null)" ]; then
  copy="$DIR/backups/before-update-$(date +%Y-%m-%d_%H%M%S).sql.gz"
  (umask 077; dc exec -T postgres pg_dump -U aiorch -d aiorch --no-owner | gzip > "$copy")
  ok "$(t "Copia del database in $copy" "Copy of the database in $copy")"
fi
ok "$(t "Progetti: $PROJECTS" "Projects: $PROJECTS")"
ok "$(t "Dati: $DIR" "Data: $DIR")"

# ---------------------------------------------------------------- 4. programmi
step "$(t "4. Preparo i programmi (la prima volta servono alcuni minuti)" "4. Preparing the programs (the first time takes a few minutes)")"
cp "$SRC"/docker/compose*.yaml "$DIR/docker/"
docker_gid=0
write_env
log="$DIR/install.log"
quiet() { "$@" >> "$log" 2>&1 || { tail -25 "$log" >&2; die "$(t "vedi il registro completo in $log" "see the full log in $log")"; }; }
: > "$log"
say "$(t "  Compilo backend e interfaccia…" "  Building server and interface…")"
(cd "$DIR" && COMPOSE_FILE="$SRC/docker/compose.yaml:$SRC/docker/build.yaml" quiet docker compose --env-file "$ENV_FILE" build)
ok "$(t "Programmi pronti" "Programs ready")"
say "$(t "  Scarico i database…" "  Downloading the databases…")"
quiet dc pull --quiet postgres qdrant
ok "$(t "Database pronti" "Databases ready")"
backend_image="orkuzio/backend:$version"
if [ "$SANDBOX" != no ]; then
  # Il gruppo si legge da dentro un container: con Docker Desktop non è quello del computer.
  docker_gid="$(docker run --rm -v /var/run/docker.sock:/s "$backend_image" stat -c %g /s)"
fi
if [ -n "$gpu" ] && docker run --rm --gpus all -e NVIDIA_DRIVER_CAPABILITIES=utility "$backend_image" nvidia-smi > /dev/null 2>&1; then
  files+=(compose.gpu.yaml)
elif [ -n "$gpu" ]; then
  warn "$(t "Docker non vede la scheda grafica: Ollama la usa lo stesso, ma il Monitor non la mostra." "Docker cannot see the graphics card: Ollama still uses it, but the Monitor does not show it.")"
  say "$(t "    Per mostrarla: installa «nvidia-container-toolkit» e rilancia questo script." "    To show it: install “nvidia-container-toolkit” and run this script again.")"
fi
write_env

# ---------------------------------------------------------------- 5. avvio
step "$(t "5. Avvio ORKUZIO" "5. Starting ORKUZIO")"
if ! dc up -d --wait --remove-orphans >> "$log" 2>&1; then
  dc logs --tail 30 backend frontend >&2 || true
  die "$(t "un servizio non è partito. Registro: $log" "a service did not start. Log: $log")"
fi
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.local/share/icons"
sed "s|^DIR=.*|DIR='$DIR'|" "$SRC/docker/orkuzio" > "$HOME/.local/bin/orkuzio.new"
chmod +x "$HOME/.local/bin/orkuzio.new"
# Sostituito, non riscritto: può essere lui («orkuzio update») ad aver lanciato questo script.
mv "$HOME/.local/bin/orkuzio.new" "$HOME/.local/bin/orkuzio"
cp "$SRC/desktop/build/icon.png" "$HOME/.local/share/icons/orkuzio.png" 2> /dev/null || true
cat > "$HOME/.local/share/applications/orkuzio.desktop" << END
[Desktop Entry]
Type=Application
Name=ORKUZIO
Comment=AI assistant with local and cloud models
Comment[it]=Assistente AI con modelli locali e cloud
Exec="$HOME/.local/bin/orkuzio" open
Icon=$HOME/.local/share/icons/orkuzio.png
Categories=Development;
END
# Le immagini delle versioni precedenti occupano spazio e non servono più.
for image in backend frontend; do
  docker images "orkuzio/$image" --format '{{.Repository}}:{{.Tag}}' | grep -vx "orkuzio/$image:$version" \
    | xargs -r docker rmi > /dev/null 2>&1 || true
done
url="http://localhost:$UI"
step "$(t "ORKUZIO è pronto: $url" "ORKUZIO is ready: $url")"
[ "$UI" = 3010 ] || say "$(t "  (la porta 3010 era occupata)" "  (port 3010 was busy)")"
say "$(t "  Riparte da solo con il computer e si apre anche dal menu delle applicazioni." "  It restarts with the computer and is also in the applications menu.")"
say "  $(t "Comandi" "Commands"): orkuzio open · status · stop · start · logs · update · dictation · uninstall"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) say "$(t "  («orkuzio» sarà disponibile nei terminali dal prossimo accesso)" "  (“orkuzio” will be available in terminals after your next login)")" ;; esac
say "$(t "  I modelli si scelgono dall'app: Impostazioni → Provider di modelli." "  Choose your models in the app: Settings → Model providers.")"
if [ -n "$OPEN" ]; then "$HOME/.local/bin/orkuzio" open; fi
