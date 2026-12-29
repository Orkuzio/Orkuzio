"""Tavolo di lavoro: un coordinatore pianifica, gli agenti delle sezioni eseguono, il
coordinatore riassume (piano, fase 5).

Ogni compito parte quando sono pronti quelli da cui dipende: i modelli cloud lavorano in
parallelo, quelli locali in fila per server (con 16 GB di VRAM non stanno insieme in memoria).
Ogni compito usa lo stesso ciclo della chat (strumenti, Auto con scalata, statistiche) in una
conversazione interna di tipo "team". Le modifiche proposte sono visibili ai compiti successivi,
la revisione può chiedere correzioni e, se qualcosa fallisce, il coordinatore ripianifica.

Moduli: `setup` (tavolo predefinito), `planning` (piano del coordinatore), `material`
(documenti e memoria), `review` (revisione e ripianificazione), `prompts` (istruzioni ed
eventi), `consent` (cloud e modelli degli agenti), `runner` (esecuzione). Qui si riesportano i
nomi, così `from app.services.team import …` resta com'era.
"""

from app.services.team.consent import (
    CONSENT_TIMEOUT_S,
    _consents,
    agent_ladder,
    cloud_agents,
    cloud_allowed_by_budget,
    commands_of,
    give_budget,
    give_consent,
)
from app.services.team.material import (
    LOCAL_CONTEXT_CHARS,
    MATERIAL_CONTEXT_SHARE,
    MAX_CONTEXT_CHARS,
    MEMORY_RUNS,
    MEMORY_SUMMARY_CHARS,
    PLANNING_EXCERPT_CHARS,
    TableMaterial,
    load_material,
    material_budget,
    team_memory,
)
from app.services.team.planning import (
    PlannedTask,
    collect_text,
    parse_plan,
    parse_plan_json,
    planning_messages,
    roster,
)
from app.services.team.prompts import (
    SUMMARY_OUTPUT_CHARS,
    SUMMARY_TOTAL_CHARS,
    _event,
    _task_info,
    agent_header,
    summary_prompt,
    summary_system,
    task_prompt,
)
from app.services.team.review import (
    MAX_EXTRA_TASKS,
    MAX_REVIEW_ROUNDS,
    REPLAN_OUTPUT_CHARS,
    REVIEW_RULE,
    VERDICT,
    edits,
    is_review,
    parse_extra_tasks,
    replan_messages,
    review_round,
    review_verdict,
)
from app.services.team.runner import (
    Emit,
    TaskRun,
    _finish,
    _run_task,
    run_team,
)
from app.services.team.setup import (
    DEFAULT_AGENTS,
    DEFAULT_PROFILES,
    DEFAULT_SECTIONS,
    MAX_TASKS,
    PREVIOUS_OUTPUT_CHARS,
    READ_ONLY_TOOLS,
    default_team,
    load_team,
    team_for_workspace,
)

__all__ = [
    "CONSENT_TIMEOUT_S",
    "DEFAULT_AGENTS",
    "DEFAULT_PROFILES",
    "DEFAULT_SECTIONS",
    "Emit",
    "LOCAL_CONTEXT_CHARS",
    "MATERIAL_CONTEXT_SHARE",
    "MAX_CONTEXT_CHARS",
    "MAX_EXTRA_TASKS",
    "MAX_REVIEW_ROUNDS",
    "MAX_TASKS",
    "MEMORY_RUNS",
    "MEMORY_SUMMARY_CHARS",
    "PLANNING_EXCERPT_CHARS",
    "PREVIOUS_OUTPUT_CHARS",
    "PlannedTask",
    "READ_ONLY_TOOLS",
    "REPLAN_OUTPUT_CHARS",
    "REVIEW_RULE",
    "SUMMARY_OUTPUT_CHARS",
    "SUMMARY_TOTAL_CHARS",
    "TableMaterial",
    "TaskRun",
    "VERDICT",
    "_consents",
    "_event",
    "_finish",
    "_run_task",
    "_task_info",
    "agent_header",
    "agent_ladder",
    "cloud_agents",
    "cloud_allowed_by_budget",
    "collect_text",
    "commands_of",
    "default_team",
    "team_for_workspace",
    "edits",
    "give_budget",
    "give_consent",
    "is_review",
    "load_material",
    "load_team",
    "material_budget",
    "parse_extra_tasks",
    "parse_plan",
    "parse_plan_json",
    "planning_messages",
    "replan_messages",
    "review_round",
    "review_verdict",
    "roster",
    "run_team",
    "summary_prompt",
    "summary_system",
    "task_prompt",
    "team_memory",
]
