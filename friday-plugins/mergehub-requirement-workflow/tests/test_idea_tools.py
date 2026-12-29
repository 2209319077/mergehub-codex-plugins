import base64
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import idea_checks
import idea_tools
import idea_workspace
import mcp_server

REPOSITORY = {"id": 33, "repositoryName": "shop", "defaultBranch": "master",
              "repositoryUrl": "https://codeup.aliyun.com/org/team/shop.git"}
CHOICE = {"repositoryId": 33, "branch": "dev"}
PROTOTYPE = ('<!doctype html>\r\n<html><body><button id="add" onclick="this.textContent=\'已加入\'">加入'
             '</button></body></html>\r\n')
CASES = [{"name": "点击加入后显示已加入", "steps": [
    {"action": "click", "selector": "#add"}, {"action": "text", "selector": "#add", "value": "已加入"}]}]
JPEG = b"\xff\xd8\xff" + b"x" * 15
API = "https://api.example"
WEB = "https://web.example"


class IdeaWorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve()
        self.local = self.path / "alias"
        self.local.mkdir()
        self.git("init", "--initial-branch=dev")
        self.git("remote", "add", "origin", "git@codeup.aliyun.com:org/team/shop.git")
        self.git("-c", "user.name=demo", "-c", "user.email=x@example.invalid", "commit", "--allow-empty", "-m", "demo")
        self.git("checkout", "-b", "other")
        (self.local / "note").write_text("uncommitted")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.local), *args], stderr=subprocess.DEVNULL).decode().strip()

    def test_ssh_and_https_identify_same_repo_even_with_other_branch_and_uncommitted_files(self):
        result = idea_workspace.prepare(self.path, [REPOSITORY], [CHOICE])
        self.assertEqual(result, [{**CHOICE, "commitId": self.git("rev-parse", "dev"),
                                   "path": str(self.local), "cloned": False}])
        self.assertEqual(self.git("branch", "--show-current"), "other")
        self.assertEqual((self.local / "note").read_text(), "uncommitted")

    def test_missing_repository_clones_only_confirmed_branch_from_bound_remote(self):
        real_git = idea_workspace.git
        def local_clone(root, *args, **kwargs):
            if args[0] == "clone":
                self.assertEqual(args[-2], REPOSITORY["repositoryUrl"])
                self.assertEqual(args[args.index("--branch") + 1], "dev")
                # Exercise the actual Git clone with an isolated, offline transport fixture.
                subprocess.check_call(["git", "-C", str(root), *args[:-2], str(self.local), args[-1]],
                                      stderr=subprocess.DEVNULL)
                return ""
            return real_git(root, *args, **kwargs)
        destination = self.path / "empty"
        destination.mkdir()
        with patch.object(idea_workspace, "git", side_effect=local_clone):
            result = idea_workspace.prepare(destination, [REPOSITORY], [CHOICE])[0]
        self.assertTrue(result["cloned"])
        self.assertEqual(result["commitId"], self.git("rev-parse", "dev"))
        self.assertEqual(Path(result["path"]), destination / "shop")

    def test_ambiguous_copies_and_mismatched_project(self):
        second = self.path / "other"
        subprocess.check_call(["git", "init", "-q", str(second)])
        subprocess.check_call(["git", "-C", str(second), "remote", "add", "x", REPOSITORY["repositoryUrl"]])
        with self.assertRaisesRegex(ValueError, "多个"):
            idea_workspace.prepare(self.path, [REPOSITORY], [CHOICE])
        self.assertFalse(idea_workspace.prepare(self.path, [REPOSITORY], [{**CHOICE, "path": str(self.local)}])[0]["cloned"])
        with self.assertRaisesRegex(ValueError, "不匹配"):
            idea_workspace.prepare(self.path, [REPOSITORY], [{**CHOICE, "path": str(self.path)}])

    def test_reject_unknown_transports_branch_injection_and_mismatched_ids(self):
        for url in ("https://codeup.aliyun.com/team/../x", "git@codeup.aliyun.com:org/team/.",
                    "https://name:secret@codeup.aliyun.com/a/b", "ext::anything", "file:///tmp/example",
                    "git@codeup.aliyun.com.evil.org:org/team/shop", "https://codeup.aliyun.com/-/--x?token=abc"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                idea_workspace.prepare(self.path, [{**REPOSITORY, "repositoryUrl": url}], [CHOICE])
        for choices in ([], [CHOICE, CHOICE], [{**CHOICE, "branch": "--all"}], [{**CHOICE, "branch": "../main"}]):
            with self.assertRaises(ValueError):
                idea_workspace.prepare(self.path, [REPOSITORY], choices)


class IdeaToolsTests(unittest.TestCase):
    def setUp(self):
        self.tools = {}
        self.http = Mock()
        store = Mock()
        store.read.return_value = {"apiBaseUrl": API, "webBaseUrl": WEB}
        self.login = {"session": "demo"}
        idea_tools.register(self.tools, lambda _: (API, self.login), mcp_server.validate_management_value, self.http, store)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.cover = self.folder / "cover.jpg"
        self.cover.write_bytes(JPEG)
        self.prototype = self.folder / "demo.html"
        self.prototype.write_bytes(PROTOTYPE.encode())
        self.prd = self.folder / "requirements.md"
        self.prd.write_bytes(("# 加入\r\n- " + CASES[0]["name"] + "\r\n").encode())
        self.detail = {"id": 7, "ideaNo": "IDEA000007", "mine": True, "title": "商城", "repositories": [REPOSITORY],
                       "versions": [], "latestVersionNo": 0, "images": [], "cover": "large"}
        self.version = {"versionNo": 1, "revision": 0, "locked": False, "designContext": "设计上下文",
                        "htmlSha256": idea_checks.sha(PROTOTYPE), "html": PROTOTYPE,
                        "previewHtml": idea_checks.PREVIEW_PREFIX + PROTOTYPE, "prds": [], "comments": []}
        self.browser = patch.object(idea_checks, "run_browser", return_value={
            "coverPath": str(self.cover), "screenshots": [], "browser": "Chromium"})
        self.run_browser = self.browser.start()
        self.addCleanup(self.browser.stop)
        self.prepare_args = {"ideaId": 7, "workspaceRoot": str(self.folder), "confirmed": True,
                             "repositories": [CHOICE]}
        self.verify_prd_args = {"ideaId": 7, "versionNo": 1, "expectedRevision": 0, "confirmed": True,
                                "prdPath": str(self.prd), "cases": CASES}

    def call(self, name, **args):
        return self.tools[name]["handler"](args)

    def workspace(self, **kwargs):
        self.http.return_value = self.detail
        repo = {**CHOICE, "commitId": "a" * 40, "path": "/private/local", "cloned": True}
        with patch.object(idea_workspace, "prepare", return_value=[repo]):
            result = self.call("prepare_idea_workspace", **self.prepare_args, **kwargs)
        return result["workspaceKey"]

    def verified(self, **kwargs):
        key = self.workspace(**kwargs)
        checked = self.call("verify_idea_prototype", ideaId=7, htmlPath=str(self.prototype),
                            workspaceKey=key, cases=CASES)
        return {"ideaId": 7, "summary": "新增加入", "designContext": "点击可加入", "verification": "加入按钮状态变化符合预期",
                "verificationKey": checked["verificationKey"], "inspected": True}

    def verified_prd(self):
        self.http.return_value = self.version
        result = self.call("verify_idea_prd", **self.verify_prd_args)
        return {"ideaId": 7, "versionNo": 1, "matched": True, "verificationKey": result["verificationKey"],
                "verification": "实测加入提示，按钮文案和状态与唯一验收项一致"}

    def test_listing_detail_version_and_local_artifacts(self):
        self.assertTrue(self.tools.keys() <= mcp_server.TOOLS.keys())
        self.http.return_value = [self.detail, {**self.detail, "mine": False}]
        result = self.call("list_ideas")
        self.assertEqual(1, result["total"])
        self.assertNotIn("cover", result["items"][0])
        self.assertEqual(2, self.call("list_ideas", mine=False, query="商城")["total"])
        self.http.return_value = {**self.detail, "images": ["data:image/jpeg;base64," + base64.b64encode(JPEG).decode()]}
        detail = self.call("get_idea", identifier="idea000007")
        self.assertEqual(detail["url"], WEB + "/ideas?idea=IDEA000007")
        self.assertEqual(Path(detail["referencePaths"][0]).read_bytes(), JPEG)
        self.assertNotIn("repositoryUrl", str(detail))
        self.http.return_value = {**self.version, "prds": [{"revision": 1, "content": "正文"}]}
        version = self.call("get_idea_version", ideaId=7, versionNo=1)
        self.assertEqual(Path(version["htmlSourcePath"]).read_bytes(), PROTOTYPE.encode())
        self.assertTrue(version["htmlSourcePath"].endswith(".txt"))
        self.assertNotIn("html", version)
        self.assertEqual(Path(version["prds"][0]["path"]).read_text(), "正文")
        with self.assertRaises(ValueError):
            self.call("get_idea", identifier="../anything")

    def test_submit_version_does_not_leak_workspace_credentials_or_generate_prd(self):
        submit = self.verified()
        self.http.side_effect = [self.detail, {"versionNo": 1}]
        result = self.call("submit_idea_version", **submit)
        self.assertEqual(result["nextStep"], "ask_prd")
        self.assertEqual(result["url"], WEB + "/ideas?idea=IDEA000007&version=1")
        method, url, _, payload = self.http.call_args.args
        self.assertEqual((method, url), ("POST", API + "/api/ideas/7/versions"))
        self.assertEqual(payload["html"], PROTOTYPE)
        self.assertEqual(payload["htmlSha256"], self.version["htmlSha256"])
        self.assertTrue(payload["browserVerified"])
        self.assertIsNone(payload["baseVersionNo"])
        self.assertEqual(payload["baselines"], [{**CHOICE, "commitId": "a" * 40}])
        self.assertNotIn(str(self.folder), str(payload))
        with self.assertRaises(ValueError):
            self.call("submit_idea_version", **submit)

    def test_changes_after_verification_refuse_upload(self):
        submit = self.verified()
        self.prototype.write_text(PROTOTYPE + "changed")
        with self.assertRaisesRegex(ValueError, "发生变化"):
            self.call("submit_idea_version", **submit)
        submit = self.verified()
        self.detail["description"] = "new text"
        with self.assertRaisesRegex(ValueError, "创意或仓库"):
            self.call("submit_idea_version", **submit)
        self.assertTrue(all(c.args[0] == "GET" for c in self.http.call_args_list))

    def test_reject_fabricated_proof_consent_account_and_secrets(self):
        submit = self.verified()
        self.http.reset_mock()
        for change in ({"verificationKey": "bypass"}, {"ideaId": 8}, {"inspected": False},
                       {"browserVerified": True}, {"summary": "satoken=do_not_upload"}):
            with self.assertRaises(ValueError):
                self.call("submit_idea_version", **{**submit, **change})
        self.login = {"session": "another account"}
        with self.assertRaises(ValueError):
            self.call("submit_idea_version", **submit)
        with self.assertRaises(ValueError):
            self.call("verify_idea_prd", **{**self.verify_prd_args, "confirmed": False})
        self.http.assert_not_called()

    def test_parent_version_and_locked_sources(self):
        self.detail.update(versions=[self.version, {"versionNo": 2, "locked": True}], latestVersionNo=2)
        with self.assertRaisesRegex(ValueError, "确认"):
            self.workspace()
        with self.assertRaisesRegex(ValueError, "定版"):
            self.workspace(baseVersionNo=2)
        submit = self.verified(baseVersionNo=1)
        self.http.side_effect = [self.detail, {"versionNo": 3}]
        self.call("submit_idea_version", **submit)
        self.assertEqual(self.http.call_args.args[3]["baseVersionNo"], 1)
        self.assertEqual(self.http.call_args.args[3]["expectedLatestVersionNo"], 2)

    def test_cannot_edit_other_users_ideas_but_can_copy_selected_version(self):
        self.detail["mine"] = False
        with self.assertRaisesRegex(ValueError, "复制"):
            self.workspace()
        self.http.return_value = {"ideaNo": "IDEA000008", "id": 8}
        result = self.call("copy_idea_version", ideaId=7, versionNo=3, visibility="private", confirmed=True)
        self.assertEqual(result["url"], WEB + "/ideas?idea=IDEA000008&version=1")
        self.http.assert_called_with("POST", API + "/api/ideas/7/versions/3/copy", self.login, {"visibility": "private"})

    def test_review_comment_requires_accepted_version_and_user_choice(self):
        args = {"ideaId": 7, "versionNo": 1, "commentId": 8, "status": "accepted", "confirmed": True}
        with self.assertRaises(ValueError):
            self.call("review_idea_comment", **args)
        self.call("review_idea_comment", **args, acceptedVersionNo=4)
        self.http.assert_called_once_with("PUT", API + "/api/ideas/7/versions/1/comments/8",
                                          self.login, {"acceptedVersionNo": 4, "status": "accepted"})

    def test_prd_revision_uses_exact_remote_html_and_markdown(self):
        self.version["revision"] = self.verify_prd_args["expectedRevision"] = 2
        submit = self.verified_prd()
        self.run_browser.assert_called_once_with(PROTOTYPE, CASES)
        self.http.side_effect = [self.version, {"revision": 3}]
        self.assertEqual(self.call("submit_idea_prd", **submit), {"revision": 3})
        method, url, _, payload = self.http.call_args.args
        self.assertEqual((method, url), ("POST", API + "/api/ideas/7/versions/1/prds"))
        self.assertEqual(payload["expectedRevision"], 2)
        self.assertEqual(payload["content"].encode(), self.prd.read_bytes())
        self.assertEqual(payload["prdSha256"], idea_checks.sha(payload["content"]))
        self.assertEqual(payload["htmlSha256"], self.version["htmlSha256"])
        self.assertTrue(payload["confirmed"] and payload["matched"])

    def test_prd_must_match_text_cannot_race_a_transfer_revision_or_file_change(self):
        self.http.return_value = self.version
        for cases in ([], [{"name": "不存在的内容", "steps": CASES[0]["steps"]}],
                      [{**CASES[0], "steps": CASES[0]["steps"][:1]}], [{**CASES[0], "steps": CASES[0]["steps"][1:]}]):
            with self.assertRaises(ValueError):
                self.call("verify_idea_prd", **{**self.verify_prd_args, "cases": cases})
        self.run_browser.assert_not_called()
        for change in ({"revision": 2}, {"locked": True}, {"html": "different"}):
            submit = self.verified_prd()
            self.http.return_value = {**self.version, **change}
            with self.assertRaises(ValueError):
                self.call("submit_idea_prd", **submit)
        submit = self.verified_prd()
        self.prd.write_text("different")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.call("submit_idea_prd", **submit)
        self.assertTrue(all(c.args[0] == "GET" for c in self.http.call_args_list))

    @unittest.skipUnless(os.environ.get("MERGEHUB_TEST_BROWSER") == "1", "本机浏览器端到端测试")
    def test_real_browser_verifies_the_upload_and_prd_and_blocks_broken_interactions(self):
        self.browser.stop()
        submit = self.verified()
        self.assertTrue(submit["verificationKey"])
        self.assertTrue(self.verified_prd()["verificationKey"])
        for bad in (PROTOTYPE.replace("this.textContent=", "void "),
                    PROTOTYPE.replace("</body>", "<script>throw Error('oops')</script></body>"),
                    PROTOTYPE.replace("</body>", '<img src="https://example.invalid/"></body>')):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "自测失败"):
                idea_checks.run_browser(bad, CASES)


if __name__ == "__main__":
    unittest.main()
