"""Estrazione dei ricordi da una conversazione (funzioni pure: prompt e lettura del JSON).

Un modello locale (qwen3:8b di default) legge la conversazione e restituisce fatti strutturati,
entità e relazioni. Riceve anche i ricordi già noti più simili, così può dire quali aggiorna
(«replaces») invece di duplicarli.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

FACT_KINDS = ("profile", "preference", "decision", "problem", "solution", "project", "fact")
ENTITY_KINDS = ("project", "technology", "module", "file", "problem", "person", "tool", "concept")
MAX_FACTS = 12
MAX_ENTITIES = 20
MAX_RELATIONS = 24
TRANSCRIPT_CHARS = 14_000

SYSTEM = """You extract long-term memories from a conversation between a user and an AI assistant.
Keep only durable information that will help in future conversations:
- profile: who the user is, their hardware, tools, accounts, habits
- preference: how the user wants things done
- decision: choices made about a project (architecture, libraries, rules)
- problem: bugs or issues found, with project, module and file when mentioned
- solution: how a problem was solved or should be solved, with file and function
- project: what a project is, its stack, its purpose
- fact: other durable facts
Ignore greetings, small talk, generic knowledge anyone could look up, and anything temporary.
Each memory is ONE self-contained sentence: name the project, module and file explicitly,
never write "the user's project" or "this file". Write memories in the language of the
conversation.

Known memories are listed with their id. If a new memory updates or contradicts a known one,
set "replaces" to that id. If something is already known exactly, do not repeat it.

Also list the entities involved (projects, technologies, modules, files, problems, people,
tools, concepts) and the relations between them (e.g. "uses", "part of", "has problem",
"solved by", "depends on", "located in").

Reply with JSON only, no other text:
{"facts": [{"kind": "...", "subject": "<project or topic, short>", "content": "...",
  "confidence": 0.0-1.0, "replaces": "<id or null>", "entities": ["<entity name>"],
  "decision": {"rationale": "<why>", "alternatives": ["<option not chosen>"],
               "revisit": "<when or under which condition to reconsider, or null>",
               "revisit_on": "<YYYY-MM-DD or null>"}}],
(only decisions have "decision"; fill only what the conversation actually says.)
 "entities": [{"name": "...", "kind": "...", "description": "<short>"}],
 "relations": [{"source": "<entity name>", "target": "<entity name>", "kind": "..."}]}
If there is nothing worth remembering, reply {"facts": [], "entities": [], "relations": []}."""


@dataclass(frozen=True)
class KnownFact:
    id: str
    content: str


@dataclass(frozen=True)
class ExtractedFact:
    kind: str
    subject: str
    content: str
    confidence: float
    replaces: str | None = None
    entities: tuple[str, ...] = ()
    details: dict[str, Any] | None = None  # solo per le decisioni


@dataclass(frozen=True)
class ExtractedEntity:
    name: str
    kind: str
    description: str = ""


@dataclass(frozen=True)
class ExtractedRelation:
    source: str
    target: str
    kind: str


@dataclass(frozen=True)
class Extraction:
    facts: list[ExtractedFact] = field(default_factory=list)
    entities: list[ExtractedEntity] = field(default_factory=list)
    relations: list[ExtractedRelation] = field(default_factory=list)


def transcript(turns: list[tuple[str, str]], limit: int = TRANSCRIPT_CHARS) -> str:
    """Conversazione come testo; se è lunga resta la parte finale (la più recente)."""
    lines = [f"{'User' if role == 'user' else 'Assistant'}: {text.strip()}"
             for role, text in turns if text.strip()]  # fmt: skip
    text = "\n\n".join(lines)
    return text if len(text) <= limit else "[…]\n" + text[-limit:]


def extraction_messages(
    conversation: str, known: list[KnownFact], context: str = ""
) -> list[tuple[str, str]]:
    known_text = "\n".join(f"- {k.id}: {k.content}" for k in known) or "(none)"
    user = f"{context}\n\n" if context else ""
    user += f"Known memories:\n{known_text}\n\nConversation:\n{conversation}"
    return [("system", SYSTEM), ("user", user)]


def entity_key(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())[:200]


def _text(value: object, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def decision_details(raw: object) -> dict[str, Any] | None:
    """Motivazione, alternative, quando rivederla: solo campi validi, testi corti."""
    if not isinstance(raw, dict):
        return None
    alternatives = raw.get("alternatives")
    details: dict[str, Any] = {
        "rationale": _text(raw.get("rationale"), 600),
        "alternatives": [
            _text(a, 200)
            for a in (alternatives if isinstance(alternatives, list) else [])[:6]
            if _text(a, 200)
        ],
        "revisit": _text(raw.get("revisit"), 300),
        "state": "active",
    }
    revisit_on = str(raw.get("revisit_on") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", revisit_on):
        details["revisit_on"] = revisit_on
    details = {k: v for k, v in details.items() if v}
    return details if set(details) - {"state"} else None


def parse_extraction(text: str, known_ids: set[str]) -> Extraction:
    """JSON del modello → ricordi validi (campi controllati, tipi ammessi, limiti)."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    match = re.search(r"\{.*\}", cleaned, re.S)
    if not match:
        return Extraction()
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return Extraction()
    if not isinstance(data, dict):
        return Extraction()

    facts: list[ExtractedFact] = []
    for raw in data.get("facts") or []:
        if not isinstance(raw, dict) or len(facts) >= MAX_FACTS:
            continue
        content = _text(raw.get("content"), 600)
        if len(content) < 8:
            continue
        kind = str(raw.get("kind") or "fact").lower()
        try:
            confidence = min(1.0, max(0.0, float(raw.get("confidence") or 0.7)))
        except (TypeError, ValueError):
            confidence = 0.7
        replaces = str(raw.get("replaces") or "") or None
        raw_names = raw.get("entities")
        names: list[object] = raw_names if isinstance(raw_names, list) else []
        facts.append(ExtractedFact(
            kind=kind if kind in FACT_KINDS else "fact",
            subject=_text(raw.get("subject"), 200),
            content=content,
            confidence=confidence,
            replaces=replaces if replaces in known_ids else None,
            entities=tuple(_text(n, 200) for n in names[:8] if _text(n, 200)),
            details=decision_details(raw.get("decision")) if kind == "decision" else None,
        ))  # fmt: skip

    entities: dict[str, ExtractedEntity] = {}
    for raw in data.get("entities") or []:
        if not isinstance(raw, dict) or len(entities) >= MAX_ENTITIES:
            continue
        name = _text(raw.get("name"), 200)
        if not name:
            continue
        kind = str(raw.get("kind") or "concept").lower()
        entities.setdefault(entity_key(name), ExtractedEntity(
            name, kind if kind in ENTITY_KINDS else "concept", _text(raw.get("description"), 300)
        ))  # fmt: skip
    # Le entità citate dai fatti esistono anche se il modello non le ha elencate.
    for fact in facts:
        for name in fact.entities:
            entities.setdefault(entity_key(name), ExtractedEntity(name, "concept"))

    relations: list[ExtractedRelation] = []
    for raw in data.get("relations") or []:
        if not isinstance(raw, dict) or len(relations) >= MAX_RELATIONS:
            continue
        source, target = _text(raw.get("source"), 200), _text(raw.get("target"), 200)
        kind = _text(raw.get("kind"), 60) or "related to"
        if source and target and entity_key(source) != entity_key(target):
            for name in (source, target):
                entities.setdefault(entity_key(name), ExtractedEntity(name, "concept"))
            relations.append(ExtractedRelation(source, target, kind))
    return Extraction(facts, list(entities.values()), relations)
