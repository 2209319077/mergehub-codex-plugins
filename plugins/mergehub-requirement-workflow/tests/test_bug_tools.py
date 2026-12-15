import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bug_tools
import mcp_server


class BugToolsTests(unittest.TestCase):
    def setUp(self):
        self.tools = {}
        store = Mock()
        store.read.return_value = {"webBaseUrl": "https://web.example"}
        self.api = Mock()
        bug_tools.register(self.tools, lambda args: ("https://api.example", {}), mcp_server.validate_management_value,
                           self.api, store)
        self.row = {"bug": {"id": 9, "revision": 8, "status": "review", "requirementNo": "REQ000001"},
                    "details": {"analysisVersion": 2, "analysis": {"cause": "race"}}}

    def call(self, name, **kwargs):
        return self.tools[name]["handler"](kwargs)

    def test_review_link_is_read_only_and_version_specific(self):
        self.api.return_value = self.row
        result = self.call("review_bug_analysis", bugId=9)
        self.assertEqual(result["reviewUrl"], "https://web.example/bugs?bugId=9&analysisVersion=2")
        self.api.assert_called_once_with("GET", "https://api.example/api/bugs/9", {}, None)
        self.assertNotIn("approve_bug_analysis", mcp_server.TOOLS)
        with self.assertRaises(ValueError):
            self.call("review_bug_analysis", bugId=9, approve=True)

    def test_incomplete_inputs_never_call_server(self):
        for name, args in [
            ("start_bug_fix", {"bugId": 9, "revision": 8}),
            ("start_bug_fix", {"bugId": 9, "revision": 8, "analysisVersion": 2, "reviewedBy": 1}),
            ("submit_bug_analysis", {"bugId": 9, "revision": 8, "analysis": {"cause": "guess"}}),
            ("submit_bug_self_test", {"bugId": 9, "revision": 8, "analysisVersion": 2,
                                      "selfTest": {"result": "unknown"}}),
            ("list_my_bugs", {"size": 101}), ("verify_bug", {"bugId": 9, "revision": 8, "reason": "  "}),
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.call(name, **args)
        self.api.assert_not_called()

    def test_conflict_never_replayed(self):
        self.api.side_effect = HTTPError("https://api.example", 409, "conflict", {}, None)
        with self.assertRaisesRegex(ValueError, "不得自动覆盖"):
            self.call("start_bug_fix", bugId=9, revision=8, analysisVersion=2)
        self.api.assert_called_once_with("POST", "https://api.example/api/bugs/9/actions/start", {},
                                         {"revision": 8, "analysisVersion": 2})

    def test_delivery_from_real_local_commit_only_after_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

            git("init", "-q", "-b", "fix")
            Path(tmp, "sample.txt").write_text("example")
            git("add", "sample.txt")
            git("-c", "user.name=Tests", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "REQ000001 BUG000009 lock form")
            with self.assertRaisesRegex(ValueError, "其他 Bug"):
                bug_tools.git_delivery(tmp, "HEAD", "REQ000001", 10)
            args = dict(bugId=9, revision=8, analysisVersion=2, repositoryPath=tmp,
                        summary="lock form", regression="double click")
            ctx = {"detail": self.row, "runs": [{"runId": 7}], "artifacts": [{"runId": 7, "id": 42}]}
            self.api.return_value = ctx
            with self.assertRaisesRegex(ValueError, "状态"):
                self.call("submit_bug_fix", **args)
            self.row["bug"]["status"] = "fixing"
            with self.assertRaisesRegex(ValueError, "人工审核"):
                self.call("submit_bug_fix", **args)
            self.row["details"]["approvedVersion"] = 2
            self.call("submit_bug_fix", **args)
            method, url, _, body = self.api.call_args.args
            self.assertEqual((method, url), ("POST", "https://api.example/api/bugs/9/actions/fix"))
            self.assertEqual(body["fix"]["files"], "sample.txt")
            self.assertEqual(body["fix"]["branch"], "fix")
            self.assertEqual(body["fix"]["commitId"], git("rev-parse", "HEAD"))
            self.assertEqual(body["fix"]["runId"], 7)
            self.assertNotIn("repositoryPath", body["fix"])
            with self.assertRaisesRegex(ValueError, "产物"):
                self.call("submit_bug_fix", **args, artifactIds=[43])
            self.call("submit_bug_fix", **args, artifactIds=[42])
            self.assertEqual(self.api.call_args.args[-1]["fix"]["artifactIds"], [42])
            ctx["runs"].append({"runId": 8})
            with self.assertRaisesRegex(ValueError, "多条开发记录"):
                self.call("submit_bug_fix", **args)
            with self.assertRaisesRegex(ValueError, "不属于"):
                self.call("submit_bug_fix", **args, runId=12)
            Path(tmp, "sample.txt").write_text("unrelated")
            git("-c", "user.name=Tests", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=/dev/null", "commit", "-qam", "REQ000001 unrelated")
            with self.assertRaisesRegex(ValueError, "缺少 BUG000009"):
                bug_tools.git_delivery(tmp, "HEAD", "REQ000001", 9)
