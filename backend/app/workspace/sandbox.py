"""Confinamento dei percorsi: ogni accesso ai file passa da qui (piano §3, sicurezza RF-03)."""

from pathlib import Path

# Cartelle che non si leggono e non si scrivono mai, anche se dentro il workspace.
FORBIDDEN_PARTS = {".git"}


class WorkspacePathError(ValueError):
    """Percorso fuori dal workspace, inesistente o vietato."""


def strip_root_name(base: Path, relative: str) -> str:
    """I percorsi partono dalla root del workspace. I modelli ci mettono spesso davanti il nome
    della cartella del progetto («italyparking_plugin/includes/…», visto dal vivo con tre
    modelli di fila, anche dopo l'errore che indicava il percorso giusto): si toglie, a meno che
    nel progetto esista davvero una sottocartella con quel nome."""
    cleaned = relative.removeprefix("./")
    name = base.name
    if (cleaned == name or cleaned.startswith(f"{name}/")) and not (base / name).exists():
        cleaned = cleaned[len(name) :].lstrip("/") or "."
    return cleaned


def resolve_in_workspace(root: str | Path, relative: str, *, must_exist: bool = True) -> Path:
    """Risolve `relative` dentro `root` seguendo i symlink; rifiuta tutto ciò che esce."""
    base = Path(root).resolve(strict=True)
    cleaned = strip_root_name(base, (relative or ".").strip())
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve(strict=False)
    if resolved != base and base not in resolved.parents:
        raise WorkspacePathError(f"Percorso fuori dal workspace: {relative}")
    rel_parts = resolved.relative_to(base).parts
    if FORBIDDEN_PARTS.intersection(rel_parts):
        raise WorkspacePathError(f"Percorso non accessibile: {relative}")
    if must_exist and not resolved.exists():
        raise WorkspacePathError(f"Percorso inesistente: {relative}")
    return resolved


def relative_to_root(root: str | Path, path: Path) -> str:
    rel = path.resolve().relative_to(Path(root).resolve())
    return rel.as_posix() or "."


def validate_workspace_root(path: str, allowed_parents: list[str]) -> Path:
    """La root di un workspace deve essere una cartella esistente sotto una radice ammessa."""
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_dir():
        raise WorkspacePathError(f"Cartella inesistente: {path}")
    allowed = [Path(p).expanduser().resolve() for p in allowed_parents]
    if not any(resolved == a or a in resolved.parents for a in allowed):
        roots = ", ".join(str(a) for a in allowed)
        raise WorkspacePathError(f"La cartella deve stare sotto una radice ammessa ({roots})")
    return resolved
