import copy
import json
import pathlib
import re
import tempfile
import unittest
from unittest.mock import patch

from test_mcp_server_requirements import server

d = server.delivery
FRONTEND = """# 订单导出
## 页面变化与兼容性
未选择门店时沿用原行为。
## 接口与字段
POST /export，storeId 可选。
## 请求与响应示例
`{"storeId":"SH01"}` 返回 `{"count":36}`。
## 异常与联调
无权限时返回 403。"""
SQL = """-- 前置检查
SHOW INDEX FROM orders;
-- 正向变更
CREATE INDEX idx_store ON orders(store_id);
-- 验证
SHOW INDEX FROM orders;
-- 回滚
-- DROP INDEX idx_store ON orders;"""
NACOS = """# 所属服务：orders
# 新增：orders.enabled
# 生效：重启
# 回滚：移除新增键
orders:
  enabled: true"""


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": 12, "taskTitle": "导出", "requirementNo": "REQ000010",
                     "taskStatus": "integrating", "artifacts": []}
        self.delivery = dict(frontend=None, sql=None, nacos=None, preparation="测试门店", version="dev abc123",
                             regression="回归旧入口", followUp="无遗留", cases=[
                                 dict(priority="P0", steps="选上海店", expected="36 条", method="导出",
                                      actual="36 | 36\n无差异", outcome="通过")])
        self.context = dict(apiBaseUrl="http://127.0.0.1:8080", tokenValue="token-1", taskId=12, developmentRunId=90)
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        directory = pathlib.Path(storage.name)
        paths = patch.multiple(server, DATA_DIR=directory, DB_PATH=directory / "test.sqlite3")
        paths.start()
        self.addCleanup(paths.stop)
        server.remember_run(self.context["apiBaseUrl"], {"id": 90, "taskId": 12, "projectId": 3})
        self.args = dict(self.context, result="passed", environment="local", delivery=self.delivery)
        self.changes = dict(frontend=False, sql=False, nacos=False)
        self.writes = []
        self.counter = 10
        self.task_url = self.context["apiBaseUrl"] + "/api/codex/tasks/12"
        self.artifact_url = self.context["apiBaseUrl"] + "/api/codex/development-runs/90/artifacts"
        mock = patch.object(server, "request_json", side_effect=self.request)
        self.request_mock = mock.start()
        self.addCleanup(mock.stop)

    def request(self, method, url, headers, payload=None):
        self.assertEqual(headers, {"satoken": "token-1"})
        if method == "GET":
            self.assertEqual(url, self.task_url)
            return copy.deepcopy(self.task)
        self.writes.append((method, url, payload))
        items = self.task["artifacts"]
        if method == "DELETE":
            self.assertTrue(url.startswith(self.artifact_url + "/"))
            items.remove(next(i for i in items if i["id"] == int(url.split("/")[-1])))
        elif method == "POST" and url == self.artifact_url:
            self.counter += 1
            items.append(dict(payload, id=self.counter, developmentRunId=90))
            return items[-1]
        elif method == "POST" and url == self.task_url + "/self-tests":
            return dict(payload, id=33)
        elif method == "POST" and url == self.task_url + "/dev-done":
            return {"id": 12, "taskStatus": "dev_done"}
        else:
            self.fail((method, url))

    def submit(self):
        return server.tool_submit_development_self_test(self.args)

    def handoff(self):
        return server.tool_mark_development_done(dict(self.context, changes=self.changes))

    def files(self):
        return {i["artifactName"]: i["artifactContent"] for i in self.task["artifacts"]}

    def test_published_guide_examples_match_mcp_contract(self):
        guide = pathlib.Path(server.__file__).parents[1] / "skills" / "requirement-workflow" / "delivery-guide.md"
        examples = dict(re.findall(r"```(json|sql|yaml)\n(.*?)\n```", guide.read_text(encoding="utf-8"), re.S))
        args = {**self.context, **json.loads(examples["json"])}
        args["delivery"].update(frontend=FRONTEND, sql=examples["sql"], nacos=examples["yaml"])
        response = server.handle_request({"id": 1, "method": "tools/call", "params": {
            "name": "submit_development_self_test", "arguments": args}})
        self.assertNotIn("error", response)
        self.assertEqual(len(self.files()), 5)
        self.assertIn("未执行 1 项", self.files()[d.REPORT])
        self.assertIn("T02", self.files()[d.SCOPE])

    def test_partial_upload_can_resume_without_duplicates_or_self_test(self):
        def fail_second(method, url, headers, payload=None):
            if method == "POST" and payload and payload.get("artifactName") == d.REPORT:
                raise TimeoutError()
            return self.request(method, url, headers, payload)
        self.request_mock.side_effect = fail_second
        with self.assertRaises(TimeoutError):
            self.submit()
        self.assertEqual(list(self.files()), [d.SCOPE])
        with self.assertRaisesRegex(ValueError, d.REPORT):
            self.handoff()
        self.request_mock.side_effect = self.request
        self.submit()
        self.assertEqual(len(self.task["artifacts"]), 2)
        self.assertEqual([url for _, url, _ in self.writes],
                         [self.artifact_url, self.artifact_url, self.task_url + "/self-tests"])

    def test_progress_response_binds_run_for_first_delivery(self):
        self.args.update(developmentRunId=92, projectId=3)
        with patch.object(server, "request_json", return_value={"id": 92, "taskId": 12, "projectId": 3}):
            server.tool_sync_development_progress(dict(self.context, runId=92, progressSummary="完成实现"))
        server.check_delivery_run(self.args["apiBaseUrl"], self.task, self.args)
        with self.assertRaisesRegex(ValueError, "运行"):
            server.check_delivery_run("https://another.example", self.task, self.args)

    def test_wrong_run_task_or_project_never_writes(self):
        server.remember_run(self.context["apiBaseUrl"], {"id": 91, "taskId": 13})
        for wrong in ({"developmentRunId": 91}, {"developmentRunId": 92}, {"projectId": 5}):
            with self.subTest(wrong=wrong), patch.dict(self.args, wrong), self.assertRaisesRegex(ValueError, "运行"):
                self.submit()
        self.assertFalse(self.writes)

    def test_live_rollback_statements_blocked(self):
        self.delivery["sql"] = SQL.replace("-- DROP INDEX", "DROP INDEX")
        with self.assertRaisesRegex(ValueError, "逐行"):
            self.submit()
        self.assertFalse(self.writes)

    def test_two_files_and_original_endpoint_payload(self):
        extra = dict(scopeSummary="范围", testPoints="自测", artifactSummary="已交付",
                     evidenceUrl="http://example.test/self-test", commitSummary="2 commits")
        self.args.update(extra)
        self.assertEqual(self.submit()["id"], 33)
        self.assertEqual(self.writes[-1], ("POST", self.task_url + "/self-tests",
                                          dict(extra, developmentRunId=90, result="passed", environment="local")))
        files = self.files()
        self.assertEqual(set(files), {"测试范围.md", "自测报告.md"})
        self.assertIn("| T01 | P0 | 选上海店 | 36 条 |", files[d.SCOPE])
        self.assertIn(r"| T01 | 导出 | 36 条 | 36 \| 36<br>无差异 | 通过 |", files[d.REPORT])
        self.assertNotIn("无差异", files[d.SCOPE])
        self.assertEqual(self.handoff()["taskStatus"], "dev_done")
        self.assertEqual(self.writes[-1], ("POST", self.task_url + "/dev-done", None))

    def test_all_five_files_native_and_not_truncated(self):
        self.delivery.update(frontend=FRONTEND, sql=SQL + "\n-- " + "长" * 60000, nacos=NACOS)
        self.changes.update(frontend=True, sql=True, nacos=True)
        self.submit()
        self.assertEqual(set(self.files()), {"前端对接文档.md", "SQL变更.sql", "nacos配置变更.yml", "测试范围.md", "自测报告.md"})
        for key, name in d.OPTIONAL.items():
            self.assertEqual(self.files()[name], self.delivery[key])
        self.assertNotIn("environment", next(i for i in self.task["artifacts"] if i["artifactName"] == d.NACOS))
        self.handoff()

    def test_pure_config_deletion_and_multiple_services(self):
        self.delivery.update(nacos=NACOS + "\n---\n# 服务：api\n# 删除：a.b\n# 生效：刷新\n# 回滚：恢复 a.b 为 1")
        self.submit()
        self.assertEqual(self.files()[d.NACOS], self.delivery["nacos"])

    def test_invalid_or_missing_inputs_never_write(self):
        for key, bad in [("frontend", "# 文档"), ("sql", SQL.split("-- 回滚")[0]), ("nacos", "---"),
                         ("nacos", "# 环境：线上\n" + NACOS), ("nacos", "# Data ID: orders.yml\n" + NACOS),
                         ("nacos", "```yaml\n" + NACOS + "\n```"), ("cases", []), ("sql", " ")]:
            with self.subTest(key=key), patch.dict(self.delivery, {key: bad}), self.assertRaises(ValueError):
                self.submit()
        del self.delivery["frontend"]
        with self.assertRaisesRegex(ValueError, "frontend"):
            self.submit()
        self.assertEqual(self.writes, [])

    def test_retries_skip_unchanged_and_replace_exact_record_only(self):
        old = {"id": 1, "artifactName": d.SCOPE, "developmentRunId": 19, "artifactContent": "旧范围"}
        self.task["artifacts"].append(old)
        self.submit()
        self.writes.clear()
        self.submit()
        self.assertEqual(len(self.writes), 1)
        self.delivery["preparation"] = "新准备条件"
        self.submit()
        self.assertEqual(self.writes[1], ("DELETE", self.artifact_url + "/11", None))
        self.assertEqual(len(self.task["artifacts"]), 3)
        self.assertIn(old, self.task["artifacts"])
        self.assertIn("新准备条件", self.files()[d.SCOPE])

    def test_failed_delete_stops_before_replacement(self):
        self.submit()
        self.delivery["preparation"] = "已变化"
        self.writes.clear()
        self.request_mock.side_effect = lambda m, *a: self.request(m, *a) if m == "GET" else self.fail_delete(m)
        with self.assertRaises(TimeoutError):
            self.submit()
        self.assertEqual(self.writes, ["DELETE"])

    def fail_delete(self, method):
        self.writes.append(method)
        raise TimeoutError()

    def test_conflicting_existing_files_do_not_get_overwritten(self):
        self.submit()
        self.writes.clear()
        self.delivery["preparation"] = "已变化"
        with patch.dict(self.task["artifacts"][-1], projectId=99), self.assertRaisesRegex(ValueError, "项目"):
            self.submit()
        self.task["artifacts"].append(self.task["artifacts"][-1])
        with self.assertRaisesRegex(ValueError, "多份"):
            self.submit()
        self.assertFalse(self.writes)

    def test_failed_and_unexecuted_results_are_honest_and_block_handoff(self):
        for verdict in ["未执行", "失败", "阻塞"]:
            self.delivery["cases"][0]["outcome"] = verdict
            self.args["result"] = "passed"
            with self.assertRaisesRegex(ValueError, "不能填报通过"):
                self.submit()
            self.args["result"] = "failed" if verdict == "失败" else "blocked"
            self.submit()
            self.assertIn(verdict, self.files()[d.REPORT])
            with self.assertRaisesRegex(ValueError, "不能提测"):
                self.handoff()
        self.assertFalse(any(url.endswith("/dev-done") for _, url, _ in self.writes))

    def test_handoff_ignores_history_rechecks_remote_files_and_declarations(self):
        self.submit()
        self.writes.clear()
        self.context["developmentRunId"] = 91
        with self.assertRaisesRegex(ValueError, "测试范围.md"):
            self.handoff()
        self.context["developmentRunId"] = 90
        for key, name in d.OPTIONAL.items():
            with patch.dict(self.changes, {key: True}), self.assertRaisesRegex(ValueError, name):
                self.handoff()
        with patch.dict(self.task["artifacts"][0], hasChange=False), self.assertRaises(ValueError):
            self.handoff()
        with patch.dict(self.task["artifacts"][0], artifactContent=""), self.assertRaises(ValueError):
            self.handoff()
        self.assertFalse(self.writes)

    def test_missing_optional_file_cannot_be_hidden_by_changing_flags(self):
        self.delivery["sql"] = SQL
        self.submit()
        self.task["artifacts"].pop(0)
        with self.assertRaisesRegex(ValueError, "交付清单"):
            self.handoff()

    def test_unverified_upload_never_posts_self_test(self):
        self.request_mock.side_effect = lambda m, *a: self.request(m, *a) if m == "GET" else None
        with self.assertRaisesRegex(ValueError, "缺少"):
            self.submit()
        self.assertFalse(any(call.args[1].endswith("/self-tests") for call in self.request_mock.call_args_list))
