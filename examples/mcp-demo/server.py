"""Server MCP di prova per il client dell'orchestratore: un'agenda in un file JSON.

- `list_events` è di sola lettura (parte senza conferma);
- `add_event` scrive (l'orchestratore chiede conferma prima di chiamarlo).

Avvio come server locale (stdio), dalle impostazioni dei server MCP:
    comando: <repo>/backend/.venv/bin/python
    argomenti: <repo>/examples/mcp-demo/server.py
"""

import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

AGENDA = Path(__file__).with_name("agenda.json")
mcp = MCPServer("Agenda di prova", instructions="Eventi dell'agenda dell'utente.")


def _load() -> list[dict[str, str]]:
    source = AGENDA if AGENDA.exists() else AGENDA.with_name("agenda.example.json")
    return json.loads(source.read_text()) if source.exists() else []


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_events(day: str = "") -> list[dict[str, str]]:
    """Eventi in agenda. `day` (AAAA-MM-GG) filtra un giorno; vuoto = tutti."""
    return [e for e in _load() if not day or e["day"] == day]


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
def add_event(day: str, title: str, time: str = "") -> str:
    """Aggiunge un evento: giorno AAAA-MM-GG, titolo, ora facoltativa (HH:MM)."""
    events = _load()
    events.append({"day": day, "time": time, "title": title})
    AGENDA.write_text(json.dumps(events, ensure_ascii=False, indent=1))
    return f"Aggiunto: {day} {time} {title}".strip()


if __name__ == "__main__":
    mcp.run()
