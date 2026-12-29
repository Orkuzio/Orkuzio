"""Nomi del progetto scritti quasi giusti in un comando («bollettes» per «bollette»).

Visto dal vivo in 14 lavori su 64: il comando fallisce perché il modulo o il file non esiste, e il
modello insiste o conclude senza prove. Si guarda solo ciò che il comando ha detto di non trovare:
un nome che esiste non si tocca mai, anche se nel progetto ce n'è uno simile."""

import re
from pathlib import Path

from app.tools.commands import SANDBOX_ROOT
from app.workspace.files import intended_path
from app.workspace.sandbox import WorkspacePathError

_MODULE = re.compile(r"No module named '([\w.]+)'")
_NO_FILE = re.compile(r"no such file or directory|file or directory not found", re.I)
_NODE = re.compile(r"Cannot find module '([^'\n]+)'")
# Il percorso nel messaggio: tra virgolette, prima di «: No such file» o in fondo dopo i due punti.
_PATHS = re.compile(
    r"['\"]([^'\"\n]+)['\"]|([^\s:]+): No such file|(?:not found|directory): ([^\s'\"]+)"
)
_MANIFESTS = ("requirements*.txt", "pyproject.toml")


def _path(root: str, path: str, overlay: dict[str, str] | None) -> str | None:
    try:
        return intended_path(root, path, overlay)
    except (WorkspacePathError, OSError, ValueError):
        return None


def _is_dependency(root: str, module: str) -> bool:
    """Una libreria da installare, non un nome scritto male («requests» accanto a `request/`)."""
    top = re.compile(rf"(?<![\w-]){re.escape(module.split('.')[0])}(?![\w-])", re.I)
    return any(
        top.search(file.read_text("utf-8", "replace"))
        for pattern in _MANIFESTS
        for file in Path(root).glob(pattern)
        if file.is_file()
    )


def _module(root: str, name: str, overlay: dict[str, str] | None) -> str | None:
    path = name.replace(".", "/")
    right = _path(root, path, overlay) or _path(root, f"{path}.py", overlay)
    if right is None or _is_dependency(root, name):
        return None
    return right.removesuffix(".py").replace("/", ".")


def misnamed(output: str, root: str, overlay: dict[str, str] | None = None) -> dict[str, str]:
    """{nome che il comando non ha trovato: nome giusto nel progetto}."""
    found: dict[str, str] = {}
    for name in _MODULE.findall(output):
        if right := _module(root, name, overlay):
            found[name] = right
    paths = _NODE.findall(output)
    for line in output.splitlines():
        if _NO_FILE.search(line):
            paths += [a or b or c for a, b, c in _PATHS.findall(line)]
    for raw in paths:
        path = raw.removeprefix(f"{SANDBOX_ROOT}/").removeprefix("./").rstrip("/")
        if path and (right := _path(root, path, overlay)):
            found[path] = right
    return found


def rename(command: str, names: dict[str, str]) -> str:
    for wrong, right in names.items():
        command = re.sub(rf"(?<![\w-]){re.escape(wrong)}(?![\w-])", lambda _, r=right: r, command)
    return command
