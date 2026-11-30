import logging
import os
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel

from mikoshi.git import GitService
from mikoshi.routes.chats import ensure_no_active_stream_for_workspace
from mikoshi.routes.schemas import format_timestamp
from mikoshi.workspace import WorkspaceError

router = APIRouter(prefix="/workspaces")
logger = logging.getLogger(__name__)


class CreateWorkspaceRequest(BaseModel):
    name: str
    repo_url: Optional[str] = None
    connector: Optional[str] = None
    default_agent: Optional[str] = None


class UpdateWorkspaceRequest(BaseModel):
    name: Optional[str] = None
    default_agent: Optional[str] = None


class WriteFileRequest(BaseModel):
    content: str


class RenameFileRequest(BaseModel):
    new_path: str


class GitCommitRequest(BaseModel):
    message: str
    paths: Optional[list[str]] = None


class GitDiscardRequest(BaseModel):
    paths: list[str]


class GitCheckoutRequest(BaseModel):
    branch: str
    create: bool = False


def _serialize_workspace(workspace) -> dict:
    return {
        "id": workspace.id,
        "name": workspace.name,
        "repo_url": workspace.repo_url,
        "connector": workspace.connector,
        "default_agent": workspace.default_agent,
        "created_at": format_timestamp(workspace.created_at),
        "updated_at": format_timestamp(workspace.updated_at),
    }


def _get_workspace_service(request: Request):
    service = getattr(request.app.state, "workspace_service", None)
    if not service:
        raise HTTPException(status_code=503, detail="Workspace service not available")
    return service


def _require_workspace(database, workspace_id):
    workspace = database.get_workspace(workspace_id)
    if not workspace:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return workspace


def _validate_agent_name(request: Request, agent_name: str):
    agent_registry = getattr(request.app.state, "model_registry", None)
    if agent_registry is None:
        return
    if not agent_registry.get_agent_class(agent_name):
        valid = ", ".join(sorted(agent_registry.list_agent_names()))
        raise HTTPException(
            status_code=400,
            detail=f"Unknown agent '{agent_name}'. Available agents: {valid}",
        )


@router.post("")
async def create_workspace(request: Request, body: CreateWorkspaceRequest):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)

    if body.default_agent is not None:
        _validate_agent_name(request, body.default_agent)

    workspace = database.create_workspace(
        name=body.name,
        repo_url=body.repo_url,
        connector=body.connector,
        default_agent=body.default_agent,
    )

    try:
        await workspace_service.initialize_workspace(
            workspace_id=workspace.id,
            repo_url=workspace.repo_url,
            connector_name=workspace.connector,
        )
    except WorkspaceError as e:
        database.delete_workspace(workspace.id)
        raise HTTPException(status_code=400, detail=str(e))

    updated = database.get_workspace(workspace.id)
    return _serialize_workspace(updated)


@router.get("")
async def list_workspaces(request: Request):
    database = request.app.state.database
    workspaces = database.list_workspaces()
    return {"workspaces": [_serialize_workspace(w) for w in workspaces]}


@router.get("/{workspace_id}")
async def get_workspace(request: Request, workspace_id: str):
    database = request.app.state.database
    workspace = _require_workspace(database, workspace_id)
    return _serialize_workspace(workspace)


@router.patch("/{workspace_id}")
async def update_workspace(
    request: Request, workspace_id: str, body: UpdateWorkspaceRequest
):
    database = request.app.state.database
    _require_workspace(database, workspace_id)

    updates = body.model_dump(exclude_unset=True)

    if updates.get("default_agent") is not None:
        _validate_agent_name(request, updates["default_agent"])

    updated = database.update_workspace(workspace_id, **updates)
    return _serialize_workspace(updated)


@router.get("/{workspace_id}/tree")
async def get_workspace_tree(request: Request, workspace_id: str, path: str = ""):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    tree = workspace_service.get_file_tree(workspace_id, path)
    return tree.model_dump()


@router.get("/{workspace_id}/files/{path:path}")
async def get_workspace_file(request: Request, workspace_id: str, path: str):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    content, mime_type = workspace_service.read_file_raw(workspace_id, path)
    if mime_type.startswith("text/") or mime_type in (
        "application/json",
        "application/javascript",
        "application/xml",
    ):
        return PlainTextResponse(content.decode("utf-8", errors="replace"))
    return Response(
        content=content,
        media_type=mime_type,
        headers={"Content-Disposition": "inline"},
    )


async def _write_workspace_file(
    request: Request, workspace_id: str, path: str, body: WriteFileRequest
):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    workspace_service.write_file(workspace_id, path, body.content)

    return {"success": True}


@router.put("/{workspace_id}/files/{path:path}")
async def write_workspace_file(
    request: Request, workspace_id: str, path: str, body: WriteFileRequest
):
    return await _write_workspace_file(request, workspace_id, path, body)


@router.post("/{workspace_id}/files/{path:path}")
async def create_workspace_file(
    request: Request, workspace_id: str, path: str, body: WriteFileRequest
):
    return await _write_workspace_file(request, workspace_id, path, body)


@router.delete("/{workspace_id}/files/{path:path}")
async def delete_workspace_file(request: Request, workspace_id: str, path: str):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    workspace_service.delete_file(workspace_id, path)

    return {"success": True}


@router.patch("/{workspace_id}/files/{path:path}")
async def rename_workspace_file(
    request: Request, workspace_id: str, path: str, body: RenameFileRequest
):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    new_path = workspace_service.rename_file(workspace_id, path, body.new_path)

    return {"success": True, "new_path": new_path}


