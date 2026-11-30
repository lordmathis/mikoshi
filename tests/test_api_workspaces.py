from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from mikoshi.connectors.client_base import FileNode
from mikoshi.git import ChangedFile, GitBranch, GitResult, GitStatus
from mikoshi.routes.workspaces import router as workspaces_router
from mikoshi.workspace import WorkspaceError


class _StubAgentManager:
    def __init__(self):
        self._agents = {}

    def remove(self, chat_id):
        self._agents.pop(chat_id, None)


class _StubAgentRegistry:
    def __init__(self, names):
        self._names = set(names)

    def get_agent_class(self, name):
        return object() if name in self._names else None

    def list_agent_names(self):
        return sorted(self._names)


class _StubWorkspaceService:
    def __init__(self, fail_init=False):
        self._fail_init = fail_init
        self._files = {}
        self.frontmatter_calls = []
        self.indexer = None

    async def initialize_workspace(self, workspace_id, repo_url, connector_name=None):
        if self._fail_init:
            raise WorkspaceError("clone failed")

    def get_workspace_path(self, workspace_id):
        return f"/tmp/workspaces/{workspace_id}"

    def delete_workspace_files(self, workspace_id):
        pass

    def read_file_raw(self, workspace_id, path):
        key = (workspace_id, path)
        if key not in self._files:
            raise WorkspaceError(f"File not found: {path}")
        content, mime = self._files[key]
        return content, mime

    def write_file(self, workspace_id, path, content):
        self._files[(workspace_id, path)] = (content.encode(), "text/plain")

    def delete_file(self, workspace_id, path):
        self._files.pop((workspace_id, path), None)

    def rename_file(self, workspace_id, old_path, new_path):
        key = (workspace_id, old_path)
        if key not in self._files:
            raise WorkspaceError(f"File not found: {old_path}")
        self._files[(workspace_id, new_path)] = self._files.pop(key)
        return new_path

    def get_file_tree(self, workspace_id, path=""):
        return FileNode(path=path, name="", type="dir", children=[])

    def list_files_flat(self, workspace_id):
        return [path for ws, path in self._files if ws == workspace_id]

    def get_frontmatter(self, workspace_id, pattern):
        self.frontmatter_calls.append((workspace_id, pattern))
        return [{"path": "a.md", "frontmatter": {"status": "draft"}}]

    def connector_token(self, connector_name):
        return None


@pytest_asyncio.fixture
async def client(db, app_config):
    app = FastAPI()
    app.include_router(workspaces_router, prefix="/api")
    app.state.database = db
    app.state.workspace_service = _StubWorkspaceService()
    app.state.agent_manager = _StubAgentManager()
    app.state.model_registry = _StubAgentRegistry(names=["workout"])
    app.state.app_config = app_config
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


def _create_workspace_payload(**overrides):
    base = {"name": "test-ws", "repo_url": "https://github.com/org/repo"}
    base.update(overrides)
    return base


