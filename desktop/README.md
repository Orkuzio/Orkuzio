# Desktop app (Windows and Linux)

An Electron window that starts the services on the computer and shows the interface. If a requirement is missing, it says
which one and how to install it.

## What you need to use it

Docker (with Compose, running), [uv](https://docs.astral.sh/uv/) and git. Ollama is optional, and not needed on host nodes,
which use a server's models. Node is not needed: Electron brings its own. The first start needs a network connection and a
few minutes (Docker images, Python and libraries).

## Building

Run `npm install` in `frontend/` and in `desktop/`, then from `desktop/`:

```bash
npm test              # requirement checks and configuration
npm run stage         # collects the backend and the built interface in stage/
npm start             # starts the app from the sources (after stage)
npm run dist:linux    # dist/ORKUZIO-<version>.AppImage
npm run dist:win      # .exe installer: run it on Windows
```

The Windows installer must be built on Windows, because the built interface contains native modules of the system that builds
it.

## How it behaves

- If the services are already running on 8010 and 3010 (installation from the repository), it only opens the window.
- Otherwise it starts its own Docker project `aiorch-desktop` (Postgres on 5462, Qdrant on 6343), the backend on
  `127.0.0.1:8010` and the interface on `127.0.0.1:3010`. Only model sharing (port 8020) is exposed to the network, if you turn
  it on.
- Data, encryption key, Python environment and logs (`logs/`) are in the user's data folder (`~/.config/ORKUZIO`, on Windows
  `%APPDATA%\ORKUZIO`; those who already had the app under its old name keep using their `AI Orchestrator` folder).
- On first start it also downloads the dictation model (Whisper "small", about 460 MB) into the data folder: speech is
  transcribed on this computer. Without a network the app starts anyway, without dictation, and tries again next time.
- Closing the window stops interface, backend and containers; the data stays.

## Updates

The app looks for new versions among the [ORKUZIO releases](https://github.com/emanueledemarchis/Orkuzio/releases) and offers
them. With one click it downloads the file, checks its fingerprint, stops the services, installs and reopens. On the first start
of each new version, before changing the database, it saves a copy in `backups/` in the data folder (the last three are kept).

To publish a version: update `version` in `desktop/package.json`, write what is new in [CHANGELOG.md](../CHANGELOG.md), then:

```bash
git tag v0.4.0 && git push origin v0.4.0
```

[Release](../.github/workflows/release.yml) builds Windows and Linux and publishes only when all the files are there. A published
version is never changed: if it has a defect, a newer one is made.

## What is missing

- On Windows, installing and using the app have been tried, but not an update yet.
- The backup before a reset uses `scripts/backup.sh`, which is not in the app: a reset with a backup is refused.
- The packages are not signed: Windows may show a warning.

Ports and project name can be changed with `AIORCH_DESKTOP_API_PORT`, `…_UI_PORT`, `…_PG_PORT`, `…_QDRANT_PORT` and `…_PROJECT`.
