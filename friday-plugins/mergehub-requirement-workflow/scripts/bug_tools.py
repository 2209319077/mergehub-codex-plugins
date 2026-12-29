"""MCP surface for the versioned MergeHub defect workflow. No approval POST is exposed."""
import re
import subprocess
import urllib.error
import urllib.parse
from pathlib import Path

import browser_login

ID = {"type": "integer", "minimum": 1}
TEXT = {"type": "string", "minLength": 1}
PAGING = {"page": ID, "size": {**ID, "maximum": 100}, "status": TEXT, "priority": TEXT, "query": TEXT}


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def fields(names):
    return dict.fromkeys(names.split(), TEXT)


def git_delivery(directory, revision, requirement_no, bug_id):
    path = Path(directory)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("请提供实际修改的本地 Git 仓库绝对路径。")
    if revision != "HEAD" and not re.fullmatch(r"[0-9a-fA-F]{7,64}", revision):
        raise ValueError("仅接受 HEAD 或提交哈希。")

    def git(*args):
        result = subprocess.run(["git", "-C", str(path), "--no-pager", *args], timeout=12,
                                capture_output=True, text=True)
        if result.returncode:
            raise ValueError("无法核对本地 Git 提交，请检查仓库和提交号。")
        return result.stdout.strip()

    commit = git("rev-parse", "--verify", revision + "^{commit}")
    git("merge-base", "--is-ancestor", commit, "HEAD")
    branch = git("branch", "--show-current")
    message = git("show", "--no-patch", "--format=%B", commit)
    files = git("diff-tree", "--root", "--no-commit-id", "--name-only", "-r", commit)
    if not branch or not files or requirement_no not in re.findall(r"\bREQ\d{6}\b", message):
        raise ValueError(f"请核对分支、变更文件与提交信息。提交必须包含 {requirement_no}。")
    identifiers = {int(n) for n in re.findall(r"(?<![A-Za-z0-9])BUG(\d{1,18})(?![A-Za-z0-9])", message, re.I)}
    if identifiers and bug_id not in identifiers:
        raise ValueError(f"提交关联了其他 Bug，请核对 BUG{bug_id:06d} 的提交。")
    if revision == "HEAD" and not identifiers:
        raise ValueError(f"最新提交缺少 BUG{bug_id:06d}，请核对变更后明确指定 commit 哈希。")
    return {"branch": branch, "commitId": commit, "commitMessage": message, "files": files}


