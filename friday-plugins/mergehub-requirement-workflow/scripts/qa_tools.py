"""MergeHub QA records and evidence. Friday chooses how to test."""
import base64
import hashlib
import json
import re
import urllib.error
from pathlib import Path

from bug_tools import ID, TEXT, fields, obj

CHUNK = 480 * 1024
PRIORITY = {**TEXT, "enum": ["P0", "P1", "P2", "P3"]}
STATUS = {**TEXT, "enum": ["passed", "failed", "blocked", "skipped"]}
CASE = obj({**fields("code scenario preconditions expected"), "priority": PRIORITY},
           "code scenario preconditions expected priority".split())
RESULT = obj({**fields("code steps actual evidenceNote"), "status": STATUS,
              "screenshots": {"type": "array", "items": TEXT,
                              "description": "按步骤排列的已脱敏截图绝对路径。无图时给出 evidenceNote。"}},
             ["code", "steps", "actual", "status"])
CONFIRMED = {"type": "boolean", "enum": [True]}
SECRET = re.compile(r"(?i)(?:\b(?:satoken|authorization|cookie|password|passwd|access_token|refresh_token)|密码)\s*[:=：]\s*[^\s*]+|https?://[^/\s]+:[^/\s]+@")


def check_content(value):
    if SECRET.search(json.dumps(value, ensure_ascii=False)):
        raise ValueError("内容疑似包含凭据，请脱敏后再提交。")


def image_file(name):
    path = Path(name)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size > 24 * CHUNK:
        raise ValueError("请提供不超过 11.25 MiB 的本地脱敏截图绝对路径。")
    data = path.read_bytes()
    if len(data) <= 12 or not (data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))
                              or data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        raise ValueError("仅接受 PNG、JPEG、WebP 截图。")
    return data


def archive(call, args):
    run = f"/runs/{args['runId']}"
    report = {"summary": args["summary"], "results": []}
    pending = {}
    for item in args["results"]:
        row = {k: v for k, v in item.items() if k != "screenshots"}
        row["images"] = []
        for path in item.get("screenshots", []):
            digest = hashlib.sha256(image_file(path)).hexdigest()
            row["images"].append(digest)
            pending[digest] = path
        if not row["images"] and not row.get("evidenceNote"):
            raise ValueError("缺少截图时请提供原因和替代证据，未验证的内容不要标记通过。")
        report["results"].append(row)
    check_content(report)
    current = call("GET", run + "/check")
    codes = [r["code"] for r in report["results"]]
    if sorted(codes) != sorted(current["spec"]["codes"]):
        raise ValueError("请为本轮选取的每个用例提交一条结果，未执行项使用 skipped。")
    for digest, path in pending.items():
        data = image_file(path)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("截图已变化，请重新核对。")
        uploaded = set(current.get("uploaded", {}).get(digest, []))
        for pos in range(0, len(data), CHUNK):
            if pos // CHUNK in uploaded:
                continue
            call("PUT", run + "/images", {"digest": digest, "index": pos // CHUNK,
                                          "data": base64.b64encode(data[pos:pos + CHUNK]).decode("ascii")})
    return call("POST", run + "/archive", report)


