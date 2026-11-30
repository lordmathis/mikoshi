from unittest.mock import AsyncMock, patch

import pytest

from mikoshi.git import GitService, GitTimeout, auth_env, run_git


def _svc() -> GitService:
    return GitService("/tmp/ws", "ws")


class TestRunGitMethod:
    @pytest.mark.asyncio
    async def test_success_returns_stdout(self):
        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(0, "out\n", ""))):
            assert await _svc()._run_git(["status"]) == (True, "out")

    @pytest.mark.asyncio
    async def test_failure_returns_stderr(self):
        with patch(
            "mikoshi.git.run_git", new=AsyncMock(return_value=(1, "", "boom\n"))
        ):
            assert await _svc()._run_git(["push"]) == (False, "boom")

    @pytest.mark.asyncio
    async def test_timeout_returned_as_error(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(side_effect=GitTimeout("git pull timed out")),
        ):
            ok, output = await _svc()._run_git(["pull"])
            assert ok is False
            assert "timed out" in output

    @pytest.mark.asyncio
    async def test_empty_output_falls_back_to_stderr(self):
        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(0, "", "note"))):
            assert await _svc()._run_git(["x"]) == (True, "note")


class TestAuthEnv:
    def test_token_not_in_argv(self):
        env = auth_env("sekrit")
        # The token (base64 of x-access-token:sekrit) must travel in env
        # values, never in a command-line argument.
        assert "GIT_CONFIG_COUNT" in env
        assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
        assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]

    @pytest.mark.asyncio
    async def test_run_git_overlays_env_and_keeps_path(self, tmp_path):
        # Real subprocess: proves git honors GIT_CONFIG_* env vars and that
        # the overlay doesn't strip PATH (git itself must stay invocable).
        rc, stdout, _ = await run_git(
            ["config", "--get", "http.extraHeader"],
            cwd=str(tmp_path),
            env=auth_env("tok"),
        )
        assert rc == 0
        assert stdout.strip().startswith("Authorization: Basic")

    @pytest.mark.asyncio
    async def test_https_origin_returns_auth_env(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(return_value=(0, "https://github.com/o/r\n", "")),
        ):
            env = await _svc().https_auth_env("tok")
        assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
        assert "Authorization: Basic" in env["GIT_CONFIG_VALUE_0"]

    @pytest.mark.asyncio
    async def test_ssh_origin_returns_empty(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(return_value=(0, "git@github.com:o/r.git\n", "")),
        ):
            assert await _svc().https_auth_env("tok") == {}

    @pytest.mark.asyncio
    async def test_no_token_returns_empty_without_git_call(self):
        with patch("mikoshi.git.run_git", new=AsyncMock()) as mock_run:
            assert await _svc().https_auth_env(None) == {}
            mock_run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pull_passes_auth_env_through(self):
        captured = {}

        async def fake_run_git(args, cwd=None, env=None, timeout=30):
            captured["args"] = args
            captured["env"] = env
            return 0, "ok", ""

        with patch("mikoshi.git.run_git", side_effect=fake_run_git):
            result = await _svc().pull({"GIT_CONFIG_COUNT": "1"})
        assert result.success is True
        assert captured["args"] == ["pull"]
        assert captured["env"] == {"GIT_CONFIG_COUNT": "1"}


