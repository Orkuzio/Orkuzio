# ORKUZIO — technical documentation

A personal AI assistant running on your own machine: chat with local and cloud models that are chosen
automatically (Auto mode), work on projects (reading, changes to approve, sandboxed commands, git), a table
of specialised agents, long-term memory that checks itself against the code, images, external services over
MCP, and routines that work on their own.

This document explains **how it is built and how to run it**. For using each feature see the
[user guide](USER_GUIDE.md).

**Contents**
1. [Overview](#1-overview)
2. [Architecture](#2-architecture)
3. [Backend components](#3-backend-components)
4. [Interface](#4-interface)
5. [Data and storage](#5-data-and-storage)
6. [Main flows](#6-main-flows)
7. [Installation and operation](#7-installation-and-operation)
8. [Configuration](#8-configuration)
9. [Security and privacy](#9-security-and-privacy)
10. [API](#10-api)
11. [Development](#11-development)
12. [Quality and tests](#12-quality-and-tests)
13. [Troubleshooting](#13-troubleshooting)
14. [Known limits](#14-known-limits)

Prompts, some error messages and markers the agents exchange are in Italian in the code. Where this document
quotes them, it gives the literal text followed by a translation.

---

## 1. Overview

| Area | What it does |
|---|---|
| **Chat** | Streamed answers from local Ollama models, OpenAI-compatible services (Gemini, OpenRouter…) and CLI agents (Claude Code). **Auto** mode starts from the lightest suitable model and climbs a ladder when the answer does not hold up. |
| **Workspace** | A project folder with its context (confirmed stack, default specialist, conventions, documents). The assistant searches, reads, proposes changes as diffs to approve, runs tests in a Docker sandbox, consults git history and opens pull requests. |
| **Specialists** | Configurable, versioned profiles (Coding, Debug, Angular, React, Java, WordPress…) with Markdown skills in `skills/`, hand-written notes and reference documents. Chosen in the chat header, by the project or from the stack. |
| **Work table** | A coordinator splits the request among agents, each tied to a specialist, in parallel where possible, with review and replanning. |
| **Memory** | Hybrid code index, recall of past conversations, long-term memory (facts, entities, relations) with review and a daily check. |
| **Images** | Generation with ComfyUI (Z-Image, SDXL, Flux) and OpenAI services; editing by instruction (Qwen-Image 2.1) and with a mask. With local models, a small Ollama model rewrites the prompt in English with more detail (for edits it only translates it), then leaves the GPU to the image. Turn it off with *Improve the prompt* (`services/chat/image_prompt.py`). |
| **Video** | Experimental. In Image mode, choosing *Video*, Wan 2.2 5B in ComfyUI generates a clip of 2–5, 10, 15 or 20 seconds (720p, or 480p at low quality) from a description or from an image, which becomes the first frame. See [Video](#video). |
| **Connected services** | MCP client for Notion, Atlassian, Slack, Linear or your own servers (OAuth included). ORKUZIO is also an MCP server. |
| **Routines** | Agents that run tasks at intervals and leave a report in chat. |
| **Operation** | Docker installation, desktop app or systemd services; persistent job queue, GPU priority, monitor, backup, reset, evaluations. |

Principles: **local first** (*local-only* workspaces send nothing out), **no changes without approval**,
**verify rather than claim** (real tests, memory checks, measured evaluations).

### Video

Beyond 5 seconds the video is made of 5-second segments. Each starts from the last frame of the previous one,
takes its colours, and is joined into a single file. Motion may change pace at the joins, because the model sees
only one frame. Each segment takes several minutes: 10 seconds at low quality take about 5 and a half minutes on
an RTX 5060 Ti.

At medium and high quality, if `upscale_models/RealESRGAN_x2plus` is present, each segment is enlarged and brought
to one and a half times its size (720p → 1080p). Seven seconds at medium quality take about 16 minutes.

ComfyUI files: `diffusion_models/wan2.2_ti2v_5B_fp16`, `text_encoders/umt5_xxl_fp8_e4m3fn_scaled`,
`vae/wan2.2_vae`, `upscale_models/RealESRGAN_x2plus` (code: `llm/images.py`).

## 2. Architecture

```
 Browser ──► Next.js 16  :3010  (interface + /api/* proxy)
                │  session cookie, x-aiorch-proxy header
                ▼
             FastAPI     127.0.0.1:8010  (API, SSE, job queue, MCP server at /mcp)
   ┌────────────┼──────────────┬──────────────┬───────────────┬──────────────┐
   ▼            ▼              ▼              ▼               ▼              ▼
PostgreSQL   Qdrant         Ollama        ComfyUI         Docker          External
 :5452       :6333          :11434        :8188           (sandbox)       services
 data,       vectors        chat and      images          agent           cloud LLMs,
 queue,      (code, chats,  embedding                     commands        MCP servers,
 memory      memories, git) models                                        web search
```

- **A single backend process** (uvicorn, async): API, SSE streaming, job queue, file watcher, MCP connections.
  There are no separate workers: the queue is in Postgres and runs in the same process, with GPU priorities.
- **The browser talks only to Next.js:** the proxy `src/app/api/[...path]/route.ts` forwards to the backend,
  which stays on `127.0.0.1`. No CORS in production.
- **Postgres and Qdrant** run in Docker; Ollama and ComfyUI are existing services on the machine.

Ports are those of an installation from the repository; `install.sh` picks free ones for the databases.

### Stack

| Layer | Technologies |
|---|---|
| Backend | Python 3.12, FastAPI (SSE), SQLAlchemy 2 async + asyncpg, Alembic, Pydantic 2, httpx, `mcp` 2.3 (server and client), `tree-sitter-language-pack`, `pypdf`, `watchfiles`, `cryptography` (Fernet), PyJWT, `nvidia-ml-py`, `psutil` |
| Frontend | Next.js 16 (App Router, Turbopack), React 19, Tailwind CSS 4, Base UI / shadcn components, lucide-react |
| Data | PostgreSQL 17, Qdrant |
| Models | Ollama (chat and `bge-m3` embeddings), ComfyUI, OpenAI-compatible services, CLI agents |
| Tools | uv, ruff, pyright, pytest-asyncio; tsc, eslint; Playwright |

## 3. Backend components

Sources in `backend/app/`.

| Module | Responsibility |
|---|---|
| `main.py` | Start-up: providers, index, memory, job queue and its handlers, watcher, MCP client, routers, MCP server at `/mcp` |
| `config.py` | Settings from `.env` (prefix `AIORCH_`) |
| `api/routes/` | Route groups (see [API](#10-api)); `deps.py` for sessions, providers, authentication |
| `runtime/` | Shared Agent Runtime, used by chat, table and routines: `capabilities` (the seven capabilities with their reasons and the tools that follow; the only resolver), `context` (system instructions and offered tools, in the same order everywhere), `models` (where Auto starts and the specialist's preferred model), `run` (`run_agent`: model-tool loop with limits and a structured result) |
| `runtime/limits.py` | Limits and usage record: Global, Run, Task, Execution and Provider levels; checks, usage, uniform reasons |
| `assistant/` | Proactive assistant, off by default: `briefing` (what needs attention, from the data, by priority), `service` (settings, generation, scheduling in the queue, briefing chat) |
| `orchestration/` | Orchestration Engine: `graph` (tasks, dependencies, added tasks, closing on budget), `lanes` (cloud in parallel, local queued per server), `assign` (the best specialist for a task), `delegate` (the chat hands a request to the table), `handoff`, `verify` (produced ≠ verified), `checkpoint` (precise resume) |
| `services/tool_calls.py` | Life cycle of external actions (receipts, uncertain outcomes, reconciliation) |
| `services/chat/` | Chat: `prompts` (system prompts), `prepare` (conversation, model ladder, attachments), `context` (project, past conversations, memory, to-dos), `auto` (where the ladder starts), `persistence`, `tools`, `images`, `summary` (context in use and *Summarize and continue*: a message with role `summary` from which the model restarts), `stream` (agent loop, escalation, SSE events) |
| `services/team/` | Table: `setup`, `planning` (the coordinator's plan), `material` (the table's documents and memory), `review` (review and replanning), `prompts`, `consent` (cloud), `runner` (execution and resume), `manager` (background jobs) |
| `services/jobs.py` | Job queue in Postgres: deduplication by key, priorities, retries with increasing waits, resume after a restart, interruption when the chat starts again |
| `services/routines.py` | Routines: next run, execution as a chat on the runtime or as a table job (`team_id`), report (final answer or summary) in the dedicated chat |
| `services/benchmark.py` | Auto ladder benchmark from real data, and suggested order |
| `services/reset.py` | Data reset by scope, with a backup first |
| `services/updates.py` | Looks for new versions among the public repository's releases |
| `services/proposals.py`, `attachments.py`, `retrieval.py` | Changes to approve; attachments (text, PDF, images); in-memory BM25 for the table's documents |
| `services/transcription.py` | Local speech to text with faster-whisper (`POST /audio/transcriptions`): the chat microphone records and the text comes back to the field to be reread; audio never leaves the machine |
| `services/project.py` | Project context (conventions, stack, documents) and specialist memory; choice of the specialist |
| `agents/` | Auto ladder (`auto.py`), choice of the starting rung and answer checks (`routing.py`), base profiles (`profiles.py`), specialists and skills (`specialists.py`), language, tool calls written as text |
| `llm/` | Providers: Ollama, OpenAI-compatible, CLI agents, images (ComfyUI and OpenAI), registry of configured providers |
| `tools/` | Agent tools and their execution; commands with an allowed list and approval |
| `indexer/` | Workspace index: tree-sitter chunks, embeddings, hybrid search, git history, conversation memory; watcher |
| `memory/` | Long-term memory: extraction, service (add, deduplicate, replace, confirm, use), daily upkeep |
| `mcp_client/` | External MCP servers: connections, OAuth, tools exposed to agents |
| `mcp_server.py` | ORKUZIO as an MCP server (workspaces, code search, reading, memories, delegation to the table and proposed changes) |
| `sharing/` | Server and host nodes: sharing models with other computers |
| `sandbox/runner.py` | Commands in a Docker container on a copy of the workspace |
| `system/` | GPU priority (`gpu.py`), hardware monitor and loaded models |
| `security/` | Password and JWT sessions, encryption of secrets, action policy and log |
| `workspace/` | Files (with `.gitignore`), safe paths, git, GitHub/GitLab pull requests |
| `evals/` | Evaluation of search, memory and answers |

### Agent tools

`project_summary`, `list_dir`, `search`, `semantic_search`, `read_file`, `propose_edit`, `create_file`,
`withdraw_edit`, `run_command`, `git_log`, `git_show`, `search_history`, `recall`, `remember`, `add_task`,
`list_tasks`, `complete_task`, `web_search`, `fetch_url`, plus the tools of connected MCP servers
(`<service>__<tool>`). Which tools an agent receives depends on its specialist's base profile
(`agents/profiles.py`) and on the workspace.

### Specialists and skills

- **Specialist** (table `specialists`, Settings → Specialists): name, description, base profile (which gives it
  its tools: Debug cannot make changes, Coding has diffs and commands…), instructions, stacks it suits, skills,
  notes and a preferred model. In Auto the ladder starts from that model if it exists and privacy and
  capabilities allow it; otherwise the reason says so. Every edit creates a **version** (the last 20 are kept and
  can be restored), and a specialist can be **cloned**. The nine defaults (General, Coding, Debug, Research,
  DevOps, Angular, React, Java, WordPress) cannot be deleted, nor can one used by a table's agents.
- **Skill:** a Markdown file in `skills/` with a header (`id`, `name`, `version`, `description`, `tools`,
  `stacks`, `triggers`), versioned in git; the log also records the file's commit. The skill's text goes into the
  instructions of the specialist that uses it.
- **Choice in chat:** the one in the header (saved in the conversation), otherwise the project's default,
  otherwise the one that suits the detected stack. The stack comes from the project files: manifests
  (`package.json`, `pom.xml`, `build.gradle(.kts)`, `composer.json`…), `package.json` dependencies
  (`@angular/core` → Angular, `react` → React, `next` → Next.js…), `.java` files → Java, `spring-boot` in the
  build → Spring Boot. The `meta` event says which specialist and why.
- **Specialist memory:** hand-picked notes and reference documents, the same for all projects. Projects never
  write to it: a project document cannot become a specialist document (409), and a project's memories,
  conventions and documents never enter another's chats (isolation tests in `tests/test_specialists.py`).
- **Mixed stack** (e.g. React and Java): the request decides, through each specialist's keywords ("Spring",
  "useEffect"…). If that is not enough, no specialist is chosen and the header offers the candidates
  (`specialist_candidates` in the `meta` event).
- **Skills per assignment:** only those whose `triggers` appear in the request (or in the table task) and whose
  `tools` the specialist has are included; the others stay out of the prompt.
- **Log:** every action records `specialist@version` and the `skill@version` used.

## 4. Interface

Sources in `frontend/src/`.

| Page | Path | Content |
|---|---|---|
| Chat | `/` | Conversations, workspace, model or Auto, specialist, attachments, microphone dictation (transcribed locally), context indicator with *Summarize and continue* (messages stay visible), Image mode, Files panel (tree, index, project, pull request), privacy padlock |
| Work table | `/team` | Sections and agents, requests to the table, agent monitor, documents, history |
| Memory | `/memory` | To review, profile, memories, knowledge graph, export |
| Trace | `/trace?r=<request>` | Timeline of a request: model steps (tokens, times, cost, GPU), tools with outcome, table agents, waits (busy GPU, user's answer), background jobs. Opens from answers (*trace*), from the log in the Monitor and from a table job |
| Dashboard | `/dashboard` | What to do now, projects, AI status, costs, history. See [below](#dashboard) |
| Quick search | `Ctrl+K` / `⌘K` | From any page (or *Search* in the sidebar): chats, tables, workspaces and sections; with text typed in, also a search in memory and adding a to-do |
| Activity | `/activity` | The assistant's briefing (if on), table jobs in progress and recent, changes to approve and recently applied (with *Undo*), external actions with an uncertain outcome (to reconcile), job queue, routines |
| Monitor | `/monitor` | GPU, CPU, RAM, loaded models, job queue, speed and costs, and *Who can write code*: by type of work (project stack) and model, how many writing tasks at the table, how many times it created changes, how many were approved by the review and how many applied, with time and spending per success. Models that did not start because of quota or errors are not counted (`GET /monitor/outcomes`) |
| Routines | `/routines` | Timed or event-driven routines (new commit, changed files), ready-made examples, execution, reports |
| Settings | `/settings/<section>` | Providers, Auto (with benchmark), specialists, index and memory, MCP services, commands and web, proactive assistant, limits and usage, images, access, updates, evaluation, reset |
| Access | `/login` | Only with a password set |

### Dashboard

- **To do now** (`GET /dashboard/alerts`, `assistant/alerts.py`): the actions waiting for the user, written as
  things to do, most urgent first. The first is a large card, at most two more are compact rows, the rest appear on
  request. They cover to-dos that are critical, overdue or due today; results contradicted by the checks; uncertain
  external actions; stuck requests; changes to approve; interrupted requests (stopped or with failed tasks:
  *Resume*, *Archive*); decisions and memories to review; and models almost always rejected in review (at least 5
  reviews, 80% negative, not the best local model). Such a model can be removed from writing code
  (`services/writer_policy.py`) and put back from the Monitor, or given another chance.
- **Below** (`GET /dashboard`): a box per project (table) with problems, pending requests and completed jobs; the AI
  status as a traffic light (ready, working, queue paused, local models unreachable), models in memory, GPU, agents
  and queue; costs for today, 7 days and the month; a history by day of what succeeded and what did not.
- **Job titles** are written in the queue by a local model (`services/run_titles.py`); until they exist, the start of
  the request is shown.
- **To-dos** have a priority (critical, high, normal, low) and an optional due date. Their order
  (`services/task_order.py`) applies in the to-do menu, for agents and in conversation context; a near due date
  raises the level.

### Sidebar

In every section (layout `app/(app)/layout.tsx`; only the access page is outside it) the sidebar stays mounted while
navigating. It lists the sections, then the workspace and the conversations, grouped by project (the chosen one
first, five per group) or by date when there are no projects. At the bottom are Settings with the connected services
and the **Basic / Expert** switch; while something is working, the emergency stop sign appears there too.

It collapses to a column of icons (Ctrl+B or the icon at the top) and widens by dragging its edge (220–440 px,
double click for 272); width and state are kept in the browser. In Settings the sidebar becomes their menu, with
*Back* at the top.

### Basic and Expert

`lib/mode.ts`. The choice applies to the whole app, is kept in the browser and changes only what is visible: nothing
stops working, and a direct link still opens the page. The app starts in Basic, which hides:
- in the sidebar, Routines and Trace (`Ctrl+K` still finds them);
- in Settings, Server and hosts (except on a connected host), Proactive assistant, Images, Evaluation and Data
  reset, and the benchmark in Auto mode;
- in chat, video generation, unless the chosen model is already a video model.

The proactive assistant and video are marked **experimental**. Protections do not depend on the mode: while chat,
table or queue are working, the emergency stop sign appears in the sidebar of every page, and in the Monitor the
button is always there, with the action log. To hide a new settings section in Basic, set `expert: true` in
`components/settings/sections.ts`.

### Languages

The interface is in Italian and English. It follows the browser's language (Italian for those who have it set, English
for everyone else) and can be changed at the bottom of the settings menu or on the access page. In the code the texts
stay in Italian inside `tr("…")`; English is in `frontend/src/i18n/en.json`, server messages in `server.en.json`.
`npm run check` and `tests/test_translations.py` report missing translations. Chat and agents answer in the language of
whoever writes.

### Brand

The name is ORKUZIO. It used to be AI Orchestrator, and services, `AIORCH_*` variables and internal identifiers still
carry that name. The logo is an ogre's head, the mascot an ogre in a jacket. The drawings are in
`frontend/public/brand/` (logo, single-colour versions, icon, three poses); the app uses
`components/brand/app-logo.tsx` and `components/brand/orco.tsx`. The mascot appears only where it says something:
`coordina` (coordinating) on first start and while the coordinator splits the work or writes the summary, `lavora`
(working) with agents at work, `dorme` (sleeping) when there is nothing to do.

Colours are in `globals.css`: graphite for backgrounds, sage green (`primary`) for brand, actions and selection, purple
(`agent`) for agents and models at work, emerald for what succeeded or is local, amber for what waits for you, costs
money or leaves the machine. The desktop app icon (`desktop/build/icon.png`) is `icona.svg` at 512 px.

Shared components are in `components/ui/` (dialogs, confirmations, tooltips, selects); API calls are in `lib/api.ts`.

## 5. Data and storage

### PostgreSQL

| Group | Tables |
|---|---|
| Conversations | `conversations`, `messages`, `attachments`, `edit_proposals`, `command_runs` |
| Configuration | `providers`, `app_settings`, `workspaces`, `mcp_servers`, `routines`, `specialists` |
| Table | `teams`, `team_sections`, `team_agents`, `team_runs`, `team_tasks` |
| Index | `indexed_files`, `index_chunks`, `indexed_turns` |
| Memory | `facts`, `entities`, `relations`, `fact_entities`, `extraction_state` |
| Work | `tasks`, `jobs`, `audit_events`, `tool_receipts` |
| Nodes | `host_usage` |

Migrations are in `backend/migrations/` (Alembic) and are applied when the service starts, or with `make migrate`.

### Qdrant

One collection per type and embedding model: `chunks_bge_m3` (code), `commits_bge_m3` (git history), `turns_bge_m3`
(past conversations), `facts_bge_m3` (memories). Changing the embedding model creates new collections and rebuilds the
index.

### Files (`data/`)

| Path | Content |
|---|---|
| `data/secret.key` | Fernet key that encrypts API keys, tokens and MCP secrets. **If the key is lost, the secrets must be entered again.** |
| `data/session.key` | Signs access sessions |
| `data/attachments/` | Attachments and generated images |
| `data/whisper/` | Speech transcription model (faster-whisper "small", about 460 MB, downloaded once) |
| `data/sandboxes/<workspace>/` | Copies of workspaces and dependencies for commands |

`data/` and `backups/` are outside git.

## 6. Main flows

### A chat request

1. `prepare_chat`: conversation, user message, model ladder (privacy, capabilities, spending cap), specialist (header,
   project or stack) with skills and notes, context (project conventions and documents, code chunks, past
   conversations, profile and memories, to-dos), tools (from the specialist's base profile and MCP services).
2. `stream_reply`: at each step the model answers or calls tools; results go back to the model until a final answer or
   the step limit.
3. In Auto, if the answer does not hold up (error, empty, too short, rejected by the checker) it moves to the next rung,
   with the user's consent before the cloud. The next model receives the tool results, not the previous model's texts or
   failed changes, which it used to copy unchanged. If a model is replaced because it cannot edit (3 failed changes), the
   proposals it made in that turn are rejected automatically too: the next one starts from the files as they were, and
   review and checks no longer see them.
4. The answer is saved with its statistics (tokens, times, GPU, cost). Queued afterwards: conversation memory, and
   extraction of memories 90 seconds after the last message.

### A code change

`propose_edit` creates a proposal with the diff: files do not change until the user approves it. Applying it saves the
previous content. *Undo* (or `POST /proposals/revert` for several changes, last to first, all or none) puts it back, only
if the file is still as the proposal left it; a created file is removed. Later reads and commands already see pending
proposals (overlay), so sandbox tests run on the corrected code.

**Withdrawing a proposal.** `withdraw_edit` rejects the last pending change on a file, even a colleague's, and restores the
overlay. Only the last one, because later ones build on earlier ones. Without it, an agent making corrections could only
add more proposals, and the review rejected work whose code was already right. CLI agents (read-only) cannot call it: they
write `RITIRA: path` ("withdraw") in the answer, or a diff that deletes a file created only among the proposals, and the
system withdraws it for them. In correction rounds the writer works in hybrid writing and has no tools: the system carries
out the reviewer's `RITIRA:` lines (or deletion diff) before starting the correction, and tells the writer.

**Finding the text.** `old_text` must be found exactly once in the file. If the exact text is missing, `replace_once` tries
again without Windows line endings, without line numbers copied from `read_file`, and ignoring indentation (which local
models often get wrong). Each applies only if the match is unique, and the new text takes the file's indentation. If nothing
is found, the error suggests the most similar lines.

### A command

`run_command` uses no shell. With Docker the command runs on a copy of the workspace with the proposals applied, with no
network and with limits on CPU (2), memory (3 GB), processes and time; commands on the allowed list start on their own.
Without Docker: only the allowed list, with approval, on the real files.

The container's filesystem is read-only: it can write only in the workspace copy, in the dependencies and in `/tmp` (in
memory, up to 1 GB). The WordPress check is an exception, since it has to copy the site.

When time runs out, or if you stop the job, the container is removed (without Docker the whole process group is closed). Only
the tail of the output is kept, read as it arrives (`tools/process.py`).

**Against wasted rounds.** Every step of an agent sends the whole context again, and that is where tokens go:
- in the sandbox the project's real path becomes `/work`, and an initial `cd` to the root is dropped, since commands already
  start there (`commands.from_root`);
- a command with shell syntax (`>`, `<<`, `|`, `;`, `&&` outside quotes) does not start, and the agent is told why
  (`commands.uses_shell`);
- after 8 commands without changing anything, successful or not, the agent must conclude (`MAX_IDLE_COMMANDS`); identical
  reads and commands with no change in between are not run again (in chat and at the table);
- at the table, the tools for to-dos, memories and history are offered only if the request mentions them
  (`capabilities.for_request`).

### The job queue

Index, conversation memory, extraction and upkeep of memories, routines and benchmarks go through the `jobs` table. A job
starts only after 20 seconds in which chat and table are idle; if the chat starts again, the job stops and goes back to the
queue. Ollama keeps the chat's model loaded for 30 minutes and the table's for 15.

### A job at the table

`services/team/manager.py` runs jobs in the background, separate from the HTTP request:
- `POST /teams/{id}/runs` starts one and sends its events;
- `GET …/runs/{run}/events?after=<seq>` reconnects (each event has a `seq`; a pending cloud question also reaches those who
  connect later);
- `POST …/runs/{run}/stop` stops it.

The detail of a running job has `live` (`seq`, phase). At shutdown jobs are interrupted and stay `running`; at start-up
`resume_all` resumes them with `execute_run(resume=True)`. Plan and results come from `team_tasks` (with `origin` and `round`
for review rounds), cloud consent and replanning from `team_runs.state`. Interrupted tasks go back to `pending` and their
pending proposals become `rejected`; the proposals of finished tasks rebuild the overlay. At most 3 resumes. The emergency
stop also stops running jobs, and with it on jobs are closed instead of resumed.

**A tailored table.** A project's table is built from the detected stack (`setup.default_team`): Leo, Max and Vera seated, the
language specialist added, the others **resting but available** (`team_agents.on_call`; those removed by the user are not).
The coordinator picks agents for the request, including resting ones, and the plan notes show the suggested table. When the
workspace changes the table adapts; `GET/POST /teams/{id}/table-proposal` proposes the differences (*Adapt the table*). In
Auto the coordinator is the fastest among those with nearly the best score; planning and total times are in `state.timings`.
If the plan fails or exceeds `PLAN_MAX_CHARS` (12,000 characters: the model is going in circles), it is tried once more with
another local model on the ladder, or with the same one if there are none, and the plan notes say so. If replanning fails
midway, the job goes to the summary with what is already done.

**Corrections to the plan, made by the code** (`services/team/planning.py`):
- `ensure_editor`: if the request describes a defect or a change and the plan has only analysis, the task of someone who
  writes is added (questions stay questions).
- `ensure_reviewer`: whoever modifies files is always reviewed. If the plan has a writer and no review after it, one is added
  from the agent in the review section. Measured in the benchmark: almost all rejected jobs were plans with only the
  programmer.
- Tried and removed (benchmark of 15 December): giving the coordinator code excerpts and the outcome of the previous attempt,
  and filling in the writers' tasks automatically (scope, criterion, original request). With longer instructions local models
  make more mistakes: 13/20 and twice the time, against 7/8 on the worst cases without them. The plan stays lean.
- Targeted review (`review.py`): *to fix* only for blocking defects (behaviour not achieved, code that does not compile or
  breaks something, changes outside the request). Tests nobody asked for, style and improvements are suggestions after an OK.
  Measured: with the broad rule there were 14 correction rounds in 20 cases, with this one 1. A request that describes a
  behaviour is compared with README and tests before saying the code is already right.
- `review_last`: a reviewer always depends on whoever modifies the files and comes after; an analysis that a writer starts from
  stays where it is.

**Tests at the end** (`sandbox/user_tests.py`, `GET/POST /teams/{id}/runs/{run}/tests`): when a job ends with changes, the
user chooses *Run the tests* or *Skip*. The command depends on the project (`npm test`, `pytest`, the PHP tests) and runs
**only in the sandbox** (Docker, a copy without network, with the pending changes). The click is the confirmation; without
Docker the button is disabled. Outcome and choice stay in `state.user_tests`. If they fail, *Have it fixed* (`POST …/fix`)
starts a job at the same table with command and output. It begins from the previous job's changes (`state.seed_run`), which
appear with its own in the *Changes* panel, in order.

**Simulation** (`simulate: true`): after the plan, `simulate_plan` works out for each task the specialist, skills, model
ladder, tools and permissions, and who will ask for the cloud. The job stays `planned` with its tasks `pending`
(`state.simulation`). `POST …/runs/{run}/execute` runs that same plan.

**Attempts** (`team_tasks.attempts`): each round of an agent on a task leaves `execution`, conversation, start, end, outcome
(`done`, `error`, `interrupted` after a restart, `stopped` with Stop) and model. A resumed task keeps its previous attempts.

**Best specialist** (`orchestration/assign.py`): an agent with a base profile (general, coding, debug, research, devops), on a
project with a suitable specialist (the default, or from stack and instruction), receives that specialist's instructions,
skills and notes for the task. This happens only if the base profile is the same, so tools and permissions stay the agent's.
The simulation shows it.

**Routines run by the table** (`routines.team_id`): the routine becomes a table job with nobody watching
(`state.unattended`). There is no cloud question (it stays off, except within the daily budget), agents act as
`routine X · agente Y`, and whatever needs confirmation does not run. If the queue resumes it, it resumes the same job
(`state.routine_job`); `resume_all` does not touch these jobs. The summary goes to the routine's chat with a link to the job.

**Handing over from the chat** (`orchestration/delegate.py`): *Hand over to the table* in the chat header starts a job with the
request (the last message, editable) and the last answer as context, at the chosen table, the first one of the same
workspace, or a new one with the default agents. A chat in a workspace can be handed over only to a table of the same
workspace. The chat receives a notice with the link and, when the job ends, the summary (`state.chat`).

**Handoffs and verification** (`orchestration/handoff.py`, `verify.py`). Every working agent closes with `## Consegna`
("handoff": done, files, checks, to do), saved in `team_tasks.handoff`. Every review is compared with the evidence, that is
the verification commands (tests, build, lint, typecheck) actually run in the job, taking the last run of each:
- `verified`: OK with successful checks;
- `approved`: OK without checks;
- `contradicted`: OK but the checks failed;
- `rejected`: asks for corrections.

What counts as evidence:
- A command counts if it **runs** a check (`php -l`, `php tests/x.php`, `npm test`, `pytest`…), not if it looks at test files
  (`ls tests/`, `grep`, `find`).
- Commands refused or not approved appear as *not run*, and those that exit with 126 or 127 (missing command or permissions)
  as *cannot run*. Neither counts.
- If a command mixing a check with something else fails (`php -l a.php && grep x a.php`), it does not count, because it is
  unclear which part failed.

The outcome goes to `team_tasks.verification` and `state.verification`, appears on the review card, and the coordinator's
summary must state it. Files proposed by several agents produce a `conflicts` event and a warning.

**Independent review** (`orchestration/review_model.py`). For each task the coordinator writes acceptance criteria (`criteria`
in the plan, `team_tasks.criteria`).
- **What the reviewer receives:** goal, criteria, handoff, diffs and files produced, and the commands run with output and exit
  code. Never the author's account.
- **Its model** is chosen in this order: privacy, capabilities, budget, a model different from the authors'; if none is allowed,
  the same one, declared as such.
- **Setting:** in the table coordinator's dialog, *Review model* (`auto-diverso`, "a different one", is the default; or `agent`;
  or a specific model).
- **Recorded** in `verification.review`: authors, reviewer, same model or not.
- **Fallback:** if the chosen model does not load, the next candidate reviews, and the verification records both the chosen one
  and the one that actually reviewed.

**Precise resume** (`orchestration/checkpoint.py`): a resumed task receives in its prompt the steps of the interrupted attempt,
from the attempt history.

**Real changes, not described ones.** A change exists only if it is a recorded proposal (`propose_edit`, `create_file`,
`propose_patch`).
- **Nudge:** an agent that can edit and closes declaring files it never proposed gets one more round in the same conversation.
- **Scope and documentation:** a writer does only what the request asks (and reports the rest) and treats README and
  documentation as the rule: if behaviour differs, the code is fixed. If a task changes documentation nobody asked for, the
  reviewer receives a warning (`prompts.docs_warning`).
- **Agents that cannot run commands** (`REVIEW_RULE_NO_COMMANDS`) judge from the diff: a test that was not run is not enough for
  *to fix*, and is reported as still to run. A test that was run and failed remains a reason. Approval without checks is stated
  in the outcome (read-only).
- **Who counts as a reviewer:** a task that depends on whoever modifies files, given to someone who does not, or to anyone if the
  instruction asks to review ("Rivedi…", *review*; not "Rivedi e correggi…", *review and fix*).
- **Review:** an OK on authors who declare files but proposed nothing is not valid. It becomes *to fix*, with the evidence that the
  authors proposed no changes, and opens a correction round.
- **Summary:** it receives, for each agent, the changes actually proposed (files and state) and how many are to approve. Without
  proposals it opens with a line written by the code, not by the model.
- **Interface:** the *Changes* panel holds all the job's diffs, with *Apply all* / *Reject all* in the order they were proposed (it
  stops at the first that fails).

**Checks and summary from the facts.**
- If a handoff declares checks ("tested", "verified") but no command ran in the job, they are marked as declared but not run
  (`handoff.checks_unverified`) and an agent that can run commands is nudged.
- The summary opens with an outcome written by the code: the review's verdict, what to fix (`state.last_review`), changes actually
  proposed, checks not run. The coordinator cannot present as done what the review says is missing.
- After a rejection, the author's correction round in Auto starts from the strongest rung available (Claude, if the cloud is
  allowed), with the others in reserve from the strongest down (`runner.correction_ladder`). If the author is rejected in every
  round without climbing, the advice on models suggests the next local rung as the start.
- Files named in the handoff that do not exist, on disk or among the proposals, are marked (`handoff.missing_files`) for whoever
  comes next. A review that cites checks when no command ran receives evidence saying so. The summary receives an excerpt of the
  real diffs and says so at the top.
- The *different* reviewer is no longer weaker than the author: if the author is the highest rung, the most capable of the others is
  chosen.
- Tool descriptions and instructions avoid examples that look like part of the project.

**Changes applied automatically** (`chat/auto_apply.py`, `workspace.settings.auto_apply`, off by default, button at the top of
the chat): when the work is done, the chat's changes are applied if all the project's tests pass in the sandbox and the goal
judge agrees. They are left to the user, with the reason, if:
- external content came in;
- lines of an existing test change, or a hidden file or folder;
- the request names a file that does not exist even after the changes (a wrong name);
- other changes are already waiting.

It is all or nothing; *Undo all* under the answer removes them together. It does not apply at the work table.

**Goal judge** (`chat/judge.py`, option `judge_goal` in `/settings/auto`, on by default; always present when changes are applied
automatically): after the tests, if the chat changed code, a second pass checks the request.
- *Facts first*, without a model: a file named in the request that is missing, a requested name that does not appear in the changed
  files, a requested function that exists only as a method.
- *Then the code:* the same model that did the work, without the conversation, takes the request one sentence at a time (at most 12)
  and then the README (16) and executes the code by hand. It sees the changed files in full and those that import them. A defect
  counts only if a second reading confirms it. A cloud model reads all the rules in a single request (not measured yet).
- *Outcome:* with a defect the model resumes, at most twice. If it disagrees and changes nothing, the answer ends with a note of what
  to check. Without a complete check (out of time, files too long, no rule about the code) the result is not a yes.
- *Measurements* (2026-12-28, bonsai-2:27b, finished jobs whose own tests were green): on 36 jobs never used to tune it, it stops 7
  of the 12 wrong ones and wrongly flags 3 of the 24 right ones, in 50 seconds on average. False alarms come mostly from requests
  about execution times, which are hard to estimate by reading. Facts alone: 8 of 47 wrong ones, none of 140 right ones.
- *Tried and discarded:* everything in one question (it nearly always approves), with reasoning (up to 5 minutes without a verdict),
  and tests written and run by the judge (often the tests were wrong).

**Real checks before the review** (`sandbox/autocheck.py`): if pending changes touch PHP files, the table runs `php -l` on them in
the sandbox (a copy of the workspace with the changes, no network) before the review starts. The result is a command run like any
other: the reviewer sees it, the verification counts it, and the card shows it as an automatic check. PHP projects use the
`sandbox_php_image` image (default `wordpress:latest`, which has php-cli); `php -l` and `vendor/bin/phpunit` are on the default
allowed list.

**Project tests** (`sandbox/autocheck.py`):
- In PHP projects, after `php -l`, the table runs with `php` the test files in `test/` or `tests/` (`*-test.php`, `*_test.php`,
  `*Test.php`, `test-*.php`, at most 5, including those only proposed). Those that need PHPUnit are skipped.
- In Node projects (a `package.json` with a real "test" script, not the one from `npm init`) it runs `npm test` in the
  `node:22-slim` sandbox. Measured in the benchmark: read-only reviewers approved changes that broke the tests.
- A test that already failed without the changes does not count. If a test breaks, the review counts as *to fix* even if the
  reviewer wrote OK, and the error goes back to the author in the correction round.
- Writers and reviewers receive **why** the tests fail (`sandbox/test_output.py`: name, file, expected and actual, syntax errors),
  not the end of the output, which with `node --test` is only the counts. If only new tests written in that job fail, the message
  says so: the writer compares the test with the request and changes only what is wrong.
- Tests run again at every review, even if the last round proposed no changes: while they fail, the OK is not valid.

**Hybrid writing** (`services/team/hybrid.py`, on with the setting `hybrid_writing` = `true` in `app_settings`; off if missing).
For editing tasks of agents in Auto:
1. the relevant code chunks are found;
2. the *architect*, the most capable model allowed on the Auto ladder (cloud if the run permits it, otherwise the highest local
   one), divides the work into small changes with the lines to replace;
3. the local *writer* (the agent's *start from*, if local) carries them out one at a time, seeing only the chunk and the
   instructions, with `php -l` at once on PHP files and a second attempt with the error;
4. what the writer cannot do, the architect writes, that chunk only;
5. the architect rereads the diff next to the changes it had asked for and fixes real errors, missing parts included (without
   fallback models; corrections that break the syntax are discarded).

If the writer returns only a copy of the lines near the chunk, the change goes back as an error. Each call has 3 minutes. The
table's review and the automatic checks follow as usual. If the plan cannot be read or produces no changes, the task runs in the
usual way. Line numbers ignore the file's final newline; if the plan points one line past the end it is corrected (or appended),
beyond that it is refused. In the task statistics, tokens are the paid ones (cloud); local ones are in
`local_tokens_in`/`local_tokens_out`.

*Spending less.* Claude is asked for *medium* reasoning for the plan and *low* for the rereading (`--effort`). The table's review
is skipped (outcome OK without calling models) when every author had the cloud rereading with nothing unresolved, syntax and checks
pass, at least one check runs the code (project tests or WordPress) and the request does not ask for a review. It is **not**
skipped when:
- the request sets a constraint or touches input validation ("cannot", "at least", "never", "only spaces", "invalid date":
  `hybrid.CONSTRAINT`), because project tests often pass without covering it (benchmark of 16 December, vue-3);
- the changes touch only test files and the request does not ask for tests (`hybrid.TEST_PATH`; angular-2: the defect was read as a
  rule and fixed in place by a test);
- the job removes or changes checks in existing tests and the request does not mention tests (`hybrid.rewritten_tests`; adding some
  does not count). The reviewer receives a warning and compares behaviour with the request and the README, not with the criteria
  written by the coordinator.

*The README as the rule.* The hybrid architect also has the rule against reading a request backwards: one that describes a
behaviour usually reports a defect, to be compared with README and tests. It receives the project's README (first 4,000
characters, `code_context.project_readme`). The coordinator receives only the sentences about the request (`readme_rules`: at least
two words or numbers in common, at most three sentences), because with the whole README it copied every rule and split the work into
more tasks (measured: from 2 to 5 on average); and only if it is a local model, because cloud consent is asked after the plan. For a
new feature (`planning.NEW_FEATURE`) it receives nothing. A request that openly asks to change a rule outweighs the README. If the
request does not mention documentation, the coordinator does not create tasks to update it.

**Code search for planning** (`orchestration/code_context.py`): given the request, a local model that sees only the file list turns it
into words to search for (what to change, a similar function to imitate, files to open); a small Italian → code dictionary adds the
obvious ones. The search is deterministic: each line found is widened to the function that contains it, files up to 130 lines go in
whole, first all the places that name the thing to change, then the best of each file, up to 28,000 characters. On the test plugin:
about 2 seconds, 7 of the 8 necessary places.

**WordPress plugin check** (`sandbox/wordpress.py`, `sandbox/wp_smoke.php`): if the workspace is a plugin (a top-level `.php` with
"Plugin Name:") and there are pending changes, after `php -l` the table installs a disposable WordPress (images `wordpress:latest` and
`mariadb:11` already present: `--pull never`, no downloads) on an internal Docker network without internet. It tries the plugin **as it
is** and **with the changes**: activation, every shortcode (run and placed in a real page), home page, dashboard and the plugin's admin
pages, with the PHP errors from the log. The test server runs without opcache, otherwise web pages would still use the *before* code.
- Only **new** problems count (messages are compared without line numbers). It takes about 7 seconds, and the outcome is evidence for
  the verification, like `php -l`.
- Required plugins ("Requires Plugins:" or `in_array('woocommerce/woocommerce.php', active_plugins)`) are activated first, if they are in
  `data/wordpress-plugins/<slug>/` (`sandbox_wp_plugins_dir`). If they are missing the check says so, because much of the code does not
  load without them.

**Table agents** (`services/team/agents_catalog.py`): *Remove from the table* sets the agent aside (`team_agents.seated = false`). It
stays in its section, dashed, receives no tasks (the coordinator does not see it) and returns with *Put back at the table*. *Delete* is
separate, asks for confirmation and cannot be undone. When you add an agent (and right after creating a section) the dialog suggests the
system agents the table lacks (Ada, Leo, Max, Dario, Vera, Rita, Otto: `GET /teams/{id}/agent-suggestions`) and *Generate*: from a
description, a local model proposes name, personality and skills, specialist and permission to edit (`POST /teams/{id}/agents/generate`;
nothing is saved until you press *Save*).

**Models in error** (`runtime/model_health.py`):
- In Auto, a local model that fails to load (including insufficient memory) is skipped for two minutes
  when another rung is available. The same pause covers its `+think` entry. It never doubles, and you
  can still select the model manually.
- A remote model that fails for a reason that will not go away (plan without tools, payment, key, request too large for the plan, unknown
  model) is skipped for an hour. A finished daily quota counts here, even when it arrives as a 429.
- For a temporary error (429, 503, timeout) it is skipped for 2 minutes, doubling with every new error within an hour, up to 30 minutes.
- In Auto the skipped rung is not called, and the ladder notice gives the reason. The benchmark of 16 December had shown up to 110 s lost
  at each review between Groq answering 429 and Gemini silent until the timeout.
- Gemini 3 with tools wants back the `thought_signature` of its calls: it is kept (`ToolCall.extra`, saved with the message) and sent back
  in `extra_content`. Calls made by other models, after climbing, receive the documented placeholder `skip_thought_signature_validator`.
  Tried live with gemini-3.5-flash-lite.

**File tools:**
- A `path_glob` that starts with the project folder's name or with `./` is corrected, and a filter matching no files says so. A path that
  starts with the project folder's name counts as relative to the root, for all tools (`sandbox.strip_root_name`).
- A missing path answers with the files that are nearby. A name written almost right is corrected when reading and editing, and the model is
  told; `create_file` instead refuses a folder almost identical to an existing one (`files.intended_path`).
- A change that repeats a line is refused only if it is clearly a duplicate: on the same line, right after, or the same definition in the
  same block (`proposals._duplicated`).
- A call that already failed is not repeated (`chat/tools.repeated_failure`). At the forced closing step the editing tools remain: a read
  or search there is refused, and only the second one makes it climb.
- With *Allow a shell in the sandbox* (`sandbox_shell`, off by default) a command with pipes, `&&`, variables or wildcards goes through
  `bash -o pipefail` in the copy. It never counts as an allowed-list command, and an exit code 0 that may hide an error (`pytest; echo ok`)
  is not evidence (`commands.exit_code_counts`).
- If a sandbox command cannot find a module or file because its name is misspelled, it is corrected and run again, and the model reads the
  right name. If the user approved the command, or the error is inside a file, it only receives the notice (`tools/command_names.py`).
- A Python file in a subfolder run in the sandbox (`python tests/prova.py`) finds the project's code (`runner.runs_python_file`).

**Progress instead of a step limit** (`chat/stream.py`): what stops an agent is making no progress, not taking many steps.
- Progress is new files or lines read, a search with a new result, or a successful change (`progress_key`). After 4 steps with nothing new
  the model is told to conclude with what it has read. After 6, or at the last step available, it is called without tools, so it must
  answer; the answer is judged as usual, and only if it does not hold up does it climb.
- In Auto the loop check (repeating the same call, searches in a row) first asks it to close, then climbs; tool errors in a row still climb
  at once.
- If the same verification command fails 3 times in the same task, the changes in between no longer count as progress: the model is told to
  stop and write the handoff with the exact error.
- If Ollama stops the model with "token repeat limit", the same model tries once more with a nudge before climbing (`Progress.retry_repeat`).
- Table tasks have 40 steps (`team_agent_max_steps`) as a safety net. The job's token budget counts only remote models, and with *no limit* on
  the cloud it does not stop the job (time, job cost and the monthly spending cap remain).
- Beyond 100,000 tokens read (the sum over the steps, `team_task_read_tokens`) a table task is asked to close with what it has, even if it is
  still finding new things. The review has no such cap.

**Working notes** (`runtime/checkpoint.py`): when an agent's conversation no longer fits in the context, the old part (reads, searches,
results, except the last 6 messages) becomes notes before anything is shortened, and work restarts from request + notes + last steps. The code
writes the facts from the calls: files read with their lines, searches, changes actually proposed. The model, piece by piece, writes only what
is in the files it read, with only the agent's task as context; anything that looks like a handoff is cut, because left free the model listed
changes it had never made. The notes survive a change of model; if they fail, the conversation is shortened as below. Notices appear in the
task log.

**Long agent conversations** (`routing.compact_for_context`, `chat/stream.py`): beyond the requested context Ollama cuts the oldest messages,
the request included. The token estimate is therefore corrected with the real tokens of the previous step (`prompt_eval_count`) and, if the
conversation does not fit in 90% of the context, the oldest tool results are shortened. The request and the last 8 messages stay whole; if that
is not enough, recent results are shortened too, keeping their beginning, the latest one last. A notice says so.

**Context that fits the GPU** (`llm/gpu_fit.py`, `registry.context_limit`): an Ollama model on this machine never asks for more context than fits
in the GPU, because Ollama would move part of the model to the CPU. The calculation is model weights + KV cache per token (layers × KV heads ×
key and value length × 2 bytes, from the `/api/show` metadata) + 1.5 GB, against GPU memory.
- With 16 GB: qwen3:8b 32,768; mimo-v2.6:9b and bonsai-2:27b 16,384; mistral-small:24b 8,192. The conversation is shortened instead.
- The KV cache type is read from this machine's Ollama service (`systemctl show ollama -p Environment`, no sudo). With
  `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0` it takes 1 byte per element and the context doubles (bonsai-2:27b 32,768). It is
  read again when the app restarts.

**One context per model** (`registry.steady_context`): every call to a local model uses at least what fits in the GPU, up to
`AIORCH_AGENT_NUM_CTX`. Ollama reloads the model when the context changes: a plan at 8,192 followed by an agent at 32,768 cost two loads (131 out
of 907 starts, 14–16 December) without being faster.

**Index:** the watcher looks only at files that can enter it. Beyond 20,000 files the folder is only partly covered, and the Files panel shows
*Index incomplete* with the folders left out.

**Reads:** `read_file` with end_line before start_line returns an error saying so. A file of up to 400 lines is read whole, once instead of in ten
pieces. The same read still whole in the conversation, on a file not changed since, does not send the content again (`chat/tools.duplicate_read`).

**Plan to approve** (`services/team/plan_review.py`): the table's default (*Approve the plan before starting*, remembered in the browser). The
coordinator presents the plan (who does what, instructions, models, tools, cloud) and no agent works until you choose:
- *Approve and start* (`POST /teams/{id}/runs/{run}/execute`);
- *Review*: a comment, and the coordinator redoes the plan seeing the earlier ones and the comments (`POST …/revise`, at most 5 times; after a
  comment the plan is not simplified automatically);
- correct a task's instruction (`PATCH …/tasks/{task}`) or remove it (`DELETE`: whatever depended on it inherits its dependencies, and positions
  are renumbered);
- *Discard* (`POST …/discard`, the state becomes `stopped`).

Routines, which nobody is waiting for, start directly.

**Rejected review and downstream tasks** (`runner`, `orchestration/graph.py`):
- A task's result enters the graph only when the main loop processes it, verdict included. If the review rejects, the tasks waiting for it (e.g.
  "implement the plan") wait for the new review of the correction round (`graph.redirect`, event `task_waits`).
- The reviewer's fallback climbs, or stays strong, instead of dropping to the lightest rung.
- The coordinator's plan and summary ask for a context that suits the prompt (`context_for`). If the summary fails, the job stays `done` with the
  outcome written by the code and a note.
- A full model context is reported separately from the cap per answer. In chat, an answer that hits the cap while reasoning is retried without
  reasoning for one step, then reasoning returns; if it happens again on the last rung it stays off (`Progress.retry_length`).

**The app warns and suggests**, so that a failed job is not how you find out:
- **Auto ladder** (`model_library.ladder_health`, `GET /models/ladder-health`): models that cannot chat or are not installed, rungs outdone by others
  (editing benchmark), a first rung slower than another equally good one. The notice *The Auto ladder can be improved* appears above the work table and
  in Settings → Auto mode, with *Apply the suggestion* (`POST /models/ladder-health/apply`; the server computes the ladder; 409 if it changed in the
  meantime) or *Not now* (it returns if ladder or suggestion change). Suggestions to decide by hand (`model_library.cloud_hints`): cloud models on the
  ladder without tools, and configured cloud providers whose chat models are off the ladder, with links.
- **Optimize** (Settings → Auto mode, `model_library.optimize_ladder`, `POST /models/ladder-optimize`): puts the suggested order in the list, to review
  and save. It removes models that cannot chat or are not installed; orders local ones from the fastest to the most capable by the benchmark (without
  those outdone, untested ones after); then the cloud from cheapest to dearest (known price, then without a price) with subscription agents at the top;
  and notes what it changed.
- **Specialists for the request** (`agents_catalog.suggest_specialists`, `POST /teams/{id}/specialist-suggestions`): as you write, the useful
  specialists the table does not have at work appear under the field: those of the project's stack (a WordPress plugin or theme is recognised from its
  "Plugin Name:"/"Theme Name:" header), those the request mentions, and the generic ones if needed (*error* → Debug). One click opens the dialog with a
  draft of the agent, or puts back at the table the agent with that specialist.

**Precise requests** (`services/team/planning.py`): if the request names project files ("action.php:522", "form.php"), the code simplifies the
coordinator's plan.
- The preliminary analysis goes, and each agent that edits has a single task (parallel tasks for the same agent are merged) asking to do every point of
  the request; the review stays.
- If 2 to 4 files are named and only one agent edits, its task becomes a chain in sequence, one file at a time (`split_by_file`): short contexts let small
  local models succeed, and the writing stays with them instead of going to Claude. The coordinator's prompt also asks for at most two files per task.
- An agent that describes changes without proposing them is nudged once and then climbs (up to 2 times, `NO_EDIT_STEP_UPS`). A review without the `ESITO`
  ("outcome") line is asked for it, then moves to another rung.
- The team's memory flags jobs whose proposals were not applied, otherwise the coordinator would take them as done.
- With the coordinator in Auto, plan and summary are written by the strongest local rung without reasoning (`coordinator_rung`).

**Estimated progress:** while a model writes a tool call, Ollama sends nothing until the end. The `step` event carries the previous step's speed (`speed`:
model, tokens/s), and the task's status line shows an estimate of the tokens.

**`propose_edit` errors** (`services/proposals.py`): beyond the tolerances (line endings, line numbers, indentation, different blank lines), the error says
where the text stops matching and recommends a short `old_text`. The same `old_text` that already failed on the same file is flagged. As a fallback
`propose_edit` accepts `start_line` and `end_line` (the numbers from `read_file`), with only the first of those lines in `old_text`; if it does not match,
nothing is touched. It is not the main way: measured on qwen3:8b, copying the text succeeds more at the first attempt, but after a failure the lines
recover 4 times out of 8 against 0.

**Diffs from CLI agents.** Claude Code and Copilot work read-only and write changes as a unified diff. If the agent may propose changes, at the end of the
answer each diff goes through `propose_patch` (not offered to models: the system calls it, with policy, log and receipts) and becomes a normal proposal.
Each hunk is applied with the tolerances of `propose_edit`; one that cannot be found says which.

**Auto at the table.** The nudge and later rounds of the same agent in the same job restart from the rung already reached (`from_rung`), not from the first.
For each agent you can set *Auto: start from* (`team_agents.auto_start`): from that rung up, climbing still applies.

**Advice on models** (`orchestration/advice.py`, `services/team/advice.py`). At the end of a poor job (review rejected or contradicted, changes failed or only
described, model climbs for whoever edits, a reviewer that does not start, failed tasks, token budget above 80%) the job receives `state.advice`: the signals
and recommended changes, with reasons made of numbers from the job and from the last 30 days:
- **an agent's Auto start,** when it had to climb because the starting model got it wrong;
- **removing from the ladder** a model that is unavailable or did not start;
- **review:** `auto-diverso`, or a local model of another family to add to the ladder;
- **cloud:** a cloud model with tools on the ladder, or a daily budget, when even the most capable local one was not enough (never with a local-only workspace).

The *Advice on models* card shows why, before → after, and where to change it by hand; you can apply one or all (`POST …/runs/{run}/advice/{id}/apply`). Nothing
changes by itself.

**Requests to the table** can be sent again as they are, or copied into the field with *Edit and send again*.

**Following a job:** each agent card has a short log (one line per step, identical steps in a row grouped, details with a click), what it is doing now and for
how long (yellow after 3 minutes without progress), and notices (fruitless searches, failed changes, repeated calls, model climbs, nudges). The *Flow* view shows a
lane per agent, tasks by dependency level with arrows, and for each a coloured strip of its steps: a loop looks like a row of identical marks.

**Budget.** The limits are `team_run_max_tokens` (the sum of the tokens of finished tasks), `team_run_max_tasks`, `team_run_max_minutes` (time since the start of
the current execution: a resume starts from zero) and `team_run_max_cost_usd` (cost of paid models).
- When the token limit is exceeded, the job **asks whether to continue** (event `budget_request`, `POST …/runs/{run}/budget`). With *Continue* the limit doubles
  (`state.limits`, valid in a resume too). With *Stop here*, or with no answer within `team_budget_wait_s` (10 minutes), waiting tasks are closed with the reason,
  there is no replanning, and the summary says so. While it waits, running tasks finish and new ones do not start.
- The same applies to a task's attempts (one more) and to an agent's round (tokens and time doubled, in the same conversation). Routines do not ask.
- The task limit trims the plan and the added tasks.

**Cloud providers** (Settings → Model providers): presets for Ollama, Ollama Cloud, Claude Code, Copilot, ComfyUI, OpenAI, Gemini, OpenRouter, Groq, Cerebras,
Mistral, Anthropic (OpenAI compatibility layer, not tested here), LM Studio, vLLM.
- OpenAI-compatible ones read the list from `GET <base>/models`, Ollama from `/api/tags`. The dialog shows the address used, and a 404 says where it looked.
- *Models endpoint* (`providers.models_url`, optional) changes it: a path relative to the base, one from the domain (`/v1beta/models`, e.g. Gemini's native API) or a
  full address. A base pasted with `/models` at the end is corrected (`registry.split_base_url`).
- Models whose name says they cannot chat (whisper, speech/TTS, embeddings, moderation and prompt-guard, images) do not receive `completion` and do not end up with the
  agents. A model missing from the list can be added by hand.

**Recommended models** (Settings → Auto mode, `llm/library.py`, `services/model_library.py`): the app reads Ollama's public library (the most downloaded with tools,
cached for a day) and for each model picks the largest variant that fits in GPU memory (`nvidia-smi`), excluding MLX variants. *Install* asks for confirmation with the
size, downloads the model to the local Ollama server (`POST /models/library/pull`), adds it to the provider's models and starts the editing benchmark
(`scripts/bench_edits.py`, local GPU only). With the result it suggests a position on the Auto ladder. The library shows popularity, not quality: quality comes from the
benchmark. If ollama.com changes its page and nothing can be read, the section says so.

The ladder goes from the fastest to the most capable: the suggested position puts the model after the faster local rungs and before the slower ones and the cloud. If another
rung does at least the same tasks and is faster, the model is not needed. `model_library.recommended_ladder` proposes the ladder made only of rungs that none outdoes, with
what it removes and why (the models stay installed). Models that cannot chat never enter the ladder (`build_ladder`). In Auto the coordinator is the local rung with the best
benchmark (`coordinator_rung`).

**Cloud budget without a limit** (Settings → Auto mode): Auto climbs to the cloud without asking and without a daily token cap (`auto_options.cloud_unlimited`); workspace
privacy and the monthly spending cap remain. With 0 and without *No limit* it always asks: this is the initial value.

**Automatic cloud needs a spending cap** (`agents/auto.py`, `cloud_needs_cap`): without a monthly cap the API refuses (422) to turn on the budget or *No limit*, to raise the
budget, or to remove the cap; the same applies to the table's cloud budget advice (409). Those who already used the cloud without a cap stay as they are, see a notice and can
save the rest. In **Basic** the page shows only status, preference, cloud use (with confirmation or automatic, with its limits) and *Optimise automatically*
(`auto-simple.tsx`), which asks before changing the order; ladder, statistics and benchmark are in Expert.

**First setup** (`/benvenuto`, `services/setup.py`). In a new installation the app opens a guide in three optional steps: models (Ollama on the computer, cloud or both), project,
password. Those who update do not see it; it can be reopened from Ctrl+K. It downloads nothing without a click. It suggests `qwen3:8b`, or `qwen3:4b` with less than 7 GB of video
memory (without a known GPU, less than 14 GB of RAM), and `bge-m3` for search and memory. Ollama can be installed or started later: the guide reads its models again. At the end,
the first time only, the Auto ladder starts from the models that are really there (the chosen one, the installed defaults, then the cloud, with confirmation), and memories use a
local model that is present.

**Empty chat** (`components/chat/starters.tsx`): with a workspace, *Analyse the project*, *Find problems* and *Plan a change* write the request in the field without sending it;
without one there is *Open a project*.

**Changes after the outcome:** a job's proposals are approved in one place, the *Changes* panel after the summary, one by one or all together; the agents' cards show only the step.

**External actions are not repeated** (`services/tool_calls.py`): every MCP call that is not read-only, in a table task or a routine, has a receipt (`tool_receipts`, key = job,
tool, arguments), written **before** sending and updated with the outcome:
- `done`: if the job restarts and makes the same call, it receives the saved result (the log marks it as already run and not repeated);
- `uncertain`: the call left but the answer did not arrive (timeout, dropped connection, Stop, restart: at start-up receipts still `started` become uncertain). It is not repeated
  automatically: it asks the user, and in a routine it does not run;
- service error or confirmation denied: the receipt is removed, and the action can be done again.

If an earlier attempt of the same job used the same tool with different arguments, the call asks for confirmation (a possible reworded duplicate). The scope for routines is the queue
job (`routine:<id>:<job>`), stable between attempts. Actions with an uncertain outcome appear in Activity: *It happened* / *It didn't happen*, with the decision in the log. Complete map
of the flows: [RUNTIME_MAP.md](RUNTIME_MAP.md).

### The trace of a request

Every chat message has a `request_id` (16 characters) that is written on the user's message, each model step, the tool results and the action log. A table job uses the same id for all its
agents (the first 16 characters of the job). `GET /trace/{id}` (`services/trace.py`) puts on a timeline the model steps, tools, tasks and background jobs that came from the request, with
totals; `GET /trace` lists recent requests. The trace contains neither message texts nor tool results (only the request, shortened), and tool arguments are the redacted ones from the log. It
is a trace in the app's database, not OpenTelemetry: with a single process on a single machine that is enough.

**Waits** are kept apart from work: a local agent queued because another is using the GPU, the yes to the cloud, the budget answer, the confirmation of a command. They are recorded from half a
second up; totals of parallel agents add up. Ollama's internal queue (two chats at once) is not visible: it is part of the step's duration.

### Decisions

Memories of type *decision* have structured details: why, discarded alternatives, status (active, superseded, to reconsider) and when, or on what condition, to review them. They enter the context
with their reason. A replaced decision stays in the history as superseded; when its review date arrives it returns among those to review (without leaving the context).

### The proactive assistant

Off by default (Settings → Proactive assistant). When on, the queue generates every day at the chosen time a briefing (`assistant/briefing.py`), drawn from the data and without models. Items, by
priority:
- **high:** external actions with an uncertain outcome, failed routines, results contradicted by the checks;
- **medium:** table jobs stuck or in error (with *Resume* and *Ignore*), changes waiting for more than a day, failed background jobs, decisions to review;
- **low:** simulated plans never run, results approved without checks, to-dos open for more than 7 days;
- **info:** recent decisions.

The latest briefing is in `app_settings.assistant_briefing`. It appears in Activity and, if chosen, in its own chat. Turning the assistant off removes the queued job. It does not act by itself:
resuming a job (`POST /teams/{id}/runs/{run}/resume`, which restarts the failed tasks) or ignoring it happens only with a click, and goes into the log.

### Memory

Extraction (qwen3:8b) → facts, entities, relations → deduplication (similarity ≥ 0.92) → review (*to confirm*, the default) → context of answers once confirmed. Every day: check against the code,
merging of duplicates (≥ 0.95), loss of confidence and archiving of memories never used.

**Scope of memories.** A memory belongs to a workspace or to none; those without a workspace are **global** only if classified so (`facts.is_global`).
- In workspace A an agent sees A's memories and the global ones, never another workspace's, nor unclassified ones without a workspace, born in chats without a project.
- Outside workspaces, the memories without a workspace are visible.
- Profile and preferences are global by default. A memory written by hand on the Memory page is global if you choose *Global: applies everywhere*. The globe icon changes the classification.

The same rule (`memory/service._scope` and `visible`) applies to search, profile and list.

**Context plan** (`runtime/context.py`). Chat and table build the context with the same system: sections with priorities and a share of the model's window, trimmed from the bottom. The table receives
specialist, project and long-term memory, but not past conversations. The chat also receives the project's README (`code_context.readme_context`): whole up to 4,000 characters or a third of the share,
otherwise the beginning and the sentences about the request. The sources used and the outcome of each section are saved on the answer and on the attempt, and the Trace shows them as a context line.

## 7. Installation and operation

### Installation with Docker

`./install.sh` checks the computer and Docker, asks for the projects folder and whether to turn on the sandbox, builds the images,
generates the configuration (random database password, free ports) and starts everything. With `--yes` it asks nothing; the other
options are in `--help`.

| What | Where |
|---|---|
| Configuration and secrets | `~/.local/share/orkuzio/.env` (permissions 600) |
| Keys, attachments, sandboxes | `~/.local/share/orkuzio/data` |
| Database and index | Docker volumes `orkuzio_pgdata` and `orkuzio_qdrantdata` |
| Installation log | `~/.local/share/orkuzio/install.log` |

- **Updating:** `orkuzio update`, or run `install.sh` from the new version. It first copies the database into `backups/` and keeps
  configuration and data. That copy does not include `data/` or the index.
- **Network on Linux** (`compose.linux.yaml`): backend and interface use the computer's network, so Ollama and ComfyUI are found on
  `localhost`, and from the network you get in only with the password.
- **Network with Docker Desktop** (`compose.desktop.yaml`): ports are published only on the computer. With `ORKUZIO_BIND` other than
  `127.0.0.1` in `.env` you must set the password first, otherwise the app answers 403 to everyone: `server.mjs` cannot tell who is
  local.
- **Sandbox** (`compose.sandbox.yaml`): the backend receives the Docker socket, which is equivalent to administering the computer, as for
  any user in the `docker` group. With `--no-sandbox` it does not receive it, and the rules without Docker apply. Sandbox containers never
  see it.
- **Paths:** projects and data have the same path inside and outside the containers, because the sandbox has the computer's Docker mount
  them. ORKUZIO sees only the projects folder you chose.
- **GPU** (`compose.gpu.yaml`): added only if a test container sees the card (it needs `nvidia-container-toolkit`). Without it Ollama still
  uses the GPU; only the data in the Monitor is missing.
- **Not available in this installation:** the Claude Code and Copilot providers, which use programs on the computer, and the reset with
  automatic backup. Dictation is added with `orkuzio dictation`.

The `compose.yaml` in the root is something else: only the databases, for working from the code as described below.

### Updates

All installations look in the same place: the *Releases* of the public repository `Orkuzio/Orkuzio`. `services/updates.py` asks for
the latest version at most every 12 hours (15 minutes after an error) without sending any user data; it can be turned off in Settings →
Updates. A notice at the top of the pages offers it, and nothing is installed without a click.

- **Desktop app:** `desktop/src/updater.js` (electron-updater) downloads, checks the SHA-512 fingerprint, stops the services, installs and
  reopens. If a table job is running it asks for a second confirmation.
- **Docker:** `orkuzio update` downloads the tag's sources and runs `install.sh` again with the earlier choices. If a job is running it stops
  (`--force` to go ahead).
- **Copy of the database:** before the migrations, in both cases.
- **Servers and hosts:** `sharing/store.py` has a protocol number, to be raised only when two versions no longer understand each other. If it
  differs, connection and chat say which computer to update.

To publish a version, see [desktop/README.md](../desktop/README.md#updates).

### Requirements from the repository

Linux, Docker with Compose, `uv`, Node.js 22 (at least 20 for Next.js; if the PATH has an older Node, `scripts/services.sh` uses the newest nvm
version), and Ollama with at least one chat model and `bge-m3`. Optional: ComfyUI (images), an NVIDIA GPU (monitor and priority), keys for cloud
services.

### First installation from the repository

```bash
cp .env.example .env
make up
(cd backend && uv sync)
(cd frontend && npm install)
make migrate
make install-services
```

`make install-services` builds the frontend and installs three systemd user services: `aiorch-stack` (Postgres and Qdrant), `aiorch-backend`
(migrations at start-up, restarts if it crashes) and `aiorch-frontend` (production build). They start at login; to start them at boot without a
login: `sudo loginctl enable-linger $USER`.

The browser calls `/api/...` on the Next.js server, which forwards to the backend. To also require a static token (MCP clients, scripts), set
`AIORCH_API_TOKEN` in `.env` and the same value as `BACKEND_API_TOKEN` in `frontend/.env.local`: the proxy adds it on the server side, so it never
reaches the browser.

### Operating commands

| Command | Effect |
|---|---|
| `make services-status` | State of the services |
| `make services-logs` | Backend and frontend logs |
| `make update-services` | After a `git pull` or a change: rebuilds and restarts |
| `make uninstall-services` | Removes the services (the data stays) |
| `make backup` | Postgres, Qdrant snapshots and `data/` in `backups/<date>/` (last 7). **Contains secrets.** |
| `make eval` | Evaluation of search and memory |
| `make e2e` / `make e2e-pulito` | Interface tests with Playwright (on the running app / on a separate, clean one) |

### Development with automatic reload

The services use ports 8010 and 3010: to develop, stop them and use the development servers.

```bash
systemctl --user stop aiorch-backend aiorch-frontend
make backend
make frontend
```

### Restoring a backup

On an empty database:

```bash
gunzip -c backups/<date>/postgres.sql.gz | docker compose exec -T postgres psql -U aiorch -d aiorch
```

Qdrant snapshots are loaded from the Qdrant dashboard (`:6333/dashboard`) or with its API (`POST /collections/<name>/snapshots/upload`).
`data/` is copied back as it is, `secret.key` included: `tar -xzf data.tar.gz` in the project folder.

**Testing the restore** without touching the app: `make restore-test` (last backup, or `./scripts/restore-test.sh backups/<date>`). It starts
temporary Postgres and Qdrant, checks `SHA256SUMS`, gzip and tar, restores dump, snapshots and `data/`, and compares rows, points and migration
version with the backup's `counts.json`. It checks that `secret.key` decrypts every secret in the database
(`backend/scripts/restore_check.py`, without printing them) and writes times and outcome in `docs/RESTORE_TEST.md`. Repeat it now and then, and
after every migration.

**Looking after the keys** (`data/`):

| File | What it is for | If it is lost |
|---|---|---|
| `secret.key` | Decrypts provider API keys, MCP and forge tokens, web service keys | All must be entered again by hand |
| `session.key` | Signs access sessions | You sign in again |

Both have permissions 600 and are in the backup, which however is on the same machine: a disk failure calls for a copy elsewhere. `make export-key`
encrypts `secret.key` with gpg (AES256, with a passphrase chosen by whoever runs it) in `~/aiorch-secret.key.<date>.gpg`, to be moved to another
medium. Restore it with `gpg -d … > data/secret.key && chmod 600 data/secret.key`. The key must never go into git or a chat.

## 8. Configuration

### Environment variables (`.env`)

| Variable | Default | Use |
|---|---|---|
| `AIORCH_DATABASE_URL` | `postgresql+asyncpg://aiorch:aiorch-dev@127.0.0.1:5452/aiorch` | Database |
| `AIORCH_QDRANT_URL` | `http://127.0.0.1:6333` | Vectors |
| `AIORCH_OLLAMA_URL` | `http://127.0.0.1:11434` | First start only: creates the Ollama provider |
| `AIORCH_COMFYUI_URL` | `http://127.0.0.1:8188` | First start only: creates the ComfyUI provider |
| `AIORCH_DEFAULT_MODEL` | `auto` | Model for new conversations |
| `AIORCH_EMBEDDING_MODEL` | `bge-m3` | Default embedding model |
| `AIORCH_WORKSPACE_ROOTS` | `["~/Projects"]` | Folders under which workspaces can be registered |
| `AIORCH_AGENT_NUM_CTX` | `32768` | Context of conversations with tools |
| `AIORCH_AGENT_MAX_STEPS` | `40` | Maximum steps of the agent loop |
| `AIORCH_TEAM_RUN_MAX_TOKENS` | `400000` | Token budget of a table job (all agents) |
| `AIORCH_TEAM_RUN_MAX_TASKS` | `16` | Maximum tasks of a job (plan, reviews, replanning) |
| `AIORCH_TEAM_RUN_MAX_MINUTES` | `90` | Maximum duration of one execution of a table job (a resume starts from zero) |
| `AIORCH_TEAM_RUN_MAX_COST_USD` | `2.0` | Maximum cost of paid models in a job |
| `AIORCH_TEAM_TASK_MAX_ATTEMPTS` | `3` | Total attempts of a task (resumes after a restart do not count) |
| `AIORCH_AGENT_MAX_EXECUTION_TOKENS` | `150000` | Maximum tokens of one agent round (chat, task, routine) |
| `AIORCH_AGENT_MAX_EXECUTION_MINUTES` | `20` | Maximum duration of one agent round |
| `AIORCH_AGENT_MAX_OUTPUT_TOKENS` | `12288` | Cap on the tokens of a single answer on Ollama (`num_predict`, reasoning included). A truncated answer is an error, and in Auto it climbs a rung |
| `AIORCH_MAX_ATTACHMENT_MB` | `20` | Maximum size of an attachment |
| `AIORCH_SHARE_PORT` | `8020` | Port on which a server node shares its models |
| `AIORCH_UI_URL` | `http://127.0.0.1:3010` | Address used in links returned to MCP clients |
| `AIORCH_WHISPER_MODEL` | `small` | faster-whisper model for dictation, in `data/whisper`. The desktop app downloads it at start-up on the computer where it runs; from the repository: `python -m app.services.transcription` in the backend. Nothing is ever downloaded during a transcription |
| `AIORCH_API_TOKEN` | empty | Static token for local clients (`Authorization: Bearer`) |
| `AIORCH_CORS_ORIGINS` | `localhost:3010` | Only for direct calls to the backend |
| `POSTGRES_*`, `QDRANT_PORT` | see `.env.example` | Containers of `compose.yaml` |

Frontend (`frontend/.env.local`): `BACKEND_URL` (default `http://127.0.0.1:8010`) and `BACKEND_API_TOKEN` (the same as `AIORCH_API_TOKEN`, added by
the proxy on the server side).

### Settings from the interface

Providers and keys, Auto ladder and its limits (daily cloud token budget, monthly spending cap, answer checks), index and memory (models, review of
memories), commands (allowed list, sandbox), web search, MCP services, images, password. They are saved in `app_settings`, `providers` and
`mcp_servers`.

## 9. Security and privacy

- **Access.** Without a password the app can be used only from this machine: `frontend/server.mjs` (the production server in front of Next.js) answers
  403 to connections from other addresses, looking at the socket address and not at `x-forwarded-for`. It asks the backend whether a password is set at
  most every 5 seconds and, if the backend does not answer, keeps the network closed. With a password set (Settings → Access) the network opens and a
  login is required. The development server does not have this check. Passwords use PBKDF2, sessions a JWT in an httpOnly cookie, attempts are limited, and
  changing the password closes all sessions.
- **Workspace privacy.** *Local only* (default): no remote models, no remote MCP servers, local embeddings. Change it from the padlock in the chat header,
  with a confirmation when opening to the cloud.
- **Secrets.** API keys, OAuth tokens, MCP headers and variables are encrypted with `data/secret.key`.
- **Files.** Paths are resolved inside the workspace root, `.gitignore` is respected, and `fetch_url` reads only public addresses.
- **Changes and commands.** Changes are proposals to approve; commands do not use a shell, unless you allow one in the sandbox; the sandbox has no network,
  no capabilities and no Docker socket.
- **Common policy** (`app/security/policy.py`): every tool call from chat, table and routines goes through a single decision:
  - with the **emergency stop** on, no tool runs;
  - only a tool **offered** to that conversation or agent can run;
  - after **external content** (web, MCP servers) enters the conversation, for 30 minutes commands and MCP actions always ask for confirmation, and in
    routines (nobody watching) they do not run.
- **Prompt injection.** Web and MCP content reaches the model between `<<<CONTENUTO ESTERNO>>>` ("external content") markers with a warning that it is data,
  and the system prompt repeats it. Typical injection phrases ("ignore previous instructions", "send the password…") strengthen the warning, and the tool card
  flags them.
- **Action log** (`audit_events`, in the Monitor): tools with arguments (secrets redacted) and outcome, approvals, resets, privacy changes, emergency stops.
  `request_id` links the actions of one request (at the table, of a whole job).
- **Emergency stop** (sidebar, Monitor, or `POST /admin/emergency-stop`): stops tools, routines, new table jobs and the job queue. It stays on after a restart; a
  red strip shows it throughout the app, with *Resume*.
- **Tested sandbox.** `test_sandbox_escape_attempts_fail` tries from the inside: root, capabilities, `no-new-privileges`, Docker socket, user folders, writing to
  `/etc` and `/usr`, network and DNS, limits on processes (512) and memory (3 GB), variables with secrets, mounts, and deleting the copy without touching the
  project. `test_sandbox_docker.py` tries the read-only filesystem, the 1 GB `/tmp` (part of the 3 GB of memory) and the trimming of output.
- **Deletion.** Deleting a chat also removes its vectors from conversation memory; the daily check removes vectors left without a row in Postgres. Long-term
  memories extracted from that chat remain (remove them from the Memory page).
- **Costs.** Monthly spending cap and daily cloud token budget; consent before moving to the cloud in Auto and at the table.

## 10. API

FastAPI documents every operation at `http://127.0.0.1:8010/docs`. Main groups:

| Group | Examples |
|---|---|
| `chat` | `POST /chat` (SSE: `meta`, then `thinking`, `token`, `tool_call`, `tool_result`, `proposal`, `step`, `retract`, `escalate`, closing with `done`, `error` or `escalation_request`; `resume: true` continues after a confirmation) |
| `conversations` | list, read, rename, delete, summary (`POST /conversations/{id}/summary`, SSE) |
| `workspaces` | registration, folder choice (`/workspaces/folders`), privacy, project (`/workspaces/{id}/project`, documents), tree, files, index, git, pull requests |
| `specialists` | specialists (versions, restore, clone, documents), skills (`/skills`) |
| `proposals` | proposed changes: list, apply, reject, undo (`/proposals/{id}/revert`, `/proposals/revert`) |
| `trace` | `GET /trace` (recent requests), `GET /trace/{request_id}` (timeline and totals) |
| `limits` | `GET /limits` (levels, limits and usage, providers this month), `PUT /limits/providers` (optional thresholds per provider) |
| `assistant` | `GET/PUT /assistant/settings` (off by default), `GET/POST /assistant/briefing` (latest / now), `POST /assistant/dismiss/{run}`; `POST /teams/{id}/runs/{run}/resume` resumes a stuck job |
| `activity` | `GET /activity`: table jobs, to approve, recently applied, actions with an uncertain outcome, queue, routines; `POST /activity/uncertain/{key}` (happened or not) |
| `providers`, `models` | providers and available models |
| `settings` | Auto (and `/settings/auto/benchmark`), memory, images, commands, web |
| `memory` | memories, review (`/memory/review`, `/memory/facts/{id}/confirm`), upkeep, graph, export |
| `teams` | tables, sections, agents, documents, runs (SSE, in the background: `…/events` to reconnect, `…/stop`), `POST /teams/delegate` (the chat hands over to the table), `POST …/runs/{run}/advice/{id}/apply` |
| `work` | commands, to-dos, evaluations (`/evals/run?answers=true`) |
| `mcp` | external MCP servers, OAuth (`/mcp-oauth/callback`) |
| `routines` | routines and immediate execution |
| `updates` | `GET/PUT /updates` (latest version known, automatic check), `POST /updates/check` |
| `admin` | job queue (`/jobs`), reset (`/admin/reset`) |
| `monitor`, `auth`, `attachments` | monitor, access, attachments |
| `health` | `/health` (database and Ollama providers), `/health/live` (the server has started) |

If the client disconnects during an answer (*Stop*), the partial answer is saved anyway.

**Nodes** (`/node`): the server shares its models on a separate listener (port 8020, one token per host, `app/sharing/`), and the host points its own Ollama
provider at the server. See the [user guide](USER_GUIDE.md#server-node-and-host-node). Cloud models granted to a host go through `/cloud/api/*`
(`sharing/cloud.py`), still with the Ollama API: the server calls the service with its key and records the usage in `host_usage`, estimating it from the text if the
host interrupts. On the host they are a separate, remote provider (`server-cloud`), so privacy, confirmations and Auto treat them as cloud.

### MCP server

At `/mcp/` (Streamable HTTP, `app/mcp_server.py`). Local-only workspaces are not exposed, nor are the tables, jobs and changes that come from them. A workspace is
given by name, id or folder (the one open in the editor). It is off until you turn it on in Settings → VS Code integration (`/settings/integrations/mcp`), which
generates the token and shows the guide. For VS Code and Claude Code there is also an `.mcp.json` in the repository root (token from `AIORCH_API_TOKEN`).

| Tool | What it does |
|---|---|
| `list_workspaces`, `search_code`, `read_file`, `recall` | Read-only: workspaces, code, memory |
| `remember` | Adds a memory (never files) |
| `delegate_to_team` | Hands a job to the table (`workspace` or `team_id`; without a table it uses the workspace's first one or creates one, like handing over from the chat) and at once returns `run_id` and the links to the table (`/team?team=…&run=…`) and the trace (`/trace?r=…`) |
| `run_status` | State and phase, tasks, verification outcome (`verified`, `approved`, `contradicted`, `rejected`, `unreviewed`, with the evidence), summary, count of changes and `needs_you` (cloud consent, commands or changes to approve) |
| `list_proposals` | Changes proposed by a job, with explanation and diff (normally only those waiting) |
| `apply_proposal`, `reject_proposal` | Decide on a change with the rules of the Changes panel (`services/proposals.apply_with_chain`): first the waiting proposals it builds on, refusal if the file has changed. Recorded in the action log with actor `mcp` |

**Editor context** (`orchestration/editor.py`): `delegate_to_team` accepts `file`, `selection` (`start_line`, `end_line`, `text`) and `diagnostics` (`message`, `line`,
`path`, `severity`, `source`). They are appended to the request as `path:line-line`, relative to the workspace (a path outside it is refused), so the plan recognises a
precise request (`split_by_file`) and the table starts from the exact spot. With diagnostics alone, the request becomes to fix the diagnostics reported by the editor. Cloud
consent and waiting commands are still decided in the interface; with the emergency stop on, no job starts.

To have the changes you ask of Claude Code or Copilot in a project go through the table, there are two ready-made rules in `docs/examples/vscode/` (with the `.example`
suffix, so they do not apply inside this repository). Copy them to the root of the project:

```bash
cp docs/examples/vscode/CLAUDE.example.md <project>/CLAUDE.md
mkdir -p <project>/.github && cp docs/examples/vscode/copilot-instructions.example.md <project>/.github/copilot-instructions.md
```

If the project already has a `CLAUDE.md`, add the rule at the end instead of overwriting it.

## 11. Development

### Repository layout

```
backend/     FastAPI API (app/), migrations, tests (tests/), benchmarks (scripts/)
frontend/    Next.js (src/app pages, src/components, src/lib), e2e tests (e2e/)
desktop/     Electron app for Windows and Linux
docker/      images, Compose files and the orkuzio command
docs/        user guide, this documentation, runtime map, benchmarks
evals/       evaluation cases (cases.json) and thresholds
skills/      specialists' skills (versioned Markdown)
examples/    energy-demo (a bug to fix; `npm test` = Jest with ts-jest and an Angular stub, runs in the
             sandbox), sandbox-demo, edit-bench, mcp-demo (test MCP servers)
scripts/     backup, restore test, services, clean e2e, table benchmark
```

### Conventions

- Python: ruff (100-column lines), pyright, tests with pytest-asyncio on in-memory SQLite, in-memory Qdrant and a fake provider (`tests/conftest.py`).
- Frontend: strict TypeScript, eslint; no Prettier configured.
- Interface source strings, comments and commit messages are in Italian; the documentation is in English.
- After a schema change: `alembic revision --autogenerate -m "…"` and `make migrate`.
- Every new feature: tests in the backend; if it touches an interface flow, a test in `frontend/e2e/`.

### Adding a tool for agents

Define a `Tool` (name, description, JSON schema, async handler returning a `ToolResult`) in `app/tools/`, register it in `workspace_tools._all_tools()` and, if it is reserved
to a profile, in `agents/profiles.py`.

### Adding a background job

Register a handler in `register_jobs` (`main.py`) and queue it with `get_jobs().schedule(type, payload, key=…, delay_s=…)`. The key avoids duplicates, even between simultaneous
requests (on Postgres with a lock per type and key). An interruptible job must be able to start over without harm.

## 12. Quality and tests

### Trying the table on real requests

`scripts/benchmark/benchmark.py` sends the table, one at a time, the requests in `casi.json` on test projects outside the repository (by default `~/Projects/test-orchestrator`; they
are not included). For each case it restores the project, creates a new table, applies the changes **only if the review approves them**, runs the project's tests and the request's
checks, then deletes the table. It records outcome, times, plan, tasks, rounds, tokens, cost and models, compared with the previous run. For each case it also saves the timeline, what
the reviewer said, the diff and the error of a failed check, because the table's traces go with the table.

```bash
python3 scripts/benchmark/benchmark.py                         # all cases
python3 scripts/benchmark/benchmark.py --solo park             # only cases with "park" in the name
python3 scripts/benchmark/benchmark.py --solo vue-3 angular-2  # several cases, separated by spaces
```

It needs `AIORCH_API_TOKEN` (environment or `.env`) and does not start if a job is running. Latest runs (cloud allowed; 12 cases on the three small projects, 8 on the largest, with bugs
and new features):

| Run | Outcome | Time | Correction rounds | Cost |
|---|---|---|---|---|
| 12 December 2026 | 20/20 | 36.9 min | 4 | $0.0097 |
| 15 December (code excerpts in the plan, later removed) | 13/20 | 68.8 min | 20 | — |
| 16 December | 20/20 | 36.5 min | 6, all for real defects | $0.0065 |

The run of 16 December came after the targeted review, `npm test` in the sandbox, the mandatory review on constraints and on test-only changes, progressive skipping of failing cloud models
and the cap on a task's reads. These are few runs on test projects: the checks verify behaviour, not code quality, and results change from one run to the next.

### Benchmarks

Run from `backend/` with a local model; each writes its report in `docs/`:

```bash
.venv/bin/python -m scripts.bench_tools        # calling tools
.venv/bin/python -m scripts.bench_edits        # editing code
.venv/bin/python -m scripts.bench_specialists  # specialists
.venv/bin/python -m scripts.bench_team         # the whole work table
```

### Checks

| Check | Command | Notes |
|---|---|---|
| Backend: lint, format, types, tests | `make check-backend` | 759 tests; those that use Docker are skipped without it |
| Migrations and queue on a real Postgres (disposable container) | `make test-postgres` | Needs Docker |
| Frontend: types, lint, translations | `make check-frontend` | |
| Desktop app | `npm test` in `desktop/` | 14 tests |
| End-to-end interface | `make e2e-pulito` (separate) or `make e2e` (running app) | 43 tests |
| Search and memory | `make eval` or Settings → Evaluation | 21 cases: hit@5 100%, MRR 0.88 |
| Thresholds and regressions | `make quality-gate` (answers too), `make install-hooks` | Thresholds in `evals/thresholds.json`; it fails below a threshold or with a drop of more than 0.05 from the last passed run; history in `data/evals-history.jsonl` |
| Answers | Evaluation with *Also evaluate the answers* | 75% (qwen3:8b) |
| Auto ladder | Settings → Auto mode | From the answers of the last 30 days |

`make e2e-pulito` builds the interface and starts a temporary backend, database and index with two projects from `examples/`: your data is not touched. `make e2e` runs against the running app and
writes to its data (it creates and deletes a routine, turns the emergency stop on and off; if a test fails halfway, the state is restored anyway). Tests that find no data are skipped. With a password
set it needs the credentials: `E2E_PASSWORD=<password> make e2e`. Only the session is saved, in `frontend/e2e/.auth/`, ignored by git.

`make check` runs backend and frontend together.

## 13. Troubleshooting

The commands are for an installation from the repository; with Docker use `orkuzio status` and `orkuzio logs`.

| Symptom | Likely cause | Remedy |
|---|---|---|
| The interface does not respond | Service stopped | `make services-status`, then `make services-logs` |
| Access from another device is blocked | No password set | Set it from this machine (`http://localhost:3010` → Settings → Access) |
| Port 8010 or 3010 busy | Development server and services together | Stop one of the two |
| Old CSS in development | Turbopack cache | Stop the frontend, delete `frontend/.next/dev`, restart |
| *Index queued* that does not start | The chat is active, or was less than 20 s ago | Normal; Monitor → Job queue shows who has the GPU |
| *Failed* jobs | Qdrant or Ollama unreachable | Monitor → *Retry the failed ones* when they are back |
| Commands without the sandbox | Docker does not respond | Settings → Commands and web search shows Docker's state |
| A saved key cannot be decrypted | `data/secret.key` changed | Enter keys and tokens again |
| MCP server *Sign-in needed* | OAuth token expired or revoked | *Sign in again* in the connected services section |
| No images by instruction | The Qwen-Image 2.1 files are missing | See the user guide, [Editing an image](USER_GUIDE.md#editing-an-image) |
| `make update-services` updates nothing | The frontend build failed (e.g. an old Node in the PATH): the script stops before restarting | Read the output; the script picks a Node ≥ 20 from nvm, otherwise install one |
| Slow backend shutdown | Job in progress | The queue interrupts it and resumes it at start-up; systemd waits at most 30 s |

## 14. Known limits

- **Access:** until a password is set the app can be used only from this machine; ComfyUI and Ollama may still be reachable from the local network, regardless of ORKUZIO.
- **A single GPU** shared between chat, embeddings, extraction and ComfyUI: priorities help, but large models at the same time slow things down. Development and measurements were done with 16 GB.
- **Small measurements so far:** 21 evaluation cases and a few weeks of data for the benchmark.
- **Review of memories:** with *to confirm*, the memory learns only when the user reviews.
- **Model licences:** Qwen-Image 2.1 is under the Qwen Research licence (non-commercial use).
- **Use from a phone** (mobile layout, PWA, HTTPS) is not done yet.
- **Specialists:** skills are text in the instructions; their `tools` field only decides whether a skill can be used, while the base profile grants the tools.
- **Resuming table jobs:** an interrupted task does not continue the earlier conversation. It opens a new one with the list of steps already done, and unapproved proposals must be made again. MCP actions that
  already succeeded are not repeated; those with an uncertain outcome, or reworded after an interruption, ask for confirmation, and uncertain ones are reconciled from Activity. Tools the server declares
  read-only have no receipts: the server's declaration is trusted.
