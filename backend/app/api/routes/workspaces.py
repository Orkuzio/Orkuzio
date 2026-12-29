import asyncio
import contextlib
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import IndexerDep, SessionDep, SettingsDep, reload_watcher
from app.api.schemas import (
    FileOut,
    IndexStatusOut,
    SearchHitOut,
    TreeEntry,
    WorkspaceIn,
    WorkspaceOut,
    WorkspacePatch,
)
from app.db.models import Workspace
from app.llm.base import ProviderError
from app.security.secrets import decrypt, encrypt
from app.workspace import files, forge, git
from app.workspace.sandbox import WorkspacePathError, validate_workspace_root

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class FolderEntry(BaseModel):
    name: str
    path: str
    git: bool = False  # è un repository: buon candidato per un workspace
    project: str | None = None  # tipo di progetto riconosciuto (package.json, pyproject…)


class FolderListing(BaseModel):
    path: str
    parent: str | None  # None alla radice ammessa
    roots: list[str]
    folders: list[FolderEntry]
    truncated: bool = False


PROJECT_MARKERS = {
    "package.json": "Node.js",
    "pyproject.toml": "Python",
    "requirements.txt": "Python",
    "Cargo.toml": "Rust",
    "go.mod": "Go",
    "composer.json": "PHP",
    "app.json": "Expo",
    "pom.xml": "Java",
    "build.gradle": "Gradle",
}
MAX_FOLDERS = 400


def _list_folders(path: str | None, roots: list[str]) -> FolderListing:
    allowed = [Path(r).expanduser().resolve() for r in roots]
    allowed = [a for a in allowed if a.is_dir()]
    if not allowed:
        raise WorkspacePathError("Nessuna radice ammessa esiste su questo computer")
    target = validate_workspace_root(path, roots) if path else allowed[0]
    folders: list[FolderEntry] = []
    try:
        children = sorted(
            (c for c in target.iterdir() if c.is_dir() and not c.name.startswith(".")),
            key=lambda c: c.name.lower(),
        )
    except PermissionError as exc:
        raise WorkspacePathError(f"Cartella non leggibile: {target}") from exc
    for child in children[:MAX_FOLDERS]:
        project = next(
            (label for marker, label in PROJECT_MARKERS.items() if (child / marker).exists()), None
        )
        folders.append(
            FolderEntry(
                name=child.name, path=str(child), git=(child / ".git").exists(), project=project
            )
        )
    parent = None if target in allowed else str(target.parent)
    return FolderListing(
        path=str(target),
        parent=parent,
        roots=[str(a) for a in allowed],
        folders=folders,
        truncated=len(children) > MAX_FOLDERS,
    )


@router.get("/folders", response_model=FolderListing)
async def browse_folders(settings: SettingsDep, path: str | None = None) -> FolderListing:
    """Sottocartelle di `path` (solo dentro le radici ammesse), per scegliere un workspace."""
    try:
        return await asyncio.to_thread(_list_folders, path, settings.workspace_roots)
    except WorkspacePathError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


async def get_workspace_or_404(session: SessionDep, workspace_id: uuid.UUID) -> Workspace:
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
    return workspace


@router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(session: SessionDep) -> list[Workspace]:
    return list((await session.scalars(select(Workspace).order_by(Workspace.name))).all())


@router.post("", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
async def create_workspace(
    session: SessionDep, settings: SettingsDep, body: WorkspaceIn, request: Request
) -> Workspace:
    try:
        root = validate_workspace_root(body.root_path, settings.workspace_roots)
    except WorkspacePathError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    workspace = Workspace(
        name=body.name.strip(), root_path=str(root), privacy_policy=body.privacy_policy
    )
    session.add(workspace)
    try:
        await session.commit()
    except IntegrityError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Esiste già un workspace con questo nome"
        ) from exc
    reload_watcher(request)  # il watcher lo indicizza e lo segue (se l'indice automatico è attivo)
    return workspace


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
async def update_workspace(
    session: SessionDep, workspace_id: uuid.UUID, body: WorkspacePatch
) -> Workspace:
    workspace = await get_workspace_or_404(session, workspace_id)
    if body.name is not None:
        workspace.name = body.name.strip()
    if body.privacy_policy is not None and body.privacy_policy != workspace.privacy_policy:
        from app.security import audit

        await audit.record(
            None,
            session=session,
            kind="admin",
            name="privacy del workspace",
            actor="utente",
            outcome="done",
            args={
                "workspace": workspace.name,
                "da": workspace.privacy_policy,
                "a": body.privacy_policy,
            },
        )
        workspace.privacy_policy = body.privacy_policy
    elif body.privacy_policy is not None:
        workspace.privacy_policy = body.privacy_policy
    if body.auto_apply is not None and body.auto_apply != workspace.auto_apply:
        from app.security import audit

        await audit.record(
            None, session=session, kind="admin", name="approvazione automatica delle modifiche",
            actor="utente", outcome="done",
            args={"workspace": workspace.name, "attiva": body.auto_apply},
        )  # fmt: skip
        workspace.settings = {**(workspace.settings or {}), "auto_apply": body.auto_apply}
    try:
        await session.commit()
    except IntegrityError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Esiste già un workspace con questo nome"
        ) from exc
    return workspace


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    session: SessionDep, workspace_id: uuid.UUID, request: Request
) -> Response:
    """Rimuove solo la registrazione (e il suo indice): i file su disco non vengono toccati."""
    workspace = await get_workspace_or_404(session, workspace_id)
    indexer = getattr(request.app.state, "indexer", None)
    if indexer is not None:
        # Qdrant spento: restano solo vettori orfani, il workspace si toglie comunque.
        with contextlib.suppress(Exception):
            await indexer.clear(workspace_id)
    await session.delete(workspace)
    await session.commit()
    reload_watcher(request)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{workspace_id}/index", response_model=IndexStatusOut)
