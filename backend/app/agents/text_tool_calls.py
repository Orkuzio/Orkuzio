"""Recupero delle chiamate a strumenti scritte come testo.

Alcuni modelli locali (es. qwen2.5-coder) non usano il campo `tool_calls` e scrivono la
chiamata nel contenuto: un oggetto JSON {"name": ..., "arguments": {...}}, a volte dentro
```json``` o <tool_call>…</tool_call>. Se il testo è *solo* questo, lo trattiamo come chiamata.
"""

import json
import re
from typing import Any

from app.llm.base import ToolCall

_WRAPPERS = re.compile(
    r"^\s*(?:```(?:json)?\s*(?P<fenced>.*?)\s*```|<tool_call>\s*(?P<tagged>.*?)\s*</tool_call>)\s*$",
    re.S,
)


def _as_call(obj: Any, tool_names: set[str], index: int) -> ToolCall | None:
    if not isinstance(obj, dict):
        return None
    if "function" in obj and isinstance(obj["function"], dict):  # formato OpenAI
        obj = obj["function"]
    name = obj.get("name")
    args = obj.get("arguments", obj.get("parameters", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return None
    if name not in tool_names or not isinstance(args, dict):
        return None
    return ToolCall(id=f"text_call_{index}", name=name, arguments=args)


_BLOCKS = re.compile(
    r"```(?:json)?\s*(?P<fenced>\{.*?\})\s*```|<tool_call>\s*(?P<tagged>.*?)\s*</tool_call>", re.S
)


def _embedded_calls(content: str, tool_names: set[str]) -> list[ToolCall]:
    """Chiamate in blocchi ```json o <tool_call> dentro un testo più lungo. Visto nel benchmark:
    qwen2.5-coder scrive la chiamata a propose_edit e subito dopo la consegna; scartarla
    voleva dire 0 modifiche su 8 compiti. Valgono solo i blocchi che sono chiamate vere
    (strumento offerto, argomenti oggetto)."""
    calls: list[ToolCall] = []
    # Una chiamata in JSON nudo all'inizio, seguita da altro testo (anche questo visto).
    head = content.lstrip()
    if head.startswith("{"):
        try:
            obj, _ = json.JSONDecoder().raw_decode(head)
        except json.JSONDecodeError:
            obj = None
        if (call := _as_call(obj, tool_names, 0)) is not None:
            calls.append(call)
    for match in _BLOCKS.finditer(content):
        try:
            obj = json.loads(match.group("fenced") or match.group("tagged") or "")
        except json.JSONDecodeError:
            continue
        if (call := _as_call(obj, tool_names, len(calls))) is not None:
            calls.append(call)
    return calls


def extract_text_tool_calls(content: str, tool_names: set[str]) -> list[ToolCall]:
    """Le chiamate contenute in `content`: il testo intero se è solo una chiamata, altrimenti
    i blocchi ```json / <tool_call> che sono chiamate valide; [] se non ce ne sono."""
    strict = _whole_text_calls(content, tool_names)
    return strict or _embedded_calls(content, tool_names)


def _whole_text_calls(content: str, tool_names: set[str]) -> list[ToolCall]:
    text = content.strip()
    if not text:
        return []
    wrapped = _WRAPPERS.match(text)
    if wrapped:
        text = (wrapped.group("fenced") or wrapped.group("tagged") or "").strip()
    candidates: list[Any] = []
    try:
        parsed = json.loads(text)
        candidates = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        # Più oggetti uno per riga.
        try:
            candidates = [json.loads(line) for line in text.splitlines() if line.strip()]
        except json.JSONDecodeError:
            return []
    calls = [_as_call(c, tool_names, i) for i, c in enumerate(candidates)]
    return [c for c in calls if c] if all(calls) else []