@router.get("/{workspace_id}/frontmatter")
async def get_workspace_frontmatter(
    request: Request, workspace_id: str, glob: str = "**/*"
):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    files = workspace_service.get_frontmatter(workspace_id, glob)

    return {"files": files}


@router.get("/{workspace_id}/ls")
async def list_workspace_files(request: Request, workspace_id: str):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    _require_workspace(database, workspace_id)

    files = workspace_service.list_files_flat(workspace_id)
    return {"files": files}


async def _build_git_service(
    request: Request, workspace_id: str
) -> tuple[GitService, dict[str, str]]:
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    workspace = _require_workspace(database, workspace_id)

    root = workspace_service.get_workspace_path(workspace_id)

    if not workspace.repo_url:
        raise HTTPException(
            status_code=400,
            detail="No git repository configured for this workspace",
        )

    svc = GitService(root, workspace_id)

    auth_env_vars: dict[str, str] = {}
    if workspace.connector:
        token = workspace_service.connector_token(workspace.connector)
        if token:
            auth_env_vars = await svc.https_auth_env(token)

    return svc, auth_env_vars


def _validate_git_paths(root: str, paths: list[str]):
    for path in paths:
        if not path or path.startswith("-"):
            raise HTTPException(status_code=400, detail=f"Invalid path: {path}")
        real = os.path.realpath(os.path.join(root, path))
        if not (real == root or real.startswith(root + os.sep)):
            raise HTTPException(status_code=400, detail=f"Path is outside the workspace: {path}")


@router.get("/{workspace_id}/git/status")
async def git_status(request: Request, workspace_id: str):
    svc, _ = await _build_git_service(request, workspace_id)
    status = await svc.status()
    return {
        "branch": status.branch,
        "staged": status.staged,
        "unstaged": status.unstaged,
        "untracked": status.untracked,
        "ahead": status.ahead,
        "behind": status.behind,
        "files": [
            {
                "path": f.path,
                "index_status": f.index_status,
                "worktree_status": f.worktree_status,
                "orig_path": f.orig_path,
            }
            for f in status.files
        ],
    }


@router.get("/{workspace_id}/git/diff")
async def git_diff(request: Request, workspace_id: str):
    svc, _ = await _build_git_service(request, workspace_id)
    return PlainTextResponse(await svc.diff_head())


@router.post("/{workspace_id}/git/commit")
async def git_commit(request: Request, workspace_id: str, body: GitCommitRequest):
    svc, _ = await _build_git_service(request, workspace_id)
    if body.paths is not None and not body.paths:
        raise HTTPException(status_code=400, detail="No files selected")
    app_config = request.app.state.app_config
    result = await svc.commit(
        body.message,
        app_config.workspace.git_user_name,
        app_config.workspace.git_user_email,
        paths=body.paths,
    )
    return {"success": result.success, "output": result.output}


@router.get("/{workspace_id}/git/branches")
async def git_branches(request: Request, workspace_id: str):
    svc, _ = await _build_git_service(request, workspace_id)
    branches = await svc.list_branches()
    return {
        "branches": [
            {"name": b.name, "is_current": b.is_current, "is_remote": b.is_remote}
            for b in branches
        ]
    }


@router.post("/{workspace_id}/git/checkout")
async def git_checkout(request: Request, workspace_id: str, body: GitCheckoutRequest):
    svc, _ = await _build_git_service(request, workspace_id)
    result = await svc.checkout(body.branch, body.create)
    if result.success:
        workspace_service = _get_workspace_service(request)
        if workspace_service.indexer:
            workspace_service.indexer.notify_sync(workspace_id)
    return {"success": result.success, "output": result.output}


@router.post("/{workspace_id}/git/pull")
async def git_pull(request: Request, workspace_id: str):
    svc, auth_env_vars = await _build_git_service(request, workspace_id)
    result = await svc.pull(auth_env_vars)
    if result.success:
        workspace_service = _get_workspace_service(request)
        if workspace_service.indexer:
            workspace_service.indexer.notify_sync(workspace_id)
    return {"success": result.success, "output": result.output}


@router.post("/{workspace_id}/git/push")
async def git_push(request: Request, workspace_id: str):
    svc, auth_env_vars = await _build_git_service(request, workspace_id)
    result = await svc.push(auth_env_vars)
    return {"success": result.success, "output": result.output}


@router.post("/{workspace_id}/git/discard")
async def git_discard(request: Request, workspace_id: str, body: GitDiscardRequest):
    svc, _ = await _build_git_service(request, workspace_id)
    workspace_service = _get_workspace_service(request)
    _validate_git_paths(workspace_service.get_workspace_path(workspace_id), body.paths)
    result = await svc.discard(body.paths)
    if result.success and workspace_service.indexer:
        workspace_service.indexer.notify_sync(workspace_id)
    return {"success": result.success, "output": result.output}


@router.delete("/{workspace_id}")
async def delete_workspace(request: Request, workspace_id: str):
    database = request.app.state.database
    workspace_service = _get_workspace_service(request)
    agent_manager = request.app.state.agent_manager
    _require_workspace(database, workspace_id)
    ensure_no_active_stream_for_workspace(database, workspace_id)

    database.delete_chats_by_workspace(workspace_id, agent_manager)
    workspace_service.delete_workspace_files(workspace_id)
    database.delete_workspace(workspace_id)

    return {"success": True}