def register(tools, credentials, validate, request, store):
    def add(name, description, props, required, operation, read=False):
        schema = obj({"apiBaseUrl": TEXT, **props}, required)

        def handle(args):
            validate(args, schema, name)
            api, headers = credentials(args)

            def call(method, path, body=None):
                try:
                    return request(method, api + "/api/bugs" + path, headers, body)
                except urllib.error.HTTPError as error:
                    if error.code == 409:
                        raise ValueError("Bug 已更新，请重新获取详情和历史，不得自动覆盖或重试。") from None
                    if error.code == 400:
                        raise ValueError("状态、任务归属或必填字段校验失败，请重新核对 Bug 详情和操作。") from None
                    raise

            data = {k: v for k, v in args.items() if k != "apiBaseUrl"}
            return operation(call, data)

        tools[name] = {"handler": handle, "description": description, "schema": schema,
                       "annotations": {"readOnlyHint": read, "destructiveHint": False, "openWorldHint": True}}

    def listing(call, data):
        return call("GET", "?" + urllib.parse.urlencode(data))

    add("list_my_bugs", "查询分配给我的 Bug，默认仅显示待我处理。可按阶段、优先级、需求编号或标题筛选。",
        {**PAGING, "scope": {"type": "string", "enum": ["mine", "todo", "reported", "verify"]}}, [],
        lambda call, data: listing(call, {"scope": "todo", **data}), True)
    add("list_requirement_bugs", "查询需求或具体任务的 Bug。", {**PAGING, "requirementId": ID, "taskId": ID},
        ["requirementId"], listing, True)

    add("list_bug_tasks", "不传参数查询本人的可提报测试任务，传 requirementId 查询该需求下可分配的研发任务。",
        {"requirementId": ID}, [], lambda call, data: call("GET", "/tasks" + ("?" + urllib.parse.urlencode(data) if data else "")), True)

    def get(path):
        return lambda call, data: call("GET", f"/{data['bugId']}" + path)

    for name, suffix, description in [
        ("get_bug_detail", "", "读取 Bug、当前分析版本、审核、自测、验收信息。"),
        ("get_bug_delivery", "/delivery", "获取当前任务的开发记录和产物编号、名称，无需加载产物正文。"),
        ("get_bug_context", "/context", "研发获取本人的 Bug、需求任务、原始方案、产物、Git 提交和历次退回记录。"),
        ("get_bug_history", "/history", "按版本倒序查看 Bug 流转和每轮修复。"),
    ]:
        add(name, description, {"bugId": ID}, ["bugId"], get(suffix), True)

    def review(call, data):
        row = get("")(call, data)
        bug, details = row["bug"], row["details"]
        session = store.read()
        origin = browser_login.origin(session["webBaseUrl"] if session else data.get("webBaseUrl", ""))
        version = details["analysisVersion"]
        return {"status": bug["status"], "revision": bug["revision"], "analysisVersion": version,
                "analysis": details.get("analysis"), "approvedVersion": details.get("approvedVersion"),
                "reviewUrl": f"{origin}/bugs?bugId={bug['id']}&analysisVersion={version}",
                "instruction": "请研发本人打开链接审核根因和方案。不得自行点击或代替批准。"}

    add("review_bug_analysis", "仅生成指定版本的人工审核链接并读取审核状态，不能代审。",
        {"bugId": ID, "webBaseUrl": TEXT}, ["bugId"], review, True)
    add("get_bug_analysis", "读取当前分析和审核人、审核版本。", {"bugId": ID}, ["bugId"],
        lambda call, data: get("")(call, data)["details"], True)
    report = {**fields("title priority severity project application stage category environment testUrl steps expected actual attachments"),
              "requirementId": ID, "taskId": ID, "testTaskId": ID}
    add("report_bug", "测试人员向同一需求的具体研发任务提报 Bug。附件使用链接，不含账号密码。",
        report, "requirementId taskId testTaskId title priority severity environment steps expected actual".split(),
        lambda call, data: call("POST", "", data))

    def write(name, action, description, props=None, required=(), versioned=False, prepare=None):
        base = {"bugId": ID, "revision": ID}
        if versioned:
            base["analysisVersion"] = ID

        def submit(call, data):
            bug_id = data.pop("bugId")
            if prepare:
                data = prepare(call, bug_id, data)
            return call("POST", f"/{bug_id}/actions/{action}", data)

        add(name, description, {**base, **(props or {})}, [*base, *required], submit)

    write("start_bug_analysis", "inspect", "仅开始只读复现和诊断，禁止修改代码。")
    analysis = fields("reproduction cause category solution impact risks testPlan files")
    write("submit_bug_analysis", "analyze", "提交根因和方案，进入人工审核。任何修订都会撤销原批准。提交后停止并等待。",
          {"analysis": obj(analysis, "reproduction cause solution impact risks testPlan".split())}, ["analysis"])
    write("start_bug_fix", "start", "仅限人工已通过的具体分析版本。服务端成功返回 fixing 后才允许修改代码。",
          versioned=True)
    write("transfer_bug", "transfer", "转交同一需求下另一研发任务并撤销批准。",
          {"targetTaskId": ID, "reason": TEXT}, ["targetTaskId", "reason"])
    write("request_bug_termination", "request-termination", "仅 P2/P3 可申请测试确认终止。", {"reason": TEXT}, ["reason"])
    write("defer_bug", "defer", "仅测试本人明确批准后延期 P2/P3，日期 YYYY-MM-DD，继续跟踪。",
          {"deferredUntil": TEXT, "reason": TEXT}, ["deferredUntil", "reason"])

    def prepare_fix(call, bug_id, data):
        context = call("GET", f"/{bug_id}/delivery")
        bug = context["detail"]["bug"]
        if bug["revision"] != data["revision"] or bug["status"] != "fixing":
            raise ValueError("请先核对当前修复状态和版本。")
        details = context["detail"]["details"]
        if details.get("approvedVersion") != data["analysisVersion"] or details.get("analysisVersion") != data["analysisVersion"]:
            raise ValueError("根因与方案尚未通过本版人工审核。")
        values = git_delivery(data.pop("repositoryPath"), data.pop("commit", "HEAD"), bug["requirementNo"], bug_id)
        runs = context.get("runs", [])
        if "runId" not in data:
            if len(runs) > 1:
                raise ValueError("存在多条开发记录，请核对项目和仓库后指定 runId。")
            if runs:
                data["runId"] = runs[0]["runId"]
        if "runId" in data and not any(item["runId"] == data["runId"] for item in runs):
            raise ValueError("开发记录不属于当前研发任务。")
        if data.get("artifactIds"):
            options = {item["id"] for item in context["artifacts"] if item["runId"] == data.get("runId")}
            if not set(data["artifactIds"]).issubset(options):
                raise ValueError("请核对产物所属的开发记录。")
        return {"revision": data.pop("revision"), "analysisVersion": data.pop("analysisVersion"),
                "fix": {**values, **data}}

    write("submit_bug_fix", "fix", "读取本地 Git 自动填充分支、提交、文件和唯一开发记录，关联原任务。仅上传已核对的修复。",
          {**fields("repositoryPath commit summary regression"), "runId": ID, "artifactIds": {"type": "array", "items": ID}},
          ["repositoryPath", "summary", "regression"], True, prepare_fix)
    test = {**fields("environment steps outcome evidenceUrl"), "result": {"type": "string", "enum": ["passed", "failed", "blocked"]}}
    write("submit_bug_self_test", "self-test", "只记录当前修复实际执行的自测及证据，未执行时记录 blocked。",
          {"selfTest": obj(test, ["environment", "steps", "outcome", "result"])}, ["selfTest"], True)
    write("request_bug_verification", "submit", "当前修复自测通过后提交测试验收并通知验证人。", versioned=True)
    for name, action, description in [
        ("verify_bug", "pass", "测试人员本人明确验收通过后关闭 Bug。"),
        ("return_bug", "return", "测试验证失败，退回研发重新分析及审核。"),
        ("terminate_bug", "terminate", "测试人员确认无需修复后终止。"),
        ("reject_bug_termination", "reject-termination", "测试拒绝终止，要求重新分析。"),
    ]:
        write(name, action, description, {"reason": TEXT, "evidenceUrl": TEXT}, ["reason"])
