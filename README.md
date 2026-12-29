<p align="center">
  <img src="frontend/public/brand/orco-coordina.svg" width="420" alt="The ORKUZIO mascot coordinating three agents">
</p>

# ORKUZIO

A personal AI assistant that runs on your computer. It uses local models (Ollama) first, cloud models
when you allow them, and it remembers what matters.

- **Chat** with local and cloud models. In **Auto** mode it starts from a light model that suits the
  request and moves up only when the answer is not good enough.
- **Work on your projects:** it searches and reads the code, proposes changes as diffs that you approve,
  and runs commands and tests in an isolated Docker sandbox.
- **Work table:** a coordinator splits a request among specialised agents, who work, review each other
  and hand you a summary.
- **Long-term memory** that you can read, correct, export and delete.
- **Also:** scheduled routines, images and video with ComfyUI, external services over MCP, VS Code
  integration, and one computer lending its GPU and models to others.

Workspaces are *local only* by default: their content does not go to remote models. Files change only
when you apply a proposed change, unless you turn on automatic apply for a project.

The interface is in English and Italian. Website and guides: [orkuzio.com](https://orkuzio.com).

<p align="center">
  <a href="https://www.youtube.com/watch?v=K0t_WHFyixE"><img src="docs/demo.jpg" width="640" alt="Watch the demo on YouTube: a team of local AI agents fixes a failing test"></a>
</p>

One failing test, one request: [watch the one-minute demo](https://www.youtube.com/watch?v=K0t_WHFyixE).

## Install

**You need** Docker with Compose. [Ollama](https://ollama.com) is optional but recommended: it runs the
local models. An NVIDIA GPU makes them much faster.

### Linux and WSL2, with Docker

```bash
git clone https://github.com/Orkuzio/Orkuzio.git orkuzio
cd orkuzio
./install.sh
```

If Docker is missing, the script offers to install it on Ubuntu, Mint and their derivatives. Python,
Node.js and the databases live in the containers. When it finishes, ORKUZIO opens in the browser, and a
short guide helps you choose a model.

Manage it with the `orkuzio` command:

| Command | What it does |
|---|---|
| `orkuzio open` | Opens it in the browser |
| `orkuzio start` / `orkuzio stop` | Starts or stops it |
| `orkuzio status` / `orkuzio logs` | Shows the state of the services, or their logs |
| `orkuzio update` | Saves a copy of the database, then installs the latest version |
| `orkuzio dictation` | Downloads the voice dictation model |
| `orkuzio uninstall` | Removes ORKUZIO and keeps your data |

### Desktop app for Windows and Linux

Download the `.exe` installer or the `.AppImage` from the
[releases page](https://github.com/Orkuzio/Orkuzio/releases). The app starts the services for
you and tells you if something is missing: besides Docker it needs
[uv](https://docs.astral.sh/uv/) and git. The packages are not signed yet, so Windows may show a warning.
Details in [desktop/README.md](desktop/README.md).

## Documentation

| | |
|---|---|
| [User guide](docs/USER_GUIDE.md) | What each feature does and how to use it |
| [Technical documentation](docs/DOCUMENTATION.md) | Architecture, data, installation, configuration, security, development |
| [Runtime map](docs/RUNTIME_MAP.md) | How an agent runs, from the request to the answer |
| [Changelog](CHANGELOG.md) | What changes in each version |
| [Roadmap](ROADMAP.md) | What is planned |
| Benchmarks | Local models at [calling tools](docs/BENCHMARK_TOOLS.md) and [editing code](docs/BENCHMARK_EDITS.md), [specialists](docs/BENCHMARK_SPECIALISTS.md), [the work table](docs/BENCHMARK_TEAM.md), [a real project](docs/BENCHMARK_REAL.md) |

## Working on the code

You need Docker, [uv](https://docs.astral.sh/uv/), Python 3.12, Node.js 22 and a reachable Ollama.

```bash
cp .env.example .env            # first time only
make up                         # Postgres :5452, Qdrant :6333
(cd backend && uv sync)         # first time only
(cd frontend && npm install)    # first time only
make migrate
make backend                    # API  http://127.0.0.1:8010  (OpenAPI at /docs)
make frontend                   # UI   http://localhost:3010
```

`make check` runs lint, types and tests for backend and frontend. The backend tests use an in-memory
database and a fake provider, so they need neither Ollama nor the databases; the few that use Docker are
skipped without it.

```text
backend/     FastAPI API, agent runtime, database migrations, tests
frontend/    Next.js interface and end-to-end tests
desktop/     Electron app for Windows and Linux
docker/      images and Compose files used by install.sh
docs/        documentation
examples/    small projects with deliberate bugs, to try the agents and run the benchmarks
skills/      instructions the specialists can use, in Markdown
evals/       questions with expected answers, to measure search and memory
```

Code comments and commit messages are in Italian, and so are the source strings of the interface: the
English text is in `frontend/src/i18n/`. Conventions and running it as system services are in the
[technical documentation](docs/DOCUMENTATION.md#11-development).

Internal names still use the project's first name, AI Orchestrator: settings start with `AIORCH_` and
services with `aiorch-`.

## Community

- **Questions and ideas:** [Discussions](https://github.com/Orkuzio/Orkuzio/discussions).
- **Something does not work:** [open an issue](https://github.com/Orkuzio/Orkuzio/issues/new/choose).
- **Security problems:** in private, as explained in [SECURITY.md](SECURITY.md).
- **Anything else:** [info@orkuzio.com](mailto:info@orkuzio.com).
- **Want to help?** Start from [CONTRIBUTING.md](CONTRIBUTING.md). Everyone follows the [code of conduct](CODE_OF_CONDUCT.md).

## License

Copyright 2026 Emanuele De Marchis.

- **Code, installers and examples:** [Apache License 2.0](LICENSE).
- **Documentation:** [CC BY 4.0](docs/LICENSE.md).
- **Name, logo, mascot, app icons and screenshots:** all rights reserved, with the permitted uses listed
  in [TRADEMARKS.md](TRADEMARKS.md).
- **Third-party libraries, interface icons and fonts:** their own licenses, in
  [THIRD_PARTY.md](THIRD_PARTY.md).

Language and image models are not part of the project and have their own licenses.
