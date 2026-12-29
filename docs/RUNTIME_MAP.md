# Agent runtime map

How an agent runs in this app today, from entry point to answer: chat, work table, routines, assistant. It describes
the **current state** of the code (`backend/app/`). For the reasons behind these flows see the
[technical documentation](DOCUMENTATION.md#6-main-flows).

Rule for whoever updates it: when a change touches a flow, update the table that describes it, do not add a section at
the end.

## In short

- **A single path runs tools.** Everything goes through `stream_reply` (`services/chat/stream.py`) and, for each tool, through
  `_execute_tool` (`services/chat/tools.py`). That is where policy, approvals, receipts of external actions and the log apply.
  `run_tool` has a single caller; `McpManager.call` is reached only from `run_mcp_tool`.
- **A single way to prepare an agent.** `app/runtime/` builds context, tools and model choice for chat, table and routines, and
  returns a structured result.
- **A single capability resolver** (`runtime/capabilities.py`): seven capabilities (`read`, `edit`, `commands`, `web`, `tasks`,
  `memory`, `mcp`), each with its reason. Tools are derived only from there, and a test prevents alternative paths. A capability is
  not an authorisation: policy, approvals and privacy still apply to every action.
- **A single engine for plans with dependencies:** the table (`services/team/` + `app/orchestration/`). Chat and routines use it
  instead of having their own (handing over, routines at the table).
- **External actions are not repeated unknowingly.** They have receipts written before sending, and uncertain outcomes are
  reconciled from Activity.
- **Produced ≠ verified.** A review counts as *verified* only with evidence: verification commands that were actually run.

## Entry points

| Entry point | Where | Execution |
|---|---|---|
| Chat message | `POST /chat` → `prepare_chat` | `stream_reply`, events to the browser |
| Table job | `POST /teams/{id}/runs` → `TeamRunManager.start` | `execute_run` in the background |
| Simulated plan, then run | `simulate: true`; `POST …/runs/{run}/execute` | `execute_run` (job `planned` → `running`) |
| The chat hands over to the table | `POST /teams/delegate` (`orchestration/delegate.py`) | `TeamRunManager.start` with `state.chat`; the conclusion returns to the chat |
| Resume at start-up | `TeamRunManager.resume_all` | `execute_run(resume=True)`, at most 3 resumes; routine jobs excluded |
| Manual resume | `POST …/runs/{run}/resume` → `TeamRunManager.resume` (also from the assistant's briefing) | from stopped, in error or **finished with failed tasks**: failed tasks go back to `pending` (within 3 attempts); job budget reset |
| Routine (chat) | queue `routine_run` → `routines.run` → `prepare_chat` | `run_agent` |
| Routine (table) | queue `routine_run` → `routines._run_with_team` (if `routines.team_id`) | `execute_run`, on the same job between attempts |
| Proactive assistant | queue `assistant_briefing` (only if on) | runs no agents: briefing from the data, actions only on click |

## The single execution path

```
prepare_chat / _run_task  ──►  PreparedChat  ──►  stream_reply  ──►  _execute_tool  ──►  run_tool
        (runtime/context, tools, models)            ▲ run_agent        policy.decide        ├ workspace tools
                                                    │ (table, routines) tool_calls (receipts) ├ commands (sandbox, approval)
                                                    └ api/routes/chat.py audit.record        └ run_mcp_tool → McpManager.call
```

- `stream_reply` has two callers: `api/routes/chat.py`, which streams the events to the browser, and `runtime/run.run_agent`, which
  collects them in an `AgentResult`.
- `_execute_tool` is the only caller of `run_tool`. There take place:
  - **policy** (`security/policy.decide`): emergency stop, profile boundary, external content (after a web or MCP result, actions need
    confirmation);
  - **approvals:** `force_approval` and `approval_reason`. With `unattended` (the actor starts with "routine") whatever needs
    confirmation does not run;
  - **receipts of external actions** (`services/tool_calls.py`, see below);
  - **log** (`security/audit.py`), with `request_id`, specialist and skills.

## Shared runtime (`app/runtime/`)

| Piece | What it does |
|---|---|
| `context.build_context` | **Context plan:** instructions (never trimmed), then the sections in order of priority within a share of the model's window (`CONTEXT_SHARE`): `specialist`, `project`, `facts`, `index`, `conversations`, `tasks`; trimmed from the bottom. Each mode turns on its sections (`MODE_SECTIONS`). A local-only workspace sends no memory to a remote model. Report (sections included, trimmed or excluded) and sources in `AgentContext.memory`; `agent_system` for CLI agents |
| `capabilities.resolve`, `capabilities.tools_for` | Effective capabilities with their reasons, and the tools derived from them. **Chat:** from the chat's context (workspace, settings); the specialist neither removes nor grants capabilities. **Agent:** from the base profile plus the permission to propose changes, then the task's context |
| `models.choose_models` | Where Auto starts (difficulty, conversation memory, length, cloud) and the specialist's preferred model |
| `run.run_agent`, `Limits`, `AgentResult` | Model-tool loop with `max_steps` and `num_ctx`; result with final text (after the last tool), model, statistics, outcome, escalation, tools used, proposals |

### How each mode uses it

| | Chat | Table (one task) | Routine (chat) | Routine (table) |
|---|---|---|---|---|
| Preparation | `prepare_chat` | `_run_task` | `prepare_chat` | `_run_task` |
| Capabilities | `resolve(mode="chat")`: all, depending on workspace and settings (the specialist does not matter) | `resolve(mode="agent", profile, permission)` | as the chat | as the table |
| Connected services (MCP) | capability `mcp` (not in Image mode) | the profile's `mcp` capability (general, research, devops) | as the chat | as the table |
| Web search | capability `web` if on in Settings, **also without a workspace** | the profile's `web` capability (research) | as the chat | as the table |
| Specialist | chosen, the project's or from the stack | the agent's, or the best one (`orchestration/assign`) | as the chat | as the table |
| Context sections | all | `specialist`, `project`, `facts` (index and to-dos through tools) | as the chat | as the table |
| Long-term memory | yes: the workspace's memories + explicit global ones | yes, on the task's instruction | yes | yes |
| Past conversations | yes, if relevant | **no** | yes | no |
| Colleagues' results | — | handoff before the account (`handoff_text`), plus the commands run | — | as the table |
| Recorded sources | answer metadata | answer metadata and `team_tasks.attempts[].context` (with colleagues and documents) | as the chat | as the table |
| Model | `choose_models` | `choose_models` with the job's consent | as the chat | as the table |
| Cloud | monthly spending cap, daily budget, escalation asked | consent asked once per job, or daily budget | as the chat, with nobody to confirm | consent "no" without asking, except the daily budget |
| Execution | `stream_reply` | `run_agent` | `run_agent` | `run_agent` |
| Actor (log) | `chat` | `agente <name>` | `routine <name>` | `routine <name> · agente <name>` |
| External action receipts | no (the user is there) | `run:task` | `routine:<id>:<queue job>` | `run:task` |
| Trace (`request_id`) | one per message | `run_id.hex[:16]` for the whole job | one per execution | `run_id.hex[:16]` |

## Orchestration (`services/team/` + `app/orchestration/`)

**Concepts on the tables:**

| Concept | Where |
|---|---|
| Run (the job) | `team_runs`: request, plan, `state`, summary |
| Task (the goal) | `team_tasks`: agent, instruction, `depends_on`, review round, outcome, `handoff`, `verification` |
| Execution (one attempt) | `team_tasks.attempts`: `execution` (the same id as the receipts), conversation, start, end, outcome (`running`, `done`, `error`, `interrupted`, `stopped`), model |

`team_runs.state` holds:
- `consent`, `replanned`, `resumes` and `manual_resumes`;
- `budget`, `limits` (budgets widened with *Continue*), `verification`, `conflicts`, `simulation`, `advice` (advice on models);
- `chat` (job handed over by a chat);
- `routine`, `routine_name`, `routine_job` and `unattended` (routine at the table);
- `dismissed` (ignored by the assistant).

**The `execute_run` cycle:**
1. **Plan:** the coordinator writes it, or it is rebuilt from `team_tasks` on a resume.
2. **Cloud consent:** one question for the whole plan. It is not asked within the daily budget, with an answer already given, or with
   `unattended`, which counts as "no".
3. **Tasks:** `orchestration/graph.TaskGraph` starts those whose dependencies are met. `orchestration/lanes.Lanes` runs them in parallel
   if they are cloud, queued per server if local. Colleagues' proposals are visible to whoever comes next (overlay).
4. **Review:** whoever does not modify files and depends on whoever does, reviews. `DA CORREGGERE` ("to fix") opens a correction round (at
   most 2). Every outcome goes through the verification with evidence.
5. **Replanning:** once, if something failed and the budget is not used up.
6. **Shared files:** `shared_files` reports files proposed by several agents.
7. **The coordinator's summary:** it must state the verification outcome, conflicts and any exhausted budget. It receives the changes actually
   proposed per agent; without proposals it opens with a line written by the code.
8. **Advice on models** (`orchestration/advice.py`): only after a poor job, from the job's facts (models used, tools and changes failed per
   model, climbs, reviewer, budget) and from history. Saved in `state.advice`, event `advice`; applied with a command.
9. **Conclusion:** done, stopped or in error. If the job comes from a chat, the summary or the reason arrives there (`report_to_chat`, called by
   `_finish` at every closing, once only).

**Best specialist** (`orchestration/assign.best_specialist`): an agent with a base profile works as the project's specialist, the default one or the
one chosen from stack and instruction. It happens only if the specialist has the **same base profile**, so tools and permissions do not change.

**Handing over from the chat** (`orchestration/delegate.py`):
- **table:** the chosen one, the first of the same workspace, or a new one with the default agents;
- **privacy:** a chat in a workspace can be handed over only to a table of the same workspace (422);
- **request:** the last message, editable, with the last answer as context.

**Routines at the table:** the queue job (`state.routine_job`) identifies the table job.
- **Resume:** if the queue resumes it after an interruption, a restart or an error, it resumes **the same job**: failed tasks `pending` again, same
  receipts. If meanwhile nobody is running it, Activity shows it as queued (`phase: queued`).
- **Report:** the summary arrives in the routine's chat, with a link to the job.

## External actions (`services/tool_calls.py`)

For every MCP tool that is **not read-only**, in a job that can restart (table task, routine):

| State | When | If the job makes the same call again |
|---|---|---|
| `started` | written and saved **before** sending | (in progress) |
| `done` | the service answered | receives the saved result, nothing is sent again |
| `uncertain` | timeout or dropped connection during the call (`McpUncertain`), Stop, restart (at start-up `started` ones become `uncertain`) | asks for confirmation; in a routine it does not run |
| no receipt | error returned by the service, connection failed before sending, confirmation denied | can be done again |

- The key is scope, tool and arguments.
- If in an **earlier attempt** of the same job the same tool was used with different arguments, the call asks for confirmation: it could be a reworded
  duplicate.
- Reconciliation: Activity shows *Actions with an uncertain outcome*. *It happened* marks it as done, *It didn't happen* removes it, and every decision goes
  into the log.

## Real changes, Auto and CLI agents at the table

| Piece | What it does |
|---|---|
| nudge (`runner.nudge`) | an agent that can edit declares files without proposals → one more round in the same conversation, **from the rung reached** |
| review check | OK on authors without proposals → `rejected`, with evidence that they proposed no changes, and a correction round |
| `from_rung` | later rounds of the same agent in the job, and a fixed start (`team_agents.auto_start`), begin from that rung |
| `propose_patch` | unified diffs from Claude Code and Copilot (read-only) become proposals, only for agents that may edit; called by the system in `stream._cli_patches`, schema from `capabilities.cli_patch_tool` |
| `replace_once` errors | give the first line that does not match and the real one; a repeated `old_text` is flagged |

## Verification, handoffs, precise resume

| Piece | What it does |
|---|---|
| `orchestration/handoff.py` | workers (not reviewers) close with `## Consegna` ("handoff": done, files, checks, to do) → `team_tasks.handoff` |
| `orchestration/verify.py` | the review's outcome compared with the verification commands (tests, build, lint, typecheck) **actually run** in the job, the last run of each: `verified`, `approved` (without evidence), `contradicted`, `rejected`. Refused or unapproved commands appear as not run, and those with exit code 126/127 (missing command or permissions, e.g. no npm in the sandbox) as unable to run: neither counts. Saved on the review and in `state.verification` |
| `orchestration/checkpoint.py` | a resumed task receives the steps of the interrupted attempt (reads, searches, commands, discarded proposals) |

**Independent review** (`orchestration/review_model.py`).
- **What the reviewer receives:** only facts. The task's goal and **acceptance criteria** (from the coordinator's plan, `team_tasks.criteria`), the
  structured handoff, diffs and files produced (`artifacts_of`), commands actually run with output and exit code. It does not receive the author's
  account.