class TestCreateWorkspace:
    @pytest.mark.asyncio
    async def test_create_and_get_roundtrip(self, client, db):
        resp = await client.post("/api/workspaces", json=_create_workspace_payload())
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "test-ws"
        assert data["repo_url"] == "https://github.com/org/repo"
        assert data["id"]

        got = await client.get(f"/api/workspaces/{data['id']}")
        assert got.status_code == 200
        assert got.json()["id"] == data["id"]

    @pytest.mark.asyncio
    async def test_init_failure_rolls_back_db(self, db, app_config):
        app = FastAPI()
        app.include_router(workspaces_router, prefix="/api")
        app.state.database = db
        app.state.workspace_service = _StubWorkspaceService(fail_init=True)
        app.state.agent_manager = _StubAgentManager()
        app.state.app_config = app_config
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/workspaces", json=_create_workspace_payload()
            )
            assert resp.status_code == 400
            assert db.list_workspaces() == []

    @pytest.mark.asyncio
    async def test_create_with_connector(self, client, db):
        resp = await client.post(
            "/api/workspaces",
            json=_create_workspace_payload(connector="github"),
        )
        assert resp.status_code == 200
        assert resp.json()["connector"] == "github"

    @pytest.mark.asyncio
    async def test_create_without_repo_url(self, client, db):
        resp = await client.post(
            "/api/workspaces",
            json={"name": "research-only"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "research-only"
        assert data["repo_url"] is None

    @pytest.mark.asyncio
    async def test_create_with_default_agent(self, client, db):
        resp = await client.post(
            "/api/workspaces",
            json=_create_workspace_payload(default_agent="workout"),
        )
        assert resp.status_code == 200
        assert resp.json()["default_agent"] == "workout"

    @pytest.mark.asyncio
    async def test_create_with_unknown_agent_rejected(self, client, db):
        resp = await client.post(
            "/api/workspaces",
            json=_create_workspace_payload(default_agent="bogus"),
        )
        assert resp.status_code == 400
        assert "bogus" in resp.json()["detail"]


class TestListWorkspaces:
    @pytest.mark.asyncio
    async def test_list_returns_created_workspaces(self, client, db):
        await client.post("/api/workspaces", json=_create_workspace_payload(name="ws1"))
        await client.post("/api/workspaces", json=_create_workspace_payload(name="ws2"))
        resp = await client.get("/api/workspaces")
        assert resp.status_code == 200
        names = [w["name"] for w in resp.json()["workspaces"]]
        assert "ws1" in names and "ws2" in names


class TestGetWorkspace:
    @pytest.mark.asyncio
    async def test_not_found(self, client):
        resp = await client.get("/api/workspaces/nonexistent")
        assert resp.status_code == 404


class TestUpdateWorkspace:
    @pytest.mark.asyncio
    async def test_set_default_agent(self, client, db):
        ws_id = db.create_workspace("ws", "https://example.com/repo").id
        resp = await client.patch(
            f"/api/workspaces/{ws_id}", json={"default_agent": "workout"}
        )
        assert resp.status_code == 200
        assert resp.json()["default_agent"] == "workout"
        assert db.get_workspace(ws_id).default_agent == "workout"

    @pytest.mark.asyncio
    async def test_null_clears_default_agent(self, client, db):
        ws = db.create_workspace(
            "ws", "https://example.com/repo", default_agent="workout"
        )
        resp = await client.patch(
            f"/api/workspaces/{ws.id}", json={"default_agent": None}
        )
        assert resp.status_code == 200
        assert resp.json()["default_agent"] is None
        assert db.get_workspace(ws.id).default_agent is None

    @pytest.mark.asyncio
    async def test_absent_key_leaves_default_agent(self, client, db):
        ws = db.create_workspace(
            "ws", "https://example.com/repo", default_agent="workout"
        )
        resp = await client.patch(f"/api/workspaces/{ws.id}", json={"name": "renamed"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["name"] == "renamed"
        assert body["default_agent"] == "workout"

    @pytest.mark.asyncio
    async def test_unknown_agent_rejected(self, client, db):
        ws_id = db.create_workspace("ws", "https://example.com/repo").id
        resp = await client.patch(
            f"/api/workspaces/{ws_id}", json={"default_agent": "bogus"}
        )
        assert resp.status_code == 400
        assert "bogus" in resp.json()["detail"]
        assert db.get_workspace(ws_id).default_agent is None

    @pytest.mark.asyncio
    async def test_not_found(self, client):
        resp = await client.patch(
            "/api/workspaces/nonexistent", json={"default_agent": "workout"}
        )
        assert resp.status_code == 404


class TestDeleteWorkspace:
    @pytest.mark.asyncio
    async def test_delete_removes_from_db(self, client, db):
        resp = await client.post("/api/workspaces", json=_create_workspace_payload())
        ws_id = resp.json()["id"]
        del_resp = await client.delete(f"/api/workspaces/{ws_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["success"] is True
        assert db.get_workspace(ws_id) is None

    @pytest.mark.asyncio
    async def test_delete_cascades_linked_chats(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        chat = db.create_chat(workspace_id=ws.id)
        await client.delete(f"/api/workspaces/{ws.id}")
        assert db.get_chat(chat.id) is None

    @pytest.mark.asyncio
    async def test_not_found(self, client):
        resp = await client.delete("/api/workspaces/nonexistent")
        assert resp.status_code == 404


class TestFileRead:
    @pytest.mark.asyncio
    async def test_text_file_returns_plain_text(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        svc = client._transport.app.state.workspace_service
        svc._files[(ws.id, "readme.md")] = (b"Hello world", "text/markdown")
        resp = await client.get(f"/api/workspaces/{ws.id}/files/readme.md")
        assert resp.status_code == 200
        assert resp.text == "Hello world"
        assert "text/plain" in resp.headers["content-type"]

    @pytest.mark.asyncio
    async def test_binary_file_returns_response_with_media_type(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        svc = client._transport.app.state.workspace_service
        svc._files[(ws.id, "img.png")] = (b"\x89PNG\r\n", "image/png")
        resp = await client.get(f"/api/workspaces/{ws.id}/files/img.png")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert resp.headers["content-disposition"] == "inline"

    @pytest.mark.asyncio
    async def test_json_file_returns_plain_text(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        svc = client._transport.app.state.workspace_service
        svc._files[(ws.id, "data.json")] = (b'{"key": 1}', "application/json")
        resp = await client.get(f"/api/workspaces/{ws.id}/files/data.json")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers["content-type"]


class TestFileWrite:
    @pytest.mark.asyncio
    async def test_write_file(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        resp = await client.put(
            f"/api/workspaces/{ws.id}/files/test.txt",
            json={"content": "hello"},
        )
        assert resp.status_code == 200
        assert resp.json()["success"] is True


class TestFileDelete:
    @pytest.mark.asyncio
    async def test_delete_file(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        svc = client._transport.app.state.workspace_service
        svc._files[(ws.id, "del.txt")] = (b"x", "text/plain")
        resp = await client.delete(f"/api/workspaces/{ws.id}/files/del.txt")
        assert resp.status_code == 200
        assert resp.json()["success"] is True


class TestFileRename:
    @pytest.mark.asyncio
    async def test_rename_returns_new_path(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        svc = client._transport.app.state.workspace_service
        svc._files[(ws.id, "old.txt")] = (b"x", "text/plain")
        resp = await client.patch(
            f"/api/workspaces/{ws.id}/files/old.txt",
            json={"new_path": "new.txt"},
        )
        assert resp.status_code == 200
        assert resp.json()["new_path"] == "new.txt"


class TestFileTree:
    @pytest.mark.asyncio
    async def test_returns_tree(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        resp = await client.get(f"/api/workspaces/{ws.id}/tree")
        assert resp.status_code == 200
        data = resp.json()
        assert data["type"] == "dir"


class TestListFiles:
    @pytest.mark.asyncio
    async def test_returns_files_list(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        svc = client._transport.app.state.workspace_service
        svc._files[(ws.id, "a.txt")] = (b"a", "text/plain")
        svc._files[(ws.id, "b.txt")] = (b"b", "text/plain")
        resp = await client.get(f"/api/workspaces/{ws.id}/ls")
        assert resp.status_code == 200
        assert "a.txt" in resp.json()["files"]


class TestFrontmatter:
    @pytest.mark.asyncio
    async def test_returns_files_with_glob(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        resp = await client.get(
            f"/api/workspaces/{ws.id}/frontmatter",
            params={"glob": "specs/**/*.md"},
        )
        assert resp.status_code == 200
        assert resp.json()["files"] == [
            {"path": "a.md", "frontmatter": {"status": "draft"}}
        ]
        svc = client._transport.app.state.workspace_service
        assert svc.frontmatter_calls == [(ws.id, "specs/**/*.md")]

    @pytest.mark.asyncio
    async def test_default_glob(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        await client.get(f"/api/workspaces/{ws.id}/frontmatter")
        svc = client._transport.app.state.workspace_service
        assert svc.frontmatter_calls == [(ws.id, "**/*")]

    @pytest.mark.asyncio
    async def test_not_found(self, client):
        resp = await client.get("/api/workspaces/nonexistent/frontmatter")
        assert resp.status_code == 404


class TestGitEndpoints:
    @pytest.mark.asyncio
    async def test_git_status(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_status = GitStatus(
            branch="main",
            staged=1,
            unstaged=0,
            untracked=2,
            files=[
                ChangedFile(path="a.py", index_status="M", worktree_status=" "),
                ChangedFile(path="b.py", index_status="?", worktree_status="?"),
            ],
        )
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.status = AsyncMock(return_value=mock_status)
            resp = await client.get(f"/api/workspaces/{ws.id}/git/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["branch"] == "main"
        assert data["staged"] == 1
        assert data["untracked"] == 2
        assert data["files"] == [
            {
                "path": "a.py",
                "index_status": "M",
                "worktree_status": " ",
                "orig_path": None,
            },
            {
                "path": "b.py",
                "index_status": "?",
                "worktree_status": "?",
                "orig_path": None,
            },
        ]

    @pytest.mark.asyncio
    async def test_git_diff(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.diff_head = AsyncMock(
                return_value="diff --git a/a.txt b/a.txt\n+hello\n"
            )
            resp = await client.get(f"/api/workspaces/{ws.id}/git/diff")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        assert "+hello" in resp.text

    @pytest.mark.asyncio
    async def test_git_commit_uses_app_config(self, client, db, app_config):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=True, output="committed")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.commit = AsyncMock(return_value=mock_result)
            resp = await client.post(
                f"/api/workspaces/{ws.id}/git/commit",
                json={"message": "initial"},
            )
            MockGit.return_value.commit.assert_called_once_with(
                "initial",
                app_config.workspace.git_user_name,
                app_config.workspace.git_user_email,
                paths=None,
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    @pytest.mark.asyncio
    async def test_git_commit_with_paths(self, client, db, app_config):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=True, output="committed")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.commit = AsyncMock(return_value=mock_result)
            resp = await client.post(
                f"/api/workspaces/{ws.id}/git/commit",
                json={"message": "partial", "paths": ["a.txt", "sub/b.txt"]},
            )
            MockGit.return_value.commit.assert_called_once_with(
                "partial",
                app_config.workspace.git_user_name,
                app_config.workspace.git_user_email,
                paths=["a.txt", "sub/b.txt"],
            )
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_git_commit_empty_paths_rejected(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        resp = await client.post(
            f"/api/workspaces/{ws.id}/git/commit",
            json={"message": "x", "paths": []},
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_git_pull(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=True, output="already up to date")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.pull = AsyncMock(return_value=mock_result)
            resp = await client.post(f"/api/workspaces/{ws.id}/git/pull")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert resp.json()["output"] == "already up to date"

    @pytest.mark.asyncio
    async def test_git_discard(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=True, output="Discarded 1 path(s)")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.discard = AsyncMock(return_value=mock_result)
            resp = await client.post(
                f"/api/workspaces/{ws.id}/git/discard",
                json={"paths": ["a.txt"]},
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    @pytest.mark.asyncio
    async def test_git_discard_rejects_escaping_path(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        for path in ("../outside.txt", "/etc/passwd", "-rf", "../../x"):
            resp = await client.post(
                f"/api/workspaces/{ws.id}/git/discard",
                json={"paths": [path]},
            )
            assert resp.status_code == 400, path

    @pytest.mark.asyncio
    async def test_git_push(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=False, output="rejected")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.push = AsyncMock(return_value=mock_result)
            resp = await client.post(f"/api/workspaces/{ws.id}/git/push")
        assert resp.status_code == 200
        assert resp.json()["success"] is False

    @pytest.mark.asyncio
    async def test_git_branches(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_branches = [
            GitBranch(name="main", is_current=True),
            GitBranch(name="origin/feature", is_remote=True),
        ]
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.list_branches = AsyncMock(return_value=mock_branches)
            resp = await client.get(f"/api/workspaces/{ws.id}/git/branches")
        assert resp.status_code == 200
        assert resp.json()["branches"] == [
            {"name": "main", "is_current": True, "is_remote": False},
            {"name": "origin/feature", "is_current": False, "is_remote": True},
        ]

    @pytest.mark.asyncio
    async def test_git_checkout(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=True, output="Switched to branch 'feat'")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.checkout = AsyncMock(return_value=mock_result)
            resp = await client.post(
                f"/api/workspaces/{ws.id}/git/checkout",
                json={"branch": "feat"},
            )
            MockGit.return_value.checkout.assert_awaited_once_with("feat", False)
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    @pytest.mark.asyncio
    async def test_git_checkout_failure_returns_success_false(self, client, db):
        ws = db.create_workspace(name="ws", repo_url="https://example.com/repo")
        mock_result = GitResult(success=False, output="error: pathspec 'nope' did not match")
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.checkout = AsyncMock(return_value=mock_result)
            resp = await client.post(
                f"/api/workspaces/{ws.id}/git/checkout",
                json={"branch": "nope", "create": False},
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is False

    @pytest.mark.asyncio
    async def test_git_pull_builds_https_auth_env(self, client, db):
        ws = db.create_workspace(
            name="ws", repo_url="https://example.com/repo", connector="github"
        )
        svc = client._transport.app.state.workspace_service
        svc._tokens = {"github": "tok"}
        svc.connector_token = lambda name: svc._tokens.get(name)
        mock_result = GitResult(success=True, output="ok")
        auth_env_vars = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic dA==",
        }
        with patch("mikoshi.routes.workspaces.GitService") as MockGit:
            MockGit.return_value.https_auth_env = AsyncMock(
                return_value=auth_env_vars
            )
            MockGit.return_value.pull = AsyncMock(return_value=mock_result)
            resp = await client.post(f"/api/workspaces/{ws.id}/git/pull")
            MockGit.return_value.https_auth_env.assert_awaited_once_with("tok")
            MockGit.return_value.pull.assert_awaited_once_with(auth_env_vars)
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    @pytest.mark.asyncio
    async def test_git_not_found_workspace(self, client):
        resp = await client.get("/api/workspaces/nonexistent/git/status")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_git_status_rejected_without_repo(self, client, db):
        ws = db.create_workspace(name="ws")
        resp = await client.get(f"/api/workspaces/{ws.id}/git/status")
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_git_commit_rejected_without_repo(self, client, db):
        ws = db.create_workspace(name="ws")
        resp = await client.post(
            f"/api/workspaces/{ws.id}/git/commit",
            json={"message": "msg"},
        )
        assert resp.status_code == 400
