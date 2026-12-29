from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mcp_server as server
import requirement_tools as product


class ProductIntakeTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "id": 9, "status": "draft", "title": "按门店导出", "requirementNo": "REQ000009",
            "description": "仅限有权限的门店", "documentUrl": "https://example.test/prd",
            "priority": "normal", "expectedReleaseAt": None, "needReviewMeeting": False,
            "members": [{"id": 5, "userId": 1, "roleType": "backend_dev", "roleName": "后端"}],
            "tasks": [],
        }
        self.people = [
            {"id": 1, "username": "li", "displayName": "李明", "enabled": True},
            {"id": 2, "username": "chen1", "displayName": "小陈", "enabled": True, "roles": ["admin"]},
            {"id": 3, "username": "chen2", "displayName": "小陈", "enabled": True},
            {"id": 4, "username": "chen3", "displayName": "小陈", "enabled": False},
        ]
        self.calls = []
        self.tools = dict(server.TOOLS)
        self.credentials = {"apiBaseUrl": "https://example.test", "tokenValue": "test-only"}
        request = patch.object(server, "request_json", self.request)
        request.start()
        self.addCleanup(request.stop)
        product.register(self.tools, server.require_runtime_credentials, server.validate_management_value,
                         self.request, server.CREDENTIAL_FIELDS, server.editable_payload, server.REQUIREMENT_FIELDS)

    def request(self, method, url, headers, payload=None):
        path = url.removeprefix(self.credentials["apiBaseUrl"])
        self.calls.append((method, path, deepcopy(payload)))
        if method == "GET" and path == "/api/users/options":
            return deepcopy(self.people)
        if method == "POST" and path == "/api/requirements":
            self.row.update(payload)
        elif method == "PUT" and path == "/api/requirements/9":
            self.row.update(payload)
        elif method == "POST" and path == "/api/requirements/9/publish":
            self.row["status"] = "published"
            if getattr(self, "timeout", False):
                raise TimeoutError()
        else:
            self.assertEqual((method, path), ("GET", "/api/requirements/9"))
        return deepcopy(self.row)

    def call(self, name, **args):
        return self.tools[name]["handler"]({**self.credentials, **args})

    def preview(self, **overrides):
        args = {"requirementId": 9, "draftKey": product.draft_key(self.row), "precheck": "skipped",
                "notInvolved": ["frontend_dev", "testing"]}
        return self.call("prepare_requirement_publication", **{**args, **overrides})

    def publish(self, key, **overrides):
        return self.call("publish_requirement", **{"requirementId": 9, "confirmationKey": key,
                                                    "confirmed": True, **overrides})

    def test_draft_precheck_add_people_preview_publish(self):
        created = self.call("create_requirement", data={"title": self.row["title"], "members": []})
        flow = created["workflow"]
        self.assertEqual(flow["nextStep"], "ask_precheck")
        self.assertIn("预检", flow["question"])
        self.assertEqual(flow["missingRoles"], ["frontend_dev", "backend_dev", "testing"])
        self.assertEqual(len(self.calls), 1)
        review = self.call("prepare_requirement_precheck", requirementId=9)
        self.assertEqual(review["nextStep"], "analyze_current_project")
        self.assertEqual(review["data"]["description"], self.row["description"])
        self.assertTrue(any("链接" in note for note in review["inputNotes"]))
        self.assertEqual([call[0] for call in self.calls], ["POST", "GET"])
        self.row["updatedAt"] = "2026-12-01T12:00:00"
        assigned = self.call("add_requirement_members", requirementId=9, draftKey=flow["draftKey"],
                             members=[{"userId": 2, "roleType": "frontend_dev"},
                                      {"userId": 1, "roleType": "backend_dev"},
                                      {"userId": 3, "roleType": "testing"}])
        self.assertEqual(assigned["workflow"]["missingRoles"], [])
        preview = self.preview(precheck="reviewed", reviewedContentKey=review["contentKey"], notInvolved=[])
        self.assertEqual(preview["nextStep"], "ask_publish")
        self.assertEqual([u["username"] for u in preview["members"]], ["chen1", "li", "chen2"])
        self.assertEqual([c[:2] for c in self.calls if c[0] != "GET"],
                         [("POST", "/api/requirements"), ("PUT", "/api/requirements/9")])
        self.assertEqual(self.publish(preview["confirmationKey"])["status"], "published")
        self.assertEqual(self.calls[-1], ("POST", "/api/requirements/9/publish", None))

    def test_skip_and_only_ask_missing_owners(self):
        self.assertEqual(self.preview(notInvolved=[])["missingRoles"], ["frontend_dev", "testing"])
        prompt = self.preview(notInvolved=["frontend_dev"])
        self.assertEqual(prompt["nextStep"], "ask_members")
        self.assertEqual(prompt["missingRoles"], ["testing"])
        self.assertNotIn("confirmationKey", prompt)
        self.assertEqual(self.preview()["nextStep"], "ask_publish")
        with self.assertRaises(ValueError):
            self.preview(notInvolved=["backend_dev"])
        self.row["members"] = []
        self.assertEqual(self.preview(notInvolved=list(product.ROLES))["nextStep"], "keep_draft")
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_people_disambiguation_and_pagination(self):
        result = self.call("find_requirement_people", query="小陈")
        self.assertEqual([u["username"] for u in result["candidates"]], ["chen1", "chen2"])
        self.assertNotIn("roles", result["candidates"][0])
        self.assertEqual(self.call("find_requirement_people", query="CHEN2")["total"], 1)
        self.people.extend({"id": i, "enabled": True} for i in range(5, 25))
        self.assertTrue(self.call("find_requirement_people")["hasMore"])
        self.assertEqual(len(self.call("find_requirement_people", page=2)["candidates"]), 3)

    def test_append_preserves_existing_people_and_ignores_audit_fields(self):
        self.row["members"].append({"userId": 2, "roleType": "qa"})
        current = self.call("get_requirement", requirementId=9)
        self.assertEqual(current["workflow"]["missingRoles"], ["frontend_dev"])
        self.call("add_requirement_members", requirementId=9, draftKey=current["workflow"]["draftKey"],
                  members=[{"userId": 1, "roleType": "frontend_dev"}])
        method, path, body = self.calls[-1]
        self.assertEqual((method, path), ("PUT", "/api/requirements/9"))
        self.assertEqual(body["description"], "仅限有权限的门店")
        self.assertIsNone(body["expectedReleaseAt"])
        self.assertNotIn("tasks", body)
        self.assertNotIn("workflow", body)
        self.assertNotIn("id", body["members"][0])
        self.assertEqual([m["userId"] for m in body["members"]], [1, 2, 1])

    def test_no_invalid_append(self):
        for members in ([], [{"userId": 1, "roleType": "backend_dev"}],
                        [{"userId": 4, "roleType": "testing"}], [{"userId": 99, "roleType": "testing"}]):
            with self.subTest(members=members), self.assertRaises(ValueError):
                self.call("add_requirement_members", requirementId=9, draftKey=product.draft_key(self.row),
                          members=members)
        key = product.draft_key(self.row)
        self.row["description"] = "他人修改"
        with self.assertRaisesRegex(ValueError, "草稿已变化"):
            self.call("add_requirement_members", requirementId=9, draftKey=key,
                      members=[{"userId": 2, "roleType": "testing"}])
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_review_key_cannot_follow_changed_text(self):
        review = self.call("prepare_requirement_precheck", requirementId=9)
        self.call("update_requirement", requirementId=9, data={"description": "新的范围"})
        with self.assertRaisesRegex(ValueError, "重新预检"):
            self.preview(precheck="reviewed", reviewedContentKey=review["contentKey"])
        with self.assertRaises(ValueError):
            self.preview(precheck="reviewed")

    def test_only_explicit_fresh_confirmation_in_same_session(self):
        key = self.preview()["confirmationKey"]
        for args in ({"confirmed": False}, {"confirmed": 1}, {"tokenValue": "different"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.publish(key, **args)
        with self.assertRaises(ValueError):
            self.call("publish_requirement", requirementId=9)
        with patch.object(product.time, "monotonic", return_value=100):
            key = self.preview()["confirmationKey"]
        with patch.object(product.time, "monotonic", return_value=1000), self.assertRaises(ValueError):
            self.publish(key)
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_changed_draft_or_person_invalidates_confirmation(self):
        for obj, field in [(self.row, "title"), (self.people[0], "username"), (self.row, "status")]:
            key = self.preview()["confirmationKey"]
            with self.subTest(field=field), patch.dict(obj, {field: "changed"}), self.assertRaises(ValueError):
                self.publish(key)
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_old_answer_cannot_publish_or_cancel_new_preview(self):
        old = self.preview()["confirmationKey"]
        new = self.preview()["confirmationKey"]
        with self.assertRaises(ValueError):
            self.publish(old)
        self.assertTrue(all(c[0] == "GET" for c in self.calls))
        self.assertEqual(self.publish(new)["status"], "published")

    def test_uncertain_publication_is_never_replayed(self):
        key = self.preview()["confirmationKey"]
        self.timeout = True
        with self.assertRaises(TimeoutError):
            self.publish(key)
        self.row["status"] = "draft"
        with self.assertRaises(ValueError):
            self.publish(key)
        self.assertEqual(sum(c[0] == "POST" for c in self.calls), 1)