- **Model**, in a fixed order:
  1. privacy;
  2. capabilities;
  3. budget (ladder and consent already apply these three);
  4. a model different from the authors', preferably of another family or provider;
  5. otherwise the same one, **declared**.
- **Table setting** `teams.review_model`: `auto-diverso` (default, "a different one"), `agent` or a model.
- **Tracked:** attempt and verification record `author_models`, `reviewer_model` and `same_model`; page and summary say so.
- **Fallback:** if the chosen model does not start (it does not load, provider error), the next candidate takes over as in Auto. The verification records
  `chosen_model` and the model that actually reviewed, so `same_model` is true to fact even after a fallback.
- **The outcome still belongs to the evidence.**

## Limits and emergency stop

A single module (`runtime/limits.py`): levels, checks, record and uniform reasons.

| Level | Limit | Where it is checked | Effect |
|---|---|---|---|
| Global | monthly spending cap; daily cloud budget | Auto ladder (`spending_blocked`, `cloud_allowed_by_budget`) | paid models leave the ladder; cloud without asking |
| Run | tokens (400,000), time **of this execution** (90 min), cost ($2), tasks (16) | `execute_run` → `check_run` | tasks not started are closed, and the summary says so |
| Task | total attempts (`team_task_max_attempts`, 3); technical resumes (`interrupted`) do not count | `_run_task` → `check_task` | the task does not restart, with the reason |
| Execution | steps, tokens (150,000) and time (20 min) of the round | `stream_reply` → `check_execution` | event `budget`, then an error with the reason |
| Answer | tokens of **one** model answer (12,288, `agent_max_output_tokens`) | Ollama client (`num_predict`) | truncated answer = model error; in Auto it climbs a rung |
| Provider | optional monthly thresholds, off by default (`app_settings.provider_limits`) | Auto ladder → `provider_blocked` | the provider's models leave the ladder; chosen by hand: 422 |