class TestStatusParsing:
    @pytest.mark.asyncio
    async def test_porcelain_counts_and_files(self):
        output = "## main...origin/main\0M  a.py\0?? b.py\0 M c.py\0"

        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(0, output, ""))):
            status = await _svc().status()

        assert status.branch == "main"
        assert status.staged == 1
        assert status.unstaged == 1
        assert status.untracked == 1
        assert status.ahead == 0
        assert status.behind == 0
        assert [(f.path, f.index_status, f.worktree_status) for f in status.files] == [
            ("a.py", "M", " "),
            ("b.py", "?", "?"),
            ("c.py", " ", "M"),
        ]

    @pytest.mark.asyncio
    async def test_rename_entry_parses_orig_path(self):
        output = "## main\0R  new.txt\0old.txt\0"

        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(0, output, ""))):
            status = await _svc().status()

        assert status.staged == 1
        assert len(status.files) == 1
        f = status.files[0]
        assert (f.path, f.orig_path) == ("new.txt", "old.txt")

    @pytest.mark.asyncio
    async def test_z_format_against_real_repo(self, tmp_path):
        # Real subprocess: pins the -z wire format (no quoting, rename as
        # PATH\0ORIG) against actual git behavior.
        (tmp_path / "base.txt").write_text("a\n")
        for args in (
            ["init", "-q", str(tmp_path)],
            ["-C", str(tmp_path), "config", "user.email", "t@t"],
            ["-C", str(tmp_path), "config", "user.name", "t"],
            ["-C", str(tmp_path), "add", "-A"],
            ["-C", str(tmp_path), "commit", "-qm", "init"],
            ["-C", str(tmp_path), "mv", "base.txt", "moved.txt"],
            ["-C", str(tmp_path), "checkout", "-q", "-b", "feat"],
        ):
            rc, _, stderr = await run_git(args)
            assert rc == 0, stderr
        (tmp_path / "spaced file.txt").write_text("new\n")

        status = await GitService(str(tmp_path), "ws").status()

        by_path = {f.path: f for f in status.files}
        assert by_path["moved.txt"].index_status == "R"
        assert by_path["moved.txt"].orig_path == "base.txt"
        assert by_path["spaced file.txt"].index_status == "?"
        assert status.branch == "feat"

    @pytest.mark.asyncio
    async def test_failure_returns_unknown(self):
        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(128, "", "err"))):
            status = await _svc().status()
        assert status.branch == "(unknown)"
        assert status.ahead is None
        assert status.behind is None


class TestAheadBehindParsing:
    async def _status(self, output: str):
        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(0, output, ""))):
            return await _svc().status()

    @pytest.mark.asyncio
    async def test_ahead_and_behind(self):
        status = await self._status("## main...origin/main [ahead 1, behind 2]\n")
        assert status.ahead == 1
        assert status.behind == 2

    @pytest.mark.asyncio
    async def test_ahead_only(self):
        status = await self._status("## main...origin/main [ahead 3]\n")
        assert status.ahead == 3
        assert status.behind == 0

    @pytest.mark.asyncio
    async def test_behind_only(self):
        status = await self._status("## main...origin/main [behind 5]\n")
        assert status.ahead == 0
        assert status.behind == 5

    @pytest.mark.asyncio
    async def test_no_upstream(self):
        status = await self._status("## main\n")
        assert status.branch == "main"
        assert status.ahead is None
        assert status.behind is None

    @pytest.mark.asyncio
    async def test_upstream_gone(self):
        status = await self._status("## main...origin/main [gone]\n")
        assert status.ahead is None
        assert status.behind is None

    @pytest.mark.asyncio
    async def test_detached_head(self):
        status = await self._status("## HEAD (no branch)\n")
        assert status.branch == "HEAD"
        assert status.ahead is None
        assert status.behind is None

    @pytest.mark.asyncio
    async def test_unborn_branch(self):
        status = await self._status("## No commits yet on main\n")
        assert status.branch == "main"
        assert status.ahead is None
        assert status.behind is None

    @pytest.mark.asyncio
    async def test_branch_name_with_dots(self):
        status = await self._status("## v1.0...origin/v1.0 [ahead 1]\n")
        assert status.branch == "v1.0"
        assert status.ahead == 1