def register(tools, credentials, validate, request, store):
    def add(name, description, props, required, operation, read=False):
        schema = obj({"apiBaseUrl": TEXT, **props}, required)

        def handle(args):
            validate(args, schema, name)
            data = {k: v for k, v in args.items() if k != "apiBaseUrl"}
            check_content(data)
            api, headers = credentials(args)

            def call(method, path, body=None):
                try:
                    return request(method, api + "/api/qa" + path, headers, body)
                except urllib.error.HTTPError as err:
                    if err.code == 409:
                        raise ValueError("测试用例、批次或 Bug 版本变化。暂停测试，重新读取并核对，不能跳过审核。") from None
                    if err.code == 400:
                        try:
                            detail = json.loads(err.read(2048)).get("message")
                        except (ValueError, AttributeError):
                            detail = None
                        raise ValueError(detail or "测试记录校验失败，请核对任务、用例和审核状态。") from None
                    raise
            result = operation(call, data)
            if name in ("get_qa_plan", "submit_qa_plan", "archive_qa_report", "get_qa_report"):
                session = store.read() or {}
                web = session.get("webBaseUrl") if session.get("apiBaseUrl") == api else None
                page = (web or api).rstrip("/") + "/requirement-tasks?"
                if name.endswith("_plan"):
                    plan = result.get("plan") if name == "get_qa_plan" else result
                    if plan:
                        result["reviewUrl"] = page + f"qaTask={plan['taskId']}&qaVersion={plan['versionNo']}"
                        result["nextStep"] = {"submitted": "wait_for_human_review", "approved": "start_approved_run",
                                              "rejected": "revise_and_resubmit"}.get(plan["status"], "get_latest_plan")
                else:
                    result["reportUrl"] = page + f"qaReport={data['runId']}"
            return result

        tools[name] = {"description": description, "schema": schema, "handler": handle,
                       "annotations": {"readOnlyHint": read, "destructiveHint": False,
                                       "idempotentHint": read, "openWorldHint": True}}

    def plan(call, data):
        version = f"?version={data['version']}" if "version" in data else ""
        return call("GET", f"/tasks/{data['taskId']}/plan{version}")

    def submit(call, data):
        task = data.pop("taskId")
        base = data.pop("baseVersion")
        codes = [item["code"] for item in data["cases"]]
        if not codes or len(set(codes)) != len(codes):
            raise ValueError("请提供编号唯一的测试用例。")
        return call("POST", f"/tasks/{task}/plan", {"baseVersion": base, "scope": data})

    def start(call, data):
        if ("bugId" in data) != ("bugRevision" in data):
            raise ValueError("回归请提供原 Bug 和待验证版本。")
        result = call("POST", "/runs", data)
        if result.get("archivedAt"):
            raise ValueError("批次已归档，请查阅历史记录。新一轮测试需使用新请求编号。")
        return result

    def issue(call, data):
        run = data.pop("runId")
        data.pop("confirmed")
        if "existingBugId" not in data and not all(data.get(k) for k in ("title", "taskId", "priority", "severity")):
            raise ValueError("新建 Bug 需要标题、研发任务编号、优先级和严重程度。")
        return call("POST", f"/runs/{run}/bugs", data)

    add("get_qa_plan", "读取本人测试任务的当前用例、审核意见和版本。未通过必须等待本人在 MergeHub 手动确认。",
        {"taskId": ID, "version": ID}, ["taskId"], plan, True)
    add("submit_qa_plan", "提交测试目标、前提和验收标准，baseVersion 为当前最新版号，首次填 0。返回审核链接后停止。不要提交密码。",
        {"taskId": ID, "baseVersion": {"type": "integer", "minimum": 0}, **fields("environment accountRole dataImpact"),
         "cases": {"type": "array", "items": CASE, "minItems": 1, "maxItems": 500}},
        "taskId baseVersion environment accountRole dataImpact cases".split(), submit)
    add("start_qa_run", "执行测试前核验获批范围并登记批次。使用最新 plan 的 id 和 digest。requestId 每轮唯一，恢复同轮保持不变。具体测试由 Friday 自主完成。",
        {"taskId": ID, "planId": ID, **fields("digest requestId buildLabel"), "codes": {"type": "array", "items": TEXT},
         "bugId": ID, "bugRevision": ID, "previousRunId": ID},
        "taskId planId digest requestId buildLabel codes".split(), start)
    add("check_qa_run", "核验本轮是否仍可继续。遇到变化停止并重新核对。", {"runId": ID}, ["runId"],
        lambda call, d: call("GET", f"/runs/{d['runId']}/check"), True)
    add("archive_qa_report", "归档真实执行步骤、结果及脱敏截图，自动生成 Markdown 测试产物。steps 填完整步骤，summary 写覆盖、风险及回归对照。核实脱敏后传 redacted=true。不会提交正式验收。",
        {"runId": ID, "summary": TEXT, "results": {"type": "array", "items": RESULT}, "redacted": CONFIRMED},
        ["runId", "summary", "results", "redacted"], archive)
    add("list_qa_runs", "分页查看本人测试任务初测及回归历史，不包含报告正文。", {"taskId": ID, "page": ID}, ["taskId"],
        lambda call, d: call("GET", f"/tasks/{d['taskId']}/runs?page={d.get('page',1)}"), True)
    add("get_qa_report", "获取归档的 Markdown、用例、测试结果、Bug 和报告链接。", {"runId": ID}, ["runId"],
        lambda call, d: call("GET", f"/runs/{d['runId']}"), True)
    add("list_bug_qa_reports", "根据 Bug 获取关联的历次测试报告编号和失败用例。", {"bugId": ID}, ["bugId"],
        lambda call, d: call("GET", f"/bugs/{d['bugId']}/reports"), True)
    add("report_qa_bug", "查重且获得提报授权后，将失败用例关联 existingBugId 或提报到指定研发 taskId 并通知。禁止对原回归失败重复建单。",
        {"runId": ID, "code": TEXT, "confirmed": CONFIRMED, "existingBugId": ID, "taskId": ID,
         "priority": PRIORITY, **fields("title severity")}, ["runId", "code", "confirmed"], issue)
    add("submit_qa_conclusion", "仅当测试本人明确要求提交整项正式测试结论时调用，会改变测试任务及需求状态。禁止用单个 Bug 回归代替全量通过。",
        {"runId": ID, "outcome": {**TEXT, "enum": ["passed", "failed", "blocked"]}, "confirmed": CONFIRMED},
        ["runId", "outcome", "confirmed"],
        lambda call, d: call("POST", f"/runs/{d['runId']}/conclusion",
                             {"outcome": d["outcome"], "confirmed": d["confirmed"]}))
