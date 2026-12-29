"""Contesto dell'editor (VS Code via MCP) dentro la richiesta al tavolo.

File aperto, righe selezionate e diagnostiche finiscono nel testo della richiesta con la forma
`percorso:riga-riga`: così il piano riconosce una richiesta precisa (`planning.mentioned_files`,
nota «Richiesta precisa» e `split_by_file`) e il tavolo parte dal punto esatto, senza analisi
preliminare. I percorsi si riportano relativi al workspace; uno che ne esce viene rifiutato.
"""

from pydantic import BaseModel, Field

from app.workspace.sandbox import relative_to_root, resolve_in_workspace

SELECTION_CHARS = 4000
MAX_DIAGNOSTICS = 20
DIAGNOSTIC_CHARS = 300
SEVERITIES = {"error": "errore", "warning": "avviso", "information": "info", "hint": "suggerimento"}


class Selection(BaseModel):
    start_line: int = Field(ge=1, description="Prima riga selezionata (da 1)")
    end_line: int = Field(ge=1, description="Ultima riga selezionata (compresa)")
    text: str = Field(default="", description="Testo selezionato (facoltativo)")


class Diagnostic(BaseModel):
    message: str = Field(min_length=1)
    line: int | None = Field(default=None, ge=1, description="Riga (da 1)")
    end_line: int | None = Field(default=None, ge=1)
    path: str | None = Field(default=None, description="File, se diverso da quello aperto")
    severity: str = Field(default="error", description="error, warning, information o hint")
    source: str = Field(default="", description="Chi la segnala: pyright, eslint, tsc…")


def relative_path(root: str, path: str) -> str:
    """Percorso relativo al workspace (anche da assoluto); WorkspacePathError se ne esce."""
    return relative_to_root(root, resolve_in_workspace(root, path, must_exist=False))


def _lines(start: int | None, end: int | None) -> str:
    if start is None:
        return ""
    return f":{start}" if end is None or end <= start else f":{start}-{end}"


def editor_request(
    request: str,
    root: str,
    *,
    file: str | None = None,
    selection: Selection | None = None,
    diagnostics: list[Diagnostic] | None = None,
) -> str:
    """La richiesta con il contesto dell'editor in coda (in italiano, come il resto)."""
    rel = relative_path(root, file) if file else None
    lines: list[str] = []
    if rel:
        span = _lines(selection.start_line, selection.end_line) if selection else ""
        lines.append(f"- File aperto: {rel}{span}")
    if selection and selection.text.strip():
        text = selection.text[:SELECTION_CHARS] + ("…" if len(selection.text) > SELECTION_CHARS
                                                   else "")  # fmt: skip
        where = f"{rel}{_lines(selection.start_line, selection.end_line)}" if rel else "selezione"
        lines.append(f"- Righe selezionate ({where}):\n```\n{text.rstrip()}\n```")
    shown = (diagnostics or [])[:MAX_DIAGNOSTICS]
    if shown:
        lines.append("- Diagnostiche dell'editor:")
        for d in shown:
            target = relative_path(root, d.path) if d.path else rel or "?"
            severity = SEVERITIES.get(d.severity.lower(), d.severity)
            source = f" [{d.source}]" if d.source else ""
            message = " ".join(d.message.split())[:DIAGNOSTIC_CHARS]
            lines.append(f"  - {target}{_lines(d.line, d.end_line)} {severity}{source}: {message}")
        if len(diagnostics or []) > MAX_DIAGNOSTICS:
            lines.append(f"  - … altre {len(diagnostics or []) - MAX_DIAGNOSTICS}")
    text = request.strip()
    if not text and shown:
        text = "Correggi le diagnostiche segnalate dall'editor."
    if not lines:
        return text
    return f"{text}\n\nContesto dall'editor (VS Code):\n" + "\n".join(lines)


__all__ = ["Diagnostic", "Selection", "editor_request", "relative_path"]