class TestDiffHead:
    @pytest.mark.asyncio
    async def test_returns_stdout_verbatim(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(return_value=(0, "diff --git a/f b/f\n+line\n", "")),
        ):
            assert "+line" in await _svc().diff_head()

    @pytest.mark.asyncio
    async def test_empty_diff_stays_empty(self):
        # `_run_git` would return "(no output)" here; the diff endpoint
        # needs an empty string to mean "no changes".
        with patch("mikoshi.git.run_git", new=AsyncMock(return_value=(0, "", ""))):
            assert await _svc().diff_head() == ""

    @pytest.mark.asyncio
    async def test_failure_returns_stderr(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(return_value=(128, "", "fatal: not a git repository")),
        ):
            assert "not a git repository" in await _svc().diff_head()

    @pytest.mark.asyncio
    async def test_timeout_returns_message(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(side_effect=GitTimeout("git diff timed out")),
        ):
            assert "timed out" in await _svc().diff_head()


class TestCheckoutAndBranches:
    @pytest.mark.asyncio
    async def test_checkout_existing_branch(self):
        captured = {}

        async def fake_run_git(args, cwd=None, env=None, timeout=30):
            captured["args"] = args
            return 0, "Switched to branch 'main'", ""

        with patch("mikoshi.git.run_git", side_effect=fake_run_git):
            result = await _svc().checkout("main")
        assert result.success is True
        assert captured["args"] == ["checkout", "main"]

    @pytest.mark.asyncio
    async def test_checkout_create_uses_b_flag(self):
        captured = {}

        async def fake_run_git(args, cwd=None, env=None, timeout=30):
            captured["args"] = args
            return 0, "Switched to a new branch 'feat'", ""

        with patch("mikoshi.git.run_git", side_effect=fake_run_git):
            result = await _svc().checkout("feat", create=True)
        assert result.success is True
        assert captured["args"] == ["checkout", "-b", "feat"]

    @pytest.mark.asyncio
    async def test_checkout_failure_returns_error(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(
                return_value=(1, "", "error: pathspec 'nope' did not match")
            ),
        ):
            result = await _svc().checkout("nope")
        assert result.success is False
        assert "did not match" in result.output

    @pytest.mark.asyncio
    async def test_branches_returns_raw_output(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(
                return_value=(0, "* main\n  other\n  remotes/origin/main\n", "")
            ),
        ):
            output = await _svc().branches()
        assert "* main" in output
        assert "remotes/origin/main" in output

    @pytest.mark.asyncio
    async def test_list_branches_parses_local_and_remote(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(
                return_value=(
                    0,
                    "* main\n  other\n+ wt-branch\n  remotes/origin/main\n  remotes/origin/feature\n  remotes/origin/HEAD -> origin/main\n",
                    "",
                )
            ),
        ):
            branches = await _svc().list_branches()

        by_name = {b.name: b for b in branches}
        assert by_name["main"].is_current is True
        assert by_name["main"].is_remote is False
        assert by_name["other"].is_current is False
        assert by_name["wt-branch"].is_current is False
        assert by_name["origin/main"].is_remote is True
        assert by_name["origin/feature"].is_remote is True
        assert "origin/HEAD" not in by_name
        assert all(not b.is_current for b in branches if b.is_remote)

    @pytest.mark.asyncio
    async def test_list_branches_failure_returns_empty(self):
        with patch(
            "mikoshi.git.run_git",
            new=AsyncMock(return_value=(128, "", "fatal: not a git repository")),
        ):
            assert await _svc().list_branches() == []