async def index_status(
    session: SessionDep, indexer: IndexerDep, workspace_id: uuid.UUID
) -> IndexStatusOut:
    await get_workspace_or_404(session, workspace_id)
    return IndexStatusOut(**vars(await indexer.read_status(workspace_id)))


@router.post("/{workspace_id}/index", response_model=IndexStatusOut)
async def start_index(
    session: SessionDep, indexer: IndexerDep, workspace_id: uuid.UUID, wait: bool = False
) -> IndexStatusOut:
    """Aggiorna l'indice (solo i file cambiati). Con `wait` risponde a lavoro finito."""
    await get_workspace_or_404(session, workspace_id)
    if wait:
        try:
            await indexer.index_workspace(workspace_id)
        except ProviderError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    else:
        indexer.schedule(workspace_id)
        await asyncio.sleep(0)
    return IndexStatusOut(**vars(await indexer.read_status(workspace_id)))


@router.delete("/{workspace_id}/index", status_code=status.HTTP_204_NO_CONTENT)
async def clear_index(
    session: SessionDep, indexer: IndexerDep, workspace_id: uuid.UUID
) -> Response:
    await get_workspace_or_404(session, workspace_id)
    await indexer.clear(workspace_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{workspace_id}/search", response_model=list[SearchHitOut])
async def search_workspace(
    session: SessionDep, indexer: IndexerDep, workspace_id: uuid.UUID, q: str, k: int = 8
) -> list[SearchHitOut]:
    await get_workspace_or_404(session, workspace_id)
    hits = await indexer.search(workspace_id, q, max(1, min(k, 30)))
    return [SearchHitOut(**vars(h)) for h in hits]


@router.get("/{workspace_id}/tree", response_model=list[TreeEntry])
async def workspace_tree(
    session: SessionDep, workspace_id: uuid.UUID, path: str = ".", depth: int = 1
) -> list[dict[str, object]]:
    workspace = await get_workspace_or_404(session, workspace_id)
    try:
        return await asyncio.to_thread(
            files.list_dir, workspace.root_path, path, max(1, min(depth, 4))
        )
    except WorkspacePathError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.get("/{workspace_id}/file", response_model=FileOut)
async def workspace_file(
    session: SessionDep,
    workspace_id: uuid.UUID,
    path: str,
    start_line: int = 1,
    end_line: int | None = None,
) -> files.FileContent:
    workspace = await get_workspace_or_404(session, workspace_id)
    try:
        return await asyncio.to_thread(
            files.read_text, workspace.root_path, path, start_line, end_line
        )
    except (WorkspacePathError, ValueError, IsADirectoryError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


# --- git e pull request ------------------------------------------------------------------


class GitStatusOut(BaseModel):
    is_repo: bool
    branch: str | None = None
    remote: str | None = None
    forge: str | None = None  # github | gitlab
    has_token: bool = False
    api_url: str | None = None
    changed: list[str] = []


class ForgeIn(BaseModel):
    # None = invariato, "" = rimuove il token.
    token: str | None = None
    api_url: str | None = Field(default=None, max_length=300)


class PullRequestIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(default="", max_length=20_000)
    branch: str = Field(min_length=1, max_length=100)
    base: str | None = Field(default=None, max_length=100)
    files: list[str] = Field(min_length=1, max_length=500)


class PullRequestOut(BaseModel):
    url: str
    number: int | None
    branch: str
    base: str
    commit: str


@router.get("/{workspace_id}/git", response_model=GitStatusOut)
async def git_status(session: SessionDep, workspace_id: uuid.UUID) -> GitStatusOut:
    workspace = await get_workspace_or_404(session, workspace_id)
    root = workspace.root_path
    if not await asyncio.to_thread(git.is_repo, root):
        return GitStatusOut(is_repo=False)
    remote_url = await asyncio.to_thread(git.remote_url, root)
    remote = forge.parse_remote(remote_url)
    settings = workspace.settings or {}
    return GitStatusOut(
        is_repo=True,
        branch=await asyncio.to_thread(git.current_branch, root),
        remote=remote_url,
        forge=remote.kind if remote else None,
        has_token=bool(settings.get("forge_token_encrypted")),
        api_url=settings.get("forge_api_url"),
        changed=await asyncio.to_thread(git.changed_files, root),
    )


@router.put("/{workspace_id}/forge", response_model=GitStatusOut)
async def set_forge(session: SessionDep, workspace_id: uuid.UUID, body: ForgeIn) -> GitStatusOut:
    """Token GitHub/GitLab del workspace (cifrato) per aprire le pull request."""
    workspace = await get_workspace_or_404(session, workspace_id)
    settings = dict(workspace.settings or {})
    if body.token is not None:
        settings["forge_token_encrypted"] = encrypt(body.token) if body.token else None
    if body.api_url is not None:
        settings["forge_api_url"] = body.api_url.strip() or None
    workspace.settings = settings
    await session.commit()
    return await git_status(session, workspace_id)


@router.post("/{workspace_id}/pull-request", response_model=PullRequestOut)
async def pull_request(
    session: SessionDep, workspace_id: uuid.UUID, body: PullRequestIn
) -> PullRequestOut:
    """Ramo + commit dei file scelti + push + pull request. Solo su richiesta dell'utente."""
    workspace = await get_workspace_or_404(session, workspace_id)
    settings = workspace.settings or {}
    if not settings.get("forge_token_encrypted"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Manca il token GitHub/GitLab del workspace")
    try:
        created = await forge.create_pull_request(
            workspace.root_path,
            token=decrypt(settings["forge_token_encrypted"]),
            title=body.title.strip(),
            body=body.body,
            branch=body.branch.strip(),
            files=body.files,
            base=body.base,
            api=settings.get("forge_api_url"),
        )
    except (forge.ForgeError, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return PullRequestOut(**vars(created))


# --- contesto di progetto -------------------------------------------------------------------


class ProjectIn(BaseModel):
    stack: list[str] = Field(default_factory=list, max_length=12)
    default_specialist: str = Field(default="", max_length=40)
    conventions: str = Field(default="", max_length=6000)


@router.get("/{workspace_id}/project")
async def get_project(session: SessionDep, workspace_id: uuid.UUID) -> dict[str, object]:
    from app.services import project

    workspace = await get_workspace_or_404(session, workspace_id)
    return await project.project_info(workspace)


@router.put("/{workspace_id}/project")
async def put_project(
    session: SessionDep, workspace_id: uuid.UUID, body: ProjectIn
) -> dict[str, object]:
    from app.agents.specialists import get_specialist
    from app.services import project

    workspace = await get_workspace_or_404(session, workspace_id)
    if body.default_specialist and get_specialist(body.default_specialist) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Specialista sconosciuto")
    settings = dict(workspace.settings or {})
    settings["project"] = {
        "stack": [s.strip() for s in body.stack if s.strip()],
        "default_specialist": body.default_specialist,
        "conventions": body.conventions.strip(),
    }
    workspace.settings = settings
    await session.commit()
    return await project.project_info(workspace)


@router.get("/{workspace_id}/documents")
async def list_documents(session: SessionDep, workspace_id: uuid.UUID) -> list[dict[str, object]]:
    from app.db.models import Attachment

    await get_workspace_or_404(session, workspace_id)
    rows = await session.scalars(select(Attachment).where(Attachment.workspace_id == workspace_id))
    return [{"id": str(a.id), "filename": a.filename, "size": a.size, "kind": a.kind} for a in rows]


@router.put("/{workspace_id}/documents/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def attach_document(
    session: SessionDep, workspace_id: uuid.UUID, attachment_id: uuid.UUID
) -> Response:
    """Un allegato caricato diventa documento del progetto (entra nel contesto per pertinenza)."""
    from app.db.models import Attachment

    await get_workspace_or_404(session, workspace_id)
    attachment = await session.get(Attachment, attachment_id)
    if attachment is None or not attachment.extracted_text:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Serve un documento di testo o PDF"
        )
    attachment.workspace_id = workspace_id
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{workspace_id}/documents/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def detach_document(
    session: SessionDep, workspace_id: uuid.UUID, attachment_id: uuid.UUID
) -> Response:
    from app.db.models import Attachment

    attachment = await session.get(Attachment, attachment_id)
    if attachment is None or attachment.workspace_id != workspace_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Documento non trovato")
    await session.delete(attachment)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
