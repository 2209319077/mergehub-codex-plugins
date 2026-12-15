import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("integration_server", ROOT / "scripts/mcp_server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class IntegrationTests(unittest.TestCase):
    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=MergeHub test",
                               "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false", *args],
                              capture_output=True, text=True, check=check).stdout.strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "work"
        self.repo.mkdir()
        self.source = "feature_export_REQ000001"
        self.git("init", "-b", "dev")
        self.commit("base")
        self.git("checkout", "-b", self.source)
        self.commit("REQ000001 export")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "dev")
        request = patch.object(server, "request_json", return_value={"taskStatus": "integrating"})
        self.request = request.start()
        self.addCleanup(request.stop)
        auth = patch.object(server, "require_runtime_credentials", return_value=("http://localhost", {}))
        auth.start()
        self.addCleanup(auth.stop)

    def commit(self, message):
        (self.repo / "work.txt").write_text(message)
        self.git("add", "work.txt")
        self.git("commit", "-m", message)

    def sync(self, **overrides):
        args = {"taskId": 5, "repositoryPath": str(self.repo), "sourceBranch": self.source, "targetBranch": "dev"}
        return server.TOOLS["mark_task_integrating"]["handler"]({**args, **overrides})

    def test_success_posts_verified_merge_commit(self):
        self.git("merge", "--no-ff", "--no-edit", self.source)
        self.assertEqual(self.sync()["taskStatus"], "integrating")
        self.request.assert_called_once_with("POST", "http://localhost/api/codex/tasks/5/integration", {},
                                             {"sourceBranch": self.source, "targetBranch": "dev",
                                              "sourceCommit": self.sha, "targetCommit": self.git("rev-parse", "HEAD")})

    def test_unmerged_wrong_target_and_conflict_never_post(self):
        for args in ({}, {"targetBranch": "main"}, {"sourceBranch": "dev"}, {"taskId": -1}):
            with self.assertRaises(ValueError):
                self.sync(**args)
        self.commit("conflict")
        self.git("merge", self.source, check=False)
        self.assertTrue(self.git("ls-files", "--unmerged"))
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.sync()
        self.request.assert_not_called()

    def test_remote_must_already_contain_source(self):
        bare = self.repo.parent / "remote.git"
        self.git("init", "--bare", str(bare))
        self.git("remote", "add", "origin", str(bare))
        self.git("push", "origin", "dev")
        self.git("merge", "--ff-only", self.source)
        with self.assertRaises(ValueError):
            self.sync(remote="origin")
        self.request.assert_not_called()
        self.git("push", "origin", "dev")
        self.sync(remote="origin")
        self.assertEqual(self.request.call_args.args[-1]["targetCommit"], self.sha)

    def test_completed_task_cannot_use_direct_development_override(self):
        self.request.return_value = {"taskStatus": "completed", "requirementNo": "REQ000001"}
        with self.assertRaisesRegex(ValueError, "已随上线单完成"):
            server.tool_start_development_run({"taskId": 5, "functionSlug": "export", "branchType": "feature",
                                               "ignoreUnapprovedPlan": True})
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.request.call_args.args[0], "GET")

    def test_branch_with_unrelated_requirement_is_not_evidence(self):
        other = "feature_export_REQ000002"
        self.git("branch", other, self.source)
        self.git("merge", "--ff-only", self.source)
        with self.assertRaisesRegex(ValueError, "需求编号"):
            self.sync(sourceBranch=other)
        self.request.assert_not_called()