class TestPushUpstreamFallback:
    async def _push(self, rev_parse_results):
        calls = []
        results = list(rev_parse_results)

        async def fake_run_git(args, cwd=None, env=None, timeout=30):
            calls.append(args)
            if args[0] == "rev-parse":
                return results.pop(0)
            return 0, "pushed", ""

        with patch("mikoshi.git.run_git", side_effect=fake_run_git):
            return await _svc().push(), calls

    @pytest.mark.asyncio
    async def test_with_upstream_pushes_plain(self):
        result, calls = await self._push(
            [(0, "main\n", ""), (0, "origin/main\n", "")]
        )
        assert result.success is True
        assert calls[-1] == ["push"]

    @pytest.mark.asyncio
    async def test_without_upstream_sets_it(self):
        result, calls = await self._push(
            [(0, "feat\n", ""), (1, "", "fatal: no upstream")]
        )
        assert result.success is True
        assert calls[-1] == ["push", "-u", "origin", "feat"]

    @pytest.mark.asyncio
    async def test_detached_head_pushes_plain(self):
        result, calls = await self._push([(0, "HEAD\n", "")])
        assert result.success is True
        assert calls[-1] == ["push"]


class TestSelectiveCommitAndDiscard:
    async def _make_repo(self, tmp_path) -> GitService:
        (tmp_path / "tracked.txt").write_text("base\n")
        svc = GitService(str(tmp_path), "ws")
        for args in (
            ["init", "-q", str(tmp_path)],
            ["-C", str(tmp_path), "config", "user.email", "t@t"],
            ["-C", str(tmp_path), "config", "user.name", "t"],
            ["-C", str(tmp_path), "add", "-A"],
            ["-C", str(tmp_path), "commit", "-qm", "init"],
        ):
            rc, _, stderr = await run_git(args)
            assert rc == 0, stderr
        return svc

    @pytest.mark.asyncio
    async def test_selective_commit_stages_only_listed_paths(self, tmp_path):
        svc = await self._make_repo(tmp_path)
        (tmp_path / "tracked.txt").write_text("changed\n")
        (tmp_path / "other.txt").write_text("new\n")

        result = await svc.commit("partial", paths=["other.txt"])

        assert result.success is True
        status = await svc.status()
        changed = {f.path for f in status.files}
        assert changed == {"tracked.txt"}
        assert status.files[0].worktree_status == "M"

    @pytest.mark.asyncio
    async def test_discard_tracked_reverts_to_head(self, tmp_path):
        svc = await self._make_repo(tmp_path)
        (tmp_path / "tracked.txt").write_text("changed\n")

        result = await svc.discard(["tracked.txt"])

        assert result.success is True
        assert (tmp_path / "tracked.txt").read_text() == "base\n"
        assert (await svc.status()).files == []

    @pytest.mark.asyncio
    async def test_discard_untracked_deletes_file(self, tmp_path):
        svc = await self._make_repo(tmp_path)
        (tmp_path / "untracked.txt").write_text("new\n")

        result = await svc.discard(["untracked.txt"])

        assert result.success is True
        assert not (tmp_path / "untracked.txt").exists()
        assert (await svc.status()).files == []

    @pytest.mark.asyncio
    async def test_discard_staged_added_removes_file(self, tmp_path):
        svc = await self._make_repo(tmp_path)
        (tmp_path / "added.txt").write_text("staged\n")
        rc, _, stderr = await run_git(["-C", str(tmp_path), "add", "added.txt"])
        assert rc == 0, stderr

        result = await svc.discard(["added.txt"])

        assert result.success is True
        assert not (tmp_path / "added.txt").exists()
        assert (await svc.status()).files == []

    @pytest.mark.asyncio
    async def test_discard_rename_restores_orig_path(self, tmp_path):
        svc = await self._make_repo(tmp_path)
        rc, _, stderr = await run_git(
            ["-C", str(tmp_path), "mv", "tracked.txt", "moved.txt"]
        )
        assert rc == 0, stderr

        result = await svc.discard(["moved.txt"])

        assert result.success is True
        assert (tmp_path / "tracked.txt").read_text() == "base\n"
        assert not (tmp_path / "moved.txt").exists()
        assert (await svc.status()).files == []

    @pytest.mark.asyncio
    async def test_discard_unknown_path_fails(self, tmp_path):
        svc = await self._make_repo(tmp_path)

        result = await svc.discard(["nope.txt"])

        assert result.success is False
        assert "nope.txt" in result.output
