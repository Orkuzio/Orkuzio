"""Logica della chat: preparazione della conversazione e streaming della risposta.

Una conversazione legata a un workspace usa gli strumenti (agent loop): il modello chiama
un tool, riceve il risultato e prosegue, fino a una risposta senza chiamate o al limite di passi.
Con il modello "auto" il sistema sceglie il modello e, se non ce la fa, sale lungo la scala
(vedi app/agents/auto.py).

Moduli: `prompts` (prompt di sistema), `prepare` (richiesta e scala dei modelli), `context`
(progetto, conversazioni passate, memoria, attività), `auto` (partenza della scala),
`persistence` (messaggi), `tools` (strumenti), `images` (immagini), `stream` (risposta).
Qui si riesportano i nomi, così `from app.services.chat import …` resta com'era."""

from app.services.chat.auto import (
    AutoChoice,
    choose_auto_start,
)
from app.services.chat.context import (
    LONG_TERM_FACTS,
    OPEN_TASKS,
    PAST_TURN_CHARS,
    PAST_TURN_MIN_SCORE,
    PAST_TURNS,
    PROJECT_CONTEXT_CHARS,
    PROJECT_CONTEXT_SHARE,
    gather_sections,
    long_term_context,
    open_tasks_context,
)
from app.services.chat.images import (
    _generate_images,
)
from app.services.chat.persistence import (
    STAT_KEYS,
    _assistant_row,
    _hardware,
    _save_message,
)
from app.services.chat.prepare import (
    PreparedChat,
    _image_rung,
    _image_source,
    _load_attachments,
    _manual_rung,
    _safe_models,
    _unprocessable,
    pending_overlay,
    prepare_chat,
    resolve_ladder,
    spending_blocked,
)
from app.services.chat.prompts import (
    LANGUAGE_RULE,
    TITLE_MAX,
    TOOL_NAMES,
    TOOL_PREVIEW_CHARS,
    TOOL_TIMEOUT_S,
    UNTRUSTED_RULE,
    agent_system_prompt,
    base_system_prompt,
    make_title,
    system_prompt,
    to_chat_message,
)
from app.services.chat.stream import (
    stream_reply,
)
from app.services.chat.tools import (
    MCP_TOOL_TIMEOUT_S,
    TOOL_TIMEOUTS_S,
    _answer_check,
    _execute_tool,
)

__all__ = [
    "AutoChoice",
    "LANGUAGE_RULE",
    "LONG_TERM_FACTS",
    "MCP_TOOL_TIMEOUT_S",
    "OPEN_TASKS",
    "PAST_TURNS",
    "PAST_TURN_CHARS",
    "PAST_TURN_MIN_SCORE",
    "PROJECT_CONTEXT_CHARS",
    "PROJECT_CONTEXT_SHARE",
    "PreparedChat",
    "STAT_KEYS",
    "TITLE_MAX",
    "TOOL_NAMES",
    "TOOL_PREVIEW_CHARS",
    "TOOL_TIMEOUTS_S",
    "TOOL_TIMEOUT_S",
    "UNTRUSTED_RULE",
    "_answer_check",
    "_assistant_row",
    "_execute_tool",
    "_generate_images",
    "_hardware",
    "_image_rung",
    "_image_source",
    "_load_attachments",
    "_manual_rung",
    "_safe_models",
    "_save_message",
    "_unprocessable",
    "agent_system_prompt",
    "base_system_prompt",
    "choose_auto_start",
    "long_term_context",
    "make_title",
    "gather_sections",
    "open_tasks_context",
    "pending_overlay",
    "prepare_chat",
    "resolve_ladder",
    "spending_blocked",
    "stream_reply",
    "system_prompt",
    "to_chat_message",
]
