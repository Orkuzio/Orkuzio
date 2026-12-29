"""Git del workspace (piano, fase 6): storia, commit, rami e pull request.

Si usa il comando `git` (niente shell, argomenti fissi, tempo massimo). La lettura è libera;
le operazioni che scrivono (ramo, commit, push) partono solo da un'azione esplicita
dell'utente (pulsante «Crea pull request»), mai da un agente.
"""

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

GIT_TIMEOUT_S = 30
SEP = "\x1f"  # separatore dei campi in `git log --format`


class GitError(ValueError):
    """Errore di git spiegato: lo legge l'utente o il modello."""


def _git_env() -> dict[str, str]:
    env = {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "HOME": str(Path.home())}
    if os.name == "nt":  # git sta dove lo mette l'installer: si usa il PATH di sistema
        keep = ("PATH", "SYSTEMROOT", "USERPROFILE", "TEMP")
        return env | {k: os.environ[k] for k in keep if k in os.environ}
    return env | {"PATH": "/usr/bin:/bin:/usr/local/bin"}


def run_git(root: str | Path, *args: str, timeout: int = GIT_TIMEOUT_S) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_git_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError(f"git non disponibile: {exc}") from exc
    if result.returncode != 0:
        raise GitError((result.stderr or result.stdout).strip()[:500] or "errore di git")
    return result.stdout


def is_repo(root: str | Path) -> bool:
    try:
        return run_git(root, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except GitError:
        return False


@dataclass(frozen=True)
class Commit:
    hash: str
    author: str
    date: str  # ISO 8601
    subject: str
    body: str = ""
    files: tuple[str, ...] = field(default_factory=tuple)

    @property
    def short(self) -> str:
        return self.hash[:8]


def log(
    root: str | Path, limit: int = 30, *, path: str | None = None, since: str | None = None
) -> list[Commit]:
    """Commit dal più recente. `since`: solo quelli dopo questo hash (escluso)."""
    args = ["log", "--format=%H", f"-n{max(1, min(limit, 2000))}"]
    if since:
        args.append(f"{since}..HEAD")
    if path:
        args += ["--", path]
    try:
        hashes = run_git(root, *args).split()
    except GitError as exc:
        if "does not have any commits" in str(exc) or "unknown revision" in str(exc):
            return []
        raise
    return [commit(root, h) for h in hashes]


def commit(root: str | Path, ref: str) -> Commit:
    fields = run_git(root, "show", "--no-patch", f"--format=%H{SEP}%an{SEP}%aI{SEP}%s{SEP}%b", ref)
    parts = fields.rstrip("\n").split(SEP, 4)
    names = run_git(root, "show", "--format=", "--name-only", ref).split("\n")
    return Commit(
        parts[0],
        parts[1],
        parts[2],
        parts[3],
        parts[4].strip() if len(parts) > 4 else "",
        tuple(n for n in names if n.strip()),
    )


def show(root: str | Path, ref: str, max_chars: int = 12_000) -> str:
    """Messaggio, file e diff di un commit (tagliato)."""
    if ref.startswith("-"):
        raise GitError("Riferimento non valido")
    out = run_git(
        root, "show", "--stat", "--patch", "--format=commit %H%nAutore: %an%nData: %aI%n%n%B", ref
    )
    if len(out) > max_chars:
        out = out[:max_chars] + "\n[… diff tagliato]"
    return out


def current_branch(root: str | Path) -> str:
    return run_git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()


def head(root: str | Path) -> str | None:
    try:
        return run_git(root, "rev-parse", "HEAD").strip()
    except GitError:
        return None


def branches(root: str | Path) -> list[str]:
    out = run_git(root, "branch", "--format=%(refname:short)")
    return [b.strip() for b in out.splitlines() if b.strip()]


def remote_url(root: str | Path, remote: str = "origin") -> str | None:
    try:
        return run_git(root, "remote", "get-url", remote).strip() or None
    except GitError:
        return None


def changed_files(root: str | Path) -> list[str]:
    """File modificati o nuovi rispetto a HEAD, solo dentro la cartella del workspace e con i
    percorsi relativi a lei (il workspace può essere una sottocartella del repository)."""
    prefix = run_git(root, "rev-parse", "--show-prefix").strip()
    out = run_git(root, "status", "--porcelain", "--untracked-files=all", "--", ".")
    files = []
    for line in out.splitlines():
        if len(line) <= 3:
            continue
        path = line[3:].strip().split(" -> ")[-1].strip('"')
        if path.startswith(prefix):
            files.append(path[len(prefix) :])
    return files


def commit_text(c: Commit, diff_chars: int = 1_500, root: str | Path | None = None) -> str:
    """Testo di un commit per l'indice: messaggio, file e l'inizio del diff."""
    text = f"{c.subject}\n{c.body}\nFile: {', '.join(c.files[:40])}"
    if root is not None and diff_chars:
        try:
            diff = run_git(root, "show", "--format=", "--unified=1", c.hash)[:diff_chars]
            text += f"\n{diff}"
        except GitError:
            pass
    return text.strip()