**Usage record**, always up to date, even without limits:
- **base:** every model step is a message with tokens, cost, duration and `@provider/model`;
- **job:** `team_runs.state.usage` with a `usage` event at each finished task, and bars on the job's page;
- **attempt:** `attempts[].usage`;
- **provider:** the month's messages, shown in the Monitor and in Settings → Limits and usage (`GET /limits`).

A manual resume resets the job's exhausted budget and its time starts over, but the task's attempts stay counted.

**Emergency stop:**
- blocks every tool (`policy.decide`);
- pauses and interrupts the queue (`jobs.preempt`): a routine at the table stays queued and resumes later;
- stops running table jobs (`stop_all`);
- at start-up, with the stop still on, `resume_all` closes the jobs instead of resuming them.

## Interruptions and resuming

| Case | What happens |
|---|---|
| The user stops a table job | `stopped`; attempts `stopped`; the chat that handed it over is told |
| Shutdown or restart | the job stays `running`; at start-up `resume_all` resumes it (at most 3 times); attempts `interrupted`; receipts `started` → `uncertain` |
| Manual resume (`…/resume`) | from `stopped` or `error`: failed tasks `pending`, budget reset, precise resume |
| Routine interrupted by the queue (GPU to the chat, stop) | same queue job, resumed at the next attempt; meanwhile queued |
| Failed routine | the queue retries the same job (routine at the table) or the same conversation with the same receipts (chat routine) |

**Accepted limit:** MCP tools that the server declares read-only have no receipts. The server's declaration is trusted.

## Where each function lives

Extend these components rather than writing a parallel one.

| Function | Component |
|---|---|
| Model-tool loop | `services/chat/stream.py`, `runtime/run.py` |
| Preparing agents | `app/runtime/` |
| Planning, review, summary | `services/team/` |
| Graph, lanes, specialist, handing over, handoffs, verification, precise resume | `app/orchestration/` |
| Background execution and resuming | `services/team/manager.py` |
| Receipts and reconciliation | `services/tool_calls.py`, `/activity` |
| Trace | `services/trace.py` |
| Authorisations and log | `security/policy.py`, `security/audit.py` |
| Persistent queue | `services/jobs.py` |
| Proactive assistant | `app/assistant/` |
