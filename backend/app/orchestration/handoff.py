"""Passaggi di consegna strutturati tra agenti.

Ogni agente (tranne chi rivede) chiude il suo risultato con una sezione «## Consegna»: cosa ha
fatto, quali file, quali verifiche, cosa resta. Si salva sul compito (`team_tasks.handoff`): chi
viene dopo la vede per prima, la sintesi e l'interfaccia la mostrano. Se manca, il risultato resta
testo libero come prima.
"""

import re

HANDOFF_RULE = (
    "Chiudi il risultato con una sezione «## Consegna» per chi viene dopo, con quattro righe:\n"
    "- Fatto: <cosa hai fatto, in una frase>\n"
    "- File: <file letti o modificati, separati da virgole, o «nessuno»>\n"
    "- Verifiche: <comandi o test eseguiti e il loro esito, o «nessuna»>\n"
    "- Da fare: <cosa resta, o «niente»>"
)

FIELDS = {"fatto": "done", "file": "files", "verifiche": "checks", "da fare": "todo"}
SECTION = re.compile(r"#+\s*Consegna\s*\n(.*)", re.I | re.S)
LINE = re.compile(r"^\s*[-*]?\s*\**\s*(fatto|file|verifiche|da fare)\s*\**\s*:\s*\**\s*(.*)$", re.I)
EMPTY = {"nessuno", "nessuna", "niente", "-", "—", ""}


_QUOTED = re.compile(r"`([^`\n]+)`")
_COMMENT = re.compile(r"\([^()]*\)")
_VERB = re.compile(
    r"^(?:(?:file|nuov[oi]|lett[oi]|creat[oi]|modificat[oi]|propost[oi]|aggiornat[oi])\b[\s:]*)+",
    re.I,
)


def _files(value: str) -> list[str]:
    """I percorsi della riga «File», senza i commenti che i modelli ci scrivono attorno (visto dal
    vivo: «`README.md` (lettura)» segnalato come file che non esiste)."""
    if value.lower() in EMPTY or value.lower().startswith("nessun"):
        return []
    found: list[str] = []
    for part in re.split(r",|;", _COMMENT.sub("", value)):
        found += _QUOTED.findall(part) or [_VERB.sub("", part.strip(" `"))]
    return list(dict.fromkeys(f.strip() for f in found if f.strip()))


def parse_handoff(output: str) -> dict[str, object] | None:
    """{done, files, checks, todo} dall'ultima sezione «Consegna», o None."""
    matches = list(SECTION.finditer(output))
    if not matches:
        return None
    out: dict[str, object] = {}
    for line in matches[-1].group(1).splitlines():
        match = LINE.match(line)
        if not match:
            continue
        key, value = FIELDS[match.group(1).lower()], match.group(2).strip().strip("*_ ").strip()
        if key == "files":
            out[key] = _files(value)
        elif key == "checks":
            # «Nessuna verifica eseguita»: non è una verifica dichiarata.
            out[key] = "" if value.lower() in EMPTY or value.lower().startswith("nessun") else value
        else:
            out[key] = "" if value.lower() in EMPTY else value
    return out or None


def handoff_text(handoff: dict[str, object]) -> str:
    """La consegna come testo per chi viene dopo."""
    files = handoff.get("files") or []
    return "\n".join(
        [
            "Consegna:",
            f"- Fatto: {handoff.get('done') or '—'}",
            f"- File: {', '.join(str(f) for f in files) if files else 'nessuno'}"  # type: ignore[union-attr]
            + (
                f" (non esistono: {', '.join(str(f) for f in handoff['missing_files'])})"  # type: ignore[union-attr]
                if handoff.get("missing_files")
                else ""
            ),
            f"- Verifiche: {handoff.get('checks') or 'nessuna'}",
            f"- Da fare: {handoff.get('todo') or 'niente'}",
        ]
    )
