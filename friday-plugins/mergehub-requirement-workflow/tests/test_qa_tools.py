import base64
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import qa_tools
import mcp_server


class QaToolsTests(unittest.TestCase):
    def setUp(self):
        self.tools = {}
        self.http = Mock()
        store = Mock()
        store.read.return_value = {"apiBaseUrl": "https://api.example", "webBaseUrl": "https://web.example"}
        qa_tools.register(self.tools, lambda _: ("https://api.example", {}), mcp_server.validate_management_value,
                          self.http, store)
        self.plan = {"id": 20, "versionNo": 2, "taskId": 12, "status": "submitted", "digest": "case-hash"}
        self.case = {"code": "TC01", "scenario": "导出", "expected": "36", "preconditions": "选择门店", "priority": "P1"}
        self.submit = {"baseVersion": 1, "taskId": 12, "environment": "qa", "accountRole": "店长",
                       "dataImpact": "只读", "cases": [self.case]}
        self.result = {"code": "TC01", "steps": "选择门店后导出", "actual": "128", "status": "failed"}

    def call(self, name, **args):
        return self.tools[name]["handler"](args)

    def test_submits_goals_and_waits_without_approval_tool(self):
        self.http.return_value = self.plan
        result = self.call("submit_qa_plan", **self.submit)
        self.assertEqual(result["nextStep"], "wait_for_human_review")
        self.assertEqual(result["reviewUrl"], "https://web.example/requirement-tasks?qaTask=12&qaVersion=2")
        self.assertEqual(self.http.call_args.args[3]["scope"]["cases"], [self.case])
        self.assertFalse(any("approve" in name for name in self.tools))
        self.assertTrue(all(name in mcp_server.TOOLS for name in self.tools))

    def test_rejected_plan_exposes_feedback_and_requires_revision(self):
        self.http.return_value = {"plan": {**self.plan, "status": "rejected", "comment": "请补充"}}
        self.assertEqual(self.call("get_qa_plan", taskId=12)["nextStep"], "revise_and_resubmit")

    def test_no_duplicate_cases_credentials_or_override(self):
        for extra in ({"cases": [self.case, self.case]}, {"environment": "https://qa.example/?satoken=secret"},
                      {"dataImpact": "password: test"}, {"ignoreUnapprovedPlan": True}, {"password": "test"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.call("submit_qa_plan", **{**self.submit, **extra})
        self.http.assert_not_called()

    def test_changed_version_stops_without_retry(self):
        self.http.side_effect = HTTPError("https://api.example", 409, "conflict", {}, None)
        with self.assertRaisesRegex(ValueError, "暂停"):
            self.call("start_qa_run", taskId=12, planId=20, digest="a", requestId="new", buildLabel="uat", codes=["TC01"])
        self.assertEqual(self.http.call_count, 1)

    def test_image_chunks_and_deduplication(self):
        self.http.side_effect = [{"spec": {"codes": ["TC01"]}}, None, None, {"outcome": "failed"}]
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder, "x.png")
            data = b"\x89PNG\r\n\x1a\n" + b"a" * qa_tools.CHUNK
            image.write_bytes(data)
            result = self.call("archive_qa_report", runId=7, redacted=True, summary="结果",
                               results=[{**self.result, "screenshots": [str(image), str(image)]}])
            self.assertEqual(result["reportUrl"], "https://web.example/requirement-tasks?qaReport=7")
            calls = self.http.call_args_list
            self.assertEqual([c.args[0] for c in calls], ["GET", "PUT", "PUT", "POST"])
            self.assertEqual(b"".join(base64.b64decode(c.args[3]["data"]) for c in calls[1:3]), data)
            payload = calls[-1].args[3]
            self.assertNotIn(folder, str(payload))
            self.assertEqual(payload["results"][0]["images"], [hashlib.sha256(data).hexdigest()] * 2)

    def test_refuses_missing_or_unredacted_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "text.png")
            file.write_text("not an image")
            for row, redacted in [(self.result, True), ({**self.result, "screenshots": [str(file)]}, True),
                                  ({**self.result, "evidenceNote": "no screen"}, False)]:
                with self.assertRaises(ValueError):
                    self.call("archive_qa_report", runId=7, summary="结果", results=[row], redacted=redacted)
        self.http.assert_not_called()

    def test_scopeless_result_does_not_publish(self):
        self.http.return_value = {"spec": {"codes": ["TC01", "TC02"]}}
        with self.assertRaisesRegex(ValueError, "每个用例"):
            self.call("archive_qa_report", runId=7, redacted=True, summary="结果",
                      results=[{**self.result, "evidenceNote": "数据核对"}])
        self.assertEqual(self.http.call_count, 1)

    def test_issue_needs_consent_and_specific_task_or_existing_bug(self):
        with self.assertRaises(ValueError):
            self.call("report_qa_bug", runId=1, code="TC01", existingBugId=3, confirmed=False)
        with self.assertRaises(ValueError):
            self.call("report_qa_bug", runId=1, code="TC01", confirmed=True)
        self.http.assert_not_called()
        self.call("report_qa_bug", runId=1, code="TC01", confirmed=True, existingBugId=3)
        self.http.assert_called_once_with("POST", "https://api.example/api/qa/runs/1/bugs", {},
                                         {"code": "TC01", "existingBugId": 3})

    def test_resume_skips_completed_chunks(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder, "x.png")
            data = b"\x89PNG\r\n\x1a\n" + b"a" * qa_tools.CHUNK
            image.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            self.http.side_effect = [{"spec": {"codes": ["TC01"]}, "uploaded": {digest: [0]}}, None, {"outcome": "failed"}]
            self.call("archive_qa_report", runId=7, redacted=True, summary="结果",
                      results=[{**self.result, "screenshots": [str(image)]}])
            calls = self.http.call_args_list
            self.assertEqual([c.args[0] for c in calls], ["GET", "PUT", "POST"])
            self.assertEqual(calls[1].args[3]["index"], 1)

    def test_formal_conclusion_requires_confirmed_choice(self):
        with self.assertRaises(ValueError):
            self.call("submit_qa_conclusion", runId=7, confirmed=False, outcome="passed")
        self.http.assert_not_called()
        self.call("submit_qa_conclusion", runId=7, confirmed=True, outcome="failed")
        self.http.assert_called_once_with("POST", "https://api.example/api/qa/runs/7/conclusion", {},
                                         {"outcome": "failed", "confirmed": True})
