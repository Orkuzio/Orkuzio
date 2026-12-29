# ORKUZIO — user guide

What each feature does and how to use it. To install ORKUZIO see the [README](../README.md); for how it
is built and run, the [technical documentation](DOCUMENTATION.md).

**Contents**
- [Basic and Expert](#basic-and-expert)
- [Workspaces and the agent](#workspaces-and-the-agent)
- [Models, providers and Auto mode](#models-providers-and-auto-mode)
- [Work table](#work-table)
- [Specialists, skills and project context](#specialists-skills-and-project-context)
- [Commands, tests and web search](#commands-tests-and-web-search)
- [Git and pull requests](#git-and-pull-requests)
- [Workspace index and conversation memory](#workspace-index-and-conversation-memory)
- [Long-term memory](#long-term-memory)
- [Images](#images)
- [Attachments](#attachments)
- [Routines](#routines)
- [Proactive assistant](#proactive-assistant)
- [Connected services (MCP client)](#connected-services-mcp-client)
- [VS Code and other MCP clients](#vs-code-and-other-mcp-clients)
- [Server node and host node](#server-node-and-host-node)
- [Statistics, costs and monitor](#statistics-costs-and-monitor)
- [Trace of a request](#trace-of-a-request)
- [Job queue and GPU priority](#job-queue-and-gpu-priority)
- [Access from other devices](#access-from-other-devices)
- [Backup, restore and data reset](#backup-restore-and-data-reset)
- [Measured quality](#measured-quality)

## Basic and Expert

The **Basic / Expert** switch at the bottom of the sidebar changes only what you see. You start in Basic,
which hides Routines, Trace and the more technical settings. If something described here is missing,
switch to Expert or look for it with `Ctrl+K`.

## Workspaces and the agent

A workspace is a registered project folder. It must be inside one of the folders allowed at installation
(`AIORCH_WORKSPACE_ROOTS`, by default `~/Projects`). Conversations opened in a workspace use tools: the
model searches, reads and proposes changes, up to `AIORCH_AGENT_MAX_STEPS` steps per answer.

- **Confined to the folder:** no access outside the workspace root (not even through symlinks) or inside
  `.git`. Files ignored by `.gitignore` are neither listed nor searched.
- **Writing needs your confirmation:** the agent creates a proposal with a diff. The file changes only when
  you press **Apply**, and only if it has not been modified in the meantime.
- **Automatic apply** is off by default and is turned on per workspace, from the button at the top of the
  chat. Changes are then applied on their own, but only if all the project's tests pass in the sandbox.
- **Privacy:** a *Local only* workspace (the default) refuses remote models.
- The model must support tools (`tools` among its Ollama capabilities).

## Models, providers and Auto mode

Everything is in **Settings**, at the bottom of the sidebar.

### Providers

- **No provider is built in.** On first start an "Ollama" provider is created at `AIORCH_OLLAMA_URL`
  (`http://127.0.0.1:11434`) with the chat models installed there. You then change address and models in
  Settings. If you delete it, it is not created again.
- **Ollama:** native API (reasoning, context, images), for a server on this computer or on the network,
  and for **Ollama Cloud** (`https://ollama.com` with a key from ollama.com/settings/keys). Local servers
  do not offer their `:cloud` models: use them through Ollama Cloud.
- **CLI agents:** **Claude Code** (`claude -p`) and **GitHub Copilot CLI** (`copilot -p`).
  - In workspaces they work in the project folder **read-only**; outside workspaces, in a temporary folder
    with no tools. They always count as remote.
  - Without a key they use the login made in the terminal (`claude auth login`, `copilot`).
  - Claude Code also accepts an Anthropic API key (`sk-ant-api…`) or the subscription token created with
    `claude setup-token` (`sk-ant-oat…`).
  - Copilot accepts a *fine-grained* GitHub token (`github_pat_…`) with the "Copilot Requests" permission;
    classic `ghp_…` tokens do not work.
  - They are not available in the Docker installation, because they use programs on the computer.
- **OpenAI-compatible** (`/v1/chat/completions`): presets for OpenAI, Google Gemini, OpenRouter, LM Studio
  and others, or a custom endpoint. A ChatGPT subscription does not include the API: you need a key from
  platform.openai.com.
- **Models:** the form loads the list of available models by itself, and you tick the ones you want.
- **Keys** are encrypted in the database with `data/secret.key` and never returned by the API.

Models are written as `@<provider>/<model>`, for example `@ollama/qwen3:8b`. A name without `@` goes to
the first active Ollama provider.

### Auto mode

Auto is the default model. It uses the models on its ladder that suit the request (tools in workspaces,
vision with images, enough context for the conversation) and moves to the next one after an error, a tool
loop, a step limit, or an empty or unsuitable answer.

- **Cloud:** it moves between local models on its own. Before a **remote** model it asks for confirmation,
  except within the **daily cloud budget**. Local-only workspaces never use remote models.
- **Where it starts:** from the higher of two rungs, the one suggested by the difficulty of the request
  (length, words such as "analyse" or "design", code and stack traces) and the one that worked in the
  conversation. After 3 quiet turns it tries a lighter rung again. It does not start from rungs that
  succeeded less than 30% of the time in the last 30 days, and never from a cloud model.
- **Answer checks:** it discards refusals and "I don't know", answers too short for long questions, and
  answers about code given without reading any file. With *Check the answers* on, the model on the next
  rung (local only) also judges each answer.
- **Goal check:** when the chat has changed code, it compares the code with the request and the README
  before handing over, one sentence at a time. If it finds a defect it goes back to work, at most twice;
  otherwise it says so. It also applies to a model chosen by hand, adds about a minute with a local model,
  and can be turned off in Settings → Auto mode.
- **Clean handover:** the next model receives the results of the tools already used, not the text and
  reasoning of the model that failed.
- **Context:** Ollama always receives the context it needs. Models that cannot hold the conversation are
  skipped, and a model chosen by hand shows a warning.

## Work table

*Work table* in the sidebar opens the **table**: the coordinator at the head and the sections around it
(Design, Reasoning, Code and Review to begin with; you can edit and add sections) with their agents. Each
agent has a name, a model (Auto included), a personality and, if you allow it, permission to propose
changes to files. A table can be tied to a workspace.

From the chat, **Hand over to the table** (the people icon in the header) passes the request to the table
of the same workspace, or to a new one with the default agents. The summary comes back to the chat.

When you send a request:
1. the **coordinator** splits it into tasks for the agents that are needed, in a logical order;
2. if the plan uses **cloud** models, it asks once *Allow the cloud* or *Local only*, unless the daily cloud
   budget covers it. With *Local only*, agents that have only cloud models skip their task;
3. agents start as soon as what they depend on is ready, and receive their colleagues' work. Later agents
   **see the changes already proposed**; proposals must be applied in the order they were made;
4. **review:** whoever reviews an agent that modifies files closes with OK or with what needs fixing. In
   the second case the agent fixes it and the review checks again, for up to 2 more rounds;
5. if a task fails, the coordinator **replans** once (up to 3 more tasks);
6. the coordinator writes the final **summary**.

Good to know:

- **The table adapts** to the project and the request: whoever is needed works, the others rest and can be
  called back by the coordinator.
- **Approve the plan before starting** (on by default): the coordinator presents the plan and no agent works until
  you approve it. For each task you see agent, specialist, models (local or cloud), tools, whether it modifies files
  or runs commands, and what it depends on. You can comment on it, edit or remove tasks, or discard it.
- **Tests:** when the job is done, **Run the tests** runs them on the proposed changes in an isolated copy
  of the project. If they fail, **Have it fixed** sends the error back to the table.
- **Job budget:** at most 400,000 tokens (`AIORCH_TEAM_RUN_MAX_TOKENS`) and 16 tasks
  (`AIORCH_TEAM_RUN_MAX_TASKS`), review rounds and replanning included. When a limit is reached the job
  asks whether to continue or stop.
- **It runs in the background:** closing or changing page does not stop it; only **Stop** does. If the
  backend restarts, the job resumes by itself. Finished tasks are kept; interrupted ones start again and
  their unapproved proposals are discarded. After 3 resumes the job closes with an error.
- **In parallel:** independent tasks run together if they use **cloud** models. **Local** ones queue **per
  server**, since each machine has one GPU: two Ollama servers on different machines work together.
- **Memory:** the coordinator receives the summaries of the table's last 3 completed requests.
- **Documents and attachments:** *table documents* stay with the table and apply to every request;
  *request attachments* apply only to that one. Each agent receives the full text if it fits in its context,
  otherwise only the **passages relevant to its task**. Images go to agents whose model can see them.

Each task opens to show the agent's steps. Past requests stay in the history on the right. If one agent
fails, for example because its model is unavailable, the others continue.

## Specialists, skills and project context

- **Specialists** (Settings → Specialists) are configurable, versioned profiles: General, Coding, Debug,
  Research, DevOps, Angular, React, Java and WordPress. Each has a base profile (which gives it its tools),
  instructions, a preferred model, stacks, skills, notes and reference documents. Every edit creates a new
  version; you can restore a version or clone a specialist.
- **Skills** are Markdown files in `skills/` ([how they work](../skills/README.md)).
- **Stack:** detected from manifests and dependencies (Angular, React, Next.js, Java, Spring Boot,
  WordPress…). The suggested specialist starts from here.
- **In chat** you choose the specialist in the header, or *Automatic*: the project's default, otherwise the
  one that suits the stack. **At the table** each agent is tied to a specialist.
- **Project** (Files panel → Project): stack, default specialist, conventions (always in context) and
  documents (added when relevant). They stay in their project: two projects with the same specialist share
  nothing.

The base profiles are *General*, *Coding* (diffs, tests and commands), *Debug* (evidence-based cause, tests,
no changes), *Research* (web with sources) and *DevOps* (builds, dependencies, git).

## Commands, tests and web search

Commands have two modes (Settings → Commands and web search):

- **Docker sandbox** (default when Docker responds). The command runs in a container on a copy of the
  workspace, with the proposed changes on top. It has no network and no capabilities, and limits on CPU
  (2), memory (3 GB), processes and time (5 minutes). Dependencies (`node_modules`, `.venv`) are installed
  once, with network access, and again when a lockfile or manifest changes. Commands on the allowed list
  start on their own; the others wait for you to press *Run*. Your files never change.
- **Without the sandbox:** only commands on the allowed list, on your files, after you approve them.

There is no shell by default; you can allow one in the sandbox.

- **Checking with tests:** the Coding agent proposes the fix, runs the tests in the sandbox on the fixed
  code, and if they fail it corrects and retries (up to 3 times). To try it, use `examples/sandbox-demo`.
- **Web search** for Research agents: SearXNG (also local), Brave Search or Tavily. Pages are read only from
  public addresses, never from localhost or the home network.
- **To-dos:** the chat header lists the workspace's open to-dos. Agents add and complete them, and open ones
  stay in the context of conversations.

## Git and pull requests

- **Git history:** agents can read the log and commits and search them by meaning ("when did the VAT
  calculation change?").
- **Pull requests:** *Pull request* in the Files panel creates a branch, commits the files you choose, pushes
  them to `origin` with your git credentials and opens the pull request on GitHub or the merge request on
  GitLab. It needs a token (GitHub: "Pull requests: write" permission; GitLab: `api` scope), stored
  encrypted.

## Workspace index and conversation memory

Each workspace is **indexed** automatically (you can turn this off). Files, respecting `.gitignore`, are
split into chunks (functions, classes, document sections) and turned into vectors with `bge-m3` (Ollama) in
**Qdrant**; the text stays in Postgres. Only changed files are updated. Generated files, lockfiles,
`node_modules` and files that may contain secrets (`.env`, `*.pem`, `credentials…`) never enter the index.

- **Project context:** for every question in a workspace chat, the relevant chunks go into the prompt with
  file and lines. *Context: …* under the answer shows which ones.
- **Conversation memory:** past answers become searchable, and similar ones come back in new chats. They
  come only from the same workspace, or from chats without one, so what you say in a local-only workspace
  does not end up in a chat that uses the cloud.
- **Privacy:** local-only workspaces refuse a remote embedding model.

## Long-term memory

When a conversation has been idle for a while, a local model extracts **memories** from it: profile and
preferences, decisions, problems and solutions, plus the **entities** and **relations** of the knowledge
graph. A memory that updates or contradicts an old one replaces it (the history remains); duplicates are not
saved. Profile and preferences are always in context; the others come back when relevant, only in the
workspace they came from.

The **Memory** page searches by meaning, filters by type and workspace, adds, edits, deletes and exports
memories (JSON or Markdown), and shows the graph. *Read past conversations* extracts memories from
conversations not read yet.

- **New memories** (Settings → Index and memory) are *to confirm* by default, and are not used until you
  confirm them. You can also have them used at once and reviewed later, or skip the review. What you write
  yourself is never put up for review.
- **To review**, on the Memory page: confirm, correct or discard. Archived memories can be restored.
- **Daily check**, also available as *Check now*:
  - *against the code:* memories that mention files or names in the code are checked in the project. If a file
    no longer exists or a function is defined elsewhere, the memory goes back to review with a note, and is
    not used until then;
  - *duplicates:* two nearly identical memories become one;
  - *never used:* a memory not used in an answer for 30 days loses confidence every day, and is archived
    below 0.25. Your profile, preferences, pinned memories and those you wrote do not decay.

## Images

**Generate an image**, next to the paperclip in the chat, switches to Image mode. Choose the model, the
**size**, the **quality** (low, medium, high) and how many images (1–4). They appear in the answer and are
saved as attachments of the conversation. Defaults are in Settings → Images.

- **ComfyUI** (local). Its provider is created on first start if it responds at `AIORCH_COMFYUI_URL` (default
  `http://127.0.0.1:8188`). It uses the installed models: SDXL and Flux checkpoints (schnell/dev) and Z-Image
  Turbo (it needs the `qwen_3_4b` encoder and the `ae` VAE). Quality sets the number of steps. GGUF models
  are not offered yet.
- **Cloud:** OpenAI-compatible providers with `/images/generations` (OpenAI `gpt-image`, Gemini/Imagen
  through Google's compatible endpoint). Turn on the *generates images* capability for the model.
- **Video** with Wan 2.2 in ComfyUI is experimental; the required files are in the
  [technical documentation](DOCUMENTATION.md#1-overview).

### Editing an image

In Image mode attach an image, or press *Edit* on a generated one, and write what to change.

- **Redrawing the image:** ComfyUI starts from it with the strength you choose (*Touch-up*, *Medium*,
  *Strong*). It changes light, style and mood and keeps the composition, but does not follow precise
  instructions such as "add a hat".
- **A single area:** *Draw the area to change* opens an editor (brush, eraser, undo). Only that area is
  redrawn; outside it the pixels stay identical. It works with every ComfyUI model.
- **By instruction** ("add snow on the roof", "remove the hat"): with Qwen-Image 2.1 Turbo in ComfyUI. The
  files go in `ComfyUI/models/`, from the Comfy-Org/Qwen-Image-2.1 repository:
  - `diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors` (7.3 GB)
  - `text_encoders/qwen3vl_8b_int8_convrot.safetensors` (9.4 GB)
  - `vae/qwen_image_2.1_vae_bf16.safetensors` (0.7 GB)

  The model has the Qwen Research licence, for non-commercial use.
- OpenAI-compatible services use `/images/edits`.

## Attachments

Use the paperclip, drag and drop, or **Ctrl+V** in the message field: images (for models with vision), PDFs
(their text is extracted) and text or code files, up to 20 MB each. They are saved in `data/attachments/`.

## Routines

A routine is an instruction with a frequency (every day or on weekdays at a set time, or every N hours), an
optional workspace and a model. It runs like a real chat, with the same tools and privacy, and its report
arrives in its own chat. Ready-made examples cover today's git activity, open to-dos and broken tests. *Run
now* queues it at once.

- It goes through the job queue: it gives the GPU up to the chat and retries after an error. If the backend
  was off, a run missed by less than 12 hours starts when it is back.
- Nobody is there to answer, so tools that ask for confirmation do not run.
- **Run by a table** (*Who runs it*): plan, agents, review and summary, on the table's workspace. The cloud
  stays off, except within the daily budget.
- **Started by an event** in the workspace's git repository: **on every new commit**, or **when files change**
  (10 minutes after the last edit, once per set of changes). When you create the routine it only records the
  current state, so nothing old is triggered.

## Proactive assistant

Off by default (Settings → Proactive assistant). When on, every day at the time you choose it prepares a
briefing of what needs attention, by priority: table jobs that are stuck or failed, external actions with an
uncertain outcome, changes waiting for you, failed routines and jobs, unverified results, stale to-dos and
decisions to review.

You find it in Activity and, if you want, in its own chat. It does nothing by itself: a stuck job resumes
only when you click *Resume*.

## Connected services (MCP client)

In Settings → Connected services you connect MCP servers, and their tools become available in chat (also
without a workspace) and to the General, Research and DevOps agents of the table.

- **Remote services** (Streamable HTTP): presets for Notion, Atlassian, Slack (it needs approval from the
  Slack workspace admin) and Linear, or any address. Sign in with **OAuth**, a `Bearer` token, or nothing.
- **Local commands** (stdio): a program on this machine that speaks MCP, with arguments and environment
  variables. It runs with your permissions.
- **Confirmations:** tools that do not declare themselves read-only ask for confirmation, showing the
  arguments the agent wants to send. You can set always or never, and turn off individual tools.
- **Privacy:** servers outside this machine and the home network are *remote* and do not appear in
  local-only workspaces. Tokens, headers and variables are encrypted.
- **Trying it without an account:** `examples/mcp-demo/server.py` (a calendar over stdio) and
  `examples/mcp-demo/oauth_server.py` (an OAuth-protected server that approves the login itself).

## VS Code and other MCP clients

Workspaces and memory are available to VS Code, Claude Code and any MCP client at
`http://127.0.0.1:8010/mcp/` (Streamable HTTP). From the editor you can search the code and memory, hand a job
to the table with the open file, selected lines and editor errors, follow it, and decide on the proposed
changes. The tools are listed in the [technical documentation](DOCUMENTATION.md#10-api).

**It is off until you turn it on** in Settings → VS Code integration. There you generate the token (shown only
once) and find the configuration ready to copy for VS Code and Claude Code. **Local-only** workspaces are not
exposed, since those clients send what they read to the cloud. The server accepts connections only from
localhost.

This repository also has an `.mcp.json` that reads the token from `AIORCH_API_TOKEN` (the integration must
still be turned on). With VS Code fully closed, from the repository folder:

```bash
AIORCH_API_TOKEN="$(grep '^AIORCH_API_TOKEN=' .env | cut -d= -f2-)" code .
```

## Server node and host node

One computer can lend its GPU and models to another (Settings → Server and hosts).

- **Server:** *Share the models* opens port 8020 (`AIORCH_SHARE_PORT`) with only the part of the Ollama API
  needed to use the models: list, chat and embeddings. Each host has its own token, which you can revoke. No
  files, chats, settings, or model downloads and deletions.
- **Host:** enter the endpoint and the token. Workspaces, files, chats and memory stay on the host. The text
  the model reads passes through the server, which is treated as one of your own machines, also for local-only
  workspaces. *Images* disappears from the menu.
- **The server's cloud models** are excluded until you grant them. For each host you choose which ones, with
  a monthly spending cap ($5 to begin with) and a token cap for models without a price. The keys stay on the
  server, which shows the usage and counts it in its own monthly spending. Once the cap is reached new
  requests are refused; those in progress finish, so it can be exceeded slightly. Claude Code and Copilot are
  not shared. On the host these models count as cloud, so local-only workspaces do not use them. If you change
  the choice on the server, press *Refresh the server's models* on the host.
- **The host's own cloud models** are added on the host, with its own keys, and do not pass through the server.
- **From the internet you need HTTPS** (Tailscale Funnel, Cloudflare Tunnel or a reverse proxy in front of port
  8020): a public `http://` address is refused.

## Statistics, costs and monitor

Under each answer a line shows the totals for the request, over all its steps: model, input → generated tokens,
speed, total time and number of steps.

- **Speed** counts only generation time, so loading the model does not lower it. Where the service does not
  provide that time it is an estimate, marked with `~`.
- For **local models** it shows how much of the model is in GPU memory. Below 100%, in yellow, part of it runs on
  the CPU. Remote models show *cloud*. Hover to see prompt reading, generation and loading separately.
- **Prices:** each remote model has a price in dollars per million tokens, in the provider form. OpenRouter
  supplies it by itself; Claude Code declares the cost of each answer (an estimate with a subscription).
- **Monthly spending cap** (Settings → Auto mode): once reached, paid models are not used until the next month,
  whether in Auto, chosen by hand or at the table.
- **Monitor** (sidebar): GPU, CPU and RAM every 3 seconds; models in memory; for each model answers, tokens,
  speed, average time and cost; spending over the last 30 days.

## Trace of a request

*Trace* under an answer opens the timeline of the request: each model step with tokens, times, loading, GPU and
cost, tools with their outcome, the table's agents and the background jobs that followed. You can also open it
from the action log in the Monitor and from a job at the table. It contains neither message texts nor tool
results.

## Job queue and GPU priority

Indexing, conversation memory, memory extraction and routines go through a queue that survives restarts, avoids
duplicates and retries errors with increasing waits.

The GPU goes to the chat first, then the table, then the queue. Queued jobs start after 20 seconds of quiet. If
the chat starts again, the current job stops and goes back to the queue, without counting as an attempt.
Monitor → Job queue shows who has the GPU and lets you pause the queue or retry failed jobs.

## Access from other devices

Until you set a password, ORKUZIO opens only on the computer where it runs. In Settings → Access, from that
computer, set a password: from then on it opens from the network too, and asks for it. Sessions last 30 days;
changing the password closes them all.

With Docker Desktop, or in the desktop app, the interface is published only on the computer itself; see
[Installation with Docker](DOCUMENTATION.md#installation-with-docker).

## Backup, restore and data reset

`orkuzio update` and the desktop app save a copy of the database before every update. The commands below are for
an installation from the repository.

- **Backup:** `make backup` saves in `backups/<date>/` the Postgres dump, the Qdrant snapshots and `data/`
  (attachments and keys: **the backup contains secrets**). It keeps the last 7.
- **Restore test:** `make restore-test` restores the last backup into temporary databases and checks it, without
  touching the app.
- **Secrets key:** `data/secret.key` decrypts the saved API keys and tokens; if it is lost, you must enter them
  again. `make export-key` makes a copy encrypted with gpg, to keep somewhere else.

How to restore is explained in the [technical documentation](DOCUMENTATION.md#restoring-a-backup).

**Data reset** (Settings → Data reset): choose what to delete (chats, long-term memory, project index, to-dos,
work tables, sandboxes) or everything, and confirm by typing `RESET`. By default a full backup is made first, and
if it fails nothing is deleted. Providers and keys, settings, password, registered workspaces and project files are
never touched. In the Docker and desktop installations the automatic backup is not available, so the reset with a
backup is refused.

## Measured quality

- **Search and memory:** `evals/cases.json` contains questions with the expected file or memory. `make eval`, or
  Settings → Evaluation, tells how many are found among the first 5 results. Add questions about your own
  projects in `data/evals-cases.json`, with the same format.
- **Answers** (*Also evaluate the answers*): for cases with `expect_answer`, a local model answers using the first
  5 results. The answer is right if it contains all the expected words.
- **Auto ladder** (Settings → Auto mode): for each type of request, how often each rung answers on its own and how
  fast, from the answers of the last 30 days, with a suggested order. You can apply it by hand or let it reorder
  once a week.
