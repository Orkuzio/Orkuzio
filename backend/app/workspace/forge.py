"""Pull request su GitHub e merge request su GitLab (piano, fase 6).

Parte solo da un'azione esplicita dell'utente: crea un ramo dal punto attuale, fa il commit dei
file scelti (di solito le modifiche proposte dagli agenti e applicate), fa il push su `origin`
con le credenziali git dell'utente e apre la richiesta via API con il token del workspace.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from app.workspace import git

BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


@dataclass(frozen=True)
class Remote:
    kind: str  # github | gitlab
    host: str
    path: str  # owner/repo (o gruppi/sottogruppi/progetto per GitLab)

    def api_base(self, custom: str | None = None) -> str:
        if custom:
            return custom.rstrip("/")
        if self.kind == "github":
            return (
                "https://api.github.com"
                if self.host == "github.com"
                else f"https://{self.host}/api/v3"
            )
        return f"https://{self.host}/api/v4"


def parse_remote(url: str | None) -> Remote | None:
    """`git@github.com:a/b.git`, `https://github.com/a/b(.git)`, idem per GitLab."""
    if not url:
        return None
    match = re.match(r"^(?:[\w.+-]+@)?([\w.-]+):(?!//)(.+?)(?:\.git)?/?$", url) or re.match(
        r"^(?:https?|ssh)://(?:[^@/]+@)?([\w.-]+)(?::\d+)?/(.+?)(?:\.git)?/?$", url
    )
    if not match:
        return None
    host, path = match.group(1), match.group(2)
    kind = "github" if "github" in host else "gitlab" if "gitlab" in host else ""
    return Remote(kind, host, path) if kind and "/" in path else None


@dataclass(frozen=True)
class PullRequest:
    url: str
    number: int | None
    branch: str
    base: str
    commit: str


class ForgeError(ValueError):
    pass


# Sostituibile nei test (MockTransport).
transport: httpx.AsyncBaseTransport | None = None


async def _open(
    remote: Remote, token: str, api: str | None, title: str, body: str, branch: str, base: str
) -> tuple[str, int | None]:
    async with httpx.AsyncClient(timeout=30, transport=transport) as http:
        if remote.kind == "github":
            response = await http.post(
                f"{remote.api_base(api)}/repos/{remote.path}/pulls",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json={"title": title, "head": branch, "base": base, "body": body},
            )
            if response.status_code >= 400:
                detail = response.json().get("message", response.text[:200])
                raise ForgeError(f"GitHub {response.status_code}: {detail}")
            data = response.json()
            return data["html_url"], data.get("number")
        response = await http.post(
            f"{remote.api_base(api)}/projects/{quote(remote.path, safe='')}/merge_requests",
            headers={"PRIVATE-TOKEN": token},
            json={
                "source_branch": branch,
                "target_branch": base,
                "title": title,
                "description": body,
            },
        )
        if response.status_code >= 400:
            raise ForgeError(f"GitLab {response.status_code}: {response.text[:200]}")
        data = response.json()
        return data["web_url"], data.get("iid")


def _prepare(
    root: Path, branch: str, base: str | None, files: list[str], title: str
) -> tuple[str, str]:
    """Ramo + commit dei file scelti. Restituisce (base, hash del commit)."""
    if not BRANCH.match(branch) or ".." in branch:
        raise ForgeError("Nome del ramo non valido")
    if not git.is_repo(root):
        raise ForgeError("Il workspace non è un repository git")
    changed = set(git.changed_files(root))
    wanted = [f for f in files if f in changed]
    if not wanted:
        raise ForgeError("Nessuno dei file scelti ha modifiche da inviare")
    base = base or git.current_branch(root)
    if branch in git.branches(root):
        raise ForgeError(f"Il ramo {branch} esiste già")
    git.run_git(root, "switch", "-c", branch)
    try:
        git.run_git(root, "add", "--", *wanted)
        git.run_git(root, "commit", "-m", title)
    except git.GitError:
        # Niente commit: si torna al ramo di partenza, le modifiche restano dove erano.
        git.run_git(root, "switch", base)
        git.run_git(root, "branch", "-D", branch)
        raise
    return base, git.head(root) or ""


async def create_pull_request(
    root: str | Path,
    *,
    token: str,
    title: str,
    body: str,
    branch: str,
    files: list[str],
    base: str | None = None,
    api: str | None = None,
) -> PullRequest:
    import asyncio

    root = Path(root)
    remote = parse_remote(await asyncio.to_thread(git.remote_url, root))
    if remote is None:
        raise ForgeError("Il remote «origin» non è un repository GitHub o GitLab")
    try:
        base, sha = await asyncio.to_thread(_prepare, root, branch, base, files, title)
        await asyncio.to_thread(git.run_git, root, "push", "-u", "origin", branch, timeout=120)
    except git.GitError as exc:
        raise ForgeError(f"git: {exc}") from exc
    url, number = await _open(remote, token, api, title, body, branch, base)
    return PullRequest(url, number, branch, base, sha)
